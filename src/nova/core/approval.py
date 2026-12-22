"""One-call approval, never a durable grant. Controller owns dispatch."""
import asyncio
import inspect
import json
from pathlib import Path

from nova.core.approval_display import describe_approval, format_approval_cli
from nova.core.types import ToolContext, ToolResult
from nova.tools.workspace import ReadError
from nova.tools.trust import approval_revision


def format_approval(payload):
    return format_approval_cli(payload)


def binding(controller):
    store, session = controller.store, controller.session
    info = store.session_info(session)
    row = store.db.execute(
        "SELECT MAX(seq) FROM events WHERE session_id=? AND kind='delegation_directories_changed'",
        (session,)).fetchone()
    return {'workspace': info['workspace'], 'files_dir': info.get('files_dir'),
            'file_scope': getattr(controller, 'file_scope', 'workspace'),
            'access_paths': list(controller.effective_access_paths())
            if hasattr(controller, 'effective_access_paths') else store.access_paths(session),
            'revision': row[0]}


def snapshot(tool, args, ctx):
    preview = tool.preview(args, ctx) if tool.preview else {'arguments': args}
    if isinstance(preview, ToolResult):
        raise ValueError(str(preview.content))
    return json.dumps({'tool': tool.name, 'version': tool.version,
                       'implementation': approval_revision(tool),
                       'access_paths': list(ctx.access_paths_provider() if ctx.access_paths_provider else ctx.access_paths),
              'directory_binding': ctx.directory_binding_provider() if ctx.directory_binding_provider else None,
              'arguments': args, 'preview': preview}, ensure_ascii=False,
                      sort_keys=True, allow_nan=False)


async def request(controller, run, call, tool, args, *, card=None, frozen=None,
                  fresh_arguments=None, session_grant_key=None, session_grant_label=None):
    c = controller
    info = c.store.session_info(c.session)
    ctx = ToolContext(Path(info['workspace']), c._stop, run, call['id'], tool.name,
                      files_dir=Path(info['files_dir']) if info.get('files_dir') else None,
                      runtime_dir=Path(info['runtime_dir']) if info.get('runtime_dir') else None,
                      memory_dir=c.memory_dir, protected_paths=c.protected_paths,
                      access_paths=(c.effective_access_paths() if hasattr(c, 'effective_access_paths')
                                    else tuple(c.store.access_paths(c.session))),
                      file_scope=getattr(c, 'file_scope', 'workspace'),
                      directory_binding_provider=lambda: binding(c),
                      observed_file_hashes=getattr(c, '_observed_file_hashes', None))
    try:
        frozen = frozen if frozen is not None else snapshot(tool, args, ctx)
    except (ReadError, ValueError, OSError) as exc:
        return 'approval_preview_failed', str(exc)
    snap_data = json.loads(frozen)
    pending = {
        'id': call['id'],
        'snapshot': snap_data,
        'decision': None,
        'assessment': card,
        'display': describe_approval(snap_data, card),
    }
    if session_grant_key:
        pending['session_grant_key'] = session_grant_key
        pending['session_grant_label'] = session_grant_label or f'本会话允许 {tool.name}'
    c.store.approval_event(run, 'approval_requested', pending)
    c.approval = pending
    reason = 'approval_interrupted'
    try:
        if c.on_approval:
            result = c.on_approval(pending)
            if inspect.isawaitable(result):
                await result
        with c._pause_execution_budget():
            async with asyncio.timeout(c.question_timeout):
                while True:
                    c._changed.clear()
                    if c._batch_yield_reason(run) is not None:
                        return reason, None
                    if pending['decision'] is not None:
                        if not pending['decision']:
                            reason = 'approval_denied'
                            return reason, None
                        # Re-read the persisted call and native preview without yielding.
                        current = next(x for x in c.store.calls(run) if x['id'] == call['id'])
                        if current['tool_name'] != tool.name or current['state'] != 'planned':
                            reason = 'approval_stale'
                            return reason, None
                        try:
                            fresh_args = json.loads(current['args_json'])
                            if fresh_arguments is not None:
                                fresh_args = fresh_arguments(fresh_args)
                            fresh = snapshot(tool, fresh_args, ctx)
                        except (ReadError, ValueError, OSError):
                            fresh = None
                        if fresh != frozen:
                            reason = 'approval_stale'
                            return reason, None
                        reason = 'approved'
                        return None, json.loads(frozen)['preview']
                    await c._changed.wait()
    except asyncio.CancelledError:
        reason = 'approval_cancelled'
        raise
    except TimeoutError:
        reason = 'approval_timeout'
        return reason, None
    finally:
        c.approval = None
        try:
            c.store.approval_event(run, 'approval_closed', {'id': call['id'], 'reason': reason})
        except Exception:
            c.halted = True
            if reason != 'approval_cancelled':
                raise
        finally:
            await c._await_close_callback(c.on_approval, cancelled=reason == 'approval_cancelled')
