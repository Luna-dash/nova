"""Single-event-loop owner. Synchronous transitions never yield during dispatch."""
import asyncio
from contextlib import contextmanager
import copy
from dataclasses import dataclass
import inspect
import json
from pathlib import Path

from nova.context.contracts import count_prepared as _count_prepared  # noqa: F401
from nova.core.limits import UNSET, resolve_limits
from nova.core.step_runner import (
    RunStepState,
    generate_with_recovery,
    materialize_and_start_step,
    maybe_emit_checkpoint,
    observe_reply_usage,
    prepare_step_request,
    settle_final_reply,
    validate_reply,
)
from nova.core.tool_batch import (
    ask_user as _ask_user,
    execute_tool as _execute_tool,
    finalize_tool_result as _finalize_tool_result_impl,
    prepare_tool_call as _prepare_tool_call_impl,
    run_tool_batch as _run_tool_batch,
)
from nova.core.types import BudgetExceeded, ContextBudgetExceeded, ToolContext, ToolProgress
from nova.prompt import EMPTY_PREFIX, RequestFrame


@dataclass(frozen=True)
class _ReceiptCheckpoint:
    paused: bool
    handoff: bool
    question: object
    changed: bool
    media: object


class _AdmissionBinding:
    """Controller-owned lease for trusted host admission capabilities."""

    def __init__(self, controller, previous):
        self._controller = controller
        self._previous = previous

    def close(self):
        controller = self._controller
        if controller is None:
            return
        if controller._admission_binding is not self:
            raise RuntimeError('Admission binding is no longer owned by this host')
        controller.claim_next, controller.model_slots = self._previous
        controller._admission_binding = None
        self._controller = None


