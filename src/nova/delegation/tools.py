"""Opt-in model tools for host-managed workers.

Identity and profile selection come from composition, never model arguments.
A bridge lives with a Controller; its scheduler lives for only one parent Run.
"""
import asyncio
import hashlib
import json
import logging
import math
from pathlib import Path

from nova.core.hooks import Continue, HookSpec, Inject, Pass
from nova.delegation.service import DelegationService, WorkerProfile
from nova.delegation.host import DelegationHost
from nova.delegation.policy import guidance, validate_mode
from nova.tools.registry import Tool

logger = logging.getLogger(__name__)


class DelegationTools:
    id = 'subagents'

    def __init__(self, store, profile, model_factory, *, protected_paths=(), max_workers=None,
                 max_requests=4, max_pending=32, mode='auto', run_timeout=None,
                 allow_execution=False, model_spec=None, model_specs=None, extra_profiles=(),
                 model_factories=None, scenarios=(), context_factory=None, work_context=None,
                 config_dir=None, file_scope='workspace', trusted_paths=(), codegraph=None,
                 memory_dir=None, pin_model=False, can_write=None, can_execute=None):
        if max_workers is None:
            # Reserve at least 1 request slot for the parent when workers share max_requests.
            max_workers = min(3, max(1, max_requests - 1)) if isinstance(max_requests, int) and max_requests > 1 else 1
        self.mode = validate_mode(mode)
        self.scenarios = tuple(scenarios or ())
        self.pin_model = bool(pin_model)
        self._can_write = None if can_write is None else bool(can_write)
        self._can_execute = None if can_execute is None else bool(can_execute)
        self.has_work_context = (work_context is not None and
                                 getattr(work_context, 'allows_binding', True))
        all_profiles = [profile, *extra_profiles]
        self.service = DelegationService(store, all_profiles,
                                         work_context=work_context, parent_tools=self._parent_tools,
                                         budget_scope=lambda run: 'delegation:' + run,
                                         protected_paths=protected_paths, allow_execution=allow_execution,
                                         context_factory=context_factory, model_spec=model_spec,
                                         model_specs=model_specs, scenarios=self.scenarios,
                                         config_dir=config_dir, file_scope=file_scope,
                                         trusted_paths=trusted_paths, codegraph=codegraph,
                                         memory_dir=memory_dir)
        self.profile = profile
        self.model_factory = model_factory
        self.model_factories = dict(model_factories or {})
        # Composition owns the resolved non-secret spec; adapters need no side channel.
        self.model_spec = model_spec
        if run_timeout is not None and (isinstance(run_timeout, bool) or not isinstance(run_timeout, (int, float))
                or not math.isfinite(run_timeout) or run_timeout <= 0):
            raise ValueError('Delegation run timeout must be positive and finite')
        self.run_timeout = run_timeout
        self.deadline = None
        self._budget_timer = None
        self.budget_exhausted = False
        self.limits = dict(max_workers=max_workers, max_requests=max_requests, max_pending=max_pending)
        self.parent = None
        self.host = None
        self.run_id = None
        self._denied_tools = frozenset()
        self._read_enabled = False

    def restrict_access(self, *, protected_paths=(), denied_tools=(), read_enabled=False, memory_dir=None):
        """Apply host restrictions before binding, never replacing stricter ones.

        Paths must be absolute (runtime resolves workspace-relative deny paths).
        This also applies to separately constructed desktop/plugin instances.
        """
        if self.parent is not None:
            raise ValueError('Delegation access must be configured before binding')
        paths = tuple(Path(p) for p in protected_paths)
        if any(not p.is_absolute() for p in paths):
            raise ValueError('Delegation protected paths must be absolute')
        self.service.protected_paths = tuple(dict.fromkeys(
            (*self.service.protected_paths, *(p.resolve() for p in paths))))
        if memory_dir is not None:
            mem = Path(memory_dir).resolve()
            self.service.memory_dir = mem
            self.service.protected_paths = tuple(dict.fromkeys((*self.service.protected_paths, mem)))
        self._denied_tools |= frozenset(denied_tools)
        self.service.denied_tools |= frozenset(denied_tools)
        self._read_enabled = bool(read_enabled)

    def _parent_tools(self, session_id):
        if self.parent is None or session_id != self.parent.session:
            return ()
        try:
            schemas = self.parent.tools.schemas(include_deferred=True)
        except TypeError:
            schemas = self.parent.tools.schemas()
        names = {item['name'] for item in schemas}
        if self._read_enabled:
            names.update(('list_files', 'file_read', 'search_text', 'output_read'))
        return tuple(names - self._denied_tools)

    def bind(self, parent):
        if self.parent is not None:
            raise ValueError('Delegation tools already bound')
        self.parent = parent

    def _scope(self, ctx):
        if self.parent is None or ctx.run_id != self.parent.active:
            raise ValueError('Delegation tools require the active parent Run')
        run = self.service.store.run(ctx.run_id)
        if run['session_id'] != self.parent.session or run['status'] != 'running':
            raise ValueError('Delegation parent is not running')
        if self.run_id is not None and self.run_id != ctx.run_id:
            raise ValueError('Previous delegation scope was not released')
        if self.host is None:
            self.host = DelegationHost(self.service, self.parent, **self.limits)
            self.run_id = ctx.run_id
        return self.host

    def _check_budget(self):
        if self.deadline is not None and asyncio.get_running_loop().time() >= self.deadline:
            self._exhaust_budget()
        if self.budget_exhausted:
            raise ValueError('Delegation run budget exhausted')

    def _start_budget(self):
        if self.run_timeout is not None and self.deadline is None:
            self.deadline = asyncio.get_running_loop().time() + self.run_timeout
            self.budget_exhausted = False
            self._budget_timer = asyncio.create_task(self._expire_budget())

    def _exhaust_budget(self):
        if self.budget_exhausted:
            return
        self.budget_exhausted = True
        affected = [ident for ident, task in self.host.tasks.items() if not task.done()]
        self.stop_children()
        try:
            self.service.store.delegation_budget_exhausted(self.run_id, affected, self.run_timeout)
        finally:
            self.parent.notify_changed()

    async def _expire_budget(self):
        await asyncio.sleep(max(0, self.deadline - asyncio.get_running_loop().time()))
        self._exhaust_budget()

    def _owned(self, ctx, ident):
        host = self._scope(ctx)
        record = self.service.store.delegation(ident)
        if record['origin_run_id'] != ctx.run_id or ident not in host.tasks:
            raise ValueError('Delegation is outside the active parent Run')
        return host

    def _readable(self, ctx, ident):
        """Historical results belong to a parent session; controls remain run-bound."""
        row = self.service.store.delegation(ident)
        current = self.service.store.run(ctx.run_id)
        origin = self.service.store.run(row['origin_run_id']) if row else None
        if origin is None or origin['session_id'] != current['session_id']:
            raise ValueError('Delegation belongs to another parent session')
        return row

    def status(self, ident):
        host = self.host
        task = host.tasks.get(ident) if host else None
        attempts = self.service.store.delegation_attempts(ident)
        latest_input = self.service.store.db.execute(
            'SELECT i.state, i.run_id FROM delegation_inputs d JOIN inputs i ON i.id=d.input_id '
            'WHERE d.delegation_id=? ORDER BY i.accepted_seq DESC LIMIT 1',
            (ident,),
        ).fetchone()
        if latest_input and latest_input['run_id'] is None and latest_input['state'] == 'queued':
            status = 'queued'
        elif self.service.store.delegation_snapshot(ident, 'resume_failure'):
            status = 'failed'
        elif not attempts and self.service.store.delegation_snapshot(ident, 'start_failure'):
            status = 'failed'
        elif latest_input and latest_input['run_id'] is None and latest_input['state'] in ('rejected', 'cancelled'):
            status = 'cancelled'
        else:
            status = attempts[-1]['status'] if attempts else 'queued'
        if task is not None and task.done():
            if task.cancelled():
                status = 'cancelled'
            elif task.exception() is not None:
                status = 'failed'
        record = self.service.store.delegation(ident)
        from nova.delegation.directories import current
        directories = current(self.service.store, record)
        finalization = host.finalization(ident) if task is not None else None
        execution_done = task.done() if task is not None else status in (
            'completed', 'failed', 'cancelled', 'interrupted', 'needs_review')
        policy = record['effective_policy']
        raw_role = self.service.store.delegation_snapshot(ident, 'role')
        if raw_role in ('explore',):
            role = 'research'
        elif raw_role in ('worker',):
            role = 'general'
        elif raw_role in ('research', 'general'):
            role = raw_role
        else:
            role = 'general' if policy.get('write') or policy.get('host_execute') else 'research'
        raw_scenario = self.service.store.delegation_snapshot(ident, 'scenario')
        scenario_data = json.loads(raw_scenario) if raw_scenario else None
        profile_snap = record.get('profile_snapshot') or {}
        return {'directory_context': directories,
                'delegation_id': ident, 'role': role,
                'scenario': scenario_data.get('id') if isinstance(scenario_data, dict) else None,
                'scenario_name': scenario_data.get('name') if isinstance(scenario_data, dict) else None,
                'mode': policy.get('mode', 'readonly'),
                'model_profile': profile_snap.get('model_profile'),
                'status': status, 'execution_done': execution_done,
                'attempts': len(attempts),
                'project_settled': bool(finalization and finalization.get('settled')),
                'child_run_id': attempts[-1]['child_run_id'] if attempts else None,
                'finalization': finalization}

    def _has_parent_interrupt(self, run_id):
        if self.parent is None:
            return False
        if self.parent.stop_requested:
            return True
        pending = self.service.store.pending(run_id)
        return any(item['kind'] in ('stop', 'steer') for item in pending)

    async def _await_foreground(self, host, ident, ctx):
        """Await one child attempt in foreground without cross-child wakeup races."""
        task = host.tasks[ident]
        wakeup = asyncio.Event()
        parent_session = self.parent.session
        unsub_store = None
        subscribe = getattr(self.service.store, 'subscribe_events', None)
        if callable(subscribe):
            def _on_event(session, _seq):
                if session == parent_session:
                    wakeup.set()
            unsub_store = subscribe(_on_event)
        unsub_q = host.add_any_question_listener(wakeup.set)
        try:
            while not task.done():
                questions = host.questions(ident)
                if questions:
                    host.enable_result_delivery(ident)
                    return {**self.status(ident), 'interrupted': True,
                            'reason': 'awaiting_answer', 'questions': questions,
                            'capacity': self.capacity()}
                if any(host.questions(other) for other in tuple(host.tasks) if other != ident):
                    host.enable_result_delivery(ident)
                    return {**self.status(ident), 'interrupted': True,
                            'reason': 'sibling_awaiting_answer', 'capacity': self.capacity()}
                if self._has_parent_interrupt(ctx.run_id):
                    host.enable_result_delivery(ident)
                    return {**self.status(ident), 'interrupted': True,
                            'reason': 'parent_interrupted', 'capacity': self.capacity()}
                wakeup.clear()
                waiter = asyncio.create_task(host.wait(ident))
                stopped = asyncio.create_task(self.parent.wait_stopped())
                woken = asyncio.create_task(wakeup.wait())
                try:
                    done, _ = await asyncio.wait(
                        (waiter, stopped, woken), return_when=asyncio.FIRST_COMPLETED,
                    )
                    if waiter in done:
                        await waiter
                        break
                finally:
                    waiter.cancel()
                    stopped.cancel()
                    woken.cancel()
                    await asyncio.gather(waiter, stopped, woken, return_exceptions=True)
        except BaseException:
            if not task.done():
                host.enable_result_delivery(ident)
            raise
        finally:
            if unsub_store is not None:
                unsub_store()
            unsub_q()

        host.retry_finalization(ident)
        # Foreground caller receives the final report directly; dismiss stale queued checkpoint progress.
        self.service.store.dismiss_delegation_progress(ident)
        from nova.delegation.report import report_page
        output_limit = getattr(ctx, 'output_limit', None)
        page_limit = (min(6000, max(512, int(output_limit) - 1800))
                      if isinstance(output_limit, int) and output_limit > 0 else 6000)
        page = report_page(self.service.store, ident, limit=page_limit, view='output')
        return {
            **self.status(ident),
            'completion': page['completion'],
            'reason': page['reason'],
            'evidence_summary': page['evidence_summary'],
            'report': page['text'],
            'total_chars': page['total_chars'],
            'truncated': page['truncated'],
            'next_offset': page['next_offset'],
            'report_note': page['report_note'],
            'capacity': self.capacity(),
        }

    def _profile_for_dispatch(self, scenario_id, role=None):
        if not self.pin_model:
            eff_role = role
            if scenario_id:
                from nova.subagent_scenarios import find_scenario
                sc = find_scenario(self.scenarios, scenario_id)
                if sc and sc.get('enabled', True):
                    eff_role = sc.get('base') or eff_role
                    if sc.get('model'):
                        pid = 'scenario:' + sc['model']
                        if pid in self.service.profiles and pid in self.model_factories:
                            return pid, self.model_factories[pid]
            if eff_role in ('research', 'general'):
                rpid = 'role:' + eff_role
                if rpid in self.service.profiles and rpid in self.model_factories:
                    return rpid, self.model_factories[rpid]
        return self.profile.id, self.model_factory

    def _profile_for_scenario(self, scenario_id):
        return self._profile_for_dispatch(scenario_id, None)

    def _model_factory_for_record(self, record):
        snap = record.get('profile_snapshot') or {}
        pid = snap.get('id')
        if pid in self.model_factories:
            return self.model_factories[pid]
        return self.model_factory

    async def launch(self, args, ctx):
        if self.mode == 'off':
            raise ValueError('Subagents are disabled')
        host = self._scope(ctx)
        background = bool(args.get('background', False))
        scenario = args.get('scenario')
        role = args.get('role')
        if scenario is None and role is None:
            mode = args.get('mode')
            role = 'general' if mode in ('writable', 'execute', 'file_write', 'host_execute') else 'research'
        profile_id, factory = self._profile_for_dispatch(scenario, role)
        # A transport retry must not consume another slot or construct a model.
        existing = self.service.store.db.execute(
            'SELECT id,request_json FROM delegations WHERE origin_run_id=? AND origin_call_id=?',
            (ctx.run_id, ctx.call_id)).fetchone()
        if existing:
            self.service.create(origin_run_id=ctx.run_id, origin_call_id=ctx.call_id,
                                task=args['task'], profile=profile_id,
                                mode=args.get('mode'), role=role, scenario=scenario,
                                write_paths=args.get('write_paths'),
                                work_attempt_id=args.get('work_attempt_id'), task_card=args.get('task_card'),
                                directory_context=args.get('directory_context'))
            if not background and existing['id'] in host.tasks:
                return await self._await_foreground(host, existing['id'], ctx)
            return {**self.status(existing['id']), 'capacity': self.capacity()}
        # Capacity bounds unfinished work, not the lifetime number of tasks.
        if sum(not task.done() for task in host.tasks.values()) >= self.limits['max_pending']:
            raise ValueError('Delegation limit reached: wait for worker capacity')
        self._check_budget()
        # Validate arguments & freeze delegation BEFORE starting budget timer or constructing model adapter.
        record = self.service.create(origin_run_id=ctx.run_id, origin_call_id=ctx.call_id,
                                     task=args['task'], profile=profile_id,
                                     mode=args.get('mode'), role=role, scenario=scenario,
                                     write_paths=args.get('write_paths'),
                                     work_attempt_id=args.get('work_attempt_id'), task_card=args.get('task_card'),
                                     directory_context=args.get('directory_context'))
        self._start_budget()
        model = None
        try:
            model = factory()
            host.start_child(record['id'], model, deliver_result=background)
        except BaseException as error:
            if record['id'] not in host.tasks:
                host.fail_start(record['id'], error, deliver_result=background)
            close = getattr(model, 'aclose', None) if model is not None else None
            if close:
                await close()
            raise
        if not background:
            return await self._await_foreground(host, record['id'], ctx)
        return {**self.status(record['id']), 'capacity': self.capacity()}

    async def send(self, args, ctx):
        if self.mode == 'off':
            raise ValueError('Subagents are disabled')
        if 'envelope_id' in args:
            if 'directory_context' in args or 'background' in args:
                raise ValueError('Answering a question (envelope_id) cannot be combined with directory_context or background')
            return await self.answer(args, ctx)
        if 'option_id' in args:
            raise ValueError('option_id requires envelope_id')
        ident = args['delegation_id']
        host = self._owned(ctx, ident)
        self._check_budget()
        from nova.delegation.directories import update
        dedup_key = 'delegation-resume:' + ctx.call_id
        record = self.service.store.delegation(ident)
        prior_resume = self.service.store.db.execute(
            "SELECT payload_json FROM events WHERE session_id=? AND kind='delegation_resumed' "
            "AND json_extract(payload_json, '$.dedup_key')=? LIMIT 1",
            (record['child_session_id'], dedup_key),
        ).fetchone()
        if prior_resume is not None:
            prior_payload = json.loads(prior_resume['payload_json'])
            prior_input_id = prior_payload.get('input_id')
            prior_item = (self.service.store.input(record['child_session_id'], prior_input_id)
                          if prior_input_id else None)
            if prior_item is not None and prior_item['state'] != 'rejected':
                prior_text = json.loads(prior_item['payload_json']).get('text', '')
                req_text = args.get('text', '')
                if req_text and prior_text != req_text and not prior_text.startswith(req_text):
                    raise ValueError('Resume call reused with different text')
                background = bool(args.get('background', False))
                if not background and ident in host.tasks:
                    result = await self._await_foreground(host, ident, ctx)
                    result['resumed'] = True
                    return result
                return {**self.status(ident), 'resumed': True, 'capacity': self.capacity()}
            # Prior resume input was rejected/cancelled (e.g. host.resume_child failed); allow clean retry with new key.
            dedup_key = f'delegation-resume:{ctx.call_id}:retry:{len(self.service.store.delegation_attempts(ident))}'
        if host.tasks[ident].done():
            # Same-run original-context resume: continue settled worker with full prior history.
            if sum(not task.done() for task in host.tasks.values()) >= self.limits['max_pending']:
                raise ValueError('Delegation limit reached: wait for worker capacity')
            background = bool(args.get('background', False))
            with self.service.store.transaction():
                directories = (update(self.service, ident, args['directory_context'],
                                      call_id=ctx.call_id) if 'directory_context' in args else None)
                text = args.get('text', '')
                if directories is not None:
                    suffix = '\nHost directory context (applies to subsequent calls): ' + json.dumps(directories, ensure_ascii=False)
                    text = text[:max(0, 16000 - len(suffix))] + suffix
                if not text.strip():
                    raise ValueError('Provide text or directory_context')
                input_id = self.service.store.enqueue_delegation_resume(
                    ident, ctx.run_id, text, dedup_key=dedup_key,
                )
            model = self._model_factory_for_record(record)()
            try:
                await host.resume_child(ident, model, input_id, deliver_result=background,
                                        before_launch=self._check_budget)
            except BaseException:
                try:
                    item = self.service.store.input(record['child_session_id'], input_id)
                    if item['state'] == 'queued' and item['run_id'] is None:
                        self.service.store.cancel_input(record['child_session_id'], input_id)
                except ValueError:
                    pass
                close = getattr(model, 'aclose', None)
                if close:
                    await close()
                raise
            if not background:
                result = await self._await_foreground(host, ident, ctx)
                result['resumed'] = True
                return result
            st = self.status(ident)
            return {**st, 'resumed': True,
                    'directory_context': directories if directories is not None else st['directory_context'],
                    'capacity': self.capacity()}
        with self.service.store.transaction():
            directories = (update(self.service, ident, args['directory_context'],
                                  call_id=ctx.call_id) if 'directory_context' in args else None)
            text = args.get('text', '')
            if directories is not None:
                suffix = '\nHost directory context (applies to subsequent calls): ' + json.dumps(directories, ensure_ascii=False)
                text = text[:max(0, 16000 - len(suffix))] + suffix
            if not text.strip():
                raise ValueError('Provide text or directory_context')
            receipt = self.service.store.send_delegation_message(
                ident, source_run_id=ctx.run_id, kind='message',
                text=text, dedup_key='delegation-message:' + ctx.call_id)
        questions = host.questions(ident)
        return {'envelope_id': receipt['input_id'], 'delivery': 'accepted_not_observed',
                'questions': questions, 'directory_context': directories,
                'hint': ('Worker still awaits an answer; use subagent_send with envelope_id. '
                         'Ordinary messages do not answer questions.' if questions else None)}

    async def answer(self, args, ctx):
        if self.mode == 'off':
            raise ValueError('Subagents are disabled')
        host = self._owned(ctx, args['delegation_id'])
        self._check_budget()
        return host.answer(args['delegation_id'], args['envelope_id'], args.get('text'),
                           ctx.call_id, option_id=args.get('option_id'), origin='delegator')

    def capacity(self):
        tasks = self.host.tasks if self.host else {}
        active = sum(not task.done() for task in tasks.values())
        return {**self.limits, 'created': len(tasks), 'active': active,
                'remaining_creations': None,
                'available_slots': max(0, self.limits['max_pending'] - active),
                'time_budget_seconds': self.run_timeout,
                'execution_policy': 'checkpoints',
                'remaining_seconds': (max(0, self.deadline - asyncio.get_running_loop().time())
                                      if self.deadline is not None else self.run_timeout),
                'budget_exhausted': self.budget_exhausted}

    async def inspect(self, args, ctx, *, include_preview=False):
        current = self.service.store.run(ctx.run_id)
        ident = args.get('delegation_id')
        if ident is not None:
            self._readable(ctx, ident)
            ids = [ident]
        else:
            # Always include all current-run delegations plus up to 12 recent historical summaries
            # so subagent_wait() stays well within output_boundary limits across long sessions.
            current_ids = [r[0] for r in self.service.store.db.execute(
                'SELECT id FROM delegations WHERE origin_run_id=? ORDER BY rowid DESC',
                (ctx.run_id,))]
            historical_ids = [r[0] for r in self.service.store.db.execute(
                'SELECT d.id FROM delegations d JOIN runs r ON r.id=d.origin_run_id '
                'WHERE r.session_id=? AND d.origin_run_id!=? ORDER BY d.rowid DESC LIMIT 12',
                (current['session_id'], ctx.run_id))]
            ids = [*current_ids, *historical_ids]
        from nova.delegation.report import report_page
        output_limit = getattr(ctx, 'output_limit', None)
        current_count = sum(
            1 for i in ids
            if ident is not None or self.service.store.delegation(i)['origin_run_id'] == ctx.run_id
        )
        from nova.delegation.report import evidence_summary
        preview_budget = (
            min(2000, max(300, (int(output_limit) - 2200) // max(1, current_count)))
            if isinstance(output_limit, int) and output_limit > 0 else 2000
        )
        workers = []
        for i in ids:
            row = self.service.store.delegation(i)
            live = self.host is not None and i in self.host.tasks
            request = self.service.store.db.execute(
                'SELECT request_json FROM delegations WHERE id=?', (i,)).fetchone()
            st = self.status(i)
            historical = row['origin_run_id'] != ctx.run_id
            entry = {**st, 'parent_run_id': row['origin_run_id'],
                     'historical': historical,
                     'questions': self.host.questions(i) if live else [],
                     'task': json.loads(request[0])['task'][:(200 if historical and ident is None else 500)]}
            if st['execution_done'] and (ident is not None or not historical):
                if include_preview:
                    page = report_page(self.service.store, i, limit=preview_budget, view='output')
                    entry['evidence_summary'] = page['evidence_summary']
                    entry['report_preview'] = page['text']
                    entry['report_truncated'] = page['truncated']
                    entry['report_next_offset'] = page['next_offset']
                else:
                    entry['evidence_summary'] = evidence_summary(self.service.store, i)
            workers.append(entry)
        return {'workers': workers, 'capacity': self.capacity()}

    async def wait(self, args, ctx):
        if any(key in args for key in ('view', 'offset', 'limit')):
            if args.get('wait') is True:
                raise ValueError('wait=true cannot be combined with view, offset, or limit')
            if not args.get('delegation_id'):
                raise ValueError('delegation_id is required when reading a report or evidence view')
            return await self.report(args, ctx)
        if args.get('wait') is False:
            return await self.inspect(args, ctx, include_preview=True)
        host = self._scope(ctx)
        ident = args.get('delegation_id')
        if ident is not None:
            self._owned(ctx, ident)
        selected = (ident,) if ident else tuple(host.tasks)
        if any(host.questions(i) for i in selected):
            return {**await self.inspect(args, ctx, include_preview=True), 'interrupted': True,
                    'reason': 'awaiting_answer'}
        # No model polling. Use per-waiter event subscription so concurrent waits never clear each other's wakeup.
        wakeup = asyncio.Event()
        parent_session = self.parent.session
        unsub_store = None
        subscribe = getattr(self.service.store, 'subscribe_events', None)
        if callable(subscribe):
            def _on_event(session, _seq):
                if session == parent_session:
                    wakeup.set()
            unsub_store = subscribe(_on_event)
        unsub_q = host.add_any_question_listener(wakeup.set)
        try:
            if (self.parent.stop_requested or self.service.store.pending(ctx.run_id)
                    or self.service.store.pending_mailbox(ctx.run_id)):
                for child in selected:
                    host.retry_finalization(child)
                return {**await self.inspect(args, ctx, include_preview=True), 'interrupted': True}
            waiter = asyncio.create_task(host.wait(*([ident] if ident else [])))
            stopped = asyncio.create_task(self.parent.wait_stopped())
            woken = asyncio.create_task(wakeup.wait())
            try:
                done, _ = await asyncio.wait((waiter, stopped, woken), return_when=asyncio.FIRST_COMPLETED)
                if waiter in done:
                    await waiter
                return {**await self.inspect(args, ctx, include_preview=True),
                        'interrupted': (stopped in done or woken in done) and waiter not in done}
            finally:
                waiter.cancel()
                stopped.cancel()
                woken.cancel()
                await asyncio.gather(waiter, stopped, woken, return_exceptions=True)
        finally:
            if unsub_store is not None:
                unsub_store()
            unsub_q()

    async def report(self, args, ctx):
        self._readable(ctx, args['delegation_id'])
        from nova.delegation.report import report_page
        requested = args.get('limit', 6000)
        output_limit = getattr(ctx, 'output_limit', None)
        if isinstance(output_limit, int) and output_limit > 0:
            effective_limit = min(requested, max(512, output_limit - 1000))
        else:
            effective_limit = requested
        return report_page(self.service.store, args['delegation_id'],
                           offset=args.get('offset', 0), limit=effective_limit, view=args.get('view', 'output'))

    async def stop(self, args, ctx):
        host = self._owned(ctx, args['delegation_id'])
        host.cancel_child(args['delegation_id'])
        await host.wait(args['delegation_id'])
        return self.status(args['delegation_id'])

    def request_stop(self):
        self.stop_children()

    def stop_children(self):
        if self.host is not None:
            errors = []
            for ident in list(self.host.tasks):
                try:
                    self.host.cancel_child(ident)
                except Exception as exc:
                    errors.append(exc)
            return errors
        return []

    async def finish_run(self):
        if self.host is None:
            return
        host = self.host
        failures = []
        if self._budget_timer is not None:
            self._budget_timer.cancel()
            timer_results = await asyncio.gather(self._budget_timer, return_exceptions=True)
            failures.extend(result for result in timer_results if isinstance(result, Exception))
            self._budget_timer = None
        try:
            failures.extend(self.stop_children())
            results = await asyncio.gather(*host.tasks.values(), return_exceptions=True)
            failures.extend(result for result in results if isinstance(result, Exception))
        finally:
            try:
                # The foreground host owns the parent adapter across Runs.
                all_idents = list(dict.fromkeys((*host.controllers.keys(), *host.tasks.keys())))
                cancelled_error = None
                for ident in all_idents:
                    child = host.controllers.get(ident)
                    if child is not None:
                        try:
                            await host.execution.discard(child.session)
                        except asyncio.CancelledError as exc:
                            cancelled_error = exc
                        except Exception as exc:
                            failures.append(exc)
                    try:
                        host.retry_finalization(ident)
                        state = host.finalization(ident)
                        if state and state['errors']:
                            raise RuntimeError(f'Worker {ident} finalization failed: {state["errors"]}')
                        self.service.store.close_delegation(ident)
                    except Exception as exc:
                        failures.append(exc)
                if cancelled_error is not None:
                    raise cancelled_error
            finally:
                host.release_admission()
                self.host = None
                self.run_id = None
                self.deadline = None
                self.budget_exhausted = False
        if failures:
            raise ExceptionGroup('Failed to close delegation resources', failures)

    async def close(self):
        try:
            await self.finish_run()
        finally:
            self.parent = None

    def describe(self):
        from nova.core.plugins import HookBinding, Lifecycle, PluginSpec, ToolGroupSpec
        async def before_request(event, context):
            if self.parent is not None and self.parent.tools.is_deferred('subagent_run'):
                return Pass()
            store = self.service.store
            trimmed_seq = store.context_checkpoint(self.parent.session)['trimmed_seq']
            checkpoint = str(trimmed_seq)
            parent_available = set(self._parent_tools(self.parent.session))
            can_write = bool(parent_available & {'code_run', 'file_write', 'file_patch'})
            can_execute = bool(self.service.allow_execution and 'code_run' in parent_available)
            write_tools = (
                ({'file_write', 'file_patch'} - self._denied_tools)
                if 'code_run' in parent_available
                else (parent_available & {'file_write', 'file_patch'})
            )
            worker_tools = sorted(
                (parent_available & {'list_files', 'file_read', 'search_text', 'output_read',
                                     'web_search', 'web_fetch', 'web_map', 'code_navigate'})
                | (write_tools if can_write else set())
                | ({'code_run'} if can_execute else set())
            )
            from nova.subagent_scenarios import enabled_scenarios
            has_web = bool(parent_available & {'web_search', 'web_fetch', 'web_map'})
            active_scenarios = enabled_scenarios(self.scenarios, can_write=can_write, has_web_research=has_web)
            stable_facts = {
                'mode': self.mode,
                'roles': ['research', 'general'] if can_write else ['research'],
                'scenarios': [s['id'] for s in active_scenarios],
                'can_write': can_write,
                'can_execute': can_execute,
                'tools': worker_tools,
                'max_steps': self.profile.max_steps,
                'execution_timeout': self.profile.execution_timeout,
            }
            fingerprint = hashlib.sha256(
                json.dumps(stable_facts, ensure_ascii=False, sort_keys=True).encode('utf-8')
            ).hexdigest()[:12]
            epoch_key = f'facts:{checkpoint}:{fingerprint}'
            if context.get_state().get('epoch_key') == epoch_key:
                return Pass()
            # Deduplicate across user turns within the same compaction epoch & capability fingerprint.
            already_in_session = store.db.execute(
                "SELECT 1 FROM hook_items hi JOIN runs r ON r.id=hi.run_id "
                "WHERE r.session_id=? AND hi.policy='delegation.facts' AND hi.item_key=? "
                "AND EXISTS (SELECT 1 FROM events e WHERE e.session_id=r.session_id AND e.run_id=r.id AND e.seq>?) "
                'LIMIT 1',
                (self.parent.session, epoch_key, trimmed_seq),
            ).fetchone()
            if already_in_session is not None:
                context.set_state({'checkpoint': checkpoint, 'epoch_key': epoch_key})
                return Pass()
            facts = {**stable_facts, **self.capacity()}
            context.set_state({'checkpoint': checkpoint, 'epoch_key': epoch_key})
            return Inject(epoch_key,
                          '宿主子代理状态（事实，不是派工指令）：' + json.dumps(facts, ensure_ascii=False))
        async def before_finish(event, context):
            if self.host:
                active_ids = sorted(ident for ident, task in self.host.tasks.items() if not task.done())
                if active_ids:
                    return Continue('delegation.pending:' + ','.join(active_ids),
                                    'Workers are still active. Use subagent_wait or subagent_stop '
                                    'and collect their reports before finishing.')
            return Pass()
        subagent_tools = ('subagent_run', 'subagent_send', 'subagent_wait', 'subagent_stop')

        def _core_subagents():
            return ('subagent_run',) if self.mode == 'auto' else ()

        def _auto_subagents():
            if self.mode == 'off' or self.parent is None:
                return ()
            has_fn = getattr(self.service.store, 'has_session_delegations', None)
            if not (callable(has_fn) and has_fn(self.parent.session)):
                return ()
            return tuple(n for n in subagent_tools if n != 'subagent_run' or self.mode != 'auto')

        return PluginSpec(
            self.id,
            tools=self.tools(),
            bind=self.bind,
            approval_children=self.approval_children,
            lifecycle=Lifecycle(self.request_stop, self.finish_run, self.close),
            tool_groups=(
                ToolGroupSpec(
                    'subagents',
                    '启动与管理受限子代理（research/general）并行调研、审校与实施交付',
                    subagent_tools,
                    core_tools=_core_subagents,
                    auto_activate=_auto_subagents,
                    advertise=lambda: False,
                    enabled=lambda: self.mode != 'off',
                ),
            ),
            hooks=(
                HookBinding(HookSpec('delegation.facts', ('model.before_request',),
                    capabilities=frozenset({'Inject'})), before_request, frozenset({'Inject'})),
                HookBinding(HookSpec('delegation.finish', ('run.before_finish',),
                    capabilities=frozenset({'Continue'})), before_finish, frozenset({'Continue'})),
            ),
        )

    def approval_children(self):
        if self.host is None:
            return ()
        return tuple(c for ident, c in self.host.controllers.items()
                     if ident in self.host.tasks and not self.host.tasks[ident].done())

    def tools(self):
        ident = {'type': 'string', 'minLength': 1, 'maxLength': 128}
        def schema(properties, required=()):
            return {'type': 'object', 'properties': properties, 'required': list(required),
                    'additionalProperties': False}
        directory_context = schema({
            'workspace': {'type': 'string', 'minLength': 1, 'maxLength': 512},
            'access_paths': {'type': 'array', 'maxItems': 64,
                             'items': schema({'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                                              'mode': {'type': 'string', 'enum': ['read', 'write']}},
                                             ['path', 'mode'])},
            'results_dir': {'type': ['string', 'null'], 'minLength': 1, 'maxLength': 512}})
        project_binding = ('Pass work_attempt_id to bind a project worktree. '
                           if self.has_work_context else '')
        effective_can_write = True if self._can_write is None else self._can_write
        effective_can_execute = bool(
            self.service.allow_execution and effective_can_write
            and (True if self._can_execute is None else self._can_execute)
        )
        if not effective_can_write:
            role_enum = ['research']
            mode_enum = ['readonly']
        elif effective_can_execute:
            role_enum = ['research', 'general']
            mode_enum = ['readonly', 'writable', 'execute']
        else:
            role_enum = ['research', 'general']
            mode_enum = ['readonly', 'writable']
        from nova.subagent_scenarios import enabled_scenarios
        from nova.tools.web_research import is_web_search_enabled
        has_web_research = (
            is_web_search_enabled(self.service.config_dir)
            and not ({'web_search', 'web_fetch', 'web_map'} <= self._denied_tools)
        )
        active_scenarios = enabled_scenarios(
            self.scenarios, can_write=effective_can_write, has_web_research=has_web_research,
        )
        scenario_ids = [s['id'] for s in active_scenarios]
        scenario_prop = (
            {'scenario': {'type': 'string', 'enum': scenario_ids}}
            if scenario_ids else {}
        )
        from nova.tools.trust import bind_tools
        role_summary = 'role=research (read-only)' if not effective_can_write else 'role=research (read-only) or general'
        worktree_props = (
            {
                'work_attempt_id': ident,
                'task_card': schema({key: {'type': 'string', 'maxLength': 8000} for key in
                    ('goal', 'inputs', 'scope', 'exclusions', 'outputs', 'criteria', 'verification', 'stop_conditions', 'handoff')}),
            }
            if self.has_work_context else {}
        )
        return bind_tools([
            Tool('subagent_run', self.launch, may_have_effect=False, concurrent_safe=True,
                 description=f'Start an isolated subagent ({role_summary}; {project_binding}'
                             'foreground by default, parallel when multiple calls are issued in one turn). '
                             'Write a self-contained task.',
                 schema=schema({'task': {'type': 'string', 'minLength': 1, 'maxLength': 16000},
                                'summary': {'type': 'string', 'maxLength': 60,
                                            'description': '3-8 word task label.'},
                                'role': {'type': 'string', 'enum': role_enum},
                                **scenario_prop,
                                'mode': {'type': 'string', 'enum': mode_enum},
                                'background': {'type': 'boolean',
                                               'description': 'False waits for report; True runs in background.'},
                                **worktree_props,
                                'directory_context': directory_context,
                                }, ['task']),
                 guidance=guidance(self.mode, self.profile, self.limits,
                                   scenarios=active_scenarios,
                                   allow_worktree=self.has_work_context,
                                   allow_execution=effective_can_execute,
                                   can_write=effective_can_write,
                                   has_web_research=has_web_research)),
            Tool('subagent_send', self.send, may_have_effect=False,
                 description='Send a follow-up to an owned worker (steer active or resume finished same-run worker), '
                             'revise directory_context, or answer a pending question (envelope_id + text/option_id).',
                 guidance=('运行中或同 Run 已完成的子代理可用 subagent_send 纠偏或保留原上下文续聊（Resume）；'
                           '代答子代理提问传 envelope_id（加 text 或 option_id）。',),
                 schema=schema({'delegation_id': ident,
                                'text': {'type': 'string', 'minLength': 1, 'maxLength': 16000},
                                'envelope_id': ident,
                                'option_id': ident,
                                'background': {'type': 'boolean'},
                                'directory_context': directory_context}, ['delegation_id'])),
            Tool('subagent_wait', self.wait, may_have_effect=False, concurrent_safe=True,
                 description='Wait for active background workers (wait=true default) or read bounded output/evidence pages (view="output"|"evidence").',
                 guidance=('结束前确保活跃后台子代理已 subagent_wait 或 subagent_stop；优先阻塞等待（wait=true），勿用 wait=false 反复轮询；'
                           '仅缺证据细节时再按 subagent_wait(delegation_id, view="output"|"evidence", offset, limit) 分页回读。',),
                 schema=schema({'delegation_id': ident,
                                'wait': {'type': 'boolean'},
                                'view': {'type': 'string', 'enum': ['output', 'evidence']},
                                'offset': {'type': 'integer', 'minimum': 0},
                                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 6000}})),
            Tool('subagent_stop', self.stop, may_have_effect=False,
                 description='Cancel and settle one owned worker, including a queued worker; stops further execution only and does not roll back already-executed actions.',
                 schema=schema({'delegation_id': ident}, ['delegation_id']))], 'bookkeeping')



def configured_delegation(args, store, *, protected_paths=(), context_factory=None, work_context=None,
                          tool_result_view=None, allow_execution=None, config_dir=None,
                          file_scope='workspace', trusted_paths=(), codegraph=None, main_spec=None,
                          scenarios=None, memory_dir=None, session_models=None, run_timeout=None,
                          can_write=None, can_execute=None, role_models=None):
    """Validate a separately selected profile (or follow main_spec); defer credentials/network."""
    selected = getattr(args, 'subagent_model', None)
    raw_mode = getattr(args, 'subagent_mode', None)
    mode = validate_mode(raw_mode or 'auto')
    if mode == 'off':
        return None
    from nova.capabilities import RuntimeCapabilities
    caps = RuntimeCapabilities.from_namespace(args)
    resolved_config_dir = Path(config_dir).resolve() if config_dir is not None else caps.config_dir
    pin_model = False
    if selected:
        from nova.model.profiles import load_model_config
        from nova.model.resolve import resolve_model
        spec = resolve_model(load_model_config(resolved_config_dir), profile_id=selected, purpose='subagent')
        pin_model = True
    elif raw_mode == 'auto' and main_spec is not None:
        spec = main_spec
    else:
        if raw_mode == 'auto':
            raise ValueError('--subagent-mode requires --subagent-model')
        return None
    from nova.model.context_optimizer import resolve_context_optimizer
    optimizer = (resolve_context_optimizer(tool_result_view) if tool_result_view is not None else
                 resolve_context_optimizer(getattr(args, 'tool_result_view', 'off'),
                                           plugins=getattr(args, 'context_plugins', None)))
    effective_timeout = (
        run_timeout
        if isinstance(run_timeout, (int, float)) and not isinstance(run_timeout, bool) and run_timeout > 0
        else (caps.run_timeout if run_timeout is None else None)
    )
    return delegation_for_spec(store, spec, protected_paths=protected_paths, mode=mode,
                               tool_result_view=optimizer,
                               allow_execution=(caps.subagent_host_execute
                                                if allow_execution is None else allow_execution),
                               context_factory=context_factory, work_context=work_context,
                               config_dir=resolved_config_dir,
                               file_scope=file_scope, trusted_paths=trusted_paths, codegraph=codegraph,
                               scenarios=scenarios, memory_dir=memory_dir, pin_model=pin_model,
                               session_models=(session_models if session_models is not None
                                               else caps.session_models),
                               run_timeout=effective_timeout,
                               can_write=can_write, can_execute=can_execute,
                               role_models=(role_models if role_models is not None
                                            else getattr(args, 'subagent_role_models', None)))


def delegation_for_spec(store, spec, *, protected_paths=(), mode='auto', allow_execution=False,
                        context_factory=None, work_context=None, tool_result_view=None, config_dir=None,
                        file_scope='workspace', trusted_paths=(), codegraph=None, scenarios=None,
                        memory_dir=None, pin_model=False, session_models=None, run_timeout=None,
                        can_write=None, can_execute=None, role_models=None):
    """Compose from a frozen, host-selected model without reading credentials."""
    from copy import deepcopy
    from nova.model.context_optimizer import resolve_context_optimizer
    from nova.model.resolve import ResolvedModel
    from nova.subagent_scenarios import load_scenarios, validate_scenarios
    optimizer = resolve_context_optimizer(tool_result_view)
    resolved_scenarios = load_scenarios(config_dir) if scenarios is None else validate_scenarios(list(scenarios))

    def _make_factory(target_spec):
        frozen = deepcopy(target_spec)

        def _factory():
            from nova.model.adapters import make_adapter
            return make_adapter(deepcopy(frozen), tool_result_view=optimizer)

        return _factory

    default_profile = WorkerProfile('default', spec.profile_id)
    default_factory = _make_factory(spec)
    extra_profiles = []
    model_factories = {default_profile.id: default_factory}
    model_specs = {default_profile.id: deepcopy(spec)}
    allowed_session_models = set(session_models) if session_models is not None else None

    if not pin_model:
        loaded_cfg = None
        if config_dir is not None:
            try:
                from nova.model.profiles import load_model_config
                loaded_cfg = load_model_config(config_dir)
            except Exception:
                loaded_cfg = None

        explicit_roles = dict(role_models or {})
        for role_name in ('research', 'general'):
            cand = explicit_roles.get(role_name)
            if cand is None and loaded_cfg is not None:
                cand = loaded_cfg.selection.get(f'subagent_{role_name}')
                if cand is None and spec.profile_id == loaded_cfg.selection.get('main'):
                    cand = loaded_cfg.selection.get('subagent')
            if cand is None:
                continue
            if isinstance(cand, ResolvedModel):
                role_spec = cand
            elif isinstance(cand, str) and cand.strip() and loaded_cfg is not None:
                cand_id = cand.strip()
                if allowed_session_models is not None and cand_id not in allowed_session_models:
                    logger.warning('Role %s model %r is outside session_models; falling back to default',
                                   role_name, cand_id)
                    continue
                try:
                    from nova.model.resolve import resolve_model
                    role_spec = resolve_model(loaded_cfg, profile_id=cand_id, purpose=f'subagent_{role_name}')
                except Exception as exc:
                    logger.warning('Role %s model %r could not be resolved (%s); falling back to default',
                                   role_name, cand_id, exc)
                    continue
            else:
                continue
            if allowed_session_models is not None and role_spec.profile_id not in allowed_session_models:
                logger.warning('Role %s model %r is outside session_models; falling back to default',
                               role_name, role_spec.profile_id)
                continue
            if role_spec.profile_id == spec.profile_id:
                continue
            rpid = f'role:{role_name}'
            extra_profiles.append(WorkerProfile(rpid, role_spec.profile_id))
            model_factories[rpid] = _make_factory(role_spec)
            model_specs[rpid] = deepcopy(role_spec)

        if loaded_cfg is not None:
            seen_models = {spec.profile_id}
            for item in resolved_scenarios:
                sc_model = item.get('model') if item.get('enabled', True) else None
                if not sc_model or sc_model in seen_models:
                    continue
                if allowed_session_models is not None and sc_model not in allowed_session_models:
                    logger.warning('Scenario %s model %r is outside session_models; falling back to default',
                                   item.get('id'), sc_model)
                    continue
                try:
                    from nova.model.resolve import resolve_model
                    sc_spec = resolve_model(loaded_cfg, profile_id=sc_model, purpose='subagent')
                except Exception as exc:
                    logger.warning('Scenario %s model %r could not be resolved (%s); falling back to default',
                                   item.get('id'), sc_model, exc)
                    continue
                seen_models.add(sc_model)
                pid = 'scenario:' + sc_spec.profile_id
                extra_profiles.append(WorkerProfile(pid, sc_spec.profile_id))
                model_factories[pid] = _make_factory(sc_spec)
                model_specs[pid] = deepcopy(sc_spec)

    return DelegationTools(store, default_profile, default_factory,
                           protected_paths=protected_paths, mode=mode, allow_execution=allow_execution,
                           model_spec=deepcopy(spec), model_specs=model_specs,
                           extra_profiles=extra_profiles, model_factories=model_factories,
                           scenarios=resolved_scenarios,
                           context_factory=context_factory, work_context=work_context,
                           config_dir=config_dir, file_scope=file_scope, trusted_paths=trusted_paths,
                           codegraph=codegraph, memory_dir=memory_dir, pin_model=pin_model,
                           run_timeout=run_timeout, can_write=can_write, can_execute=can_execute)
