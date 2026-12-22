"""Per-step request assembly, final budget gate, model recovery, and run settlement.

Pure collaborator functions invoked by Controller._run. Keeps Controller small
and readable without introducing a second loop or hidden mutable state.
"""
import asyncio
from dataclasses import asdict, dataclass, replace
import json

from nova.context import contracts as _context_contracts
from nova.context.media import latest_attachment_ids
from nova.core.errors import ModelError
from nova.core.types import ContextBudgetExceeded, ModelReply, ModelRequest
from nova.model.context_optimizer import prepare_model_request
from nova.model.dsml import reply_rejection
from nova.model.media import has_images
from nova.store.sqlite import uid

OUTPUT_LIMIT_RECOVERY_NOTICE = (
    '上一次回复触及单次输出上限并已丢弃（未派发任何工具）。'
    '请立刻精简思考与单次输出体积：如需写大文件请分小段写入或先写骨架再 file_patch；'
    '如任务已完成请直接给出简短结论。'
)


@dataclass
class RunStepState:
    """Mutable per-run counters and recovery flags owned by one Controller._run loop."""
    dsml_rejections: int
    checkpoint_time: float
    steps_used: int = 0
    loop_turn: int = 0
    overflow_retried: bool = False
    output_limit_retries: int = 0
    run_output_limit_recoveries: int = 0
    output_limit_notice: str | None = None
    checkpoint_at: int = 0
    checkpoint_no: int = 0


@dataclass(frozen=True)
class PreparedStep:
    """Validated logical request snapshot ready to persist and send."""
    request: ModelRequest
    snapshot: dict
    hook_items: list
    request_prefix: object
    media_overhead: int
    media_plan: object
    raw_final_estimate: int
    final_estimate: int
    checkpoint_version: int | None
    input_ids: tuple


async def maybe_emit_checkpoint(controller, run, state):
    """Emit periodic step/time checkpoints; return True if stopped during callback."""
    now = asyncio.get_running_loop().time()
    reasons = []
    if controller.checkpoint_steps and state.steps_used - state.checkpoint_at >= controller.checkpoint_steps:
        reasons.append('steps')
    if controller.checkpoint_interval and now - state.checkpoint_time >= controller.checkpoint_interval:
        reasons.append('elapsed')
    if not reasons:
        return False
    state.checkpoint_no += 1
    payload = {
        'ordinal': state.checkpoint_no,
        'steps': state.steps_used,
        'elapsed': now - state.checkpoint_time,
        'reasons': reasons,
    }
    with controller.store.transaction():
        controller.store._event(controller.session, run, 'run.checkpoint', payload)
    if controller.on_checkpoint:
        await controller.on_checkpoint(run, payload)
    state.checkpoint_at, state.checkpoint_time = state.steps_used, now
    if controller._stop_pending(run):
        controller._finish_user_stop(run)
        return True
    return False


def _active_model_spec(controller):
    return getattr(controller.model, 'active_spec', None) or getattr(controller.model, 'spec', None)


def _effective_budget(controller):
    cm = controller.context_manager
    if cm is None:
        return _context_contracts.ContextBudget()
    base = getattr(cm, 'budget', None) or _context_contracts.ContextBudget()
    spec = _active_model_spec(controller)
    eff_fn = getattr(cm, 'effective_budget', None)
    if spec is None or not callable(eff_fn):
        return base
    return eff_fn(
        window=getattr(spec, 'context_window', None),
        output=getattr(spec, 'output_reserve', None),
        safety=getattr(spec, 'context_safety', None),
    )


