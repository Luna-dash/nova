"""Read-only logical request inspection, distinct from transport delivery evidence."""
import json
import re


def sanitize(value):
    """Best-effort display filtering; never load credentials or attachment bytes."""
    if isinstance(value, dict):
        image = (str(value.get('media_type', value.get('mime_type', ''))).startswith('image/')
                 or value.get('type') in ('base64', 'image'))
        return {k: ('[redacted]' if k.lower() in {
            'authorization', 'api_key', 'apikey', 'password', 'secret', 'access_token',
            'refresh_token', 'base64', 'api-key', 'x-api-key'} or
            (k == 'data' and image) else sanitize(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r'data:[^\s"\']+;base64,[A-Za-z0-9+/=]+', '[image data omitted]', value)
        value = re.sub(r'(?i)\bBearer\s+[^\s"\']+', 'Bearer [redacted]', value)
        value = re.sub(r'(?i)(\b(?:api[_-]?key|password|secret|access_token)\b["\']?\s*[:=]\s*["\']?)[^\s"\',}]+', r'\1[redacted]', value)
        return value
    return value


def report(kind, request, **metadata):
    clean = sanitize(request)
    size = lambda item: len(json.dumps(item, ensure_ascii=False))
    return {'kind': kind, 'stage': 'logical_request_before_provider_projection',
            'warning': 'Read-only snapshot, not proof of network delivery. Display filtering is '
                       'best effort; arbitrary secrets in prose may remain. Review before sharing.',
            **metadata, 'request': clean,
            'sizes': {'unit': 'characters_of_display_json_not_tokens',
                      'messages': [size(m) for m in clean.get('messages', [])],
                      'tools': size(clean.get('tools', []))}}


def preview(controller):
    frame = controller.request_frame()
    run = controller.active or controller.last_run
    if run is None:
        runs = controller.store.runs(controller.session)
        run = runs[-1]['id'] if runs else None
    if run is None:
        history = []
    elif controller.context_manager:
        history = controller.context_manager.request_messages(run)
    else:
        history = controller.store.context(run) + controller.context_contributions.messages(run)
    return report('preview', {'messages': controller.request_prefix(run, frame).compose(history),
                              'tools': frame.tools},
                  session=controller.session, run=run,
                  prefix={'persona': frame.prefix.persona_info(),
                          'project_rules': frame.prefix.project_rules_info()},
                  preview_boundary='Current stored context only; unsent input, queued tasks and '
                                   'pending compaction are not applied. Sending may change selection.')


def recorded(store, session, step='latest'):
    from nova.store.archive import SKELETON_MARKER, SkeletonizedPayloadError, skeleton_reference
    query = '''SELECT s.id, s.run_id, s.state, s.request_json FROM steps s
               JOIN runs r ON r.id=s.run_id WHERE r.session_id=?'''
    args = [session]
    if step != 'latest':
        query += ' AND s.id=?'
        args.append(step)
    row = store.db.execute(query + ' ORDER BY s.rowid DESC LIMIT 1', args).fetchone()
    if row is None:
        raise ValueError('No request snapshot for this session/step')
    try:
        payload = store.load_payload(row['request_json'])
    except SkeletonizedPayloadError:
        stub = skeleton_reference(row['request_json']) or {}
        req = {'messages': [], 'tools': []}
        if isinstance(stub.get('image_projection'), dict):
            req.update(stub['image_projection'])
        if isinstance(stub.get('model_projection'), dict):
            req.update(stub['model_projection'])
        return report('skeletonized', req, session=session, step=row['id'], run=row['run_id'],
                      state=row['state'], skeleton=stub.get(SKELETON_MARKER))
    return report('recorded', payload, session=session,
                  step=row['id'], run=row['run_id'], state=row['state'])
