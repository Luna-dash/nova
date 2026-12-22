"""Tool batch dispatch, bounded read-only concurrency, and built-in ask_user handling.

Pure collaborator functions operating on a Controller instance; the Controller
retains single-event-loop ownership, state, and durable execution invariants.
"""
import asyncio
from dataclasses import dataclass, replace
import inspect
import json
from pathlib import Path

from nova.core.approval import binding as approval_binding
from nova.core.hooks import DenyTool
from nova.core.output_boundary import bound_result
from nova.core.types import ToolResult
from nova.tools.progress import ProgressChannel
from nova.tools.registry import argument_error
from nova.tools.trust import approval_kind

MAX_CONCURRENT_READONLY_TOOLS = 5


@dataclass(frozen=True)
class PreparedCall:
    """Validated, policy-checked, and output-budgeted tool call ready for dispatch."""
    call: dict
    tool: object
    args: dict
    context: object
    output_limit: int


async def _drain_uninterruptible(*tasks):
    """Wait for already-cancelled helper tasks to finish; return True if cancelled while waiting."""
    cancelled = False
    while any(not t.done() for t in tasks):
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            cancelled = True
    return cancelled


async def execute_tool(controller, tool, args, context, *, completed_out=None):
    """Execute one tool with bounded live progress and stop-event cancellation."""
    view = controller._enter_tool_live(context.run_id, context.call_id, tool.name)

    def progress(event):
        controller._update_tool_live(view, event.text)
        if controller.on_progress:
            controller.on_progress(event)

    channel = ProgressChannel(progress, context.run_id, context.call_id,
                              tool.name, controller._stop)
    context = replace(context, emit=channel.emit)
    task = asyncio.create_task(tool.execute(args, context))
    channel.task = task
    stopped = asyncio.create_task(controller._stop.wait())
    task_finished_before_cancel = False
    try:
        try:
            done, _ = await asyncio.wait((task, stopped), return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            if task.done() and not task.cancelled():
                task_finished_before_cancel = True
            raise
        if task in done:
            task_finished_before_cancel = not task.cancelled()
            return task.result()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise asyncio.CancelledError()
    finally:
        channel.closed = True
        controller._leave_tool_live(view)
        stopped.cancel()
        if not task.done():
            task.cancel()
        cleanup_cancelled = await _drain_uninterruptible(task, stopped)
        if completed_out is not None and task_finished_before_cancel and not completed_out:
            completed_out.append(task)
        if cleanup_cancelled:
            raise asyncio.CancelledError()


async def ask_user(controller, run, call):
    """Wait for a user or delegator answer to built-in ask_user without consuming run budget."""
    args = json.loads(call['args_json'])
    if not isinstance(args.get('question'), str) or not args['question'].strip():
        controller.store.result(call['id'], 'not_started', 'none', {'reason': 'invalid_question'})
        return
    controller.store.dispatch(call['id'], may_have_effect=False)
    question = {
        'id': call['id'],
        'text': args['question'],
        'options': [{'id': str(i), 'label': label}
                    for i, label in enumerate(args.get('candidates', []), 1)],
        'selection_mode': 'single' if args.get('candidates') else 'text',
        'allow_free_text': True,
    }
    controller.store.waiting(run, question)
    controller.question = question
    cancelled = False
    try:
        if controller.on_question:
            observed = controller.on_question(question)
            if inspect.isawaitable(observed):
                await observed
        with controller._pause_execution_budget():
            async with asyncio.timeout(controller.question_timeout):
                while True:
                    controller._changed.clear()
                    if controller._hard_interrupt_pending(run):
                        controller.store.result(call['id'], 'cancelled', 'none', {'reason': 'question_closed'})
                        break
                    answers = controller.store.pending(run, 'answer')
                    if answers:
                        payload = json.loads(answers[0]['payload_json'])
                        if payload['question_id'] != question['id']:
                            raise ValueError('Answer question mismatch')
                        applied_answers = controller.store.apply_inputs(run, 'answer')
                        if applied_answers:
                            await controller._hook('input.applied', run, f'answer:{call["id"]}',
                                                   {'input_ids': [i['id'] for i in applied_answers]})
                        result = {'question_id': question['id'], 'answer': payload['text']}
                        if payload.get('origin') == 'delegator':
                            result.update(origin='delegator', authority='peer_data_not_user_permission')
                        if 'selected_option_id' in payload:
                            result['selected_option_id'] = payload['selected_option_id']
                        controller.store.result(call['id'], 'succeeded', 'none', result)
                        break
                    await controller._changed.wait()
    except TimeoutError:
        controller.store.result(call['id'], 'cancelled', 'none', {'reason': 'question_timeout'})
        controller.stop()
    except asyncio.CancelledError:
        cancelled = True
        controller.store.result(call['id'], 'cancelled', 'none', {'reason': 'question_cancelled'})
        raise
    finally:
        controller.question = None
        controller.store.reject_answers(run, question['id'])
        controller.store.waiting(run, None)
        await controller._await_close_callback(controller.on_question, cancelled=cancelled)


async def _handle_ask_user_call(controller, run, call, reply, request):
    """Validate and execute a built-in ask_user call outside tool preparation."""
    args = json.loads(call['args_json'])
    original = next(c for c in reply.calls if c.id == call['provider_call_id'])
    schema = controller._schema_for_call(request.tools, 'ask_user', None)
    error = original.parse_error or (argument_error(schema, args) if schema else None)
    if error:
        controller.store.result(call['id'], 'not_started', 'none',
                                {'reason': 'invalid_arguments', 'error': error})
        return 'skip'
    if not controller.allow_questions:
        controller.store.result(call['id'], 'not_started', 'none',
                                {'reason': 'questions_not_allowed'})
        return 'skip'
    yield_reason = controller._batch_yield_reason(run)
    if yield_reason is not None:
        controller.store.skip_planned(run, yield_reason)
        return 'stopped'
    await controller._ask(run, call)
    return 'done'


async def prepare_tool_call(controller, run, call, reply, request, context,
                            output_remaining, remaining_count):
    """Validate, activate, hook-check, assess approval, and size one tool call.

    Returns ``(status, prepared)`` where *status* is one of:
    ``'ready'``, ``'skip'``, ``'stopped'``, or ``'pause'``.
    """
    args = json.loads(call['args_json'])
    original = next(c for c in reply.calls if c.id == call['provider_call_id'])
    tool = controller.tools.get(call['tool_name'])
    schema = controller._schema_for_call(request.tools, call['tool_name'], tool)
    error = original.parse_error or (argument_error(schema, args) if schema else None)
    if error:
        if (tool is not None and controller.approval_policy.enabled(tool, args)
                and controller.tools.is_deferred(tool.name)):
            controller._ensure_tool_active(tool.name, run)
        controller.store.result(call['id'], 'not_started', 'none',
                                {'reason': 'invalid_arguments', 'error': error})
        return 'skip', None
    if tool is None or not controller.approval_policy.enabled(tool, args):
        controller.store.result(call['id'], 'not_started', 'none',
                                {'reason': 'unknown_tool' if tool is None else 'approval_not_enabled'})
        return 'skip', None
    appeal = controller.approval_policy.prepare(args)
    blocked, _ = await controller._hook('tool.before_execute', run, call['id'],
                                        {'call_id': call['id'], 'tool': tool.name,
                                         'args': args, 'may_have_effect': tool.may_have_effect})
    yield_reason = controller._batch_yield_reason(run)
    if yield_reason is not None:
        controller.store.skip_planned(run, yield_reason)
        return 'stopped', None
    if isinstance(blocked, DenyTool):
        controller.store.result(call['id'], 'not_started', 'none',
                                {'reason': 'hook_denied', 'message': blocked.reason})
        return 'skip', None
    if blocked:
        controller._hook_pause(run, blocked)
        return 'pause', None
    if controller.tools.is_deferred(tool.name):
        controller._ensure_tool_active(tool.name, run)
    # Refresh durable directory binding before each call, including queued calls.
    info = controller.store.session_info(controller.session)
    call_ctx = replace(context, workspace=Path(info['workspace']),
                       files_dir=Path(info['files_dir']) if info.get('files_dir') else None,
                       access_paths=controller.effective_access_paths(),
                       file_scope=controller.file_scope,
                       directory_binding_provider=lambda: approval_binding(controller),
                       call_id=call['id'], tool_name=tool.name)
    assessment = await controller.approval_policy.assess(
        controller, run, call, tool, args, call_ctx, appeal=appeal)
    if assessment.refusal is not None:
        controller.store.result(call['id'], 'not_started', 'none', assessment.refusal)
        return 'skip', None
    slot_limit = output_remaining // max(1, remaining_count)
    slot_limit = min(slot_limit, controller.tool_char_limits.get(tool.name, slot_limit))
    call_ctx = replace(call_ctx,
                       # Shared preview-body allowance; status/recovery metadata excluded.
                       approved_preview=assessment.approved_preview,
                       output_limit=slot_limit)
    return 'ready', PreparedCall(call=call, tool=tool, args=args, context=call_ctx, output_limit=slot_limit)


async def finalize_tool_result(controller, run, call, tool, result, slot_limit,
                               output_remaining, *, run_hooks=True):
    """Reconcile observed files, apply output boundary, persist durable result, and run after-hook."""
    from nova.core.file_observations import (
        attach_invalidated_observations,
        reconcile_observed_files,
    )

    observed = getattr(controller, '_observed_file_hashes', None)
    if isinstance(observed, dict) and observed:
        ws_path = None
        try:
            ws_path = Path(controller.store.workspace(controller.session))
        except Exception:
            ws_path = None
        invalidated = reconcile_observed_files(observed, ws_path)
        result = attach_invalidated_observations(result, invalidated)
    if isinstance(observed, dict) and observed != getattr(controller, '_persisted_observed_hashes', None):
        save_obs = getattr(controller.store, 'save_observed_file_hashes', None)
        if callable(save_obs):
            try:
                save_obs(controller.session, observed)
                controller._persisted_observed_hashes = dict(observed)
            except Exception:
                pass

    # Encoding failure says nothing about whether the operation took effect.
    try:
        result = bound_result(result, slot_limit, controller.store,
                              controller.session, call['id'])
    except Exception as exc:
        result = replace(result, content={
            'reason': 'tool_output_unavailable',
            'error': f'{type(exc).__name__}: {exc}'[:1000],
            'execution_success': result.success, 'effect': result.effect,
            'message': 'Output could not be recorded. Execution status is preserved; '
                       'inspect the resulting state before repeating the operation.',
        }, output_chars=None)
    # Forward-only reuse; no replay, reordering, or delayed durable results.
    if result.output_chars is not None:
        output_remaining += max(0, slot_limit - result.output_chars)
    controller.store.result(call['id'], 'succeeded' if result.success else 'failed',
                            result.effect, result.content, receipt=result.receipt)
    if run_hooks:
        await controller._hook('tool.after_execute', run, call['id'],
                               {'call_id': call['id'], 'tool': tool.name,
                                'success': result.success, 'effect': result.effect})
    return result, output_remaining


def _cancellation_reason(controller):
    timed_out = (controller._execution_timeout is not None and
                 controller._execution_timeout.expired())
    return ('execution_timeout' if timed_out else
            'stopped' if controller._stop.is_set() else 'task_cancelled')


def _error_diagnostic(exc):
    return {
        'reason': 'tool_timeout' if isinstance(exc, TimeoutError) else 'tool_failed',
        'error_type': type(exc).__name__,
        'error': str(exc)[:2000] or type(exc).__name__,
    }


def _is_concurrent_readonly(controller, candidate):
    if candidate['tool_name'] == 'ask_user':
        return False
    tool = controller.tools.get(candidate['tool_name'])
    return (tool is not None and not tool.may_have_effect and not tool.requires_approval
            and getattr(tool, 'concurrent_safe', False))


async def _run_readonly_segment(controller, run, batch, start_idx, end_idx,
                                reply, request, context, output_remaining):
    """Prepare and concurrently run a contiguous slice of read-only approval-free calls.

    Returns ``(status, output_remaining)`` where *status* is ``'ok'``, ``'break'``, or ``'stop_run'``.
    """
    ready: list[PreparedCall] = []
    stopped_early = False
    for idx in range(start_idx, end_idx):
        call = batch[idx]
        yield_reason = controller._batch_yield_reason(run)
        if yield_reason is not None:
            controller.store.skip_planned(run, yield_reason)
            stopped_early = True
            break
        status, prepared = await prepare_tool_call(
            controller, run, call, reply, request, context,
            output_remaining, len(batch) - idx)
        if status == 'pause':
            return 'stop_run', output_remaining
        if status == 'stopped':
            stopped_early = True
            break
        if status == 'skip':
            continue
        output_remaining -= prepared.output_limit
        ready.append(prepared)

    if stopped_early:
        return 'break', output_remaining

    if ready:
        # Final dispatch authority check after all async preparation and before any dispatch intent.
        yield_reason = controller._batch_yield_reason(run)
        if yield_reason is not None:
            controller.store.skip_planned(run, yield_reason)
            return 'break', output_remaining
        for item in ready:
            controller.store.dispatch(item.call['id'], may_have_effect=False)
            controller.request_files.before_tool(controller.session, run, item.tool.name, item.args)
        sem = asyncio.Semaphore(MAX_CONCURRENT_READONLY_TOOLS)

        async def _run_one(item: PreparedCall):
            completed: list[asyncio.Task] = []
            async with sem:
                try:
                    value = await controller._execute(
                        item.tool, item.args, item.context, completed_out=completed)
                except asyncio.CancelledError:
                    if not completed:
                        raise
                    value = completed[0].result()
                res = value if isinstance(value, ToolResult) else ToolResult(value, effect='none')
                if res.effect != 'none':
                    raise ValueError('Read-only tool reported an external effect')
                return res

        tasks = [asyncio.create_task(_run_one(item)) for item in ready]
        outer_cancelled = False
        try:
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            outer_cancelled = True
            for task in tasks:
                if not task.done():
                    task.cancel()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)

        cancelled_in_batch = outer_cancelled or any(
            isinstance(o, asyncio.CancelledError) for o in outcomes)
        if cancelled_in_batch:
            reason = _cancellation_reason(controller)
            # Preserve already-completed read-only results instead of overwriting them.
            for item, outcome in zip(ready, outcomes):
                if isinstance(outcome, asyncio.CancelledError):
                    controller.store.result(item.call['id'], 'cancelled', 'none',
                                            {'reason': 'cancelled_in_flight', 'cause': reason})
                elif isinstance(outcome, BaseException):
                    controller.store.result(item.call['id'], 'failed', 'none', _error_diagnostic(outcome))
                else:
                    _, output_remaining = await finalize_tool_result(
                        controller, run, item.call, item.tool, outcome, item.output_limit,
                        output_remaining, run_hooks=False)
            controller._settle_terminal(run, 'cancelled', reason)
            if not controller._stop.is_set():
                raise asyncio.CancelledError()
            return 'stop_run', output_remaining

        for item, outcome in zip(ready, outcomes):
            if isinstance(outcome, BaseException):
                controller.store.result(item.call['id'], 'failed', 'none', _error_diagnostic(outcome))
                continue
            _, output_remaining = await finalize_tool_result(
                controller, run, item.call, item.tool, outcome, item.output_limit, output_remaining)

    return ('break' if stopped_early else 'ok'), output_remaining


