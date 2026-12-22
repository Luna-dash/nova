"""Host-only delegation authorization; not a scheduler or shared budget.

Profiles and parent capabilities are supplied by trusted application code, never
by model tool arguments. Keep the Store's global admission gate in place.
"""
from dataclasses import asdict, dataclass
import json
from pathlib import Path

from nova.core.controller import Controller
from nova.core.hooks import Continue, DenyTool, HookSpec, Inject, Pass, Pause
from nova.worker_guidance import worker_guidance
from nova.prompt import assemble
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


CORE_READ_TOOLS = frozenset({'list_files', 'file_read', 'search_text'})
READ_TOOLS = frozenset({'list_files', 'file_read', 'search_text', 'output_read'})
WEB_RESEARCH_TOOLS = frozenset({'web_search', 'web_fetch', 'web_map'})
CODEGRAPH_TOOLS = frozenset({'code_navigate'})


@dataclass(frozen=True)
class WorkerProfile:
    id: str
    model_profile: str
    revision: str = '1'
    max_steps: int = 50
    execution_timeout: float = 600.0
    tool_batch_chars: int = 12000
    hard_max_steps: int = 0
    hard_timeout: float = 0

    def __post_init__(self):
        import math
        if any(not isinstance(s, str) or not s.strip()
               for s in (self.id, self.model_profile, self.revision)):
            raise ValueError('Profile identity must be nonempty')
        if (type(self.max_steps) is not int or not 1 <= self.max_steps <= 100
                or type(self.tool_batch_chars) is not int
                or not 1 <= self.tool_batch_chars <= 100000
                or type(self.execution_timeout) not in (int, float)
                or not math.isfinite(self.execution_timeout)
                or not 0 < self.execution_timeout <= 3600):
            raise ValueError('Invalid worker limits')
        if (type(self.hard_max_steps) is not int or self.hard_max_steps < 0
                or isinstance(self.hard_timeout, bool)
                or not isinstance(self.hard_timeout, (int, float))
                or not math.isfinite(self.hard_timeout) or self.hard_timeout < 0):
            raise ValueError('Invalid explicit worker budget')


# Source compatibility for host integrations; execution mode is a policy, not a profile type.
ReadonlyProfile = WorkerProfile


