"""Composition shared by one-shot and conversational foreground CLIs."""
from nova.core.limits import RunLimits, scale_tool_limits
from dataclasses import asdict, replace
import platform
from pathlib import Path

from nova.core.controller import Controller
from nova.prompt import ASK_USER_GUIDANCE, assemble
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


def compose_context(store, session, model, args, tool_result_view):
    from nova.context.manager import ContextManager
    from nova.context.note_builder import InProcessNoteBuilder
    from nova.model.adapters import context_meter
    config = getattr(model, 'config', None)
    main_spec = getattr(model, 'spec', None)
    output = config.max_tokens if config is not None else args.max_tokens
    if main_spec is not None and main_spec.output_reserve:
        output = main_spec.output_reserve
    from nova.context.offset import adjusted_budget, resolve_context_trigger
    from nova.personas import library_for
    session_info = store.session_info(session)
    budget_persona = library_for(store, args).get(session_info['persona_id'])
    resolved_trigger, trigger_source, legacy_offset, legacy_profile = resolve_context_trigger(
        args, budget_persona, main_spec)
    budget, budget_diagnostic = adjusted_budget(
        profile=legacy_profile,
        prepare=getattr(args, 'context_prepare', None),
        trigger=resolved_trigger,
        target=getattr(args, 'context_target', None),
        note=getattr(args, 'context_note', None),
        window=main_spec.context_window if main_spec is not None else getattr(args, 'context_window', 128000),
        output=output,
        safety=main_spec.context_safety if main_spec is not None else getattr(args, 'context_safety', 2048),
        offset=legacy_offset, source=trigger_source)
    builder = None
    if config is not None and not getattr(args, 'no_context_notes', False):
        note_timeout = getattr(args, 'note_timeout', 90)
        spec = getattr(model, 'compaction', None)
        if spec is None:
            raise ValueError('Note generation requires a resolved compaction model')
        cap = getattr(args, 'note_max_tokens', None)
        if cap is None:
            cap = spec.max_tokens
        spec = replace(spec, read_timeout=min(spec.read_timeout, note_timeout),
                       max_tokens=cap, output_reserve=max(spec.output_reserve, cap or 0))
        profile = {'resolved': asdict(spec), 'timeout': note_timeout,
                   'window': spec.context_window, 'safety': spec.context_safety,
                   'max_tokens': cap}
        alternatives = []
        for candidate in getattr(model, 'compaction_fallback', ()):
            candidate_cap = min(cap, candidate.max_tokens)
            candidate = replace(candidate, max_tokens=candidate_cap,
                                read_timeout=min(candidate.read_timeout, note_timeout))
            alternatives.append(asdict(candidate))
        if alternatives:
            profile['fallback'] = alternatives
        generation_limit = spec.generation_limit
        reserve = spec.output_reserve
        if (type(profile['window']) is not int or profile['window'] <= 0
                or (cap is not None and (type(cap) is not int or cap <= 0))
                or profile['window'] <= reserve + profile['safety']
                or profile['timeout'] <= 0
                or (cap is not None and generation_limit is not None and generation_limit < cap)):
            raise ValueError('Invalid note generation budgets')
        builder = InProcessNoteBuilder(profile, timeout=note_timeout)
    from nova.model.resolve import ResolvedModel
    from nova.model.transport import resolve_result_view, result_view_mode
    meter_cfg = config if config is not None else (main_spec if isinstance(main_spec, ResolvedModel) else None)
    manager = ContextManager(
        store, session, builder, budget=budget,
        meter=context_meter(meter_cfg, tool_result_view=tool_result_view),
        model_id=getattr(main_spec, 'model_id', None),
        result_view=result_view_mode(resolve_result_view(tool_result_view)),
    )
    manager.budget_diagnostic = budget_diagnostic
    return manager


