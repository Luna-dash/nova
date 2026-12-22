"""Frozen conversation forks and explicit workspace-state context invalidation."""
import json
from pathlib import Path

from nova.store.records import encode, now, uid


class BranchMixin:
    def invalidate_file_observations(self, session, details):
        # A completed synthetic run makes this durable context, even after restart.
        run = uid()
        self.db.execute("INSERT INTO runs(id,session_id,status,created_at,config_json) VALUES (?,?,'completed',?,'{}')",
                        (run, session, now()))
        self._message(session, run, 'user', {'workspace_state_changed': details,
                      'guidance': 'Workspace files and conversation have independent histories. '
                      'Previous file observations may be stale. Re-read files before editing. '
                      'External side effects were NOT undone.'}, index=False)
        self._event(session, run, 'workspace_context_invalidated', details)
        obs_fn = getattr(self, 'observed_file_hashes', None)
        save_obs_fn = getattr(self, 'save_observed_file_hashes', None)
        if callable(obs_fn) and callable(save_obs_fn):
            existing = obs_fn(session)
            if existing:
                from nova.core.file_observations import INVALIDATED_HASH
                save_obs_fn(session, {k: INVALIDATED_HASH for k in existing})

    def _acknowledge_workspace_invalidation(self, session, inv_id):
        self.db.execute(
            'INSERT INTO session_workspace_invalidations(session_id, last_invalidation_id) VALUES (?,?) '
            'ON CONFLICT(session_id) DO UPDATE SET last_invalidation_id=MAX(last_invalidation_id, excluded.last_invalidation_id)',
            (session, int(inv_id)),
        )

    def record_workspace_file_invalidation(self, session, workspace, details):
        resolved = str(Path(workspace).resolve())
        cur = self.db.execute(
            'INSERT INTO workspace_file_invalidations(workspace, source_session_id, details_json, created_at) '
            'VALUES (?,?,?,?)',
            (resolved, session, encode(details), now()),
        )
        inv_id = int(cur.lastrowid)
        self._acknowledge_workspace_invalidation(session, inv_id)
        return inv_id

    def sync_workspace_file_invalidations(self, session):
        if not self.capabilities.workspace_file_invalidations:
            return None
        row = self.db.execute(
            'SELECT last_invalidation_id FROM session_workspace_invalidations WHERE session_id=?',
            (session,),
        ).fetchone()
        last_id = int(row[0]) if row else 0
        latest = self.db.execute(
            'SELECT MAX(id) FROM workspace_file_invalidations WHERE id > ?',
            (last_id,),
        ).fetchone()[0]
        if latest is None:
            return None
        has_history = self.db.execute(
            'SELECT 1 FROM messages WHERE session_id=? LIMIT 1',
            (session,),
        ).fetchone() is not None
        if not has_history:
            self._acknowledge_workspace_invalidation(session, latest)
            return None
        try:
            session_ws = Path(self.workspace(session)).resolve()
        except OSError:
            return None
        candidates = self.db.execute(
            'SELECT id, workspace, source_session_id, details_json FROM workspace_file_invalidations '
            'WHERE id > ? ORDER BY id ASC',
            (last_id,),
        ).fetchall()
        matched = []
        for cand in candidates:
            try:
                cand_ws = Path(cand['workspace']).resolve()
            except OSError:
                continue
            if session_ws == cand_ws or session_ws.is_relative_to(cand_ws) or cand_ws.is_relative_to(session_ws):
                matched.append(cand)
        self._acknowledge_workspace_invalidation(session, latest)
        if not matched:
            return None
        latest_match = matched[-1]
        details = json.loads(latest_match['details_json'])
        if len(matched) > 1:
            completed = []
            seen = set()
            for item in matched:
                parsed = json.loads(item['details_json'])
                for rel in parsed.get('completed') or ():
                    if rel not in seen:
                        seen.add(rel)
                        completed.append(rel)
            details = {**details, 'completed': completed, 'restores_count': len(matched)}
        details = {**details, 'restored_by_session': latest_match['source_session_id']}
        self.invalidate_file_observations(session, details)
        return int(latest_match['id'])

    def branch_session(self, parent, cut_run, request_key, *, attachment_service=None):
        if not isinstance(request_key, str) or not request_key or len(request_key) > 200:
            raise ValueError('invalid_branch_request_key')
        old = self.db.execute('SELECT * FROM session_branches WHERE parent_id=? AND request_key=?',
                              (parent, request_key)).fetchone()
        if old:
            if old['cut_run'] != cut_run:
                raise ValueError('branch_request_key_reused')
            return {'session': old['session_id'], 'draft': json.loads(old['draft_json'])}
        source = self.session_info(parent)
        cut = self.run(cut_run)
        if cut['session_id'] != parent:
            raise ValueError('branch_run_session_mismatch')
        task = self.db.execute("SELECT payload_json FROM inputs WHERE run_id=? AND kind='task' ORDER BY accepted_seq LIMIT 1",
                               (cut_run,)).fetchone()
        if task is None:
            raise ValueError('branch_requires_user_request')
        draft = json.loads(task[0])
        previous = self.db.execute('SELECT id FROM runs WHERE session_id=? AND rowid < '
                                  '(SELECT rowid FROM runs WHERE id=?) ORDER BY rowid DESC LIMIT 1',
                                  (parent, cut_run)).fetchone()
        records = self.context_records(previous[0], _include_terminal_facts=True) if previous else []
        # context_records is a projection, not a live reference to the parent.
        with self.transaction():
            child = self.create_session(source['workspace'], workspace_kind=source['workspace_kind'],
                                        project_rules_path=source.get('project_rules_path'))
            for column in ('main_model_json', 'persona_id', 'workspace_name'):
                self.db.execute(f'UPDATE sessions SET {column}=? WHERE id=?', (source.get(column), child))
            if source.get('files_dir') and source.get('runtime_dir'):
                from pathlib import Path
                from nova.directories import checked_directory
                child_files = (
                    Path(source['workspace'])
                    if source.get('workspace_kind') in ('scratch', 'retained')
                    else Path(source['files_dir']).parent / child
                )
                child_files = checked_directory(child_files, create=True)
                for sub in ('working-files', 'results'):
                    checked_directory(child_files / sub, create=True)
                child_runtime = checked_directory(Path(source['runtime_dir']).parent / child, create=True)
                self.db.execute(
                    'INSERT INTO session_directories(session_id, files_dir, runtime_dir) VALUES (?,?,?)',
                    (child, str(child_files), str(child_runtime)),
                )
            references = {}
            service = attachment_service

            def _service():
                nonlocal service
                if service is None:
                    from nova.attachments import AttachmentService
                    service = AttachmentService(self, self.path.parent / 'attachments')
                return service

            def clone_content(value):
                if isinstance(value, list):
                    return [clone_content(item) for item in value]
                if not isinstance(value, dict):
                    return value
                result = {key: clone_content(item) for key, item in value.items()}
                ident = result.get('artifact_id')
                if ident:
                    if ident not in references:
                        from nova.attachments import AttachmentError
                        svc = _service()
                        parent_rec = self.attachment(parent, ident)
                        if parent_rec is not None and parent_rec.get('source_path'):
                            try:
                                svc.verify_record(parent, ident, allow_authorized_modified=False)
                                copied = svc.reference_file(child, parent_rec['source_path'])
                            except AttachmentError as exc:
                                if str(exc) in ('attachment_hash_changed', 'attachment_size_changed'):
                                    auth_path = svc.authorized_source_path(parent, parent_rec)
                                    if auth_path is not None:
                                        copied = svc.reference_file(child, auth_path)
                                    else:
                                        raise
                                else:
                                    raise
                        else:
                            attachment, data = svc.read_verified(parent, ident)
                            copied = svc.import_bytes(child, data, name=attachment['name'])
                        references[ident] = copied['id']
                    result['artifact_id'] = references[ident]
                return result

            if draft.get('attachments'):
                draft['attachments'] = [{'artifact_id': ident} for ident in draft['attachments']]
            draft = clone_content(draft)
            self.db.execute('INSERT INTO session_branches VALUES (?,?,?,?,?)',
                            (child, parent, cut_run, request_key, encode(draft)))
            if records:
                inherited = uid()
                self.db.execute("INSERT INTO runs(id,session_id,status,created_at,config_json) VALUES (?,?,'completed',?,'{}')",
                                (inherited, child, now()))
                for record in records:
                    message = record['message']
                    if message.get('interrupted') or record.get('maintenance'):
                        continue
                    content = message.get('content')
                    if isinstance(content, dict) and 'workspace_state_changed' in content:
                        continue
                    is_facts = record.get('id', '').startswith('facts:')
                    self._message(child, inherited, message['role'], clone_content(content),
                                  index=not is_facts)
                    if is_facts:
                        self._event(child, inherited, 'runtime_injection',
                                    {'cloned_facts': record['id']})
            self.invalidate_file_observations(child, {'branch_parent': parent, 'cut_before': cut_run,
                                                      'files': 'unchanged_shared_workspace'})
            self._event(child, None, 'session_branched', {'parent': parent, 'cut_before': cut_run})
        return {'session': child, 'draft': draft}