class DelegationService:
    def __init__(self, store, profiles, *, parent_tools, budget_scope, protected_paths=(),
                 allow_execution=False, work_context=None, context_factory=None, model_spec=None,
                 model_specs=None, scenarios=(), config_dir=None, file_scope='workspace',
                 trusted_paths=(), codegraph=None, memory_dir=None, denied_tools=()):
        """Callbacks are synchronous, host-owned, and called on the Store loop.

        budget_scope(root_run_id) identifies an existing host scope; this module
        records its identity only, and does NOT reserve/enforce aggregate spend.
        parent_tools(session_id) returns currently permitted tool names, not the
        child's advertised tools or model claims. No parent path grants inherit.
        """
        self.store = store
        self.context_factory = context_factory
        from copy import deepcopy
        self.model_spec = deepcopy(model_spec)
        self.model_specs = {k: deepcopy(v) for k, v in (model_specs or {}).items()}
        self.scenarios = tuple(deepcopy(item) for item in (scenarios or ()))
        from nova.delegation.context import NoWorkContext
        self.work_context = work_context if work_context is not None else NoWorkContext()
        profiles = tuple(profiles)
        if any(not isinstance(p, WorkerProfile) for p in profiles):
            raise ValueError('Only worker profiles are supported')
        self.profiles = {p.id: p for p in profiles}
        if len(self.profiles) != len(profiles):
            raise ValueError('Duplicate worker profile')
        self.allow_execution = bool(allow_execution)
        self.parent_tools = parent_tools
        self.budget_scope = budget_scope
        self.protected_paths = tuple(Path(p).resolve() for p in protected_paths)
        self.memory_dir = Path(memory_dir).resolve() if memory_dir is not None else None
        self.denied_tools = frozenset(denied_tools or ())
        self.config_dir = Path(config_dir).resolve() if config_dir is not None else None
        if file_scope not in ('workspace', 'trusted_paths', 'full'):
            raise ValueError('Invalid delegation file_scope')
        self.file_scope = file_scope
        self.trusted_paths = tuple(str(p) for p in (trusted_paths or ()) if str(p).strip())
        self.codegraph = codegraph

    def create(self, *, origin_run_id, origin_call_id, task, profile, mode=None, role=None,
               scenario=None, write_paths=None, task_card=None, work_attempt_id=None,
               directory_context=None):
        """Authorize a dispatched subagent_run, then atomically freeze storage."""
        worker = self.profiles.get(profile)
        if worker is None:
            raise ValueError('Unknown worker profile')
        call = self.store.db.execute(
            'SELECT c.*,s.run_id FROM calls c JOIN steps s ON s.id=c.step_id WHERE c.id=?',
            (origin_call_id,)).fetchone()
        expected_args = {'task': task}
        if call is not None:
            actual_args = json.loads(call['args_json'])
            if 'profile' in actual_args:  # legacy recorded calls only
                expected_args['profile'] = profile
            for key, value in (('task_card', task_card), ('work_attempt_id', work_attempt_id),
                               ('directory_context', directory_context), ('role', role),
                               ('scenario', scenario)):
                if key in actual_args:
                    expected_args[key] = value
            if 'mode' in actual_args:
                expected_args['mode'] = mode
            if 'write_paths' in actual_args:
                expected_args['write_paths'] = write_paths
            if 'summary' in actual_args and isinstance(actual_args['summary'], str):
                expected_args['summary'] = actual_args['summary']
            if 'background' in actual_args and isinstance(actual_args['background'], bool):
                expected_args['background'] = actual_args['background']
        if (call is None or call['run_id'] != origin_run_id
                or call['tool_name'] != 'subagent_run'
                or json.loads(call['args_json']) != expected_args):
            raise ValueError('Delegation does not match its originating tool call')
        existing = self.store.db.execute(
            'SELECT id FROM delegations WHERE origin_call_id=?', (origin_call_id,)).fetchone()
        if existing:
            record = self.store.delegation(existing['id'])
            if record['profile_snapshot'] != asdict(worker):
                raise ValueError('Worker profile changed since delegation creation')
            # Retry must not expand/recompute the frozen grant after policy changes.
            return record
        parent = self.store.run(origin_run_id)
        if (parent['status'] != 'running' or call['state'] != 'dispatch_intent'
                or self.store.db.execute('SELECT 1 FROM delegations WHERE child_session_id=?',
                                         (parent['session_id'],)).fetchone()):
            raise ValueError('Only a dispatched root call may delegate')
        scenario_obj = None
        if scenario is not None:
            from nova.subagent_scenarios import find_scenario
            scenario_obj = find_scenario(self.scenarios, scenario)
            if scenario_obj is None or not scenario_obj.get('enabled', True):
                raise ValueError(f'Unknown or disabled subagent scenario: {scenario}')
            if role is not None and role != scenario_obj['base']:
                raise ValueError(
                    f'Scenario {scenario} requires role={scenario_obj["base"]}, got role={role}'
                )
            role = scenario_obj['base']
        from nova.worker_guidance import BUILTIN_ROLES
        if role is not None and role not in BUILTIN_ROLES:
            raise ValueError('Invalid worker role; use research or general')
        available = frozenset(self.parent_tools(parent['session_id'])) - self.denied_tools
        effective_mode = mode
        if effective_mode is None:
            if role == 'general':
                effective_mode = 'execute' if (self.allow_execution and 'code_run' in available) else 'writable'
            else:
                effective_mode = 'readonly'
        if effective_mode not in ('readonly', 'writable', 'execute', 'file_write', 'host_execute'):
            raise ValueError('Invalid worker task mode; use readonly, writable, or execute')
        if role == 'research' and effective_mode != 'readonly':
            raise ValueError(f'Role research is read-only and cannot use mode={effective_mode}')
        if role == 'general' and effective_mode == 'readonly':
            raise ValueError('Role general requires writable or execute mode; use research for readonly')
        if effective_mode != 'file_write' and write_paths:
            raise ValueError('write_paths require legacy file_write mode; writable uses directory_context')
        # code_run already grants the parent filesystem authority. Workers use bounded
        # file tools instead; they need not inherit arbitrary execution unless execute/host_execute is requested.
        writable = effective_mode in ('writable', 'execute')
        if writable and not available & {'code_run', 'file_write', 'file_patch'}:
            raise ValueError('Writable delegation requires parent write authority')
        inherited = (available | (READ_TOOLS if 'code_run' in available else frozenset())) - self.denied_tools
        executing = effective_mode in ('host_execute', 'execute')
        if executing and (not self.allow_execution or 'code_run' not in available):
            raise ValueError('Host execution requires explicit host and parent code_run permission')
        copy = self.work_context.prepare(work_attempt_id, effective_mode)
        grants = []
        if effective_mode == 'file_write':
            from nova.delegation.access import freeze_paths
            if not {'file_write', 'file_patch'} & available:
                raise ValueError('Parent has not enabled file writing')
            workspace = copy['root'] if copy else self.store.session_info(parent['session_id'])['workspace']
            grants = freeze_paths(workspace, write_paths, self.protected_paths)
        base_reads = (READ_TOOLS & inherited) - self.denied_tools
        if not (base_reads & CORE_READ_TOOLS):
            base_reads = frozenset()
        write_grant = (
            (frozenset({'file_write', 'file_patch'}) - self.denied_tools)
            if (writable and 'code_run' in available)
            else ((frozenset({'file_write', 'file_patch'}) & available) - self.denied_tools
                  if (writable or grants) else frozenset())
        )
        workspace_tools = base_reads | write_grant
        if executing and 'code_run' not in self.denied_tools:
            workspace_tools = workspace_tools | {'code_run'}
        if not (workspace_tools - {'output_read'}):
            raise ValueError('Parent grants no permitted worker tools')
        if 'output_read' in inherited:
            workspace_tools = workspace_tools | {'output_read'}
        web_tools = (WEB_RESEARCH_TOOLS & inherited) - self.denied_tools
        cg_tools = (CODEGRAPH_TOOLS & inherited) - self.denied_tools
        allowed = sorted(workspace_tools | web_tools | cg_tools)
        policy = {'version': 1, 'tools': allowed, 'write': False,
                  'delegate': False, 'ask_user': False, 'external_paths': False}
        if grants:
            policy.update(version=2, write=True, mode=effective_mode, write_paths=grants)
        elif effective_mode == 'execute':
            policy.update(version=5, tools=allowed, write=True, mode='execute', host_execute=True,
                          external_paths=True)
        elif writable:
            policy.update(version=4, write=True, mode='writable', external_paths=True)
        elif executing:
            policy.update(version=3, tools=allowed, mode='host_execute', host_execute=True,
                          external_paths=True)
        scope = self.budget_scope(origin_run_id)
        with self.store.transaction():
            ident = self.store.create_delegation(
                origin_run_id=origin_run_id, origin_call_id=origin_call_id, task=task,
                profile_snapshot=asdict(worker), effective_policy=policy, budget_scope_id=scope)
            self.work_context.bind(work_attempt_id, ident, copy)
            from nova.delegation.directories import resolve, persist
            record = self.store.delegation(ident)
            value = resolve(self, record, {} if directory_context is None else directory_context,
                            copy_root=copy['root'] if copy else None)
            if effective_mode == 'file_write' and value['workspace'] != workspace:
                raise ValueError('file_write workspace is bound to frozen write_paths; share additional paths instead')
            persist(self, record, value, call_id=origin_call_id)
            card = dict(task_card or {})
            card.update(self.work_context.task_card(work_attempt_id))
            if card:
                self.store.freeze_delegation_snapshot(ident, 'task_card', json.dumps(card, ensure_ascii=False))
            if role:
                self.store.freeze_delegation_snapshot(ident, 'role', role)
            if scenario_obj is not None:
                frozen_scenario = {
                    'id': scenario_obj['id'],
                    'name': scenario_obj['name'],
                    'base': scenario_obj['base'],
                    'prompt': scenario_obj['prompt'],
                }
                self.store.freeze_delegation_snapshot(
                    ident, 'scenario', json.dumps(frozen_scenario, ensure_ascii=False))
        return self.store.delegation(ident)

    def _resolved(self, ident):
        record = self.store.delegation(ident)
        snapshot = record['profile_snapshot']
        worker = self.profiles.get(snapshot.get('id'))
        if worker is None or snapshot != asdict(worker):
            raise ValueError('Frozen worker profile is unavailable or changed')
        policy = record['effective_policy']
        tools = policy.get('tools')
        if (not isinstance(tools, list) or not tools or tools != sorted(set(tools))
                or not set(tools) <= (READ_TOOLS | WEB_RESEARCH_TOOLS | CODEGRAPH_TOOLS
                                      | {'file_write', 'file_patch', 'code_run'})
                or not self._valid_policy(policy, tools)):
            raise ValueError('Unsupported worker policy')
        self._check_workspace(record)
        return record, worker, frozenset(tools)

    @staticmethod
    def _valid_policy(policy, tools):
        from nova.delegation.access import valid_policy
        return valid_policy(policy, tools)

    def _check_workspace(self, record):
        from nova.delegation.directories import current, validate
        value = current(self.store, record)
        if value is None:
            raise ValueError('Delegated directory context is missing; create a new subtask')
        validate(self, record, value)

    def make_controller(self, ident, model, *, on_question=None, project_rules=None, pinned_memories=(), on_report=None,
                        approval_mode="deny", on_approval=None):
        """Model is host-resolved for the frozen model_profile (caller owns it).

        This intentionally bypasses the general runtime factory: no memory writes,
        history access, arbitrary commands, approvals or delegation; questions require a host callback.
        It still runs the one existing Controller and Store execution protocol.
        """
        record, worker, allowed = self._resolved(ident)
        child_session_id = record['child_session_id']
        tools = [t for t in workspace_tools(denied_paths=self.protected_paths)
                 if t.name in allowed]
        if 'output_read' in allowed:
            from nova.tools.output import output_tools
            tools.extend(output_tools(self.store, child_session_id))
        worker_plugins = []
        if allowed & CODEGRAPH_TOOLS:
            from nova.tools.codegraph import codegraph_plugin
            parent_session = self.store.run(record['origin_run_id'])['session_id']
            cg_avail = (lambda: self.codegraph.ready(parent_session)) if self.codegraph is not None else None
            worker_plugins.append(codegraph_plugin(denied_paths=self.protected_paths, available=cg_avail))
        if allowed & WEB_RESEARCH_TOOLS:
            from nova.tools.output import OutputCapture
            from nova.tools.web_research import web_search_plugin
            web_capture = (
                (lambda call_id: OutputCapture(self.store, child_session_id, call_id))
                if 'output_read' in allowed else None
            )
            worker_plugins.append(web_search_plugin(
                self.config_dir,
                capture_factory=web_capture,
                has_browser=False,
                allowed_tools=allowed,
            ))
        executing = record['effective_policy'].get('host_execute', False)
        if executing:
            if not self.allow_execution:
                raise ValueError('Host execution is disabled')
            from nova.tools.execution import execution_tools
            from nova.tools.output import OutputCapture
            def execution_access():
                self._check_workspace(record)
                parent_session = self.store.run(record['origin_run_id'])['session_id']
                if not self.allow_execution or 'code_run' not in self.parent_tools(parent_session):
                    raise ValueError('Host or parent revoked worker execution access')
            capture_factory = (
                (lambda call_id: OutputCapture(self.store, child_session_id, call_id))
                if 'output_read' in allowed else None
            )
            tools.extend(execution_tools(denied_paths=self.protected_paths,
                                         capture_factory=capture_factory,
                                         access_check=execution_access))
        writable = record['effective_policy'].get('write', False)
        if writable:
            from nova.delegation.access import scope_check
            from nova.tools.files import file_tools
            grants = record['effective_policy'].get('write_paths')
            check = scope_check(grants, lambda: self.protected_paths) if grants else None
            tools.extend(t for t in file_tools(denied_paths=self.protected_paths, access_check=check)
                         if t.name in allowed)
        from nova.core.plugins import HookBinding, PluginSpec
        bindings = []

        # Checkpoints preserve the child identity, Run, context and in-flight work.
        # Host facts are durable even if the next model request is slow or fails.
        from nova.tools.registry import Tool
        report_due = None
        last_report_step = -2
        checkpoint_step = 0

        async def progress(args, ctx):
            nonlocal report_due, last_report_step
            receipt = self.store.send_delegation_message(
                ident, source_run_id=ctx.run_id, kind='progress', text=args['text'],
                dedup_key='worker-progress:' + ctx.call_id)
            report_due = None
            last_report_step = checkpoint_step + 1
            if on_report:
                on_report()
            return {'envelope_id': receipt['input_id'], 'delivery': 'accepted_not_observed'}

        from nova.tools.trust import bind_approval
        progress_tool = bind_approval(Tool('subagent_progress', progress, may_have_effect=False,
                               description='Report findings, evidence, remaining work and next action; then continue the same task.',
                               schema={'type': 'object', 'properties': {
                                   'text': {'type': 'string', 'minLength': 1, 'maxLength': 16000}},
                                   'required': ['text'], 'additionalProperties': False}), 'bookkeeping')

        registry = Registry(tools)

        async def checkpoint(run, payload):
            nonlocal report_due, checkpoint_step
            checkpoint_step = payload['steps']
            # Do not count the reporting request itself as fresh research work.
            if payload['steps'] <= last_report_step:
                return
            if report_due is None:
                report_due = payload['ordinal']
            self.store.send_delegation_message(
                ident, source_run_id=run, kind='progress',
                text=json.dumps({'status': 'checkpoint', 'continuing': True, **payload}),
                dedup_key='worker-checkpoint:' + str(payload['ordinal']))
            if on_report:
                on_report()

        async def reporting(event, ctx):
            if report_due is None:
                return Pass()
            text = ('已到执行检查点，不是任务终止或重新派工。先调用subagent_progress，汇报已完成、'
                    '可定位证据、剩余工作/阻塞与下一步，然后在同一任务继续直到完成。'
                    '进度消息不是完成证明，不得因检查点把未完成任务宣称完成。')
            if event.name == 'model.before_request':
                return Inject('checkpoint:' + str(report_due), text)
            if event.name == 'run.before_finish':
                return Continue('checkpoint-finish:' + event.boundary, text)
            return (Pass() if event.payload.get('tool') == 'subagent_progress' else
                    DenyTool('Checkpoint report required: call subagent_progress first'))

        bindings.append(HookBinding(HookSpec('worker_reporting',
                               ('model.before_request', 'tool.before_execute', 'run.before_finish'),
                               order=1, capabilities=frozenset({'Inject', 'Continue', 'DenyTool'})),
                       reporting, granted=frozenset({'Inject', 'Continue', 'DenyTool'})))

        async def guard(event, ctx):
            self._check_workspace(record)
            parent_session = self.store.run(record['origin_run_id'])['session_id']
            available = frozenset(self.parent_tools(parent_session)) - self.denied_tools
            inherited = (available | (READ_TOOLS if 'code_run' in available else frozenset())) - self.denied_tools
            if record['effective_policy'].get('mode') in ('writable', 'execute') and 'code_run' in available:
                inherited |= ({'file_write', 'file_patch'} - self.denied_tools)
            current = allowed & inherited
            if event.name == 'model.before_request':
                return Pass() if (current - {'output_read'}) else Pause('Parent revoked worker tool access')
            return (Pass() if event.payload.get('tool') in current or
                    event.payload.get('tool') == 'subagent_progress' else
                    DenyTool('Parent no longer permits this worker tool'))

        bindings.append(HookBinding(HookSpec('worker_access',
                               ('model.before_request', 'tool.before_execute'),
                               failure_mode='pause', capabilities=frozenset({'Pause', 'DenyTool'})),
                       guard, granted=frozenset({'Pause', 'DenyTool'})))
        origin = self.store.db.execute('SELECT args_json FROM calls WHERE id=?',
                                       (record['origin_call_id'],)).fetchone()
        origin_args = json.loads(origin['args_json']) if origin else {}
        frozen_card = self.store.delegation_snapshot(ident, 'task_card')
        card = json.loads(frozen_card) if frozen_card else origin_args.get('task_card')
        role = self.store.delegation_snapshot(ident, 'role') or origin_args.get('role')
        summary = origin_args.get('summary') if isinstance(origin_args.get('summary'), str) else None
        frozen_scenario = self.store.delegation_snapshot(ident, 'scenario')
        scenario_data = json.loads(frozen_scenario) if frozen_scenario else None
        info = self.store.session_info(record['child_session_id'])
        context_factory = self.context_factory
        effective_model_spec = self.model_specs.get(worker.id, self.model_spec)
        context_manager = context_factory(info['id'], model, effective_model_spec) if context_factory else None
        effective_approval = approval_mode if writable or executing else 'deny'

        import platform
        from nova.capability_prompts import path_prompts
        from nova.core.plugins import PromptContribution
        from nova.delegation.directories import current as current_directories
        prompts = path_prompts()
        if effective_approval == 'trusted':
            from nova.core.guardrail import TRUSTED_APPROVAL_GUIDANCE
            prompts += (PromptContribution('trusted_approval', TRUSTED_APPROVAL_GUIDANCE),)

        # Deliver per-task volatile metadata (directory_context with results_dir/revision,
        # focus summary, task_card, and user pinned memories) as a user-role context delta
        # rather than splicing into system blocks[1], keeping blocks[1] cache-identical across
        # parallel sibling workers of the same role + scenario and keeping memory data in user role.
        pinned_payload = []
        for item in (pinned_memories or ())[:6]:
            title = str(item.get('title') or item.get('id') or '').strip()
            raw_body = str(item.get('body') or '').strip()
            if raw_body:
                body = (raw_body[:600] + '…') if len(raw_body) > 600 else raw_body
                pinned_payload.append({'title': title, 'body': body} if title else {'body': body})

        store_ref = self.store
        record_ref = record

        class _WorkerContextContributor:
            id = 'worker.context'

            def snapshots(self, run, *, trimmed_seq=None):
                last_ctx = None
                for payload in store_ref.session_runtime_injections(run, trimmed_seq=trimmed_seq):
                    if 'worker_initial_context' in payload:
                        last_ctx = payload['worker_initial_context']
                dirs = current_directories(store_ref, record_ref)
                current_ctx = {}
                if dirs is not None:
                    current_ctx['directory_context'] = dirs
                if isinstance(summary, str) and summary.strip():
                    current_ctx['focus'] = summary.strip()
                if isinstance(card, dict) and card:
                    current_ctx['task_card'] = card
                if pinned_payload:
                    current_ctx['pinned_memories'] = pinned_payload
                if not current_ctx or current_ctx == last_ctx:
                    return []
                return [{
                    'message': {'role': 'user', 'content': {'worker_context': current_ctx}},
                    'source': {'worker_initial_context': current_ctx},
                }]

        def prompt_factory(_schemas, guidance):
            guidance += (('bounded_worker', (worker_guidance(
                executing=executing, writable=writable, role=role,
                scenario=scenario_data),)),)
            return assemble(self.store.workspace(info['id']), platform.system(),
                            project_rules=project_rules, guidance=guidance,
                            file_scope='workspace')

        worker_batch_chars = worker.tool_batch_chars
        if (worker_batch_chars == 12000 and context_manager is not None
                and getattr(getattr(context_manager, 'budget', None), 'trigger', 80000) > 80000):
            scale = min(2.5, max(1.0, context_manager.budget.trigger / 80000.0))
            worker_batch_chars = min(100000, int(round(worker_batch_chars * scale)))

        return Controller(
            self.store, info['id'], model, registry, context_manager=context_manager, max_steps=worker.hard_max_steps,
            timeout=worker.hard_timeout, checkpoint_steps=worker.max_steps,
            checkpoint_interval=worker.execution_timeout, on_checkpoint=checkpoint,
            approval_mode=effective_approval,
            on_approval=on_approval,
            tool_batch_chars=worker_batch_chars, protected_paths=self.protected_paths,
            memory_dir=self.memory_dir,
            file_scope='workspace', trusted_paths=(),
            allow_questions=on_question is not None, on_question=on_question,
            prompt_environment=prompt_factory, plugins=(
                PluginSpec('worker.host', tools=(progress_tool,), hooks=bindings,
                           prompts=prompts, context=(_WorkerContextContributor(),)),
                *worker_plugins,
            ))