def make_model(args, *, store=None, session=None):
    from nova.model.profiles import load_model_config
    from nova.model.resolve import resolve_model
    from nova.model.context_optimizer import resolve_context_optimizer
    tool_result_view = resolve_context_optimizer(
        getattr(args, 'tool_result_view', 'off'),
        plugins=getattr(args, 'context_plugins', None))
    config = load_model_config(args.config_dir)
    cli = getattr(args, 'cli_options', frozenset())
    supplied = {key: getattr(args, key) for key in
                ('max_tokens', 'timeout', 'read_timeout', 'context_safety', 'reasoning_effort') if key in cli}
    if 'no_usage' in cli:
        supplied['stream_usage'] = not args.no_usage

    class DeferredModel:
        # Queued tasks blocked by review need no credentials or provider client.
        client = None

        def __init__(self, spec):
            from nova.model.adapters import transport_config
            self.spec = spec
            self.config = transport_config(spec, tool_result_view=tool_result_view)

        def snapshot(self):
            if self.client is not None:
                return self.client.snapshot()
            from nova.model.adapters import snapshot_for_spec
            return snapshot_for_spec(self.spec, tool_result_view=tool_result_view)

        async def _get_client(self):
            if self.client is None:
                from nova.model.adapters import make_adapter
                self.client = make_adapter(self.spec, tool_result_view=tool_result_view)
            return self.client

        async def generate(self, request):
            from nova.model.context_optimizer import prepare_model_request
            request = prepare_model_request(
                request, optimizer=getattr(self, 'context_optimizer', None))
            return await (await self._get_client()).generate(request)

        async def aclose(self):
            if self.client is not None:
                await self.client.aclose()

    import json
    from nova.model.resolve import ResolvedModel
    selected = getattr(args, 'main_model', None)
    saved = None
    if store is not None and session is not None:
        from nova.personas import library_for
        info = store.session_info(session)
        persona = library_for(store, args).get(info['persona_id'])
        saved = json.loads(info['main_model_json']) if info['main_model_json'] else None
        if saved is not None:
            if selected is not None and selected != saved['profile_id']:
                raise ValueError('--main-model conflicts with the session model')
            selected = saved['profile_id']
        elif selected is None:
            selected = persona.model
    if saved is not None:
        main = ResolvedModel(**saved['spec'])
        from nova.model.profiles import ModelConfigError, _integer, _number
        updates = {key: supplied.get(key, getattr(main, key))
                   for key in ('max_tokens', 'context_safety', 'read_timeout')}
        _integer(updates['max_tokens'], 'max_tokens')
        _integer(updates['context_safety'], 'context_safety', minimum=0)
        updates['timeout'] = supplied.get('timeout', main.timeout)
        _number(updates['timeout'], 'timeout', exclusive=True)
        _number(updates['read_timeout'], 'read_timeout', exclusive=True)
        if main.max_output_tokens is not None and updates['max_tokens'] > main.max_output_tokens:
            raise ModelConfigError('request max_tokens exceeds session model max_tokens envelope')
        if main.context_window <= updates['max_tokens'] + updates['context_safety']:
            raise ModelConfigError('context_window must exceed output_reserve plus context_safety')
        parameters = dict(main.parameters)
        if 'stream_usage' in supplied and main.protocol == 'oai_chat':
            parameters['stream_usage'] = supplied['stream_usage']
        main = replace(main, **updates, output_reserve=updates['max_tokens'], parameters=parameters)
        from nova.model.thinking import Thinking, apply_thinking
        # A saved selection is authoritative. Only an explicit CLI intent may
        # replace it. Profile defaults are only used for a new selection.
        effort = supplied.get('reasoning_effort')
        main = apply_thinking(main, Thinking('effort', effort=effort) if effort is not None else Thinking())
    else:
        main = resolve_model(config, purpose='main', profile_id=selected, overrides=supplied)
    compaction = resolve_model(config, purpose='compaction')
    if store is not None and session is not None and saved is None:
        store.bind_main_model(session, {
            'profile_id': main.profile_id,
            'source': 'explicit' if getattr(args, 'main_model', None) else
                      'persona' if persona.model else 'global',
            'spec': asdict(main)})
    main_candidates = [resolve_model(config, name, purpose='main')
                       for name in config.fallback.get('main', []) if name != main.profile_id]
    model = DeferredModel(main)
    if main_candidates:
        from nova.model.fallback import FallbackModel
        model = FallbackModel([model, *(DeferredModel(spec) for spec in main_candidates)],
                              cooldown=config.fallback['cooldown'])
    model.binding_source = saved['source'] if saved is not None else (
        'explicit' if getattr(args, 'main_model', None) else
        'persona' if store is not None and session is not None and persona.model else 'global')
    model.compaction = compaction
    model.compaction_fallback = [resolve_model(config, name, purpose='compaction')
                                 for name in config.fallback.get('compaction', [])
                                 if name != compaction.profile_id]
    model.context_optimizer = tool_result_view
    model.tool_result_view = tool_result_view
    return model


