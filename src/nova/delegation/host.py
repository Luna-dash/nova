"""Explicit host-only worker scheduling; never a tool or an auto-resume policy.

All methods run on the Store owner's loop. Waiting owns neither a worker slot nor
a model request slot. Restart recovery remains an explicit application decision.
"""
import asyncio
import json

from nova.execution import ExecutionHost


class DelegationHost:
    def __init__(self, service, parent, *, max_workers=2, max_requests=2, max_pending=128):
        for value in (max_workers, max_requests, max_pending):
            if type(value) is not int or value < 1:
                raise ValueError('Scheduler limits must be positive integers')
        if parent.store is not service.store:
            raise ValueError('Parent and service must share a Store')
        self.service, self.store, self.parent = service, service.store, parent
        self.execution = ExecutionHost()
        self.execution.register(parent)
        self._workers = asyncio.Semaphore(max_workers)
        self._requests = asyncio.Semaphore(max_requests)
        self.max_pending = max_pending
        self.tasks = {}
        self._finalizations = {}
        from nova.delegation.settlement import DelegationSettlement
        self.settlement = DelegationSettlement(self.store, service.work_context.settle)
        self.controllers = {}
        self._child_bindings = {}
        self._deliver_result = {}
        self._question_listeners = {}
        self._global_question_listeners = set()
        self._prior_attempts = {}
        self._resuming = set()
        self._closed = False
        self._closing = None
        self._root = None
        # Bind last: partial construction cannot leave admission installed.
        self._bindings = [parent.bind_admission(model_slots=self._requests)]

    def enable_result_delivery(self, ident):
        """Ensure a worker delivers its terminal result via mailbox if foreground wait exits early."""
        self._deliver_result[ident] = True

    def add_question_listener(self, ident, callback):
        listeners = self._question_listeners.setdefault(ident, set())
        listeners.add(callback)
        return lambda: listeners.discard(callback)

    def add_any_question_listener(self, callback):
        self._global_question_listeners.add(callback)
        return lambda: self._global_question_listeners.discard(callback)

    def release_admission(self):
        """Release leases after shutdown, or after the plugin closes its workers.

        Unlike aclose, plugin cleanup must not close the foreground parent adapter.
        """
        self._closed = True
        for binding in reversed(self._bindings):
            binding.close()
        self._bindings.clear()

    def start_parent(self, input_id=None):
        if self._closed:
            raise RuntimeError('Delegation host is closed')
        return self.execution.start(self.parent.session, input_id)

    def fail_start(self, ident, error, *, deliver_result=True):
        """Keep a failed launch visible and idempotent without executing its input."""
        reason = f'{type(error).__name__}: {error}'
        self.store.fail_delegation_start(ident, reason, deliver_result=deliver_result)
        receipt = asyncio.get_running_loop().create_future()
        receipt.set_result({'delegation_id': ident, 'status': 'failed', 'reason': reason})
        self.tasks[ident] = receipt
        self._finalizations[ident] = {'attempt': {'child_run_id': None, 'status': 'failed'},
                                      'text': None, 'delivered': True, 'settled': False, 'errors': {}}
        self.retry_finalization(ident)

    def start_child(self, ident, model, *, deliver_result=True):
        """Caller resolves the frozen model profile; ownership transfers on success.

        Initial launch for a delegation link. Follow-up turns within the same
        active parent Run use resume_child() explicitly.
        """
        if self._closed:
            raise RuntimeError('Delegation host is closed')
        if ident in self.tasks:
            return self.tasks[ident]
        if sum(not t.done() for t in self.tasks.values()) >= self.max_pending:
            raise ValueError('Delegation queue is full')
        if self.store.delegation_attempts(ident):
            raise ValueError('Delegation has already been attempted')
        binding = self.store.db.execute(
            'SELECT input_id FROM delegation_inputs WHERE delegation_id=?', (ident,)).fetchall()
        if len(binding) != 1:
            raise ValueError('Delegation requires exactly one reserved input')
        return self._launch_attempt(ident, model, binding[0]['input_id'],
                                    deliver_result=deliver_result, prior_attempts=0)

    async def resume_child(self, ident, model, input_id, *, deliver_result=True, before_launch=None):
        """Resume a settled same-run child with its preserved session history."""
        if self._closed:
            raise RuntimeError('Delegation host is closed')
        if ident in self._resuming:
            raise ValueError('Worker resume already in progress')
        if ident in self.tasks and not self.tasks[ident].done():
            raise ValueError('Worker is still active')
        if sum(not t.done() for t in self.tasks.values()) >= self.max_pending:
            raise ValueError('Delegation queue is full')
        self._resuming.add(ident)
        try:
            old_controller = self.controllers.get(ident)
            old_binding = self._child_bindings.pop(ident, None)
            if old_binding is not None:
                old_binding.close()
                if old_binding in self._bindings:
                    self._bindings.remove(old_binding)
            if old_controller is not None:
                await self.execution.discard(old_controller.session)
                if self.controllers.get(ident) is old_controller:
                    self.controllers.pop(ident, None)
            if self._closed:
                raise RuntimeError('Delegation host is closed')
            if before_launch is not None:
                before_launch()
            if ident in self.tasks and not self.tasks[ident].done():
                raise ValueError('Worker is still active')
            if sum(not t.done() for t in self.tasks.values()) >= self.max_pending:
                raise ValueError('Delegation queue is full')
            prior_attempts = len(self.store.delegation_attempts(ident))
            return self._launch_attempt(ident, model, input_id,
                                        deliver_result=deliver_result, prior_attempts=prior_attempts)
        finally:
            self._resuming.discard(ident)

    def _launch_attempt(self, ident, model, input_id, *, deliver_result=True, prior_attempts=0):
        if self._closed:
            raise RuntimeError('Delegation host is closed')
        record = self.store.delegation(ident)
        root = self.store.run(record['root_run_id'])
        if (root['session_id'] != self.parent.session
                or root['id'] != self.parent.active
                or root['status'] not in ('running', 'waiting_user', 'waiting_approval')
                or (self._root is not None and self._root != root['id'])):
            raise ValueError('Delegation requires this host active root')
        self._deliver_result[ident] = bool(deliver_result)
        self._prior_attempts[ident] = prior_attempts
        self._finalizations.pop(ident, None)
        held = False

        async def resume():
            nonlocal held
            if controller.stop_requested:
                return
            acquired = asyncio.create_task(self._workers.acquire())
            stopped = asyncio.create_task(controller.wait_stopped())
            try:
                await asyncio.wait((acquired, stopped), return_when=asyncio.FIRST_COMPLETED)
                if acquired.done() and not controller.stop_requested:
                    acquired.result()
                    held = True
            finally:
                acquired.cancel()
                stopped.cancel()
                await asyncio.gather(acquired, stopped, return_exceptions=True)
                if not held and not acquired.cancelled() and acquired.exception() is None:
                    self._workers.release()

        def question_changed(question):
            nonlocal held
            self._question(ident, question)
            if question is not None and held:
                held = False
                self._workers.release()
            elif question is None and not held:
                return resume()

        def approval_changed(pending):
            nonlocal held
            self.parent.notify_changed()
            if pending is not None and held:
                held = False
                self._workers.release()
            elif pending is None and not held:
                return resume()

        rules = None
        for message in self.parent.request_frame().prefix.prepend([]):
            content = message.get('content', {})
            if isinstance(content, dict) and 'project_rules' in content:
                rules = content['project_rules']
                break
        pinned_memories = ()
        if getattr(self.parent, 'memory_dir', None):
            try:
                from nova.memory import Memory
                parent_ws = self.store.session_info(self.parent.session)['workspace']
                mem = Memory(
                    self.parent.memory_dir,
                    index_path=self.store.path.parent / 'memory_index.db',
                    initialize=False,
                )
                pinned_memories = tuple(mem.pinned_entries(workspace=parent_ws))
            except (OSError, ValueError):
                pinned_memories = ()
        controller = self.service.make_controller(
            ident, model, on_question=question_changed, project_rules=rules,
            pinned_memories=pinned_memories, on_report=self.parent.notify_changed,
            approval_mode=self.parent.approval_mode,
            on_approval=approval_changed)
        # Share the parent session's temporary D2 approval grant set so grants & denial revocations
        # apply consistently across parent, sibling workers, and resumed attempts.
        if hasattr(self.parent, '_session_approval_grants') and hasattr(controller, '_session_approval_grants'):
            controller._session_approval_grants = self.parent._session_approval_grants
        binding = controller.bind_admission(
            model_slots=self._requests,
            claim_next=lambda session, input_id=None: self.store.claim_next(
                session, input_id, managed_root=root['id'],
                file_scope=getattr(self.service, 'file_scope', 'workspace'),
                trusted_paths=getattr(self.service, 'trusted_paths', ())))
        try:
            self.execution.register(controller)
        except BaseException:
            binding.close()
            raise
        self._bindings.append(binding)
        self._child_bindings[ident] = binding
        self.controllers[ident] = controller
        self._root = root['id']

        async def execute():
            nonlocal held
            try:
                await self._workers.acquire()
                held = True
                try:
                    await self.execution.start(controller.session, input_id)
                    attempts = self.store.delegation_attempts(ident)
                    if len(attempts) <= prior_attempts:
                        raise RuntimeError(f'Worker admission: {controller.last_claim.status}')
                    attempt = attempts[-1]
                    message = self.store.last_assistant_message(attempt['child_run_id'])
                    report = {'run_id': attempt['child_run_id'], 'status': attempt['status'],
                              'reason': attempt['end_reason'],
                              'report': json.loads(message['content_json']) if message else None}
                    self._finalizations[ident] = {
                        'attempt': dict(attempt), 'text': None,
                        'delivered': False, 'settled': False, 'errors': {}}
                    self.retry_finalization(ident)
                    return report
                finally:
                    if held:
                        held = False
                        self._workers.release()
                    if controller.context_manager is not None:
                        try:
                            await controller.context_manager.invalidate()
                        except Exception:
                            pass
            except asyncio.CancelledError:
                attempts = self.store.delegation_attempts(ident)
                if len(attempts) > prior_attempts:
                    attempt = attempts[-1]
                    if ident not in self._finalizations:
                        self._finalizations[ident] = {
                            'attempt': dict(attempt), 'text': None,
                            'delivered': False, 'settled': False, 'errors': {}}
                    self.retry_finalization(ident)
                else:
                    item = self.store.input(controller.session, input_id)
                    if item['state'] == 'queued' and item['run_id'] is None:
                        self.store.cancel_input(controller.session, item['id'])
                raise
            except Exception as error:
                attempts = self.store.delegation_attempts(ident)
                if len(attempts) > prior_attempts:
                    attempt = attempts[-1]
                    if ident not in self._finalizations:
                        self._finalizations[ident] = {
                            'attempt': dict(attempt), 'text': None,
                            'delivered': False, 'settled': False, 'errors': {}}
                    self.retry_finalization(ident)
                    raise
                deliver = self._deliver_result.get(ident, True)
                if prior_attempts == 0:
                    self.fail_start(ident, error, deliver_result=deliver)
                else:
                    reason = f'{type(error).__name__}: {error}'
                    self.store.fail_delegation_resume(ident, input_id, reason, deliver_result=deliver)
                    self._finalizations[ident] = {
                        'attempt': {'child_run_id': None, 'status': 'failed'},
                        'text': None, 'delivered': True, 'settled': True, 'errors': {},
                    }
                # The failure is now a durable receipt, not a pending execution
                # error to re-raise during shutdown. Keep the controller owned
                # by ExecutionHost so its model/context resources still close.
                self.execution.tasks.pop(controller.session, None)
                self.execution.errors.pop(controller.session, None)
                self.parent.notify_changed()
                return {'run_id': None, 'status': 'failed',
                        'reason': f'{type(error).__name__}: {error}', 'report': None}

        task = asyncio.create_task(execute())
        self.tasks[ident] = task
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return task

    def _question(self, ident, question):
        controller = self.controllers[ident]
        if question is not None:
            envelope = self.store.send_delegation_message(
                ident, source_run_id=controller.active, kind='question',
                text=json.dumps(question, ensure_ascii=False), dedup_key='question:' + question['id'])
            controller.question['envelope_id'] = envelope['input_id']
            self.parent.notify_changed()
            for cb in tuple(self._question_listeners.get(ident, ())):
                cb()
            for cb in tuple(self._global_question_listeners):
                cb()
        else:
            # A closed question cannot be answered after timeout, stop, or shutdown.
            self.store.expire_delegation_questions(ident)

    def questions(self, ident):
        controller = self.controllers.get(ident)
        task = self.tasks.get(ident)
        question = controller.question if controller else None
        return [dict(question)] if (task and not task.done() and question
                                   and not question.get('answered') and not controller.stop_requested) else []

    def answer(self, ident, envelope_id, text, key, option_id=None, *, origin='user'):
        if origin not in ('user', 'delegator'):
            raise ValueError('Invalid answer origin')
        # Keep model retries separate from human answer receipts.
        if origin == 'delegator':
            key = 'delegator:' + key
        record = self.store.delegation(ident)
        if (ident not in self.tasks or self.store.run(record['origin_run_id'])['session_id']
                != self.parent.session):
            raise ValueError('Question does not belong to this host')
        receipt = self.store.delegation_answer_receipt(ident, envelope_id, text, key, option_id)
        if receipt is not None:
            return receipt
        if self._closed or self.parent.active != record['origin_run_id'] or ident not in self.controllers:
            raise ValueError('Question is not owned by this live parent Run')
        controller = self.controllers[ident]
        question = controller.question
        if not question or question.get('envelope_id') != envelope_id or controller.stop_requested:
            raise ValueError('Question is no longer open')
        if option_id is not None:
            if text is not None:
                raise ValueError('Choose one option or provide text, not both')
            option = next((item for item in question['options'] if item['id'] == option_id), None)
            if option is None:
                raise ValueError('Unknown option for this question')
            text = option['label']
        elif not isinstance(text, str) or not text.strip() or len(text) > 16000:
            raise ValueError('Answer must contain 1..16000 characters')
        with self.store.transaction():
            envelope = self.store.send_delegation_message(
                ident, source_run_id=record['origin_run_id'], kind='answer', text=text,
                dedup_key='user-answer:' + key, correlation_id=envelope_id)
            if not question.get('answered'):
                receipt = (controller.answer(question['id'], option_id=option_id, origin=origin)
                           if option_id is not None else controller.answer(question['id'], text, origin=origin))
                # The envelope is durable peer correlation, not a second user message.
                # Only the Controller answer enters the tool result/context.
                self.store.mark_delegation_answer_forwarded(
                    controller.session, controller.active, envelope['input_id'], receipt.input_id)
        return {'accepted': True, 'envelope_id': envelope['input_id']}

    def finalization(self, ident):
        """Host delivery/settlement state, separate from the child Run status."""
        state = self._finalizations.get(ident)
        if state is None:
            task = self.tasks[ident]
            if task.done() and not task.cancelled() and task.exception() is not None:
                error = task.exception()
                return {'errors': {'host': f'{type(error).__name__}: {error}'}}
            return None
        return {'delivered': state['delivered'], 'settled': state['settled'],
                'errors': dict(state['errors'])}

    def retry_finalization(self, ident):
        """One bounded, synchronous attempt per unfinished step; never rerun a model.

        Mailbox deduplication covers a write that committed before raising. Project
        settlement has a durable transactional receipt. Restart repairs project ledgers.
        """
        state = self._finalizations.get(ident)
        if state is None:
            return
        attempt = state['attempt']
        for step in ('delivered', 'settled'):
            if state[step]:
                continue
            try:
                if step == 'delivered':
                    if not self._deliver_result.get(ident, True):
                        state[step] = True
                        state['errors'].pop(step, None)
                        continue
                    if state['text'] is None:
                        from nova.delegation.report import report_page
                        page = report_page(self.store, ident, limit=2000)
                        state['text'] = json.dumps({**page,
                            'read_more': 'subagent_wait with delegation_id, view="output" and offset=next_offset'
                            if page['truncated'] else None}, ensure_ascii=False)
                    self.store.send_delegation_message(
                        ident, source_run_id=attempt['child_run_id'], kind='result',
                        text=state['text'], dedup_key='host-result:' + attempt['child_run_id'])
                else:
                    self.settlement.finish(ident, attempt['child_run_id'], attempt['status'])
            except Exception as error:
                state['errors'][step] = f'{type(error).__name__}: {error}'
            else:
                state[step] = True
                state['errors'].pop(step, None)

    async def wait(self, *idents):
        """Join without holding model/worker capacity or answering user questions.

        Cancelling a waiter never cancels a worker. Reports remain peer data in
        the parent's mailbox; this does not start a new parent Run.
        """
        async def join(ident):
            task = self.tasks[ident]
            try:
                report = await asyncio.shield(task)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling() or not task.cancelled():
                    raise
                return {'delegation_id': ident, 'status': 'cancelled'}
            except Exception:
                # Unexpected host errors are visible without hiding sibling results.
                return {'delegation_id': ident, 'finalization': self.finalization(ident)}
            self.retry_finalization(ident)
            return {**report, 'finalization': self.finalization(ident)}

        return await asyncio.gather(*(join(ident) for ident in (idents or tuple(self.tasks))))

    def cancel_child(self, ident):
        task = self.tasks[ident]
        if task.done():
            return
        controller = self.controllers.get(ident)
        if controller is None:
            task.cancel()
            return
        if controller.active:
            controller.stop()
            return
        prior = self._prior_attempts.get(ident, 0)
        if len(self.store.delegation_attempts(ident)) > prior:
            # Child already claimed and finished its Run (teardown/finalization in progress); do not drop finalization.
            controller.stop()
            return
        row = self.store.db.execute(
            "SELECT d.input_id FROM delegation_inputs d JOIN inputs i ON i.id=d.input_id "
            "WHERE d.delegation_id=? AND i.state='queued' AND i.run_id IS NULL "
            "ORDER BY i.accepted_seq DESC LIMIT 1",
            (ident,)).fetchone()
        if row is not None:
            self.store.cancel_input(controller.session, row['input_id'])
            if prior == 0 and not self.store.delegation_attempts(ident):
                # No child Run exists to execute resume()'s settlement path.
                self.settlement.finish(ident, None, 'cancelled')
        task.cancel()

    def stop(self):
        """Explicit tree stop, including workers not yet admitted."""
        self.parent.stop()
        errors = []
        for ident in list(self.tasks):
            try:
                self.cancel_child(ident)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise errors[0]

    async def _shutdown(self, grace):
        self.stop()
        # Let ExecutionHost settle active Runs before closing their resources.
        try:
            await self.execution.aclose(grace=grace)
        finally:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
            for ident in self.tasks:
                self.retry_finalization(ident)
            errors = {ident: state['errors'] for ident in self.tasks
                      if (state := self.finalization(ident)) and state['errors']}
            if errors:
                raise RuntimeError('Worker finalization failed: ' + json.dumps(errors, ensure_ascii=False))

    async def aclose(self, *, grace=None):
        if self._closing is None:
            self._closed = True
            self._closing = asyncio.create_task(self._shutdown(grace))
        try:
            await asyncio.shield(self._closing)
        except asyncio.CancelledError:
            await self._closing
            raise
        finally:
            self.release_admission()


# Compatibility exports; application surfaces use ApprovalFacade instead.
from nova.approvals import approval_controller as approval_controller, pending_approvals as pending_approvals