async def prepare_step_request(controller, run, frame, *, output_limit_notice=None):
    """Assemble context, optimize request, plan media, and enforce final input budget.

    Returns a PreparedStep or ``None`` if interrupted during context preparation.
    """
    schemas = frame.tools
    hook_items = controller.store.pending_hook_items(run)
    # Persist before assembly/metering; no await separates this write
    # from the ensuing context preparation. Retried requests reuse it.
    controller.context_contributions.persist(run, hook_items)
    request_prefix = controller.request_prefix(run, frame, hook_items=hook_items)
    spec = _active_model_spec(controller)
    media_policy = None
    if controller.media is not None:
        media_policy = {
            'vision': getattr(spec, 'vision', False),
            'image_detail': getattr(spec, 'parameters', {}).get('image_detail', 'auto'),
        }
    budget = _effective_budget(controller)
    media_overhead = 0
    if controller.context_manager:
        if controller.media is not None and callable(getattr(controller.media, 'estimate_overhead', None)):
            media_overhead = controller.media.estimate_overhead(
                controller.context_manager.request_messages(run), media_policy, session=controller.session)
        prepare_kwargs = {'prefix': request_prefix}
        if media_overhead > 0:
            prepare_kwargs['media_overhead'] = media_overhead
        cm_base = getattr(controller.context_manager, 'budget', None)
        if cm_base is not None and budget is not cm_base:
            prepare_kwargs['budget'] = budget
        messages = await controller._interruptible(controller.context_manager.prepare(
            run, schemas, **prepare_kwargs))
        if messages is None:
            await controller.context_manager.invalidate()
            return None
        # Compaction can retire the just-delivered snapshot. Freeze any
        # replacement at the new epoch boundary, then use stored history
        # for dispatch and preview alike. The final meter checks this view.
        controller.context_contributions.persist(run, hook_items)
        request_prefix = controller.request_prefix(run, frame, hook_items=hook_items)
        messages = request_prefix.compose(
            controller.context_manager.request_messages(run, include_input_ids=True))
    else:
        messages = request_prefix.compose(
            controller.store.context(run, include_input_ids=True)
            + controller.context_contributions.messages(run))
    if output_limit_notice:
        messages = [*messages, {'role': 'user', 'content': {'runtime_notice': output_limit_notice}}]

    request = ModelRequest(uid(), tuple(messages), schemas, session_id=controller.session)
    request = prepare_model_request(
        request, optimizer=getattr(controller.model, 'context_optimizer', None))
    # Carry source identity through final preparation, never to providers.
    input_ids = tuple(m['_nova_input_id'] for m in request.messages if '_nova_input_id' in m)
    request = replace(request, messages=tuple(
        {k: v for k, v in m.items() if k != '_nova_input_id'} for m in request.messages))

    snapshot = asdict(request)
    if frame.prefix.persona_info() is not None:
        snapshot['persona'] = frame.prefix.persona_info()
    if controller.context_manager:
        meter = controller.context_manager.meter
        raw_meter_tokens = _context_contracts.count_prepared(meter, request.messages, request.tools)
        snapshot['context_estimate'] = {
            'meter': meter.name, 'exact': meter.exact,
            'input_tokens': raw_meter_tokens,
        }
    else:
        raw_meter_tokens = None
    if hasattr(controller.model, 'snapshot'):
        snapshot['model'] = controller.model.snapshot()

    meter = getattr(controller.context_manager, 'meter', None) or _context_contracts.CharacterMeter()
    media_plan = None
    if controller.media is not None:
        meter_scale = float(getattr(controller.context_manager, '_meter_scale', 1.0) or 1.0)
        media_budget = int(budget.limit / meter_scale) if meter_scale > 1.0 else budget.limit
        media_plan = controller.media.plan(
            request.messages, media_policy, session=controller.session,
            budget=max(1, media_budget), tools=request.tools, prepared=True,
            protected=latest_attachment_ids(request.messages))
        snapshot['media'] = media_plan.summary()
    raw_final_estimate = (
        media_plan.estimate if media_plan is not None else
        (raw_meter_tokens if raw_meter_tokens is not None
         else _context_contracts.count_prepared(meter, request.messages, request.tools))
    )
    checkpoint_version = (
        controller.store.context_checkpoint(controller.session)['version']
        if controller.context_manager else None
    )
    if (controller.context_manager is not None
            and callable(getattr(controller.context_manager, 'calibrated_estimate', None))):
        final_estimate = controller.context_manager.calibrated_estimate(
            raw_final_estimate, checkpoint_version=checkpoint_version, allow_anchor=True)
    else:
        final_estimate = raw_final_estimate
    if final_estimate > budget.limit:
        raise ContextBudgetExceeded('Final request exceeds input budget')
    snapshot['final_context_estimate'] = final_estimate
    return PreparedStep(
        request=request,
        snapshot=snapshot,
        hook_items=hook_items,
        request_prefix=request_prefix,
        media_overhead=media_overhead,
        media_plan=media_plan,
        raw_final_estimate=raw_final_estimate,
        final_estimate=final_estimate,
        checkpoint_version=checkpoint_version,
        input_ids=input_ids,
    )


