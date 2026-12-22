"""Explicit trusted feature declarations; no discovery or sandbox boundary.

Declarations are side-effect free. Binding only connects in-memory references;
run-owned resources are acquired lazily and drained by lifecycle callbacks.
"""
from dataclasses import dataclass
import re
from types import MappingProxyType

from nova.core.hooks import HookRegistry, HookSpec
from nova.context.contributions import ContextContributions
from nova.tools.registry import Registry


@dataclass(frozen=True)
class HookBinding:
    spec: HookSpec
    handler: object
    granted: frozenset = frozenset()


@dataclass(frozen=True)
class Lifecycle:
    request_stop: object = None
    finish_run: object = None
    close: object = None


@dataclass(frozen=True)
class PromptView:
    tool_names: frozenset


@dataclass(frozen=True)
class PromptContribution:
    id: str
    text: object
    slot: str = 'guidance'
    required_tools: frozenset = frozenset()

    def __post_init__(self):
        object.__setattr__(self, 'required_tools', frozenset(self.required_tools))


@dataclass(frozen=True)
class ToolGroupSpec:
    """Declarative deferred tool group owned by the feature plugin that provides the tools."""
    id: str
    description: str = ''
    tools: tuple[str, ...] = ()
    core_tools: object = None
    auto_activate: object = None
    on_event: object = None
    advertise: object = None
    enabled: object = None
    summary: object = None

    def __post_init__(self):
        object.__setattr__(self, 'tools', tuple(self.tools))


def _merge_tool_groups(entries):
    """Merge same-id ToolGroupSpecs across plugins while rejecting cross-group tool conflicts."""
    groups = {}
    tool_owners = {}
    for plugin_id, group in entries:
        if (not isinstance(group, ToolGroupSpec)
                or not isinstance(group.id, str)
                or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', group.id)
                or not isinstance(group.description, str)
                or any(not isinstance(t, str) or not t for t in group.tools)):
            raise ValueError(f'Plugin {plugin_id}: invalid tool group specification')
        for cb_name in ('core_tools', 'auto_activate', 'on_event', 'advertise', 'enabled', 'summary'):
            cb = getattr(group, cb_name)
            if cb is not None and not callable(cb):
                raise ValueError(f'Plugin {plugin_id}: invalid tool group callback {cb_name}')
        for tool_name in group.tools:
            prev = tool_owners.get(tool_name)
            if prev is not None and prev[1] != group.id:
                raise ValueError(
                    f'Tool group {tool_name}: conflict between {prev[0]}:{prev[1]} and {plugin_id}:{group.id}'
                )
            tool_owners[tool_name] = (plugin_id, group.id)
        bucket = groups.get(group.id)
        if bucket is None:
            groups[group.id] = {
                'description': group.description,
                'tools': list(dict.fromkeys(group.tools)),
                'core_tools': [group.core_tools] if group.core_tools is not None else [],
                'auto_activate': [group.auto_activate] if group.auto_activate is not None else [],
                'on_event': [group.on_event] if group.on_event is not None else [],
                'advertise': [group.advertise] if group.advertise is not None else [],
                'enabled': [group.enabled] if group.enabled is not None else [],
                'summary': group.summary,
            }
        else:
            if not bucket['description'] and group.description:
                bucket['description'] = group.description
            for tool_name in group.tools:
                if tool_name not in bucket['tools']:
                    bucket['tools'].append(tool_name)
            for key in ('core_tools', 'auto_activate', 'on_event', 'advertise', 'enabled'):
                cb = getattr(group, key)
                if cb is not None:
                    bucket[key].append(cb)
            if bucket['summary'] is None and group.summary is not None:
                bucket['summary'] = group.summary

    def _combine_iter(callbacks):
        if not callbacks:
            return None
        if len(callbacks) == 1:
            return callbacks[0]
        fns = tuple(callbacks)

        def _merged(*args):
            items = []
            for fn in fns:
                items.extend(fn(*args) or ())
            return tuple(dict.fromkeys(items))

        return _merged

    def _combine_all(callbacks):
        if not callbacks:
            return None
        if len(callbacks) == 1:
            return callbacks[0]
        fns = tuple(callbacks)
        return lambda: all(bool(fn()) for fn in fns)

    merged = []
    for gid, bucket in groups.items():
        merged.append(ToolGroupSpec(
            id=gid,
            description=bucket['description'],
            tools=tuple(bucket['tools']),
            core_tools=_combine_iter(bucket['core_tools']),
            auto_activate=_combine_iter(bucket['auto_activate']),
            on_event=_combine_iter(bucket['on_event']),
            advertise=_combine_all(bucket['advertise']),
            enabled=_combine_all(bucket['enabled']),
            summary=bucket['summary'],
        ))
    return tuple(merged)


