"""Session lifecycle, access grants and summaries for Store."""
import json
from pathlib import Path

from nova.store.records import encode, now, uid
from nova.store.runs import UNRESOLVED_UNKNOWN_CALL_SQL


class SessionMixin:
    """Mixin for Store; relies on self.db, self.transaction() and self._event()."""

    def create_session(self, workspace, *, workspace_kind='directory', project_rules_path=None):
        workspace = Path(workspace).resolve(strict=True)
        if not workspace.is_dir():
            raise ValueError('Workspace must be a directory')
        session = uid()
        ts = now()
        with self.transaction():
            if self.capabilities.session_projections:
                self.db.execute(
                    'INSERT INTO sessions '
                    '(id,workspace,created_at,updated_at,last_seq,workspace_kind,project_rules_path) '
                    'VALUES (?,?,?,?,0,?,?)',
                    (session, str(workspace), ts, ts, workspace_kind, project_rules_path),
                )
                self.db.execute(
                    'INSERT OR IGNORE INTO session_usage_state(session_id, dirty, max_step_rowid, max_run_rowid) '
                    'VALUES (?, 0, 0, 0)',
                    (session,),
                )
            else:
                self.db.execute(
                    'INSERT INTO sessions '
                    '(id,workspace,created_at,last_seq,workspace_kind,project_rules_path) VALUES (?,?,?,0,?,?)',
                    (session, str(workspace), ts, workspace_kind, project_rules_path),
                )
            if self.capabilities.workspace_file_invalidations:
                latest_inv = self.db.execute('SELECT COALESCE(MAX(id), 0) FROM workspace_file_invalidations').fetchone()[0]
                self.db.execute(
                    'INSERT OR IGNORE INTO session_workspace_invalidations(session_id, last_invalidation_id) VALUES (?,?)',
                    (session, int(latest_inv)),
                )
            self._event(session, None, 'session_created', {})
        return session

    def access_paths(self, session):
        return [dict(row) for row in self.db.execute(
            'SELECT path,mode FROM session_access WHERE session_id=? ORDER BY path', (session,))]

    def grant_paths(self, session, paths):
        self.session_info(session)
        with self.transaction():
            for path, mode in paths.items():
                if mode not in ('read', 'write'):
                    raise ValueError('Invalid access mode')
                self.db.execute("""INSERT INTO session_access(session_id,path,mode) VALUES (?,?,?)
                    ON CONFLICT(session_id,path) DO UPDATE SET mode=
                    CASE WHEN session_access.mode='write' THEN 'write' ELSE excluded.mode END""",
                                (session, path, mode))
            if paths:
                self._event(session, None, 'access_granted', dict(paths))

    def keep_workspace(self, session, name):
        name = name.strip()
        if not name or len(name) > 120 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise ValueError('Workspace name must be 1-120 printable characters')
        with self.transaction():
            info = self.session_info(session)
            if info['workspace_kind'] not in ('scratch', 'retained'):
                raise ValueError('Only scratch workspaces can be retained')
            self.db.execute("UPDATE sessions SET workspace_kind='retained', workspace_name=? WHERE id=?",
                            (name, session))
            self._event(session, None, 'workspace_retained', {'name': name})
        return self.session_info(session)

    def rename_session(self, session, title):
        if not isinstance(title, str):
            raise ValueError('会话名称必须是文本')
        title = title.strip()
        if not title or len(title) > 120 or any(ord(c) < 32 or ord(c) == 127 for c in title):
            raise ValueError('会话名称需为 1–120 个可显示字符')
        with self.transaction():
            self.session_info(session)
            self.db.execute('UPDATE sessions SET title=? WHERE id=?', (title, session))
            self._event(session, None, 'session_renamed', {'title': title})
        return self.session_info(session)

    def session_info(self, session):
        if self.capabilities.session_directories:
            row = self.db.execute(
                'SELECT sessions.*, files_dir, runtime_dir FROM sessions '
                'LEFT JOIN session_directories ON session_id=sessions.id WHERE sessions.id=?',
                (session,),
            ).fetchone()
        else:
            row = self.db.execute(
                'SELECT sessions.*, NULL AS files_dir, NULL AS runtime_dir FROM sessions WHERE sessions.id=?',
                (session,),
            ).fetchone()
        if row is None:
            raise ValueError('Unknown session')
        return dict(row)

    def bind_persona(self, session, ident):
        from nova.personas import checked_id
        checked_id(ident)
        self.session_info(session)
        with self.transaction():
            self.db.execute('UPDATE sessions SET persona_id=? WHERE id=?', (ident, session))
            self._event(session, None, 'persona_bound', {'persona_id': ident})

    def bind_main_model(self, session, spec):
        self.session_info(session)
        with self.transaction():
            self.db.execute('UPDATE sessions SET main_model_json=? WHERE id=? AND main_model_json IS NULL',
                            (encode(spec), session))

    def set_main_model(self, session, spec):
        """Explicit desktop selection; never rebind an executing or queued task."""
        self.session_info(session)
        with self.transaction():
            run = self.latest_run_id(session)
            if (self.queued_input_ids(session) or self.unresolved_reviews(session)
                    or (run and self.run(run)['status'] in
                        ('running', 'waiting_user', 'waiting_approval', 'stopping'))):
                raise ValueError('请先完成或停止当前任务，并处理待审核事项')
            self.db.execute('UPDATE sessions SET main_model_json=? WHERE id=?',
                            (encode(spec), session))
            self._event(session, None, 'main_model_selected', {
                'profile_id': spec['profile_id'],
                'reasoning_effort': spec['spec'].get('reasoning_effort')})

    def approval_mode(self, session, default='trusted'):
        self.session_info(session)
        row = self.db.execute("SELECT payload_json FROM events WHERE session_id=? "
                              "AND kind='approval_mode_selected' ORDER BY seq DESC LIMIT 1",
                              (session,)).fetchone()
        mode = json.loads(row[0])['mode'] if row else default
        return 'trusted' if mode in ('ask', 'smart') else mode

    def batch_approval_modes(self, session_ids, default='trusted'):
        """Load effective approval_mode for many sessions in chunked SQL queries."""
        ids = list(dict.fromkeys(sid for sid in session_ids if isinstance(sid, str) and sid))
        modes = {sid: default for sid in ids}
        if not ids:
            return modes
        for offset in range(0, len(ids), 500):
            chunk = ids[offset:offset + 500]
            placeholders = ','.join('?' for _ in chunk)
            rows = self.db.execute(
                'SELECT e.session_id, e.payload_json FROM events e '
                'JOIN ('
                '  SELECT session_id, MAX(seq) AS max_seq FROM events '
                f"  WHERE kind='approval_mode_selected' AND session_id IN ({placeholders}) "
                '  GROUP BY session_id'
                ') latest ON latest.session_id=e.session_id AND latest.max_seq=e.seq',
                chunk,
            ).fetchall()
            for row in rows:
                try:
                    mode = json.loads(row['payload_json']).get('mode', default)
                except (ValueError, TypeError, AttributeError):
                    mode = default
                modes[row['session_id']] = 'trusted' if mode in ('ask', 'smart') else mode
        return modes

    def set_approval_mode(self, session, mode, *, origin=None):
        if mode not in ('trusted', 'auto'):
            raise ValueError('Invalid approval mode')
        with self.transaction():
            self.session_info(session)
            if self.db.execute("SELECT 1 FROM runs WHERE session_id=? AND status IN "
                               "('running','waiting_user','waiting_approval','stopping')",
                               (session,)).fetchone():
                raise ValueError('请先停止当前任务再切换审批模式')
            payload = {'mode': mode}
            if isinstance(origin, str) and origin.strip():
                payload['origin'] = origin.strip()[:32]
            self._event(session, None, 'approval_mode_selected', payload)

    def latest_event_seq(self, session):
        return self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE session_id=?',
                               (session,)).fetchone()[0]

    def session_events(self, session, after_seq=0):
        return [dict(row) for row in self.db.execute(
            'SELECT * FROM events WHERE session_id=? AND seq>? ORDER BY seq', (session, after_seq))]

    def session_events_page(self, session, *, after_seq=0, limit=128):
        """Return a bounded page of decoded session events after cursor plus has_more flag."""
        rows = self.db.execute(
            'SELECT seq, kind, run_id, payload_json, created_at FROM events '
            'WHERE session_id=? AND seq>? ORDER BY seq LIMIT ?',
            (session, after_seq, limit + 1),
        ).fetchall()
        has_more = len(rows) > limit
        events = [dict(row) for row in rows[:limit]]
        for event in events:
            event['payload'] = json.loads(event.pop('payload_json'))
        return events, has_more

    def workspace(self, session):
        row = self.db.execute('SELECT workspace FROM sessions WHERE id=?', (session,)).fetchone()
        if row is None:
            raise ValueError('Unknown session')
        return row[0]

    def session_summaries(self, *, limit=20, workspace=None, session=None):
        """Read-only, bounded previews; run state is durable, not live process state."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('Session limit must be between 1 and 100')
        return self._session_summaries(limit=limit, workspace=workspace, session=session)

    def desktop_sessions(self):
        """All sidebar rows, using the same durable projection as session previews."""
        return self._session_summaries()

    def delete_session(self, session):
        """Hide a session without removing its history or workspace files."""
        with self.transaction():
            row = self.db.execute('SELECT deleted_at FROM sessions WHERE id=?', (session,)).fetchone()
            if row is None:
                raise ValueError('Unknown session')
            if row['deleted_at'] is not None:
                return
            if self.db.execute("SELECT 1 FROM runs WHERE session_id=? AND status IN "
                               "('running','waiting_user','waiting_approval','stopping') LIMIT 1",
                               (session,)).fetchone():
                raise ValueError('请先停止当前任务再删除会话')
            ts = now()
            self.db.execute('UPDATE sessions SET deleted_at=? WHERE id=?', (ts, session))
            self.db.execute(
                'UPDATE sessions SET deleted_at=? WHERE deleted_at IS NULL AND id IN '
                '(SELECT d.child_session_id FROM delegations d JOIN runs r ON r.id=d.origin_run_id WHERE r.session_id=?)',
                (ts, session),
            )
            # Wake live Desktop/Portal subscribers without appending to the session's immutable event log.
            if getattr(self, '_event_listeners', None):
                seq = self.latest_event_seq(session)
                listeners = tuple(self._event_listeners)

                def _published():
                    for listener in listeners:
                        if listener in self._event_listeners:
                            listener(session, seq)

                self.after_commit(_published)

    def _notify_session_listeners(self, session):
        if getattr(self, '_event_listeners', None):
            seq = self.latest_event_seq(session)
            listeners = tuple(self._event_listeners)

            def _published():
                for listener in listeners:
                    if listener in self._event_listeners:
                        listener(session, seq)

            self.after_commit(_published)

    def pin_session(self, session, pinned=True):
        """Mark or unmark a root session as pinned (exempt from auto-skeletonization and eviction)."""
        with self.transaction():
            row = self.db.execute('SELECT deleted_at FROM sessions WHERE id=?', (session,)).fetchone()
            if row is None:
                raise ValueError('Unknown session')
            if row['deleted_at'] is not None:
                raise ValueError('已删除的会话不能置顶')
            if self.db.execute(
                'SELECT 1 FROM delegations WHERE child_session_id=? LIMIT 1', (session,)
            ).fetchone() is not None:
                raise ValueError('子代理会话不支持置顶')
            self.db.execute(
                'UPDATE sessions SET pinned_at=? WHERE id=?',
                (now() if pinned else None, session),
            )
            self._event(session, None, 'session_pinned', {'pinned': bool(pinned)})
        return self.session_summaries(limit=1, session=session)[0]

    def deleted_sessions(self, *, limit=200):
        """List soft-deleted root sessions in the recycle bin with approximate byte sizes."""
        caps = self.capabilities
        if not caps.soft_delete:
            return []
        lim = max(1, min(500, int(limit)))
        title_expr = 's.title' if caps.session_title else 'NULL AS title'
        wk_expr = 's.workspace_kind' if caps.workspace_kind else "'directory' AS workspace_kind"
        wn_expr = 's.workspace_name' if caps.workspace_name else 'NULL AS workspace_name'
        skel_expr = 's.skeletonized_at' if caps.skeletonized_sessions else 'NULL AS skeletonized_at'
        root_clause = (
            'AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=s.id)'
            if caps.delegations else ''
        )
        rows = self.db.execute(f"""
            SELECT s.id, {title_expr}, s.workspace, {wk_expr}, {wn_expr},
                   s.created_at, s.deleted_at, {skel_expr},
                   (SELECT substr(json_extract(payload_json, '$.text'), 1, 161)
                    FROM inputs i WHERE i.session_id=s.id AND kind='task'
                    ORDER BY accepted_seq LIMIT 1) AS task_preview
            FROM sessions s
            WHERE s.deleted_at IS NOT NULL
              {root_clause}
            ORDER BY s.deleted_at DESC, s.id
            LIMIT ?
        """, (lim,)).fetchall()
        from nova.store.lifecycle import estimate_session_tree_bytes, expand_session_tree
        result = []
        for row in rows:
            item = dict(row)
            preview = ' '.join((item.get('task_preview') or '').split())
            preview = ''.join(c if c.isprintable() else ' ' for c in preview)
            item['task_preview'] = preview[:160] + ('…' if len(preview) > 160 else '')
            tree = expand_session_tree(self.db, [item['id']])
            placeholders = ','.join('?' for _ in tree)
            item['message_count'] = int(self.db.execute(
                f'SELECT COUNT(*) FROM messages WHERE session_id IN ({placeholders})',
                tuple(tree),
            ).fetchone()[0])
            item['child_session_count'] = max(0, len(tree) - 1)
            item['estimated_bytes'] = estimate_session_tree_bytes(self.db, tree)
            result.append(item)
        return result

    def restore_session(self, session):
        """Restore a soft-deleted root session and its delegated child tree from the recycle bin."""
        with self.transaction():
            row = self.db.execute('SELECT deleted_at FROM sessions WHERE id=?', (session,)).fetchone()
            if row is None:
                raise ValueError('Unknown session')
            if row['deleted_at'] is None:
                return {'restored': False, 'session': session, 'restored_sessions': 0}
            from nova.store.lifecycle import expand_session_tree
            tree = expand_session_tree(self.db, [session])
            placeholders = ','.join('?' for _ in tree)
            cur = self.db.execute(
                f'UPDATE sessions SET deleted_at=NULL WHERE deleted_at IS NOT NULL AND id IN ({placeholders})',
                tuple(tree),
            )
            self._notify_session_listeners(session)
            return {'restored': True, 'session': session, 'restored_sessions': int(cur.rowcount or 0)}

    def _active_root_session_clauses(self):
        caps = self.capabilities
        clauses = []
        if caps.soft_delete:
            clauses.append('s.deleted_at IS NULL')
        if caps.delegations:
            clauses.append('NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=s.id)')
        if caps.automation_tasks:
            inst_clause = (
                ' AND NOT EXISTS (SELECT 1 FROM automation_instances at_i WHERE at_i.session=s.id)'
                if caps.automation_instances else ''
            )
            clauses.append(
                "NOT (EXISTS (SELECT 1 FROM automation_tasks at_t WHERE at_t.session=s.id "
                "AND json_extract(at_t.spec, '$.enabled')=0) "
                "AND NOT EXISTS (SELECT 1 FROM runs at_r WHERE at_r.session_id=s.id)"
                f"{inst_clause})"
            )
        return clauses

    def _unresolved_review_candidates(self):
        caps = self.capabilities
        if caps.delegation_origin_session:
            owner_sql = '(SELECT d.origin_session_id FROM delegations d WHERE d.child_session_id=r.session_id LIMIT 1)'
        elif caps.delegations:
            owner_sql = (
                '(SELECT pr.session_id FROM delegations d JOIN runs pr ON pr.id=d.origin_run_id '
                'WHERE d.child_session_id=r.session_id LIMIT 1)'
            )
        else:
            owner_sql = 'NULL'
        raw_candidates = self.db.execute(f"""
            SELECT r.id, r.session_id, s.workspace, {owner_sql} AS owner_session
            FROM runs r JOIN sessions s ON s.id=r.session_id
            WHERE r.id IN (
                SELECT id FROM runs WHERE status='needs_review'
                UNION
                SELECT st.run_id FROM calls c JOIN steps st ON st.id=c.step_id
                WHERE {UNRESOLVED_UNKNOWN_CALL_SQL}
            )
            AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run_id=r.id AND e.kind='review_resolved')
            ORDER BY r.rowid
        """).fetchall()
        resolved_cache = {}
        candidates = []
        for cand in raw_candidates:
            ws_str = cand['workspace']
            ws_path = resolved_cache.get(ws_str)
            if ws_path is None:
                ws_path = Path(ws_str).resolve()
                resolved_cache[ws_str] = ws_path
            candidates.append((cand['id'], cand['session_id'], cand['owner_session'], ws_path))
        return candidates, resolved_cache

    @staticmethod
    def _format_task_preview(raw_preview):
        preview = ' '.join((raw_preview or '').split())
        preview = ''.join(c if c.isprintable() else ' ' for c in preview)
        return preview[:160] + ('…' if len(preview) > 160 else '')

    def _hydrate_session_summaries(self, session_rows, *, review_candidates=None, resolved_cache=None):
        """Phase 2 hydration: enrich ONLY the selected target page rows with run/queue/review summaries."""
        if not session_rows:
            return []
        sids = [row['id'] for row in session_rows]
        has_v31 = self.capabilities.session_projections

        queued_by_session = {}
        for offset in range(0, len(sids), 500):
            chunk = sids[offset:offset + 500]
            ph = ','.join('?' for _ in chunk)
            for qrow in self.db.execute(
                "SELECT session_id, COUNT(*) AS cnt FROM inputs "
                f"WHERE state='queued' AND kind='task' AND run_id IS NULL AND session_id IN ({ph}) "
                'GROUP BY session_id',
                chunk,
            ):
                queued_by_session[qrow['session_id']] = int(qrow['cnt'])

        if review_candidates is None:
            review_candidates, resolved_cache = self._unresolved_review_candidates()
        elif resolved_cache is None:
            resolved_cache = {}

        result = []
        for row in session_rows:
            info = dict(row)
            sid = info['id']
            if not has_v31 or not info.get('updated_at'):
                ev_row = self.db.execute(
                    'SELECT created_at FROM events WHERE session_id=? ORDER BY seq DESC LIMIT 1',
                    (sid,),
                ).fetchone()
                info['updated_at'] = ev_row['created_at'] if ev_row is not None else info['created_at']
            if not has_v31 or 'task_preview' not in info:
                tp_row = self.db.execute(
                    "SELECT substr(json_extract(payload_json, '$.text'), 1, 161) "
                    "FROM inputs WHERE session_id=? AND kind='task' ORDER BY accepted_seq LIMIT 1",
                    (sid,),
                ).fetchone()
                raw_preview = tp_row[0] if tp_row is not None else ''
            else:
                raw_preview = info.get('task_preview') or ''
            info['task_preview'] = self._format_task_preview(raw_preview)

            latest_row = self.db.execute(
                'SELECT id AS last_run, status AS last_run_status FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
                (sid,),
            ).fetchone()
            info['last_run'] = latest_row['last_run'] if latest_row is not None else None
            info['last_run_status'] = latest_row['last_run_status'] if latest_row is not None else None
            info['queued_count'] = queued_by_session.get(sid, 0)

            if review_candidates:
                ws_str = info['workspace']
                ws_path = resolved_cache.get(ws_str)
                if ws_path is None:
                    ws_path = Path(ws_str).resolve()
                    resolved_cache[ws_str] = ws_path
                info['unresolved_reviews'] = [
                    rid for rid, _cand_sid, owner_sid, cand_ws in review_candidates
                    if owner_sid == sid or ws_path.is_relative_to(cand_ws) or cand_ws.is_relative_to(ws_path)
                ]
            else:
                info['unresolved_reviews'] = []
            result.append(info)
        return result

    @staticmethod
    def _encode_session_cursor(row):
        stamp = row['updated_at'] or row['created_at']
        return f"{stamp}|{row['id']}"

    @staticmethod
    def _decode_session_cursor(cursor):
        if not isinstance(cursor, str) or '|' not in cursor:
            raise ValueError('invalid_session_cursor')
        stamp, sid = cursor.rsplit('|', 1)
        if not stamp or not sid:
            raise ValueError('invalid_session_cursor')
        return stamp, sid

    @staticmethod
    def _pin_cursor(row, resume):
        return 'pins:' + json.dumps([row['pinned_at'], row['id'], resume])

    def desktop_sessions_page(
        self,
        *,
        limit=50,
        cursor=None,
        query=None,
        include_session=None,
        session_ids=None,
        priority_session_ids=(),
        search_workspace=True,
    ):
        """Return a bounded, keyset-paginated page of sidebar sessions.

        Page 1 (no cursor, no query) surfaces attention/pinned/selected sessions first alongside
        the newest page of non-pinned recent sessions. Drain overflow pins by pinned_at
        before resuming the saved (updated_at DESC, id ASC) recent cursor.
        """
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('Session list limit must be between 1 and 200')
        if not self.capabilities.session_projections:
            rows = self._session_summaries()
            return {'sessions': rows[:limit], 'has_more': len(rows) > limit, 'next_cursor': None}

        base_clauses = self._active_root_session_clauses()
        needle = query.strip().lower() if isinstance(query, str) and query.strip() else ''

        if needle or session_ids is not None:
            where = list(base_clauses)
            params = []
            if session_ids is not None:
                if len(session_ids) > 200:
                    raise ValueError('invalid_session_ids')
                if not session_ids:
                    return {'sessions': [], 'has_more': False, 'next_cursor': None}
                where.append('s.id IN (' + ','.join('?' for _ in session_ids) + ')')
                params.extend(session_ids)
            if needle:
                workspace = 's.workspace' if search_workspace else 's.workspace_name'
                fields = ('s.title', workspace, 's.task_preview', 's.id')
                escaped = needle.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                where.append('(' + ' OR '.join(
                    f"lower(COALESCE({field}, '')) LIKE ? ESCAPE '\\'" for field in fields
                ) + ')')
                params.extend([f'%{escaped}%'] * len(fields))
            if cursor is not None:
                c_stamp, c_id = self._decode_session_cursor(cursor)
                where.append('(s.updated_at < ? OR (s.updated_at = ? AND s.id > ?))')
                params.extend((c_stamp, c_stamp, c_id))
            rows = self.db.execute(
                'SELECT s.* FROM sessions s WHERE ' + ' AND '.join(where) +
                ' ORDER BY s.updated_at DESC, s.id ASC LIMIT ?',
                (*params, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            page_rows = rows[:limit]
            hydrated = self._hydrate_session_summaries(page_rows)
            next_cursor = self._encode_session_cursor(page_rows[-1]) if has_more and page_rows else None
            return {'sessions': hydrated, 'has_more': has_more, 'next_cursor': next_cursor}

        if isinstance(cursor, str) and cursor.startswith('pins:'):
            # A first page can have both streams. Keep the recent cursor opaque.
            try:
                stamp, sid, resume = json.loads(cursor[5:])
                if not all(isinstance(x, str) and x for x in (stamp, sid)):
                    raise ValueError
                if resume is not None:
                    self._decode_session_cursor(resume)
            except (TypeError, ValueError):
                raise ValueError('invalid_session_cursor') from None
            rows = self.db.execute(
                'SELECT s.* FROM sessions s WHERE s.pinned_at IS NOT NULL AND ' + ' AND '.join(base_clauses) +
                ' AND (s.pinned_at < ? OR (s.pinned_at = ? AND s.id > ?))'
                ' ORDER BY s.pinned_at DESC, s.id ASC LIMIT ?',
                (stamp, stamp, sid, limit + 1),
            ).fetchall()
            next_cursor = self._pin_cursor(rows[limit - 1], resume) if len(rows) > limit else resume
            return {'sessions': self._hydrate_session_summaries(rows[:limit]),
                    'has_more': next_cursor is not None, 'next_cursor': next_cursor}

        if cursor is not None:
            c_stamp, c_id = self._decode_session_cursor(cursor)
            where = [*base_clauses, 's.pinned_at IS NULL', '(s.updated_at < ? OR (s.updated_at = ? AND s.id > ?))']
            rows = self.db.execute(
                'SELECT s.* FROM sessions s WHERE ' + ' AND '.join(where) +
                ' ORDER BY s.updated_at DESC, s.id ASC LIMIT ?',
                (c_stamp, c_stamp, c_id, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            page_rows = rows[:limit]
            hydrated = self._hydrate_session_summaries(page_rows)
            next_cursor = self._encode_session_cursor(page_rows[-1]) if has_more and page_rows else None
            return {'sessions': hydrated, 'has_more': has_more, 'next_cursor': next_cursor}

        # Page 1: surface attention + pinned + recent non-pinned page + selected session without full-table hydration.
        review_candidates, resolved_cache = self._unresolved_review_candidates()
        priority_ids = list(dict.fromkeys(
            sid for sid in priority_session_ids if isinstance(sid, str) and sid
        ))
        for _rid, cand_sid, owner_sid, _cand_ws in review_candidates:
            target_sid = owner_sid or cand_sid
            if target_sid and target_sid not in priority_ids:
                priority_ids.append(target_sid)

        pinned_rows = self.db.execute(
            'SELECT s.* FROM sessions s WHERE s.pinned_at IS NOT NULL AND ' + ' AND '.join(base_clauses) +
            ' ORDER BY s.pinned_at DESC, s.id ASC LIMIT 201'
        ).fetchall()

        extra_ids = list(priority_ids)
        if isinstance(include_session, str) and include_session and include_session not in extra_ids:
            extra_ids.append(include_session)
        extra_rows_by_id = {}
        if extra_ids:
            for offset in range(0, len(extra_ids), 500):
                chunk = extra_ids[offset:offset + 500]
                ph = ','.join('?' for _ in chunk)
                for erow in self.db.execute(
                    f'SELECT s.* FROM sessions s WHERE s.id IN ({ph}) AND ' + ' AND '.join(base_clauses),
                    chunk,
                ):
                    extra_rows_by_id[erow['id']] = erow

        recent_rows = self.db.execute(
            'SELECT s.* FROM sessions s WHERE s.pinned_at IS NULL AND ' + ' AND '.join(base_clauses) +
            ' ORDER BY s.updated_at DESC, s.id ASC LIMIT ?',
            (limit + 1,),
        ).fetchall()
        has_more = len(recent_rows) > limit
        recent_page = recent_rows[:limit]
        next_cursor = self._encode_session_cursor(recent_page[-1]) if has_more and recent_page else None

        if len(pinned_rows) > 200:
            pinned_rows = pinned_rows[:200]
            next_cursor = self._pin_cursor(pinned_rows[-1], next_cursor)
            has_more = True

        combined = []
        seen = set()
        for sid in priority_ids:
            row = extra_rows_by_id.get(sid)
            if row is not None and sid not in seen:
                seen.add(sid)
                combined.append(row)
        for row in pinned_rows:
            if row['id'] not in seen:
                seen.add(row['id'])
                combined.append(row)
        for row in recent_page:
            if row['id'] not in seen:
                seen.add(row['id'])
                combined.append(row)
        if isinstance(include_session, str) and include_session and include_session not in seen:
            row = extra_rows_by_id.get(include_session)
            if row is not None:
                seen.add(include_session)
                combined.append(row)

        hydrated = self._hydrate_session_summaries(
            combined,
            review_candidates=review_candidates,
            resolved_cache=resolved_cache,
        )
        return {'sessions': hydrated, 'has_more': has_more, 'next_cursor': next_cursor}

    def _session_summaries(self, *, limit=None, workspace=None, session=None):
        caps = self.capabilities
        where, params = (['s.deleted_at IS NULL'] if caps.soft_delete else []), []
        if session is None:
            where = self._active_root_session_clauses()
        if workspace is not None:
            where.append('s.workspace=?')
            params.append(str(Path(workspace).resolve()))
        if session is not None:
            self.session_info(session)
            where.append('s.id=?')
            params.append(session)
        if caps.session_projections:
            rows = self.db.execute(
                'SELECT s.* FROM sessions s'
                + (' WHERE ' + ' AND '.join(where) if where else '')
                + ' ORDER BY s.updated_at DESC, s.id ASC'
                + (' LIMIT ?' if limit is not None else ''),
                (*params, limit) if limit is not None else params,
            ).fetchall()
            return self._hydrate_session_summaries(rows)
        rows = self.db.execute("""
            SELECT s.*,
                COALESCE((SELECT created_at FROM events e WHERE e.session_id=s.id
                          ORDER BY seq DESC LIMIT 1), s.created_at) AS updated_at
            FROM sessions s
        """ + (' WHERE ' + ' AND '.join(where) if where else '') +
            ' ORDER BY updated_at DESC, s.id' + (' LIMIT ?' if limit is not None else ''),
            (*params, limit) if limit is not None else params).fetchall()
        return self._hydrate_session_summaries(rows)

    def sessions(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM sessions ORDER BY created_at')]

    def active_sessions_with_main_model(self):
        """Return active (non-deleted) sessions that have an explicit frozen main_model_json."""
        caps = self.capabilities
        if not caps.session_main_model:
            return []
        where = ['main_model_json IS NOT NULL']
        if caps.soft_delete:
            where.insert(0, 'deleted_at IS NULL')
        return [
            dict(r)
            for r in self.db.execute(
                'SELECT id, main_model_json FROM sessions WHERE ' + ' AND '.join(where)
            ).fetchall()
        ]

    def active_sessions_without_main_model(self):
        """Return IDs of active (non-deleted) sessions following the global default model."""
        caps = self.capabilities
        where = []
        if caps.soft_delete:
            where.append('deleted_at IS NULL')
        if caps.session_main_model:
            where.append('main_model_json IS NULL')
        clause = (' WHERE ' + ' AND '.join(where)) if where else ''
        return [r['id'] for r in self.db.execute(f'SELECT id FROM sessions{clause}').fetchall()]

    def latest_context_note_failure(self, session):
        """Return (seq, payload_dict, published_since) for the latest context_note_failed event, or None."""
        row = self.db.execute(
            "SELECT seq, payload_json FROM events WHERE session_id=? "
            "AND kind='context_note_failed' ORDER BY seq DESC LIMIT 1",
            (session,),
        ).fetchone()
        if row is None:
            return None
        published = self.db.execute(
            "SELECT 1 FROM events WHERE session_id=? AND seq>? AND kind='context_published' LIMIT 1",
            (session, row['seq']),
        ).fetchone()
        return row['seq'], json.loads(row['payload_json']), (published is not None)

    def queued_task_count(self, session):
        return self.db.execute(
            "SELECT COUNT(*) FROM inputs WHERE session_id=? AND kind='task' AND run_id IS NULL AND state='queued'",
            (session,),
        ).fetchone()[0]

    def visible_message_rows(self, session, *, before=None, after=None, through=None, limit=120):
        """Return user-visible timeline message rows excluding maintenance/runtime injections."""
        branch_filter = (
            "AND NOT (m.role='user' AND json_type(m.content_json)='object' "
            "AND json_extract(m.content_json, '$.text') IS NULL "
            "AND json_extract(m.content_json, '$.attachments') IS NULL "
            'AND EXISTS (SELECT 1 FROM session_branches sb WHERE sb.session_id=m.session_id) '
            'AND NOT EXISTS (SELECT 1 FROM inputs inp WHERE inp.run_id=m.run_id) '
            "AND (json_extract(m.content_json, '$.execution_facts') IS NOT NULL "
            "OR json_extract(m.content_json, '$.workspace_state_changed') IS NOT NULL "
            "OR json_extract(m.content_json, '$.hook_context') IS NOT NULL "
            "OR json_extract(m.content_json, '$.task_checkpoint') IS NOT NULL "
            "OR json_extract(m.content_json, '$.memory_catalog') IS NOT NULL "
            "OR json_extract(m.content_json, '$.memory_delta') IS NOT NULL "
            "OR json_extract(m.content_json, '$.session_state_delta') IS NOT NULL "
            "OR json_extract(m.content_json, '$.unresolved_execution') IS NOT NULL))"
            if self.capabilities.branches else ''
        )
        sql = (
            'SELECT m.*, e.created_at FROM messages m LEFT JOIN events e '
            'ON e.session_id=m.session_id AND e.seq=m.seq WHERE m.session_id=? '
            'AND NOT EXISTS (SELECT 1 FROM events injection '
            'WHERE injection.session_id=m.session_id AND injection.run_id=m.run_id '
            "AND injection.seq=m.seq+1 AND injection.kind IN ('runtime_injection', 'workspace_context_invalidated')) "
            + branch_filter
        )
        args = [session]
        for value, operator in ((before, '<'), (after, '>'), (through, '<=')):
            if value is not None:
                sql += f' AND m.seq{operator}?'
                args.append(value)
        rows = self.db.execute(sql + ' ORDER BY m.seq DESC LIMIT ?', (*args, limit)).fetchall()[::-1]
        return [dict(r) for r in rows]

    def sync_event_cursor_page(self, session, cursor, limit=128):
        """Return up to limit+1 lightweight (seq, run_id) event entries strictly after cursor."""
        rows = self.db.execute(
            'SELECT seq, run_id FROM events WHERE session_id=? AND seq>? ORDER BY seq LIMIT ?',
            (session, cursor, limit + 1),
        ).fetchall()
        return [dict(r) for r in rows]
