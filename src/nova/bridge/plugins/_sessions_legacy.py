"""Transitional legacy flat-op adapters for sessions.* (retained for existing Python test callers only)."""
from __future__ import annotations

from typing import Any

from nova.bridge import session_ops
from nova.bridge.legacy_compat import LegacyCompatTable, legacy_receipt_fingerprint


def register_sessions_legacy_compat(table: LegacyCompatTable) -> None:
    async def _receipt(runtime: Any, req: dict[str, Any], **_kw: Any) -> tuple[bool, Any]:
        return True, await runtime.call('bridge.receipt', {'idempotency_key': req.get('submission_id')})

    async def _list(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {}
        for key in ('limit', 'cursor', 'query', 'include_session'):
            if req.get(key) is not None:
                payload[key] = req[key]
        return True, await runtime.call('sessions.list', payload)

    async def _create(runtime: Any, req: dict[str, Any], *, receipt_scope: Any = None, **_kw: Any) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'workspace': req.get('workspace', '')}
        for key in ('profile', 'effort', 'persona'):
            if req.get(key) is not None:
                payload[key] = req[key]
        idem = req.get('submission_id')
        fp = legacy_receipt_fingerprint(req, receipt_scope) if idem is not None else None
        return True, await runtime.call('sessions.create', payload, idempotency_key=idem, fingerprint_override=fp)

    async def _snapshot(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'session': req['session']}
        if 'limit' in req and req['limit'] is not None:
            payload['limit'] = req['limit']
        return True, await runtime.call('sessions.snapshot', payload)

    async def _sync(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        cursor = session_ops.event_cursor(req.get('cursor', 0))
        limit = session_ops.page_limit(req.get('limit', 128))
        return True, await runtime.call('sessions.sync', {'session': req['session'], 'cursor': cursor, 'limit': limit})

    async def _history(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'session': req['session'], 'limit': session_ops.page_limit(req.get('limit', 120))}
        if req.get('before') is not None:
            payload['before'] = session_ops.event_cursor(req['before'])
        return True, await runtime.call('sessions.history', payload)

    async def _events_after(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        cursor = req.get('cursor', 0)
        limit = req.get('limit', 128)
        if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
            raise ValueError('invalid_event_cursor')
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError('invalid_event_limit')
        return True, await runtime.call('sessions.events_after', {'session': req['session'], 'cursor': cursor, 'limit': limit})

    async def _rename(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('sessions.rename', {'session': req['session'], 'title': req.get('title')})

    async def _delete(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('sessions.delete', {'session': req['session']})

    async def _send(
        runtime: Any,
        req: dict[str, Any],
        *,
        staged_uploads: Any = None,
        require_globally_idle: bool = False,
        receipt_scope: Any = None,
    ) -> tuple[bool, Any]:
        mode = req.get('mode', 'send')
        if mode not in ('send', 'queue', 'steer'):
            raise ValueError('Unknown send mode')
        raw_att = req.get('attachments', [])
        if not isinstance(raw_att, list) or any(not isinstance(item, str) for item in raw_att):
            raise ValueError('invalid_attachments')
        payload: dict[str, Any] = {
            'session': req['session'],
            'text': req.get('text', ''),
            'mode': mode,
            'attachments': raw_att,
        }
        idem = req.get('submission_id')
        fp = legacy_receipt_fingerprint(req, receipt_scope) if idem is not None else None
        extras = {'staged_uploads': staged_uploads, 'require_globally_idle': require_globally_idle}
        return True, await runtime.call(
            'sessions.send', payload, idempotency_key=idem, fingerprint_override=fp, extras=extras
        )

    async def _continue(
        runtime: Any,
        req: dict[str, Any],
        *,
        staged_uploads: Any = None,
        require_globally_idle: bool = False,
        **_kw: Any,
    ) -> tuple[bool, Any]:
        extras = {'staged_uploads': staged_uploads, 'require_globally_idle': require_globally_idle}
        return True, await runtime.call('sessions.continue_run', {'session': req['session']}, extras=extras)

    async def _resume_queue(
        runtime: Any,
        req: dict[str, Any],
        *,
        staged_uploads: Any = None,
        require_globally_idle: bool = False,
        **_kw: Any,
    ) -> tuple[bool, Any]:
        extras = {'staged_uploads': staged_uploads, 'require_globally_idle': require_globally_idle}
        return True, await runtime.call('sessions.resume_queue', {'session': req['session']}, extras=extras)

    async def _stop(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('sessions.stop', {'session': req['session']})

    async def _answer(runtime: Any, req: dict[str, Any], *, receipt_scope: Any = None, **_kw: Any) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'session': req['session'], 'id': req['id']}
        if req.get('text') is not None:
            payload['text'] = req['text']
        if req.get('option_id') is not None:
            payload['option_id'] = req['option_id']
        idem = req.get('submission_id')
        fp = legacy_receipt_fingerprint(req, receipt_scope) if idem is not None else None
        return True, await runtime.call('sessions.answer', payload, idempotency_key=idem, fingerprint_override=fp)

    async def _approve(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if req.get('decision') not in ('once', 'session', 'deny'):
            raise ValueError('Invalid approval decision')
        return True, await runtime.call(
            'sessions.approve', {'session': req['session'], 'id': req['id'], 'decision': req['decision']}
        )

    async def _compact(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not req.get('session'):
            raise ValueError('请先选择会话后再整理上下文')
        return True, await runtime.call(
            'sessions.compact', {'session': req['session'], 'retry': bool(req.get('retry'))}
        )

    async def _resolve_review(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not req.get('session'):
            raise ValueError('session_required')
        payload: dict[str, Any] = {'session': req['session'], 'note': str(req.get('note') or '')}
        if req.get('run'):
            payload['run'] = req['run']
        return True, await runtime.call('sessions.resolve_review', payload)

    async def _select_model(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if not isinstance(req.get('profile'), str):
            raise ValueError('请选择已配置的模型')
        payload: dict[str, Any] = {'session': req['session'], 'profile': req['profile']}
        if req.get('effort') is not None:
            payload['effort'] = req['effort']
        return True, await runtime.call('sessions.select_model', payload)

    async def _select_approval_mode(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'session': req['session'], 'mode': req.get('mode')}
        if req.get('origin') is not None:
            payload['origin'] = req['origin']
        return True, await runtime.call('sessions.select_approval_mode', payload)

    async def _select_subagent_mode(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('sessions.select_subagent_mode', {'session': req['session'], 'mode': req.get('mode')})

    async def _select_subagent_model(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        res = await runtime.call(
            'sessions.select_subagent_model',
            {
                'session': req['session'],
                'profile': req.get('profile'),
                'inherit_global': bool(req.get('inherit_global', False)),
            },
        )
        return True, res['selection']

    async def _subagent_message(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'sessions.subagent_message',
            {
                'session': req['session'],
                'delegation_id': req.get('delegation_id'),
                'text': req.get('text'),
                'message_id': req.get('message_id'),
            },
        )

    async def _subagent_answer(runtime: Any, req: dict[str, Any], *, receipt_scope: Any = None, **_kw: Any) -> tuple[bool, Any]:
        payload: dict[str, Any] = {
            'session': req['session'],
            'delegation_id': req.get('delegation_id'),
            'question_id': req.get('question_id'),
            'dedup_key': req.get('dedup_key'),
        }
        if req.get('text') is not None:
            payload['text'] = req['text']
        if req.get('option_id') is not None:
            payload['option_id'] = req['option_id']
        idem = req.get('submission_id')
        fp = legacy_receipt_fingerprint(req, receipt_scope) if idem is not None else None
        return True, await runtime.call(
            'sessions.subagent_answer', payload, idempotency_key=idem, fingerprint_override=fp
        )

    async def _subagent_stop(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'sessions.subagent_stop',
            {'session': req['session'], 'delegation_id': req.get('delegation_id')},
        )

    async def _workspace_options(runtime: Any, _req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('sessions.workspace_options', {})

    async def _validate_workspace(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('sessions.validate_workspace', {'workspace': req.get('workspace', '')})

    async def _source_preview(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('sessions.source_preview', {'path': req['path']})

    async def _attach(runtime: Any, req: dict[str, Any], *, receipt_scope: Any = None, **_kw: Any) -> tuple[bool, Any]:
        payload: dict[str, Any] = {'session': req['session']}
        for key in ('path', 'sha256', 'name', 'data'):
            if req.get(key) is not None:
                payload[key] = req[key]
        idem = req.get('submission_id')
        fp = legacy_receipt_fingerprint(req, receipt_scope) if idem is not None else None
        return True, await runtime.call('sessions.attach', payload, idempotency_key=idem, fingerprint_override=fp)

    async def _attachment_preview(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'sessions.attachment_preview', {'session': req['session'], 'attachment': req['attachment']}
        )

    async def _artifact_info(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'sessions.artifact_info', {'session': req['session'], 'call': req['call'], 'index': req['index']}
        )

    async def _file_checkpoints_configure(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if type(req.get('enabled')) is not bool:
            raise ValueError('enabled_must_be_boolean')
        return True, await runtime.call(
            'sessions.file_checkpoints_configure', {'session': req['session'], 'enabled': req['enabled']}
        )

    async def _file_restore_preview(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call(
            'sessions.file_restore_preview', {'session': req['session'], 'checkpoint': req['checkpoint']}
        )

    async def _file_restore(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        if req.get('confirmed') is not True:
            raise ValueError('restore_requires_confirmation')
        return True, await runtime.call(
            'sessions.file_restore',
            {
                'session': req['session'],
                'plan': req['plan'],
                'confirmed': True,
                'confirm_conflicts': req.get('confirm_conflicts') is True,
            },
        )

    async def _sidebar(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        section = req.get('section')
        if section not in ('memories', 'usage', 'capabilities'):
            raise ValueError('Unsupported sidebar section')
        payload: dict[str, Any] = {'section': section}
        if req.get('session') is not None:
            payload['session'] = req['session']
        return True, await runtime.call('sessions.sidebar', payload)

    table.register('receipt', _receipt)
    table.register('list', _list)
    table.register('create', _create)
    table.register('snapshot', _snapshot)
    table.register('sync', _sync)
    table.register('history', _history)
    table.register('events.after', _events_after)
    table.register('rename', _rename)
    table.register('delete', _delete)
    table.register('send', _send)
    table.register('continue', _continue)
    table.register('resume_queue', _resume_queue)
    table.register('stop', _stop)
    table.register('answer', _answer)
    table.register('approve', _approve)
    table.register('compact', _compact)
    table.register('resolve_review', _resolve_review)
    table.register('select_model', _select_model)
    table.register('select_approval_mode', _select_approval_mode)
    table.register('select_subagent_mode', _select_subagent_mode)
    table.register('select_subagent_model', _select_subagent_model)
    table.register('subagent_message', _subagent_message)
    table.register('subagent_answer', _subagent_answer)
    table.register('subagent_stop', _subagent_stop)
    table.register('workspace_options', _workspace_options)
    table.register('validate_workspace', _validate_workspace)
    table.register('source_preview', _source_preview)
    table.register('attach', _attach)
    table.register('attachment_preview', _attachment_preview)
    table.register('artifact_info', _artifact_info)
    table.register('file_checkpoints_configure', _file_checkpoints_configure)
    table.register('file_restore_preview', _file_restore_preview)
    table.register('file_restore', _file_restore)
    table.register('sidebar', _sidebar)