@dataclass(frozen=True)
class PluginSpec:
    id: str
    tools: tuple = ()
    hooks: tuple = ()
    context: tuple = ()
    prompts: tuple = ()
    tool_groups: tuple = ()
    request_files: object = None
    tool_visibility: object = None
    approval_children: object = None
    lifecycle: Lifecycle | None = None
    bind: object = None

    def __post_init__(self):
        for name in ('tools', 'hooks', 'context', 'prompts', 'tool_groups'):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    def describe(self):
        return self


class PluginAssembly:
    """Validate the whole surface before exposing a controller or calling bind."""
    def __init__(self, tools, plugins):
        plugins = tuple(plugins)
        specs = tuple(plugin.describe() for plugin in plugins)
        if any(not isinstance(spec, PluginSpec) for spec in specs):
            raise ValueError('Plugins must describe a PluginSpec')
        ids = [spec.id for spec in specs]
        if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError('Plugin IDs must be nonempty and unique')
        self.items = MappingProxyType(dict(zip(ids, plugins)))
        self.specs = specs
        base_tools = tools.declared()
        tool_owners = {tool.name: 'host' for tool in base_tools}
        declared_tools = list(base_tools)
        for spec in specs:
            for tool in spec.tools:
                if tool.name in tool_owners:
                    raise ValueError(f'Tool {tool.name}: conflict between {tool_owners[tool.name]} and {spec.id}')
                tool_owners[tool.name] = spec.id
                declared_tools.append(tool)
        self.tools = Registry(declared_tools)
        self.hooks = HookRegistry()
        contributors = []
        contributor_ids = {}
        hook_owners = {}
        for spec in specs:
            for binding in spec.hooks:
                if not isinstance(binding, HookBinding) or not isinstance(binding.spec, HookSpec):
                    raise ValueError(f'Plugin {spec.id}: invalid hook binding')
                ident = binding.spec.id
                if ident in hook_owners:
                    raise ValueError(f'Hook {ident}: conflict between {hook_owners[ident]} and {spec.id}')
                hook_owners[ident] = spec.id
                self.hooks.register(binding.spec, binding.handler, granted=binding.granted)
            for contributor in spec.context:
                ident = getattr(contributor, 'id', None)
                if not isinstance(ident, str) or not ident:
                    raise ValueError(f'Plugin {spec.id}: context contributor ID must be nonempty')
                if ident in contributor_ids:
                    raise ValueError(f'Context {ident}: conflict between {contributor_ids[ident]} and {spec.id}')
                if not callable(getattr(contributor, 'snapshots', None)):
                    raise ValueError(f'Plugin {spec.id}: invalid context contributor {ident}')
                contributor_ids[ident] = spec.id
                contributors.append(contributor)
            for name in ('bind', 'approval_children'):
                value = getattr(spec, name)
                if value is not None and not callable(value):
                    raise ValueError('Invalid plugin callback: ' + name)
            if spec.lifecycle is not None:
                if not isinstance(spec.lifecycle, Lifecycle):
                    raise ValueError('Invalid lifecycle')
                for callback in (spec.lifecycle.request_stop, spec.lifecycle.finish_run, spec.lifecycle.close):
                    if callback is not None and not callable(callback):
                        raise ValueError('Invalid lifecycle callback')
            if spec.request_files is not None and (
                    any(not callable(getattr(spec.request_files, n, None)) for n in ('start', 'before_tool', 'finish'))
                    or any(getattr(spec.request_files, n, None) is not None
                           and not callable(getattr(spec.request_files, n))
                           for n in ('start_async', 'finish_async'))):
                raise ValueError('Invalid request files capability')
            if spec.tool_visibility is not None and (
                    any(not callable(getattr(spec.tool_visibility, n, None))
                        for n in ('visible_tools', 'is_deferred', 'ensure_tool_active'))
                    or (getattr(spec.tool_visibility, 'configure_groups', None) is not None
                        and not callable(spec.tool_visibility.configure_groups))):
                raise ValueError('Invalid tool visibility capability')
        self.tool_groups = _merge_tool_groups(
            (spec.id, group) for spec in specs for group in spec.tool_groups
        )
        prompt_ids = {}
        for spec in specs:
            for contribution in spec.prompts:
                if (not isinstance(contribution, PromptContribution)
                        or not isinstance(contribution.id, str) or not contribution.id
                        or contribution.slot != 'guidance'
                        or not (isinstance(contribution.text, str) or callable(contribution.text))
                        or any(not isinstance(n, str) or not n for n in contribution.required_tools)):
                    raise ValueError(f'Plugin {spec.id}: invalid or duplicate prompt contribution')
                if contribution.id in prompt_ids:
                    raise ValueError(f'Prompt {contribution.id}: conflict between '
                                     f'{prompt_ids[contribution.id]} and {spec.id}')
                prompt_ids[contribution.id] = spec.id
        self.contributors = tuple(contributors)
        for name in ('request_files', 'tool_visibility'):
            providers = [(spec.id, getattr(spec, name)) for spec in specs if getattr(spec, name) is not None]
            if len(providers) > 1:
                raise ValueError(f'Capability {name}: conflict between ' + ', '.join(p[0] for p in providers))
            setattr(self, name, providers[0][1] if providers else None)
        self._installed = False

    def install(self, controller):
        if self._installed:
            raise ValueError('Plugin assembly already installed or failed binding')
        self._installed = True
        controller.tools = self.tools
        controller.hooks = self.hooks
        controller.context_contributions = ContextContributions(controller.store, self.contributors)
        if controller.context_manager:
            controller.context_manager.contributions = controller.context_contributions
        from nova.core.request_files import NullRequestFiles
        controller.request_files = self.request_files if self.request_files is not None else NullRequestFiles()
        controller.tool_visibility = self.tool_visibility
        if self.tool_visibility is not None:
            configure = getattr(self.tool_visibility, 'configure_groups', None)
            if callable(configure):
                configure(self.tool_groups)
            self.tools.set_visibility_policy(self.tool_visibility)
        for spec in self.specs:
            if spec.bind is not None:
                spec.bind(controller)
        return ControllerPlugins(self)