async def materialize_and_start_step(controller, run, prepared):
    """Persist step snapshot, record hook items, and materialize media payload if planned."""
    # The keyword is optional so lightweight integrations overriding the
    # historical two-argument start_step remain compatible when no input
    # identity needs to be recorded.
    if prepared.input_ids:
        step = controller.store.start_step(run, prepared.snapshot, input_ids=prepared.input_ids)
    else:
        step = controller.store.start_step(run, prepared.snapshot)
    controller.store.hook_request_items(run, prepared.request.id, prepared.hook_items)
    request = prepared.request
    if prepared.media_plan is not None:
        if callable(getattr(controller.media, 'materialize_async', None)):
            materialized = await controller.media.materialize_async(
                prepared.media_plan, session=controller.session)
        else:
            materialized = controller.media.materialize(
                prepared.media_plan, session=controller.session)
        request = replace(request, messages=materialized)
    return step, request


def validate_reply(reply):
    """Validate structural invariants on a completed ModelReply before commit."""
    if not isinstance(reply, ModelReply) or not isinstance(reply.text, str):
        raise ValueError('Invalid model reply')
    if len(reply.text) > 100_000 or len(reply.calls) > 32:
        raise ValueError('Model reply exceeds limits')
    if not reply.calls and not reply.text.strip():
        raise ModelError('Model returned an empty reply (no text or tool calls)',
                         diagnostics={'reason': 'empty_reply'})
    ids = set()
    for call in reply.calls:
        if not call.id or call.id in ids or not isinstance(call.args, dict):
            raise ValueError('Invalid or duplicate tool call')
        ids.add(call.id)
        if len(json.dumps(call.args)) > 100_000:
            raise ValueError('Tool arguments exceed limits')