def worker_context_factory(store, model, args):
    """Build child context from the host's frozen spec, never adapter attributes."""
    from types import SimpleNamespace
    parent_profile = getattr(getattr(model, 'spec', None), 'profile_id', None)
    def worker_context(child_session, worker_model, worker_spec):
        if worker_spec is None:
            raise ValueError('Worker context requires a resolved model spec')
        settings = SimpleNamespace(**vars(args))
        if parent_profile is not None and worker_spec.profile_id != parent_profile:
            raw_cli = frozenset(getattr(settings, 'cli_options', ()) or ())
            settings.cli_options = raw_cli - {'max_tokens', 'context_trigger', 'reasoning_effort'}
            if 'context_trigger' in raw_cli:
                sources = dict(getattr(settings, 'config_sources', {}) or {})
                if sources.get('context_trigger') == 'cli':
                    settings.context_trigger = None
                    sources.pop('context_trigger', None)
                    settings.config_sources = sources
            if worker_spec.max_tokens:
                settings.max_tokens = worker_spec.max_tokens
        # Subagents follow their own model's context_trigger / global baseline without artificial shrinking.
        worker_config = SimpleNamespace(config=getattr(worker_model, 'config', None),
            spec=worker_spec, compaction=getattr(model, 'compaction', None),
            compaction_fallback=getattr(model, 'compaction_fallback', ()))
        # Meter the exact projection used by the actual outbound worker adapter.
        return compose_context(store, child_session, worker_config, settings,
                               getattr(worker_model, 'context_optimizer', None))
    return worker_context


def delegation_options(store, session, model, args, *, protected_paths=(), codegraph=None, memory_dir=None,
                       capabilities=None):
    """Common host-owned worker inputs for CLI and desktop composition."""
    from nova.capabilities import RuntimeCapabilities
    from nova.project.delegation import HistoricalWorkContext, work_context_for
    caps = capabilities if capabilities is not None else RuntimeCapabilities.from_namespace(args)
    effective_memory_dir = Path(memory_dir).resolve() if memory_dir is not None else None
    effective_protected = caps.protected_paths_with(*(protected_paths or ()), effective_memory_dir)
    return dict(protected_paths=effective_protected,
                context_factory=worker_context_factory(store, model, args),
                work_context=(work_context_for(store, session)
                              if caps.enable_projects
                              else HistoricalWorkContext(store)),
                tool_result_view=getattr(model, 'context_optimizer', None),
                allow_execution=caps.subagent_host_execute,
                config_dir=caps.config_dir,
                file_scope=caps.file_scope,
                trusted_paths=caps.trusted_paths,
                codegraph=None if caps.enable_codegraph else codegraph,
                memory_dir=effective_memory_dir,
                session_models=caps.session_models,
                run_timeout=caps.run_timeout,
                can_write=caps.can_write,
                can_execute=caps.can_execute)


def base_tools(store, session, args, *, denied, native_denied, vault, attachments=None, capabilities=None):
    """Assemble built-in tools; feature plugins are composed separately."""
    from nova.capabilities import RuntimeCapabilities
    caps = capabilities if capabilities is not None else RuntimeCapabilities.from_namespace(args)
    tool_list = list(workspace_tools(denied_paths=native_denied))
    if caps.enable_file_writes:
        from nova.tools.files import file_tools
        tool_list.extend(file_tools(denied_paths=native_denied))
    if caps.file_scope != 'full':
        from nova.tools.access import read_access_tool
        tool_list.append(read_access_tool(store, session, denied_paths=native_denied))
    from nova.tools.outcome import outcome_tool
    tool_list.append(outcome_tool(denied_paths=native_denied))
    from nova.tools.steps import steps_tool
    tool_list.append(steps_tool(store, session))
    from nova.tools.output import OutputCapture, output_tools
    # Raw-output recovery is a runtime guarantee, independent of projection plugins.
    tool_list.extend(output_tools(store, session))
    capture_factory = lambda call_id: OutputCapture(store, session, call_id)
    if caps.enable_code_run:
        from nova.tools.execution import execution_tools
        tool_list.extend(execution_tools(
            denied_paths=denied, capture_factory=capture_factory, credential_vault=vault,
            git_evidence=lambda: bool(caps.enable_projects and store.session_project(session) is not None),
            session=session,
        ))
    return tool_list