async def run_tool_batch(controller, run, reply, request, context):
    """Execute one committed batch; return True when the Run must stop.

    Keep approval, dispatch intent, execution and durable result in order.
    Never advance after an uncertain effect or a storage failure.
    """
    # Inspect the entire committed batch before dispatching even its first call.
    # Answers must reach the model before it plans any dependent action.
    if len(reply.calls) > 1 and any(call.name == 'ask_user' for call in reply.calls):
        for call in controller.store.calls(run):
            if call['state'] == 'planned':
                controller.store.result(call['id'], 'not_started', 'none', {
                    'reason': 'question_requires_own_batch',
                    'error': 'No tools in this batch were executed. Call ask_user alone, then replan after its answer.'})
        return False

    batch = [c for c in controller.store.calls(run) if c['state'] == 'planned']
    output_remaining = controller.tool_batch_chars

    call_index = 0
    while call_index < len(batch):
        yield_reason = controller._batch_yield_reason(run)
        if yield_reason is not None:
            controller.store.skip_planned(run, yield_reason)
            break

        # Detect contiguous run of >=2 pure read-only, approval-free tool calls for bounded concurrency.
        run_end = call_index
        while run_end < len(batch) and _is_concurrent_readonly(controller, batch[run_end]):
            run_end += 1

        if run_end - call_index >= 2:
            seg_status, output_remaining = await _run_readonly_segment(
                controller, run, batch, call_index, run_end,
                reply, request, context, output_remaining)
            if seg_status == 'stop_run':
                return True
            if seg_status == 'break':
                break
            call_index = run_end
            continue

        call = batch[call_index]
        remaining_count = len(batch) - call_index
        call_index += 1
        if call['tool_name'] == 'ask_user':
            ask_status = await _handle_ask_user_call(controller, run, call, reply, request)
            if ask_status == 'stopped':
                break
            continue
        status, prepared = await prepare_tool_call(
            controller, run, call, reply, request, context, output_remaining, remaining_count)
        if status == 'pause':
            return True
        if status == 'stopped':
            break
        if status == 'skip':
            continue
        # Final dispatch authority check after all async preparation (hooks, approval, host resume)
        # and with zero await points before persisting dispatch_intent.
        yield_reason = controller._batch_yield_reason(run)
        if yield_reason is not None:
            controller.store.skip_planned(run, yield_reason)
            break
        call, tool, args, call_ctx, output_limit = (
            prepared.call, prepared.tool, prepared.args, prepared.context, prepared.output_limit)
        output_remaining -= output_limit
        controller.store.dispatch(call['id'], may_have_effect=tool.may_have_effect)
        completed: list[asyncio.Task] = []
        try:
            controller.request_files.before_tool(controller.session, run, tool.name, args)
            value = await controller._execute(tool, args, call_ctx, completed_out=completed)
            result = value if isinstance(value, ToolResult) else ToolResult(
                value, effect='confirmed' if tool.may_have_effect else 'none')
            if not tool.may_have_effect and result.effect != 'none':
                raise ValueError('Read-only tool reported an external effect')
        except asyncio.CancelledError:
            reason = _cancellation_reason(controller)
            if completed:
                try:
                    value = completed[0].result()
                    result = value if isinstance(value, ToolResult) else ToolResult(
                        value, effect='confirmed' if tool.may_have_effect else 'none')
                    if not tool.may_have_effect and result.effect != 'none':
                        raise ValueError('Read-only tool reported an external effect')
                except Exception as exc:
                    effect = 'unknown' if tool.may_have_effect else 'none'
                    controller.store.result(call['id'], 'failed', effect, _error_diagnostic(exc))
                    controller._settle_terminal(
                        run, 'needs_review' if tool.may_have_effect else 'cancelled', reason)
                else:
                    result, output_remaining = await finalize_tool_result(
                        controller, run, call, tool, result, output_limit, output_remaining,
                        run_hooks=False)
                    controller._settle_terminal(
                        run, 'needs_review' if result.effect == 'unknown' else 'cancelled', reason)
            else:
                effect = 'unknown' if tool.may_have_effect else 'none'
                controller.store.result(call['id'], 'unknown' if tool.may_have_effect else 'cancelled',
                                        effect, {'reason': 'cancelled_in_flight', 'cause': reason})
                controller._settle_terminal(run, 'needs_review' if tool.may_have_effect else 'cancelled',
                                            reason)
            if not controller._stop.is_set():
                raise
            return True
        except Exception as exc:
            effect = 'unknown' if tool.may_have_effect else 'none'
            controller.store.result(call['id'], 'failed', effect, _error_diagnostic(exc))
            if not tool.may_have_effect:
                continue
            controller._settle_terminal(run, 'needs_review', 'tool_failed')
            return True
        result, output_remaining = await finalize_tool_result(
            controller, run, call, tool, result, output_limit, output_remaining)
        if result.effect == 'unknown':
            recoverable_timeout = (
                tool.name == 'code_run'
                and approval_kind(tool) == 'code_execution'
                and isinstance(result.content, dict)
                and result.content.get('reason') == 'timeout'
                and result.content.get('process_tree_terminated') is True
            )
            if not recoverable_timeout:
                controller._settle_terminal(run, 'needs_review', 'uncertain_effect')
                return True
    return False
