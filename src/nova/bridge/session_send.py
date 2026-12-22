"""Session execution, model binding/sync, and receipt-protected send/queue/steer transactions."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from nova.bridge.session_reads import (
    attachment_service,
    other_active_session,
    require_active_session,
    selection_spec,
    snapshot,
)
from nova.context.media import MediaProjector
from nova.core.controller import Controller
from nova.core.types import ModelReply
from nova.model.fake import FakeModel
from nova.runtime import make_controller, make_model
from nova.tools.registry import Registry


async def _discard_session_controller(bridge: Any, session: str) -> None:
    if hasattr(bridge, 'discard_controller'):
        await bridge.discard_controller(session)
        return
    await bridge.host.discard(session)
    if hasattr(bridge, 'prune_idle_background_managers'):
        await bridge.prune_idle_background_managers([session])


async def _release_unowned_controllers(bridge: Any, controllers: Any, *, best_effort: bool = False) -> None:
    """Release only controllers not currently owned by ``bridge.controllers`` and prune empty managers."""
    unowned = [
        ctrl for ctrl in controllers
        if ctrl is not None and bridge.controllers.get(getattr(ctrl, 'session', None)) is not ctrl
    ]
    if not unowned:
        return
    if hasattr(bridge, 'release_detached_controllers'):
        await bridge.release_detached_controllers(unowned, best_effort=best_effort)
        return
    try:
        await bridge.host.release_many(unowned)
    except Exception:
        if not best_effort:
            raise
    finally:
        if hasattr(bridge, 'prune_idle_background_managers'):
            sessions = [getattr(ctrl, 'session', None) for ctrl in unowned]
            await bridge.prune_idle_background_managers([sid for sid in sessions if sid is not None])


async def _close_model_and_prune(bridge: Any, model: Any, session: str) -> None:
    try:
        await model.aclose()
    finally:
        if hasattr(bridge, 'prune_idle_background_managers'):
            await bridge.prune_idle_background_managers([session])


async def select_model(bridge: Any, session: str, profile: Any, effort: Any = None) -> dict[str, Any]:
    require_active_session(bridge, session)
    if session in bridge._compacting_sessions:
        raise ValueError('当前会话正在整理上下文，请等待完成后再切换模型')
    if bridge.busy(session):
        raise ValueError('请先停止当前任务再切换模型')
    spec = selection_spec(bridge, profile, effort)
    bridge.store.set_main_model(session, spec)
    await _discard_session_controller(bridge, session)
    return snapshot(bridge, session)


def sync_idle_session_models(bridge: Any, request: dict[str, Any]) -> int:
    """Refresh frozen main_model_json on idle sessions when model definitions change."""
    kind = request.get('kind')
    if kind not in ('model', 'models', 'rename_model', 'delete_model', 'delete_channel', 'channel'):
        return 0
    cfg_dir = getattr(bridge.args, 'config_dir', None)
    if cfg_dir is None:
        return 0
    from nova.model.profiles import load_model_config
    from nova.model.resolve import resolve_model
    from nova.model.thinking import supported_efforts

    try:
        config = load_model_config(cfg_dir)
    except Exception:
        return 0

    req_name = request.get('name')
    req_values = request.get('values') if isinstance(request.get('values'), dict) else {}
    rebind_from = None
    rebind_to = None
    if kind == 'rename_model' and isinstance(req_name, str):
        new_name = req_values.get('new_name')
        if isinstance(new_name, str) and new_name and new_name != req_name:
            rebind_from, rebind_to = req_name, new_name
    elif kind == 'delete_model' and isinstance(req_name, str):
        repl = req_values.get('replace_with')
        if isinstance(repl, str) and repl:
            rebind_from, rebind_to = req_name, repl
    elif kind == 'delete_channel':
        repl = req_values.get('replace_with')
        if isinstance(repl, str) and repl:
            rebind_to = repl

    rows = bridge.store.active_sessions_with_main_model()
    updated = 0
    synced_ids: list[str] = []
    for row in rows:
        sid = row['id']
        if bridge.busy(sid) or sid in bridge._compacting_sessions:
            continue
        try:
            saved = json.loads(row['main_model_json'])
        except (TypeError, ValueError):
            continue
        if not isinstance(saved, dict):
            continue
        old_profile = saved.get('profile_id')
        old_spec = saved.get('spec') if isinstance(saved.get('spec'), dict) else {}
        target_profile = old_profile
        if rebind_from is not None and old_profile == rebind_from:
            target_profile = rebind_to
        elif kind == 'delete_channel' and rebind_to and old_profile not in config.models:
            if old_spec.get('channel_id') == req_name:
                target_profile = rebind_to
        if not isinstance(target_profile, str) or target_profile not in config.models:
            continue

        old_effort = old_spec.get('reasoning_effort')
        try:
            probe = resolve_model(config, profile_id=target_profile)
            efforts = supported_efforts(probe)
            keep_effort = old_effort if (isinstance(old_effort, str) and old_effort in efforts) else None
            fresh = selection_spec(bridge, target_profile, keep_effort)
        except Exception:
            continue
        fresh['source'] = saved.get('source', 'global')
        fresh_spec = fresh.get('spec') or {}
        keys = (
            'channel_id', 'base_url', 'model_id', 'protocol',
            'context_window', 'max_tokens', 'max_output_tokens', 'vision',
            'timeout', 'read_timeout', 'reasoning', 'reasoning_effort', 'parameters',
        )
        changed = (target_profile != old_profile) or any(
            fresh_spec.get(k) != old_spec.get(k) for k in keys
        )
        if not changed:
            continue
        try:
            bridge.store.set_main_model(sid, fresh)
            updated += 1
            synced_ids.append(sid)
        except ValueError:
            continue
    bridge._last_synced_session_ids = synced_ids
    return updated


def _automation_signature(bridge, session, release_ids=()):
    if bridge.automation is None:
        return None
    if release_ids:
        return bridge.automation.run_signature(session, resume_head=release_ids[0])
    return bridge.automation.run_signature(session)


def _controller_is_stale(bridge, ctrl, auto_sig) -> bool:
    ctrl_gen = getattr(ctrl, '_config_generation', None)
    stale_config = ctrl_gen is not None and ctrl_gen != bridge._config_generation
    stale_auto = getattr(ctrl, '_automation_signature', None) != auto_sig
    return stale_config or stale_auto


async def _build_controller(bridge, session, auto_sig, *, ctx=None):
    args = copy.copy(bridge.args)
    if auto_sig is not None:
        auto_sig.apply(args)
    if bridge.automation is not None:
        from nova.automation.tools import AutomationTools

        plugins = (AutomationTools(bridge.store, session=session),)
    else:
        plugins = ()
    args.session = session
    args.approval_mode = (
        getattr(args, 'automation_approval_mode', None)
        or bridge.store.approval_mode(session)
    )
    if bridge.demo:
        from nova.core.limits import RunLimits

        new_ctrl = Controller(
            bridge.store,
            session,
            FakeModel([]),
            Registry(),
            limits=RunLimits.from_namespace(args),
            approval_mode=args.approval_mode,
            allow_questions=getattr(args, 'allow_questions', True),
            plugins=plugins,
        )
    else:
        model_factory = getattr(bridge, '_make_model', make_model)
        ctrl_factory = getattr(bridge, '_make_controller', make_controller)
        model = model_factory(args, store=bridge.store, session=session)
        try:
            from nova.delegation.tools import delegation_for_spec
            from nova.desktop_delegation import settings as delegation_settings
            from nova.memory import Memory
            from nova.model.resolve import ResolvedModel
            from nova.runtime import delegation_options

            cfg = delegation_settings(bridge.store, session, default_mode=bridge._default_subagent_mode())
            spec = cfg['model']
            policy = cfg['mode']
            args.subagent_model = None  # Desktop selection is session-local.
            args.subagent_mode = None
            effective_spec = (
                ResolvedModel(**spec)
                if spec
                else (
                    getattr(model, 'spec', None)
                    if cfg.get('follow_main')
                    else bridge._resolve_default_subagent_spec(model)
                )
            )
            explicit_session_model = bool(spec or cfg.get('follow_main'))
            memory_root = Memory.for_runtime(args, bridge.store).root
            delegation = (
                delegation_for_spec(
                    bridge.store,
                    effective_spec,
                    mode=policy,
                    pin_model=explicit_session_model,
                    **delegation_options(
                        bridge.store,
                        session,
                        model,
                        args,
                        codegraph=bridge.codegraph,
                        memory_dir=memory_root,
                    ),
                )
                if effective_spec is not None and policy != 'off'
                else None
            )
            new_ctrl = ctrl_factory(
                bridge.store,
                session,
                model,
                args,
                delegation=delegation,
                plugins=plugins,
                codegraph=bridge.codegraph,
                credential_vault=bridge.credential_vault,
            )
        except BaseException:
            if ctx is None:
                await _close_model_and_prune(bridge, model, session)
            else:
                ctx.defer_cleanup(
                    lambda: _close_model_and_prune(bridge, model, session), on='rollback',
                )
            raise
    new_ctrl._config_generation = bridge._config_generation
    new_ctrl._automation_signature = auto_sig
    return new_ctrl


async def _drain_queue(bridge, ctrl):
    """Refresh only between runs; never claim a queued task with stale options."""
    session = ctrl.session
    while not ctrl.paused and not ctrl.halted:
        auto_sig = _automation_signature(bridge, session)
        if _controller_is_stale(bridge, ctrl, auto_sig):
            next_input_id = (
                bridge.store.next_claimable_input_id(session)
                if hasattr(bridge.store, 'next_claimable_input_id')
                else (bridge.store.queued_task_count(session) or None)
            )
            if next_input_id is None:
                return
            new_ctrl = await _build_controller(bridge, session, auto_sig)
            if bridge.demo:
                new_ctrl.model.replies.extend(ctrl.model.replies)
            if new_ctrl.media is None and ctrl.media is not None:
                new_ctrl.media = MediaProjector(attachment_service(bridge))
            # Keep stop and new submissions routed to the owner during async cleanup.
            bridge.controllers[session] = new_ctrl
            await _release_unowned_controllers(bridge, (ctrl,), best_effort=True)
            ctrl = new_ctrl
            continue  # Stop, config, or automation policy may have changed during cleanup.
        if not await ctrl.drain(single_run=True):
            return


async def execute_send_like(
    ctx: Any,
    *,
    op: str,
    session: str,
    text: str = '',
    mode: str = 'send',
    attachments: list[str] | tuple[str, ...] = (),
    submission_id: str | None = None,
) -> dict[str, Any]:
    """Core implementation of send / continue / resume_queue shared by sessions, projects, and memory plugins."""
    bridge = ctx.bridge
    extras = getattr(ctx, 'extras', {}) or {}
    staged_uploads = extras.get('staged_uploads')
    require_globally_idle = bool(
        extras.get('require_globally_idle') or getattr(ctx.principal, 'surface', 'desktop') == 'remote'
    )

    cleaned_text = text.strip() if isinstance(text, str) else ''
    if mode not in ('send', 'queue', 'steer'):
        raise ValueError('Unknown send mode')
    if (
        not isinstance(attachments, (list, tuple))
        or len(attachments) + len(staged_uploads or ()) > 8
        or any(not isinstance(item, str) for item in attachments)
    ):
        raise ValueError('invalid_attachments')
    att_list = list(attachments)
    if len(set(att_list)) != len(att_list):
        raise ValueError('Attachments must be unique artifact IDs')
    if op == 'send' and not cleaned_text and not att_list and not staged_uploads:
        raise ValueError('消息不能为空')
    if op == 'send' and len(cleaned_text) > 100_000:
        raise ValueError('Input must be nonempty and at most 100000 characters')
    if session in bridge._compacting_sessions:
        raise ValueError('当前会话正在整理上下文，请等待完成后再发送')
    running = bridge.busy(session)
    # Stop or another dispatch may have won while the scheduler waited for this lock.
    automation_wake = op == 'resume_queue' and 'automation_input_id' in extras
    if automation_wake and (running or not bridge.store.is_task_claimable(session, extras['automation_input_id'])):
        return {'accepted': False}
    if running and (op != 'send' or mode == 'send'):
        raise ValueError('任务正在运行，请选择排队或立即纠偏')
    if mode == 'steer' and not running:
        raise ValueError('没有可纠偏的正在执行任务')
    require_active_session(bridge, session)
    if (require_globally_idle or op == 'resume_queue') and other_active_session(bridge, session) is not None:
        if automation_wake:
            return {'accepted': False}
        if op == 'resume_queue':
            raise ValueError('另一会话正在执行任务，请等待其结束后再恢复队列')
        raise ValueError('桌面端另一会话正在执行任务，请等待其结束后再发送')
    if op == 'continue':
        bridge.store.continuation(session)

    # Preview exactly the tasks we will release, without changing the pause on setup failure.
    release_ids = bridge.store.queued_input_ids(session) if op == 'resume_queue' and not automation_wake else ()
    ctrl = bridge.controllers.get(session)
    auto_sig = _automation_signature(bridge, session, release_ids)
    needs_rebuild = ctrl is None or (
        not running and (ctrl.halted or _controller_is_stale(bridge, ctrl, auto_sig))
    )
    if needs_rebuild:
        for ident in att_list:
            if bridge.store.attachment(session, ident) is None:
                raise ValueError('Unknown attachment in this session')

    in_txn = bool(getattr(bridge.store, 'in_write_transaction', False))

    async def _do_work() -> dict[str, Any]:
        if staged_uploads:
            svc = attachment_service(bridge)
            for upload_name, upload_bytes in staged_uploads:
                existed = bridge.store.attachment_by_hash(session, hashlib.sha256(upload_bytes).hexdigest())
                record = svc.import_bytes(session, upload_bytes, name=upload_name)
                if record['id'] not in att_list:
                    att_list.append(record['id'])
                if existed is None:
                    db_row = bridge.store.attachment(session, record['id'])
                    if db_row and db_row.get('relative_path'):
                        stored_path = svc.root / db_row['relative_path']

                        def _unlink_new(path: Path = stored_path) -> None:
                            try:
                                path.unlink(missing_ok=True)
                            except OSError:
                                pass

                        ctx.defer_cleanup(_unlink_new, on='rollback')

        if bridge.codegraph is not None:
            bridge.codegraph.enter(session)
        active_ctrl = ctrl
        new_ctrl = None
        if needs_rebuild:
            if not in_txn and not staged_uploads:
                await _discard_session_controller(bridge, session)
            new_ctrl = await _build_controller(bridge, session, auto_sig, ctx=ctx)
            # Defer release of an uncommitted new controller (and empty manager pruning) on rollback.
            ctx.defer_cleanup(
                lambda c=new_ctrl: _release_unowned_controllers(bridge, (c,), best_effort=True),
                on='rollback',
            )
            active_ctrl = new_ctrl
        receipt = None
        if op == 'resume_queue':
            for ident in release_ids:
                bridge.store.release_task(session, ident)
            active_ctrl.paused = False
        elif op == 'continue':
            active_ctrl.continue_queue()
        else:
            if att_list and active_ctrl.media is None:
                active_ctrl.media = MediaProjector(attachment_service(bridge))
            fallback_text = '(image attached)'
            if not cleaned_text and att_list:
                kinds = {(bridge.store.attachment(session, ident) or {}).get('kind', 'image') for ident in att_list}
                if 'document' in kinds or 'file' in kinds:
                    fallback_text = '(attachment)' if 'image' in kinds else '(file attached)'
            receipt = active_ctrl.send(
                cleaned_text or fallback_text,
                attachments=att_list,
                queue=mode == 'queue',
                steer=mode == 'steer',
                input_id=submission_id,
            )
        if bridge.demo:
            active_ctrl.model.replies.append(ModelReply(text='Desktop demo (not an LLM): ' + cleaned_text))
        if new_ctrl is not None:
            old_controller = bridge.host.detach(session)
            if old_controller is not None:
                ctx.defer_cleanup(
                    lambda oc=old_controller: _release_unowned_controllers(bridge, (oc,), best_effort=False),
                    on='commit',
                )
                ctx.defer_cleanup(
                    lambda oc=old_controller: _release_unowned_controllers(bridge, (oc,), best_effort=True),
                    on='rollback',
                )
            bridge.host.register(new_ctrl)
            evicted = (
                bridge.detach_idle_overflow(exclude=(session,))
                if hasattr(bridge, 'detach_idle_overflow')
                else []
            )
            if evicted:
                ctx.defer_cleanup(
                    lambda items=evicted: _release_unowned_controllers(bridge, items, best_effort=True),
                    on='always',
                )
        bridge.errors.pop(session, None)
        if not running:
            drain_queue = None
            if getattr(active_ctrl, '_config_generation', None) is not None:
                drain_queue = lambda controller: _drain_queue(bridge, controller)
            bridge.host.start(session, capture_errors=True, drain_queue=drain_queue)
        out: dict[str, Any] = {'accepted': True}
        if op == 'send' and receipt is not None:
            out['input_id'] = receipt.input_id
            out['attachments'] = list(att_list)
        return out

    if staged_uploads and not in_txn:
        checkpoint = bridge.capture_receipt_checkpoint() if hasattr(bridge, 'capture_receipt_checkpoint') else None
        try:
            with bridge.store.transaction():
                res = await _do_work()
        except BaseException:
            if checkpoint is not None and hasattr(bridge, 'restore_receipt_checkpoint'):
                bridge.restore_receipt_checkpoint(checkpoint)
            raise
    else:
        res = await _do_work()
    ctx.emit_event('sessions.list', 'updated', {'reason': op, 'session': session}, invalidate=('sessions',))
    return res
