"""Host-resolved, durable directory contexts for delegated tasks.

The event journal is the revision history; sessions/session_access are its materialized
view. Directory binding never changes tool capabilities or replays an operation.
"""
import json
from pathlib import Path
import threading
from types import SimpleNamespace

from nova.tools.workspace import Workspace, ReadError

EVENT = 'delegation_directories_changed'


def current(store, record):
    rows = store.session_events(record['child_session_id'])
    for event in reversed(rows):
        if event['kind'] == EVENT:
            return json.loads(event['payload_json'])['directory_context']
    return None


def parent_context(service, record):
    from nova.tools.workspace import resolve_effective_access_paths
    store = service.store
    parent = store.session_info(store.run(record['origin_run_id'])['session_id'])
    file_scope = getattr(service, 'file_scope', 'workspace') or 'workspace'
    trusted_paths = tuple(getattr(service, 'trusted_paths', ()) or ())
    access_paths = resolve_effective_access_paths(
        store.access_paths(parent['id']),
        file_scope=file_scope,
        trusted_paths=trusted_paths,
        protected_paths=service.protected_paths,
    )
    return SimpleNamespace(workspace=Path(parent['workspace']),
                           files_dir=parent.get('files_dir'),
                           memory_dir=getattr(service, 'memory_dir', None),
                           access_paths=access_paths,
                           file_scope=file_scope,
                           protected_paths=service.protected_paths, cancelled=threading.Event())


def resolve(service, record, spec, *, previous=None, copy_root=None):
    if not isinstance(spec, dict) or set(spec) - {'workspace', 'access_paths', 'results_dir'}:
        raise ValueError('directory_context: expected workspace, access_paths and/or results_dir')
    parent = parent_context(service, record)
    ws = Workspace(parent, service.protected_paths, threading.Event())
    executing = record['effective_policy'].get('host_execute', False)
    writing = executing or record['effective_policy'].get('write', False)

    from nova.core.dangerous_actions import is_hard_sensitive_path
    _SENSITIVE_ROOT_PARTS = frozenset({'.git', '.github', '.gitlab', '.ssh', '.aws', '.gnupg', '.nova'})

    def target(raw, mode='read', directory=False):
        try:
            p = ws.target(raw, write=mode == 'write')
            if directory and not p.is_dir():
                raise ReadError('not_directory')
            if mode == 'write' and p != ws.root:
                if is_hard_sensitive_path(p) or any(part.lower() in _SENSITIVE_ROOT_PARTS for part in p.parts):
                    raise ReadError('sensitive_directory_root')
            return str(p)
        except (ReadError, ValueError, OSError) as exc:
            raise ValueError(f'directory_context: {raw}: {exc}; select an existing path within '
                             'the parent workspace, task files or access grants; obtain parent '
                             'access before sharing a new external location') from exc

    root = spec.get('workspace', previous['workspace'] if previous else copy_root or str(ws.root))
    # Registered worktrees have their own host binding, independent of parent roots.
    if copy_root:
        if Path(root).resolve() != Path(copy_root).resolve():
            raise ValueError('directory_context.workspace conflicts with registered worktree binding')
        from nova.directories import checked_directory
        root = str(checked_directory(copy_root))
    else:
        root = target(root, 'write' if writing else 'read', directory=True)
    grants = {g['path']: g['mode'] for g in (previous or {}).get('access_paths', [])}
    requested = spec.get('access_paths', [])
    if not isinstance(requested, list) or len(requested) > 64:
        raise ValueError('directory_context.access_paths requires at most 64 path/mode entries')
    for g in requested:
        if (not isinstance(g, dict) or set(g) != {'path', 'mode'} or
                g['mode'] not in ('read', 'write')):
            raise ValueError('directory_context.access_paths entries require path and read/write mode')
        p = target(g['path'], g['mode'])
        if grants.get(p) != 'write':
            grants[p] = g['mode']
    # Revalidate previously inherited access too (including parent revocations).
    for p, mode in grants.items():
        target(p, mode)
    results = spec.get('results_dir', (previous or {}).get('results_dir'))
    if results is not None:
        results_mode = 'write' if writing else 'read'
        results = target(results, results_mode, directory=True)
        grants[results] = grants.get(results, results_mode)
    if len(grants) > 64:
        raise ValueError('directory_context: too many shared locations')
    return {'workspace': root, 'access_paths': [{'path': p, 'mode': m} for p, m in sorted(grants.items())],
            'results_dir': results, 'revision': (previous or {}).get('revision', 0) + 1}


def persist(service, record, value, *, call_id):
    service.store.bind_delegation_directories(record['id'], value, call_id=call_id)


def validate(service, record, value):
    child = service.store.session_info(record['child_session_id'])
    if (child['workspace'] != value['workspace'] or
            service.store.access_paths(child['id']) != value['access_paths'] or
            child.get('files_dir') or child.get('runtime_dir') or child['workspace_kind'] != 'directory'):
        raise ValueError('Delegated directory context changed outside host binding')
    checked = resolve(service, record, {}, previous=value,
                      copy_root=service.work_context.workspace(record))
    checked['revision'] = value['revision']
    if checked != value:
        raise ValueError('Delegated directory context is no longer authorized')


def update(service, ident, spec, *, call_id):
    record, _, _ = service._resolved(ident)
    store = service.store
    with store.transaction():
        for event in reversed(store.session_events(record['child_session_id'])):
            if event['kind'] == EVENT and json.loads(event['payload_json']).get('call_id') == call_id:
                return json.loads(event['payload_json'])['directory_context']
        previous = current(store, record)
        value = resolve(service, record, spec, previous=previous,
                        copy_root=service.work_context.workspace(record))
        # Frozen file_write grants refer to the original root. Never rebase them.
        if record['effective_policy'].get('write_paths') and value['workspace'] != previous['workspace']:
            raise ValueError('file_write workspace is bound to frozen write_paths; share additional paths instead')
        persist(service, record, value, call_id=call_id)
        return value