class Controller:
    def __init__(self, store, session, model, tools, *, max_steps=UNSET, timeout=UNSET, question_timeout=UNSET, context_manager=None, on_progress=None, approval_mode='deny', media=None, model_retries=UNSET, model_retry_timeout=UNSET, memory_dir=None, protected_paths=(), file_scope='workspace', trusted_paths=(), tool_batch_chars=UNSET, file_read_chars=UNSET, code_run_chars=UNSET, approval_policy=None, allow_questions=True, on_question=None, plugins=(), prompt_environment=None, checkpoint_steps=UNSET, checkpoint_interval=UNSET, on_checkpoint=None, on_approval=None, limits=None, readonly_paths=()):
        self.store, self.session, self.model, self.tools = store, session, model, tools
        self.allow_questions = allow_questions
        self.on_question = on_question
        self.on_approval = on_approval
        if prompt_environment is not None and not callable(prompt_environment):
            raise ValueError('Invalid host prompt environment')
        self.prompt_environment = prompt_environment
        self._hook_runner = None
        self.limits = resolve_limits(limits,
            max_steps=max_steps,
            timeout=timeout,
            question_timeout=question_timeout,
            model_retries=model_retries,
            model_retry_timeout=model_retry_timeout,
            tool_batch_chars=tool_batch_chars,
            file_read_chars=file_read_chars,
            code_run_chars=code_run_chars,
            checkpoint_steps=checkpoint_steps,
            checkpoint_interval=checkpoint_interval)
        max_steps = self.limits.max_steps
        timeout = self.limits.timeout
        question_timeout = self.limits.question_timeout
        model_retries = self.limits.model_retries
        model_retry_timeout = self.limits.model_retry_timeout
        tool_batch_chars = self.limits.tool_batch_chars
        file_read_chars = self.limits.file_read_chars
        code_run_chars = self.limits.code_run_chars
        checkpoint_steps = self.limits.checkpoint_steps
        checkpoint_interval = self.limits.checkpoint_interval
        if on_checkpoint is not None and not callable(on_checkpoint):
            raise ValueError('Invalid checkpoint configuration')
        self.tool_batch_chars = tool_batch_chars
        self._host_tool_char_limits = {'file_read': file_read_chars, 'code_run': code_run_chars}
        self.model_retries, self.model_retry_timeout = model_retries, model_retry_timeout
        self.question_timeout = question_timeout
        self._execution_timeout = None
        self.context_manager = context_manager
        self.media = media
        self.memory_dir = memory_dir
        self.protected_paths = tuple(protected_paths)
        self.on_progress = on_progress
        self.live = None
        self.live_revision = 0
        self._active_tool_views: list[dict] = []
        self._frame = None
        self.max_steps, self.timeout = max_steps, timeout
        self.checkpoint_steps, self.checkpoint_interval = checkpoint_steps, checkpoint_interval
        self.on_checkpoint = on_checkpoint
        self.active = None
        self.last_run = None
        self.last_claim = None
        self.paused = False
        self.halted = False
        self._draining = False
        # Trusted host extensions only; defaults retain foreground serial admission.
        self.claim_next = None
        self.model_slots = None
        self._admission_binding = None
        self._handoff = False
        self._stop = asyncio.Event()
        self._changed = asyncio.Event()
        self.question = None
        if approval_policy is not None:
            approval_mode = getattr(approval_policy, 'mode', approval_mode)
        if approval_mode not in ('ask', 'auto', 'deny', 'trusted'):
            raise ValueError('Invalid approval mode')
        if file_scope not in ('workspace', 'trusted_paths', 'full'):
            raise ValueError('Invalid file scope')
        self.approval_mode = approval_mode
        self.file_scope = file_scope
        self.trusted_paths = tuple(str(p) for p in (trusted_paths or ()) if str(p).strip())
        self.readonly_paths = tuple(str(p) for p in (readonly_paths or ()) if str(p).strip())
        from nova.core.approval_policy import ApprovalPolicy
        self.approval_policy = ApprovalPolicy(approval_mode) if approval_policy is None else approval_policy
        self.approval = None
        self._session_approval_grants: set[str] = set()
        self._observed_file_hashes: dict[str, str] = self._restore_observed_file_hashes()
        self._persisted_observed_hashes: dict[str, str] = dict(self._observed_file_hashes)
        from nova.context.session_state import SessionStateContributor
        from nova.core.plugins import PluginAssembly, PluginSpec
        state_plugin = PluginSpec(
            'host.session_state',
            context=(SessionStateContributor(store, session, access_paths_provider=self.effective_access_paths),),
        )
        self.plugins = PluginAssembly(tools, (state_plugin, *plugins)).install(self)
        declared_limits = {
            t.name: t.output_limit
            for t in self.tools.declared()
            if t.output_limit is not None
        }
        self.tool_char_limits = {**declared_limits, **self._host_tool_char_limits}

    def effective_access_paths(self):
        from nova.tools.workspace import resolve_effective_access_paths
        return resolve_effective_access_paths(
            self.store.access_paths(self.session),
            file_scope=self.file_scope,
            trusted_paths=self.trusted_paths,
            protected_paths=self.protected_paths,
            readonly_paths=self.readonly_paths,
        )

    def _restore_observed_file_hashes(self) -> dict[str, str]:
        obs_fn = getattr(self.store, 'observed_file_hashes', None)
        if not callable(obs_fn):
            return {}
        try:
            loaded = dict(obs_fn(self.session))
        except Exception:
            return {}
        if not loaded:
            return {}
        from nova.core.file_observations import reconcile_observed_files
        ws_path = None
        try:
            ws_path = Path(self.store.workspace(self.session))
        except Exception:
            ws_path = None
        if reconcile_observed_files(loaded, ws_path):
            save_fn = getattr(self.store, 'save_observed_file_hashes', None)
            if callable(save_fn):
                try:
                    save_fn(self.session, loaded)
                except Exception:
                    pass
        return loaded

    @property
    def stop_requested(self):
        """Trusted host view; callers cannot clear the stop signal."""
        return self._stop.is_set()

    async def wait_stopped(self):
        await self._stop.wait()

    def notify_changed(self):
        self._changed.set()

    def bind_admission(self, *, model_slots, claim_next=None):
        """Install one host's admission capabilities until its lease is closed."""
        if (self._admission_binding is not None or self.model_slots is not None
                or self.claim_next is not None):
            raise ValueError('Controller already belongs to a managed host')
        binding = _AdmissionBinding(self, (self.claim_next, self.model_slots))
        self.claim_next, self.model_slots = claim_next, model_slots
        self._admission_binding = binding
        return binding

    def receipt_checkpoint(self):
        """Capture only synchronous state mutated by receipted host operations."""
        return _ReceiptCheckpoint(self.paused, self._handoff, copy.deepcopy(self.question),
                                  self._changed.is_set(), self.media)

    def restore_receipt_checkpoint(self, checkpoint):
        """Restore state after a host receipt transaction fails (without yielding)."""
        self.paused, self._handoff = checkpoint.paused, checkpoint.handoff
        self.question, self.media = copy.deepcopy(checkpoint.question), checkpoint.media
        (self._changed.set if checkpoint.changed else self._changed.clear)()

    def acknowledge_changes(self):
        self._changed.clear()

    async def wait_changed(self):
        await self._changed.wait()

    def decide_approval(self, call_id, allow, *, remember_session=False):
        pending = self.approval
        if (pending is None or pending['id'] != call_id or pending['decision'] is not None
                or self._stop.is_set() or self.halted or self.store.pending(self.active, 'steer')):
            raise ValueError('Approval is no longer accepting decisions')
        if type(allow) is not bool or type(remember_session) is not bool:
            raise ValueError('Decision must be boolean')
        grant_key = pending.get('session_grant_key')
        if remember_session and (not allow or not grant_key):
            raise ValueError('Session-scoped approval is not permitted for this action')
        # Durable receipt before waking dispatch; on failure no authority is granted.
        payload = {'id': call_id, 'allow': allow}
        if remember_session:
            payload['scope'] = 'session'
            payload['session_grant_key'] = grant_key
        self.store.approval_event(self.active, 'approval_decided', payload)
        if allow and remember_session:
            self._session_approval_grants.add(grant_key)
        elif not allow:
            # Explicit human denial revokes all session-scoped temporary grants immediately.
            self._session_approval_grants.clear()
        pending['decision'] = allow
        self._changed.set()

    def answer(self, question_id, text=None, *, option_id=None, input_id=None, origin='user'):
        if origin not in ('user', 'delegator'):
            raise ValueError('Invalid answer origin')
        if self.question is None or self.question['id'] != question_id or self.question.get('answered'):
            raise ValueError('Question is no longer accepting answers')
        if self._stop.is_set() or self.halted or self.store.pending(self.active, 'steer'):
            raise ValueError('Controller is stopping, halted, or changing direction')
        payload = {'question_id': question_id}
        if origin == 'delegator':
            payload['origin'] = origin
        if option_id is not None:
            if text is not None or not isinstance(option_id, str):
                raise ValueError('Choose one option or provide text, not both')
            option = next((o for o in self.question['options'] if o['id'] == option_id), None)
            if option is None:
                raise ValueError('Unknown option for this question')
            text = option['label']
            payload['selected_option_id'] = option_id
        if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
            raise ValueError('Invalid answer')
        payload['text'] = text
        question = self.question

        def committed():
            question['answered'] = True
            self._changed.set()

        with self.store.transaction():
            receipt = self.store.accept(self.session, self.active, 'answer', payload, input_id)
            self.store.after_commit(committed)
        return receipt

    def request_prefix(self, run, frame=None, *, hook_items=None):
        """Read-only assembly shared by dispatch and context previews."""
        frame = frame or self.request_frame()
        if hook_items is None:
            hook_items = self.store.pending_hook_items(run) if run else []
        tail_messages = json.loads(frame.prefix.suffix_json)
        hook_items = self.store.new_hook_items(run, hook_items) if run else []
        tail_messages.extend({'role': 'user', 'content': {'hook_context': [
            {'policy': i['policy'], 'key': i['item_key'], 'content': i['content']}]},
            'interrupted': False} for i in hook_items)
        from nova.prompt import PromptPrefix
        request_prefix = PromptPrefix(
            frame.prefix.messages_json,
            frame.prefix.persona_json, json.dumps(tail_messages, ensure_ascii=False))
        return request_prefix

    def send(self, text, *, attachments=(), queue=False, steer=False, input_id=None):
        if self.halted:
            raise RuntimeError('Storage/execution gate closed; restart and inspect')
        if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
            raise ValueError('Input must be nonempty and at most 100000 characters')
        if isinstance(attachments, (str, bytes)):
            raise ValueError('Attachments must be artifact IDs')
        try:
            attachments = tuple(attachments)
        except TypeError as exc:
            raise ValueError('Attachments must be artifact IDs') from exc
        if (any(not isinstance(ident, str) for ident in attachments)
                or len(set(attachments)) != len(attachments)):
            raise ValueError('Attachments must be unique artifact IDs')
        if attachments and self.media is None:
            raise ValueError('Attachments are not configured')
        for ident in attachments:
            if self.store.attachment(self.session, ident) is None:
                raise ValueError('Unknown attachment in this session')
        if self.question is not None and not self._stop.is_set() and not queue and not steer:
            if attachments:
                raise ValueError('Answers cannot carry attachments; queue a new task')
            return self.answer(self.question['id'], text, input_id=input_id)
        accepting = (self.active is not None and self.store.run(self.active)['status']
                     in ('running', 'waiting_user', 'waiting_approval') and not self._stop.is_set())
        if steer and not accepting:
            raise ValueError('No active task to steer')
        if queue or not accepting:
            receipt = self.store.enqueue(self.session, text, input_id, attachments=attachments,
                                         release=not queue)
            if not queue and self.store.input(self.session, receipt.input_id)['state'] == 'queued':
                if self._draining:
                    self._handoff = True
                self.paused = False
        else:
            payload = {'text': text}
            if attachments:
                payload['attachments'] = list(attachments)
            receipt = self.store.accept(self.session, self.active, 'steer' if steer else 'message', payload, input_id)
        self._changed.set()
        return receipt

    def _run_open(self, run):
        return self.store.run(run)['status'] in ('running', 'waiting_user', 'waiting_approval', 'stopping')

    def stop(self):
        self._handoff = False  # Only a later explicit send may resume draining.
        self.paused = True
        self._stop.set()
        self._changed.set()
        try:
            # active remains set during async cleanup even after run_ended.
            if self.active and self._run_open(self.active):
                return self.store.accept(self.session, self.active, 'stop', {})
            self.store.hold_queue(self.session)
        finally:
            self.plugins.stop()

    def continue_queue(self):
        if self.active or self.halted:
            raise ValueError('Cannot continue while active or halted')
        receipt = self.store.enqueue_continuation(self.session)
        self.paused = False
        self._stop.clear()
        return receipt

    def resolve_review(self, run, note):
        self.store.resolve_review(self.session, run, note)

    def _live(self, value):
        self.live = value
        self.live_revision += 1

    def _enter_tool_live(self, run_id, call_id, tool_name):
        view = dict(run_id=run_id, call_id=call_id, phase='tool', tool=tool_name, text='')
        self._active_tool_views.append(view)
        if len(self._active_tool_views) == 1:
            self._live(view)
        else:
            self._active_tool_views[0]['active_tools'] = len(self._active_tool_views)
            self.live_revision += 1
        return view

    def _update_tool_live(self, view, text):
        view['text'] = text
        if self.live is view:
            self.live_revision += 1

    def _leave_tool_live(self, view):
        try:
            self._active_tool_views.remove(view)
        except ValueError:
            pass
        if self._active_tool_views:
            next_view = self._active_tool_views[0]
            if len(self._active_tool_views) == 1:
                next_view.pop('active_tools', None)
            else:
                next_view['active_tools'] = len(self._active_tool_views)
            if self.live is not next_view:
                self._live(next_view)
            else:
                self.live_revision += 1
        elif self.live is view:
            self._live(None)

    def _stop_pending(self, run):
        return self._stop.is_set() or bool(run and self.store.pending(run, 'stop'))

    def _hard_interrupt_pending(self, run):
        """Stop or steer interrupts in-flight generation, hooks, and question waits."""
        return self._stop_pending(run) or bool(run and self.store.pending(run, 'steer'))

    def _batch_yield_reason(self, run):
        """Return skip reason ('stopped' or 'superseded') when tool batching/dispatch must yield."""
        if self._stop_pending(run):
            return 'stopped'
        if run and (self.store.pending(run, 'steer') or self.store.pending(run, 'message')):
            return 'superseded'
        return None

    def _finish_user_stop(self, run):
        self.store.apply_inputs(run, 'stop')
        self._abort(run, 'cancelled', 'user_stop')

    def _settle_terminal(self, run, status, reason):
        """Commit terminal run status while settling any accepted stop input and planned calls."""
        if self._stop_pending(run):
            self.store.apply_inputs(run, 'stop')
        self.store.skip_planned(run, reason)
        self.store.finish(run, status, reason)
        self.paused = True

    async def _await_close_callback(self, callback, *, cancelled=False):
        """Invoke an approval/question close callback; stop cancels pending host resume wait."""
        if not callback:
            return
        result = callback(None)
        if not inspect.isawaitable(result):
            return
        if cancelled or self._stop.is_set():
            if inspect.iscoroutine(result):
                result.close()
            return
        task = asyncio.ensure_future(result)
        stopped = asyncio.create_task(self._stop.wait())
        try:
            done, _ = await asyncio.wait((task, stopped), return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                task.result()
                return
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            stopped.cancel()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, stopped, return_exceptions=True)

    @contextmanager
    def _pause_execution_budget(self):
        """Pause only the active run execution deadline while waiting on human input."""
        budget = self._execution_timeout
        when = budget.when() if budget is not None else None
        remaining = max(0, when - asyncio.get_running_loop().time()) if when is not None else None
        if budget is not None and remaining is not None:
            budget.reschedule(None)
        try:
            yield
        finally:
            if budget is not None and remaining is not None and not budget.expired():
                budget.reschedule(asyncio.get_running_loop().time() + remaining)

    async def _generate(self, request):
        from nova.model.retry import recover_request
        from nova.core.types import ToolProgress

        def emit(kind, payload):
            self.store.model_retry_event(self.active, kind, payload)
            if kind in ('scheduled', 'fallback'):
                self._live(dict(run_id=self.active, request_id=request.id, phase='retry',
                                text='', truncated=False, retry=payload.get('retry', 0),
                                delay=payload.get('delay', 0),
                                from_profile=payload.get('from_profile'),
                                to_profile=payload.get('to_profile'),
                                category=payload.get('category')))
            if self.on_progress:
                if kind == 'scheduled':
                    text = (f"Model request {payload['category']}; retry "
                            f"{payload['retry']}/{self.model_retries} in {payload['delay']:.1f}s")
                elif kind == 'fallback' and payload.get('from_profile') and payload.get('to_profile'):
                    reason = payload.get('category') or 'error'
                    text = f"Model fallback ({reason}): {payload['from_profile']} -> {payload['to_profile']}"
                else:
                    text = f"Model retry {kind}"
                try:
                    self.on_progress(ToolProgress(self.active, request.id, 'model', text))
                except Exception:
                    pass  # Display failure must not alter execution.

        from nova.model.stream_progress import observe_text, observe_thinking

        async def generate(attempt):
            view = dict(run_id=self.active, request_id=request.id, phase='model',
                        text='', thinking='', truncated=False)
            self._live(view)

            def preview(text):
                if self.live is not view or self._stop.is_set():
                    return
                room = max(0, 32000 - len(view['text']))
                if room or not view['truncated']:
                    view['text'] += text[:room]
                    view['truncated'] |= len(text) > room
                    self.live_revision += 1

            def preview_thinking(text):
                if self.live is not view or self._stop.is_set():
                    return
                room = max(0, 12000 - len(view['thinking']))
                if room:
                    view['thinking'] += text[:room]
                    self.live_revision += 1

            # A waiting parent, approval, tool batch or retry backoff owns no slot.
            with observe_text(preview), observe_thinking(preview_thinking):
                if self.model_slots is None:
                    return await self.model.generate(attempt)
                async with self.model_slots:
                    return await self.model.generate(attempt)

        try:
            return await self._interruptible(recover_request(
                self.model, request, retries=self.model_retries,
                timeout=self.model_retry_timeout, emit=emit, generate=generate))
        finally:
            self._live(None)

    def execution_status(self, run=None):
        """Frontend snapshot independent of assistant text or summary availability."""
        run = run or self.active or self.last_run
        if run is None:
            runs = self.store.runs(self.session)
            run = runs[-1]['id'] if runs else None
        if run is None:
            return None
        snapshot = self.store.execution_status(run)
        if run == self.active and snapshot['status'] not in ('completed', 'cancelled', 'failed'):
            if self._stop.is_set():
                snapshot['phase'] = 'stopping'
            elif self.approval and self.approval['decision'] is None:
                snapshot['phase'] = 'approval'
            elif self.context_manager and self.context_manager.task:
                snapshot['phase'] = 'compacting'
                snapshot['context_revision'] = self.context_manager.retries_used
                snapshot['context_revision_limit'] = 2
        return snapshot

    async def _interruptible(self, operation):
        task = asyncio.create_task(operation)
        try:
            while True:
                self._changed.clear()
                if self._hard_interrupt_pending(self.active):
                    return None
                wake = asyncio.create_task(self._changed.wait())
                try:
                    done, _ = await asyncio.wait((task, wake), return_when=asyncio.FIRST_COMPLETED)
                    if self._hard_interrupt_pending(self.active):
                        return None
                    if task in done:
                        return task.result()
                finally:
                    wake.cancel()
                    await asyncio.gather(wake, return_exceptions=True)
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _execute(self, tool, args, context, *, completed_out=None):
        return await _execute_tool(self, tool, args, context, completed_out=completed_out)

    async def drain(self, input_id=None, *, single_run=False):
        """In single-run mode, return True only after a successful claim and run cleanup."""
        if self._draining:
            raise RuntimeError('Only one drain may run')
        self._draining = True
        try:
            while not self.paused and not self.halted:
                claim = self.claim_next or self.store.claim_next
                self.last_claim = (claim(self.session) if input_id is None
                                   else claim(self.session, input_id))
                run = self.last_claim.run_id
                if run is None:
                    break
                self.active = self.last_run = run
                self._stop.clear()
                try:
                    start_async = getattr(self.request_files, 'start_async', None)
                    if callable(start_async):
                        await start_async(self.session, run)
                    else:
                        self.request_files.start(self.session, run)
                    async with asyncio.timeout(self.timeout or None) as budget:
                        self._execution_timeout = budget if self.timeout else None
                        await self._run(run)
                except asyncio.CancelledError:
                    self._abort(run, 'cancelled', 'controller_cancelled')
                    raise
                except Exception as exc:
                    self.paused = True
                    try:
                        reason = f'{type(exc).__name__}: {exc}'
                        if hasattr(exc, 'category'):
                            failure = {'category': exc.category, 'retryable': exc.retryable,
                                       'message': str(exc), 'usage': None}
                            if getattr(exc, 'diagnostics', None) is not None:
                                failure.update(exc.diagnostics)
                                # An intent is durable evidence of possible execution, not
                                # proof of a completed side effect. Include earlier steps.
                                failure['run_tool_dispatch_intents'] = sum(
                                    call['intent_seq'] is not None for call in self.store.calls(run))
                            reason = json.dumps(failure)
                        context_diagnostic = (self.context_manager.last
                                              if isinstance(exc, ContextBudgetExceeded)
                                              and self.context_manager is not None else None)
                        self._abort(run, 'interrupted' if isinstance(exc, ContextBudgetExceeded) else 'failed',
                                    reason, context_interrupted=isinstance(exc, ContextBudgetExceeded),
                                    context_diagnostic=context_diagnostic)
                    except Exception:
                        self.halted = True
                        raise
                finally:
                    try:
                        await self.plugins.finish_run()
                    finally:
                        try:
                            if self._hook_runner is not None:
                                # Observers do not reopen the execution/control gate.
                                from nova.core.hooks import HookRunner
                                observer = HookRunner(self.store, self.session, self.hooks, asyncio.Event())
                                observer.handlers = self._hook_runner.handlers
                                await observer.dispatch('run.finished', run, 'finished',
                                                        {'status': self.store.run(run)['status']})
                        finally:
                            try:
                                finish_async = getattr(self.request_files, 'finish_async', None)
                                if callable(finish_async):
                                    await finish_async(self.session, run)
                                else:
                                    self.request_files.finish(self.session, run)
                            finally:
                                self._hook_runner = None
                                self._execution_timeout = None
                                self.active = None
                                self._frame = None
                                if self._handoff and not self.halted:
                                    self.paused = False
                                self._handoff = False
                                if self.context_manager:
                                    completed = self.store.run(run)['status'] == 'completed'
                                    if completed and hasattr(self.context_manager, 'finish_run'):
                                        await self.context_manager.finish_run()
                                    else:
                                        await self.context_manager.invalidate()
                if single_run:
                    return True
                if input_id is not None:
                    break
        finally:
            self._draining = False

    def _abort(self, run, status, reason, *, context_interrupted=False, context_diagnostic=None):
        self.paused = True
        if not self._run_open(run):
            return  # Inner tool cancellation may already have settled the run for review.
        if self._stop_pending(run):
            self.store.apply_inputs(run, 'stop')
        self.store.skip_planned(run, reason)
        uncertain = False
        for call in self.store.calls(run):
            if call['state'] == 'dispatch_intent':
                effect = self.store.inflight_effect(call)
                uncertain |= effect == 'unknown'
                self.store.result(call['id'], 'unknown' if effect == 'unknown' else 'cancelled',
                                  effect, {'reason': reason})
        self.store.interrupt_steps(run)
        self.store.finish(run, 'needs_review' if uncertain else status, reason,
                          context_interrupted=context_interrupted,
                          context_diagnostic=context_diagnostic)

    def request_frame(self):
        """Active runs reuse their snapshot; idle diagnostics observe current inputs."""
        if self._frame is not None:
            return self._frame
        schemas = self._schemas()
        prefix = EMPTY_PREFIX
        if self.prompt_environment:
            # Resolve trusted guidance against the installed tools in schema order.
            guidance = tuple((tool.name, tool.guidance) for schema in schemas
                             if (tool := self.tools.get(schema['name'])) is not None)
            prefix = self.prompt_environment(schemas, guidance)
        prefix = self.plugins.prompt(prefix, schemas)
        return RequestFrame(prefix, json.dumps(schemas))

    def refresh_request_frame(self):
        """Rebuild the frozen request frame explicitly after host-controlled tool activation."""
        if self._frame is not None:
            self._frame = None
            self._frame = self.request_frame()

    def _ensure_tool_active(self, tool_name, run):
        if self.tool_visibility is not None:
            self.tool_visibility.ensure_tool_active(tool_name, run)

    def _schema_for_call(self, request_tools, tool_name, tool):
        schema = next((s['parameters'] for s in request_tools if s['name'] == tool_name), None)
        if schema is not None or tool is None:
            return schema
        augmented = self.approval_policy.augment_schemas(
            ({'name': tool.name, 'version': tool.version,
              'description': tool.description, 'parameters': copy.deepcopy(tool.schema)},),
            tools=self.tools)
        return augmented[0]['parameters']

    def _tool_versions(self):
        versions = {t['name']: t['version'] for t in self._schemas()}
        available = getattr(self.tools, 'available_tools', None)
        if callable(available):
            for tool in available():
                versions.setdefault(tool.name, tool.version)
        return versions

    def _schemas(self):
        schemas = self.tools.schemas()
        schemas = self.approval_policy.augment_schemas(schemas, tools=self.tools)
        if not self.allow_questions:
            return schemas
        return schemas + ({'name': 'ask_user', 'version': '2',
            'description': 'Ask the user one question with optional single-choice candidates; free text is always allowed. Use this tool whenever you need user-specific facts, format specs, or decisions to proceed (do not just ask in plain text and stop). Call alone and wait for the answer before further actions.',
            'parameters': {'type': 'object', 'properties': {
                'question': {'type': 'string', 'minLength': 1, 'maxLength': 10000,
                             'pattern': r'\S'},
                'candidates': {'type': 'array', 'maxItems': 12, 'uniqueItems': True,
                               'items': {'type': 'string', 'minLength': 1,
                                         'maxLength': 1000, 'pattern': r'\S'}}},
                           'required': ['question'], 'additionalProperties': False}},)

    async def _ask(self, run, call):
        await _ask_user(self, run, call)

    def _hook_activity(self, run, spec, active):
        self._live(dict(run_id=run, request_id=spec.id, phase='maintenance',
                        label=spec.activity, text='', truncated=False) if active else None)

    def _hook_progress(self, run, policy, text):
        if self.on_progress is not None:
            self.on_progress(ToolProgress(run, policy, policy, text))

    async def _hook(self, name, run, boundary, payload=None):
        from nova.core.hooks import Continue, DenyTool, Inject, Pause
        operation = self._hook_runner.dispatch(name, run, boundary, payload)
        if name in ('model.before_request', 'tool.before_execute', 'run.before_finish'):
            decisions = await self._interruptible(operation)
            if decisions is None:
                return None, False
        else:
            try:
                decisions = await operation
            except asyncio.CancelledError:
                if self._stop.is_set():
                    return None, False
                raise
        if self._hard_interrupt_pending(run):
            return None, False
        queued, blocked = False, None
        for spec, decision in decisions:
            if isinstance(decision, (Inject, Continue)):
                added = self.store.queue_hook_item(run, spec.id, spec.revision,
                                                   decision.key, decision.content)
                queued |= added
                if isinstance(decision, Continue) and not added:
                    blocked = Pause(f'{spec.id}: repeated continuation without new work')
            elif isinstance(decision, (Pause, DenyTool)):
                blocked = decision
                break
        return blocked, queued

    def _hook_pause(self, run, decision):
        self.store.skip_planned(run, 'hook_paused')
        outcome = self.store.finish(run, 'needs_review', decision.reason)
        self.paused = outcome != 'stop'

    async def _prepare_tool_call(self, run, call, reply, request, context,
                                 output_remaining, remaining_count):
        return await _prepare_tool_call_impl(
            self, run, call, reply, request, context, output_remaining, remaining_count)

    async def _finalize_tool_result(self, run, call, tool, result, slot_limit,
                                    output_remaining, *, run_hooks=True):
        return await _finalize_tool_result_impl(
            self, run, call, tool, result, slot_limit, output_remaining, run_hooks=run_hooks)

    async def _run_tools(self, run, reply, request, context):
        return await _run_tool_batch(self, run, reply, request, context)

    async def _run(self, run):
        from nova.core.hooks import HookRunner
        self._hook_runner = HookRunner(self.store, self.session, self.hooks, self._stop,
                                       progress_sink=self._hook_progress,
                                       activity_sink=self._hook_activity)
        self._frame = self.request_frame()
        await self._hook('run.started', run, 'start')
        info = self.store.session_info(self.session)
        context = ToolContext(Path(info['workspace']), self._stop, run_id=run,
                              files_dir=Path(info['files_dir']) if info.get('files_dir') else None,
                              runtime_dir=Path(info['runtime_dir']) if info.get('runtime_dir') else None,
                              memory_dir=self.memory_dir, protected_paths=self.protected_paths,
                              access_paths=self.effective_access_paths(),
                              file_scope=self.file_scope,
                              observed_file_hashes=self._observed_file_hashes)
        state = RunStepState(
            dsml_rejections=self.store.dsml_rejections(run),
            checkpoint_time=asyncio.get_running_loop().time(),
        )
        idle_turn_limit = max(32, (self.max_steps or 180) * 4)
        idle_turns = 0
        while True:
            if self._stop_pending(run):
                self._finish_user_stop(run)
                return
            if idle_turns > idle_turn_limit:
                raise BudgetExceeded('Control loop limit reached before starting a model step')
            if self.max_steps and state.steps_used >= self.max_steps:
                raise BudgetExceeded('Model step limit reached')
            if await maybe_emit_checkpoint(self, run, state):
                return
            if self.context_manager and self.store.pending(run, 'steer'):
                await self.context_manager.invalidate()
            self.store.deliver_mailbox(run)
            applied = self.store.apply_inputs(run, ('message', 'steer'))
            state.loop_turn += 1
            if applied:
                await self._hook('input.applied', run, f'input:{state.loop_turn}',
                                 {'input_ids': [i['id'] for i in applied]})
            blocked, _ = await self._hook('model.before_request', run, f'request:{state.loop_turn}')
            if self._hard_interrupt_pending(run):
                idle_turns += 1
                continue
            if blocked:
                self._hook_pause(run, blocked)
                return
            prepared = await prepare_step_request(
                self, run, self._frame, output_limit_notice=state.output_limit_notice)
            if prepared is None:
                idle_turns += 1
                continue
            state.steps_used += 1
            idle_turns = 0
            step, request = await materialize_and_start_step(self, run, prepared)
            outcome, reply = await generate_with_recovery(
                self, run, step, request, prepared, self._frame.tools, state)
            if outcome == 'continue':
                continue
            if outcome == 'abort':
                return
            self.store.commit_reply(step, reply, self._tool_versions())
            observe_reply_usage(self, reply, request, prepared)
            self.store.hook_request_items(run, request.id, prepared.hook_items, consumed=True)
            if not reply.calls:
                if await settle_final_reply(self, run, step, reply) == 'done':
                    return
                continue
            if await self._run_tools(run, reply, request, context):
                return

    _validate_reply = staticmethod(validate_reply)