def make_controller(store, session, model, args, *, on_progress=None, delegation=None, plugins=(),
                    codegraph=None, credential_vault=None, background_manager=None):
    from nova.capabilities import RuntimeCapabilities
    from nova.model.context_optimizer import resolve_context_optimizer
    caps = RuntimeCapabilities.from_namespace(args)
    tool_result_view = getattr(model, 'context_optimizer', None)
    if tool_result_view is None:
        tool_result_view = getattr(model, 'tool_result_view', None)
    if tool_result_view is None:
        tool_result_view = resolve_context_optimizer(
            getattr(args, 'tool_result_view', 'off'),
            plugins=getattr(args, 'context_plugins', None))

    from nova.credential_vault import vault_for
    vault = credential_vault if credential_vault is not None else vault_for(args)
    config_dir = caps.config_dir
    protected = caps.protected_paths
    native_denied = list(caps.native_denied_paths)
    denied = list(caps.denied_paths)
    from nova.memory import Memory
    memory = Memory.for_runtime(args, store)
    from nova.attachments import AttachmentService, attachments_plugin
    attachments = AttachmentService(store, store.path.parent / 'attachments', denied_paths=denied,
                                    protected_paths=protected, file_scope=caps.file_scope,
                                    trusted_paths=caps.trusted_paths)
    tool_list = base_tools(store, session, args, denied=denied, native_denied=native_denied,
                           vault=vault, capabilities=caps)
    manager = compose_context(store, session, model, args, tool_result_view)
    main_spec = getattr(model, 'spec', None)
    history_available = (any(t.name == 'code_run' for t in tool_list)
                         and caps.history_cross_session_available)

    from nova.core.plugins import PluginSpec, PromptContribution
    from nova.core.hook_policies import ToolAccessPolicy
    from nova.memory_features import memory_plugins
    from nova.tools.context_history import history_context_plugin
    from nova.tools.output import OutputCapture
    from nova.tools.web_research import web_search_plugin
    capture_factory = lambda call_id: OutputCapture(store, session, call_id)
    features = (
        ToolAccessPolicy(caps.hook_denied_tools),
        history_context_plugin(store, session, cross_session=history_available),
        *memory_plugins(store, args, memory, session, context_manager=manager, capabilities=caps),
    )
    if caps.enable_code_run:
        from nova.tools.background import background_jobs_plugin
        features += (background_jobs_plugin(
            denied_paths=denied,
            credential_vault=vault,
            session=session,
            manager=background_manager,
        ),)
    media = None
    if main_spec is not None:
        from nova.context.media import MediaProjector
        media = MediaProjector(attachments, meter=manager.meter)
        if main_spec.vision and main_spec.protocol not in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            raise ValueError('Vision requires an image-capable model protocol')
        features += (attachments_plugin(attachments, session, vision=bool(main_spec.vision)),)
    features += (web_search_plugin(
        config_dir,
        capture_factory=capture_factory,
        has_browser=caps.enable_web,
    ),)
    if caps.enable_web:
        from nova.tools.web import web_browser_plugin
        features += (web_browser_plugin(
            denied_paths=denied,
            capture_factory=capture_factory,
            attachments=attachments,
            session=session,
        ),)
    if caps.enable_gui:
        from nova.tools.gui import gui_plugin
        features += (gui_plugin(attachments=attachments, session=session, denied_paths=native_denied),)
    if codegraph is not None or caps.enable_codegraph:
        from nova.tools.codegraph import codegraph_plugin
        features += (codegraph_plugin(denied_paths=denied, available=
                     None if caps.enable_codegraph else lambda: codegraph.ready(session)),)
    readonly_paths = ()
    if caps.enable_skills:
        from nova.skills import SkillsPlugin, skills_roots
        skills_plugin = SkillsPlugin(
            skills_roots(args, store.workspace(session), store=store),
            denied_paths=native_denied,
            protected_paths=protected,
        )
        features += (skills_plugin,)
        readonly_paths = skills_plugin.readonly_paths
    from nova.delegation.tools import configured_delegation
    memory_root = memory.root.resolve()
    if delegation is None:
        delegation = configured_delegation(args, store, main_spec=main_spec,
            **delegation_options(store, session, model, args, protected_paths=protected,
                                 codegraph=codegraph, memory_dir=memory_root, capabilities=caps))
    if delegation is not None:
        # Apply the same restrictions to both configured and injected bridges.
        # Workspace tools interpret relative deny paths against the session root.
        workspace = Path(store.session_info(session)['workspace'])
        delegation.restrict_access(
            protected_paths=(*protected, memory_root, *(p if p.is_absolute() else workspace / p
                                           for p in map(Path, native_denied))),
            denied_tools=caps.hook_denied_tools, read_enabled=True,
            memory_dir=memory_root)
    def prompt_environment(schemas, guidance):
        if any(schema['name'] == 'ask_user' for schema in schemas):
            guidance += (('ask_user', (ASK_USER_GUIDANCE,)),)
        from nova.project.rules import load_effective_rules
        info = store.session_info(session)
        rules = load_effective_rules(
            info['workspace'],
            info['project_rules_path'],
            denied,
            workspace_kind=info.get('workspace_kind'),
            auto_discover=caps.auto_project_rules,
        )
        from nova.personas import library_for
        persona = library_for(store, args).get(info['persona_id'])
        from nova.directories import prompt_paths
        return assemble(info['workspace'], platform.system(), guidance,
                        project_rules=rules, persona=persona, task_directories=prompt_paths(info),
                        workspace_kind=info.get('workspace_kind'),
                        file_scope=caps.file_scope,
                        history_database=({'path': str(store.path.resolve()),
                                           'uri': store.path.resolve().as_uri() + '?mode=ro',
                                           'session_id': session}
                                          if history_available and any(s['name'] == 'code_run' for s in schemas) else None))

    from nova.project.tools import ProjectTools
    from nova.credential_plugin import CredentialPlugin
    from nova.file_checkpoints import FileCheckpoints
    from nova.core.guardrail import TRUSTED_APPROVAL_GUIDANCE
    from nova.capability_prompts import path_prompts
    prompts = path_prompts()
    if caps.approval_mode == 'trusted':
        prompts += (PromptContribution('trusted_approval', TRUSTED_APPROVAL_GUIDANCE),)
    if caps.unattended_notice:
        prompts += (PromptContribution('automation_unattended', caps.unattended_notice),)
    activation_plugin = None
    if caps.defer_tools:
        from nova.tools.activation import ToolActivationPlugin
        activation_plugin = ToolActivationPlugin(store, session)
    limits = RunLimits.from_namespace(args)
    sources = getattr(args, 'config_sources', {}) or {}
    cli_opts = getattr(args, 'cli_options', ()) or ()
    explicit_limit_fields = {
        key for key in ('tool_batch_chars', 'file_read_chars', 'code_run_chars')
        if key in cli_opts or sources.get(key) in ('cli', 'config')
    }
    limits = scale_tool_limits(limits, manager.budget.trigger, explicit_fields=explicit_limit_fields)
    return Controller(store, session, model, Registry(tool_list),
                            limits=limits, context_manager=manager,
                            on_progress=on_progress,
                            approval_mode=caps.approval_mode, media=media,
                            allow_questions=caps.allow_questions,
                            memory_dir=memory.root, protected_paths=protected,
                            file_scope=caps.file_scope, trusted_paths=caps.trusted_paths,
                            readonly_paths=readonly_paths,
                            prompt_environment=prompt_environment,
                            plugins=tuple(p for p in (*features, PluginSpec('host.guidance', prompts=prompts),
                                PluginSpec('files.checkpoints', request_files=FileCheckpoints(store, protected=protected)),
                                CredentialPlugin(vault, session=session), activation_plugin, *plugins, delegation,
                                ProjectTools(store) if caps.enable_projects and store.session_project(session) else None) if p is not None))