class ControllerPlugins:
    def __init__(self, assembly):
        self._items = assembly.items
        self._specs = assembly.specs

    def get(self, ident):
        """Host UI lookup only; execution routing uses typed capabilities."""
        return self._items.get(ident)

    def prompt(self, prefix, schemas):
        from nova.prompt import add_guidance
        view = PromptView(frozenset(s['name'] for s in schemas))
        guidance = []
        for spec in self._specs:
            for contribution in spec.prompts:
                if contribution.required_tools <= view.tool_names:
                    text = contribution.text(view) if callable(contribution.text) else contribution.text
                    if not isinstance(text, str):
                        raise ValueError(f'Plugin {spec.id}: prompt {contribution.id} must return text')
                    if text:
                        guidance.append((contribution.id, (text,)))
        return add_guidance(prefix, guidance)

    def approval_children(self):
        return tuple(child for spec in self._specs if spec.approval_children is not None
                     for child in spec.approval_children())

    def stop(self):
        errors = []
        for spec in reversed(self._specs):
            callback = spec.lifecycle.request_stop if spec.lifecycle else None
            if callback is not None:
                try:
                    callback()
                except Exception as exc:
                    errors.append(exc)
        self._raise(errors)

    async def finish_run(self):
        errors = []
        for spec in reversed(self._specs):
            callback = spec.lifecycle.finish_run if spec.lifecycle else None
            if callback is not None:
                try:
                    await callback()
                except BaseException as exc:
                    errors.append(exc)
        self._raise(errors)

    async def aclose(self):
        import inspect
        errors = []
        for spec in reversed(self._specs):
            callback = spec.lifecycle.close if spec.lifecycle else None
            if callback is not None:
                try:
                    res = callback()
                    if inspect.isawaitable(res):
                        await res
                except BaseException as exc:
                    errors.append(exc)
        self._raise(errors)

    @staticmethod
    def _raise(errors):
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup('Controller plugin lifecycle failures', errors)