async def generate_with_recovery(controller, run, step, request, prepared, schemas, state):
    """Invoke model generation with bounded overflow, output_limit, and DSML recovery.

    Returns ``(status, reply)`` where *status* is ``'ok'``, ``'continue'``, or ``'abort'``.
    """
    try:
        reply = await controller._generate(request)
    except ModelError as exc:
        if (exc.category in ('context_limit', 'context_window') and not state.overflow_retried
                and controller.context_manager is not None):
            state.overflow_retried = True
            controller.store.settle_step(step, 'failed')
            state.steps_used -= 1
            diag = exc.diagnostics if isinstance(getattr(exc, 'diagnostics', None), dict) else {}
            spec = _active_model_spec(controller)
            target_window = diag.get('candidate_window') or getattr(spec, 'context_window', None)
            target_output = diag.get('candidate_output_reserve') or getattr(spec, 'output_reserve', None)
            target_safety = diag.get('candidate_safety') or getattr(spec, 'context_safety', None)
            with controller.store.transaction():
                controller.store._event(controller.session, run, 'context_overflow_recovery', {
                    'step': step, 'estimate': prepared.final_estimate, 'category': exc.category,
                    **({'candidate_window': target_window} if 'candidate_capacity' in diag else {}),
                })
            # Local FallbackModel candidate-window preflight rejections reflect a smaller
            # backup window rather than a miscalibrated meter for the primary model.
            if 'candidate_capacity' not in diag:
                try:
                    controller.context_manager.record_overflow_signal(
                        prepared.raw_final_estimate,
                        window=target_window, output=target_output, safety=target_safety,
                    )
                except TypeError:
                    controller.context_manager.record_overflow_signal(prepared.raw_final_estimate)
            recover_kwargs = {'prefix': prepared.request_prefix}
            if prepared.media_overhead > 0:
                recover_kwargs['media_overhead'] = prepared.media_overhead
            if target_window is not None:
                recover_kwargs.update(
                    target_window=target_window,
                    target_output=target_output,
                    target_safety=target_safety,
                )
            try:
                recovered = await controller._interruptible(
                    controller.context_manager.emergency_recover(run, schemas, **recover_kwargs))
            except TypeError:
                recover_kwargs.pop('target_window', None)
                recover_kwargs.pop('target_output', None)
                recover_kwargs.pop('target_safety', None)
                recovered = await controller._interruptible(
                    controller.context_manager.emergency_recover(run, schemas, **recover_kwargs))
            if recovered is None:
                await controller.context_manager.invalidate()
                return 'continue', None
            if recovered:
                return 'continue', None
        if (exc.category == 'output_limit'
                and state.output_limit_retries < 1
                and state.run_output_limit_recoveries < 2):
            state.output_limit_retries += 1
            state.run_output_limit_recoveries += 1
            controller.store.settle_step(step, 'failed')
            state.steps_used -= 1
            with controller.store.transaction():
                controller.store._event(controller.session, run, 'output_limit_recovery', {
                    'step': step,
                    'attempt': state.run_output_limit_recoveries,
                    'diagnostics': dict(exc.diagnostics or {}),
                })
            state.output_limit_notice = OUTPUT_LIMIT_RECOVERY_NOTICE
            if controller.context_manager:
                await controller.context_manager.invalidate()
            return 'continue', None
        raise

    if reply is None:
        controller.store.settle_step(step, 'interrupted')
        return 'continue', None

    controller._validate_reply(reply)
    rejection = reply_rejection(reply)
    if rejection is not None:
        state.dsml_rejections += 1
        retry = state.dsml_rejections < rejection.max_rejections
        controller.store.reject_dsml_reply(step, reply, retry=retry)
        if not retry:
            controller.store.finish(run, 'failed', 'model_error:dsml_retry_exhausted')
            controller.paused = True
            return 'abort', None
        # Format regeneration has its own small budget, not the tool-step budget.
        state.steps_used -= 1
        if controller.context_manager:
            await controller.context_manager.invalidate()
        return 'continue', None

    state.overflow_retried = False
    state.output_limit_retries = 0
    state.output_limit_notice = None
    return 'ok', reply


def observe_reply_usage(controller, reply, request, prepared):
    """Feed actual provider usage back into the context manager calibration & cache tracker."""
    if not (controller.context_manager and reply.usage):
        return
    active_model_id = (
        (reply.metadata.get('model') if isinstance(getattr(reply, 'metadata', None), dict) else None)
        or (prepared.snapshot.get('model') or {}).get('model_id')
        or getattr(getattr(controller.model, 'spec', None), 'model_id', None)
    )
    observe = controller.context_manager.observe_usage
    try:
        observe(
            reply.usage,
            estimated_tokens=prepared.raw_final_estimate,
            checkpoint_version=prepared.checkpoint_version,
            has_ephemeral_media=has_images(request.messages),
            model_id=active_model_id,
        )
    except TypeError:
        observe(
            reply.usage,
            estimated_tokens=prepared.raw_final_estimate,
            checkpoint_version=prepared.checkpoint_version,
            has_ephemeral_media=has_images(request.messages),
        )


async def settle_final_reply(controller, run, step, reply):
    """Run completion gates when the model returned no tool calls.

    Returns ``'done'`` if the run ended (completed/cancelled/paused) or ``'continue'``
    to loop for another model step.
    """
    if controller._stop_pending(run):
        controller._finish_user_stop(run)
        return 'done'
    blocked, queued = await controller._hook('run.before_finish', run, f'finish:{step}',
                                             {'step_id': step, 'text': reply.text})
    if controller._stop_pending(run):
        controller._finish_user_stop(run)
        return 'done'
    if controller.store.pending(run, 'steer'):
        return 'continue'
    if blocked:
        controller._hook_pause(run, blocked)
        return 'done'
    if queued:
        return 'continue'
    decision = controller.store.finish(run, 'completed')
    if decision == 'stop':
        controller._finish_user_stop(run)
        return 'done'
    if decision in ('steer', 'message'):
        return 'continue'
    return 'done'
