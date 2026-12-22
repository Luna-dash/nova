"""On-demand deferred tool group activation with monotonic per-session persistence.

Feature plugins declare their own deferred groups via ``PluginSpec.tool_groups``
(``ToolGroupSpec``). This module owns only the generic activation engine and the
host base-tool groups (``output_read``, ``request_read_access``, ``report_task``);
it holds no references to other feature plugins or domain tables.
"""
from __future__ import annotations

from nova.core.hooks import HookSpec, Pass
from nova.core.plugins import HookBinding, Lifecycle, PluginSpec, PromptContribution, ToolGroupSpec
from nova.tools.registry import Tool
from nova.tools.trust import bind_approval

ACTIVATION_HOOK_ID = 'tools.activation'
ACTIVATION_REVISION = '1'

# Built-in base-tool extension groups only; plugin-owned groups are declared on each PluginSpec.
BASE_TOOL_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ('history', '搜索与分页回读会话历史及超长归档输出', ('output_read',)),
    ('workspace_extra', '申请工作区外只读授权、CodeGraph符号导航与交付物声明', ('request_read_access', 'report_task')),
)

GROUP_MAP: dict[str, tuple[str, ...]] = {name: tools for name, _, tools in BASE_TOOL_GROUPS}
TOOL_TO_GROUP: dict[str, str] = {
    tool_name: group_name
    for group_name, _, tools in BASE_TOOL_GROUPS
    for tool_name in tools
}


def _safe_names(callback, *args) -> tuple[str, ...]:
    if callback is None:
        return ()
    try:
        raw = callback(*args)
    except Exception:
        return ()
    if not raw:
        return ()
    return tuple(n for n in raw if isinstance(n, str) and n)


def _safe_flag(callback, *, default: bool = True) -> bool:
    if callback is None:
        return default
    try:
        return bool(callback())
    except Exception:
        return default


class ToolActivationPlugin:
    """Keep default tool schemas lean while allowing zero-friction on-demand group activation."""

    id = ACTIVATION_HOOK_ID

    def __init__(self, store, session):
        self.store = store
        self.session = session
        self.controller = None
        # Configured by PluginAssembly from all installed PluginSpec.tool_groups.
        self._groups: tuple[ToolGroupSpec, ...] = ()
        self._groups_by_id: dict[str, ToolGroupSpec] = {}
        self._tool_to_group: dict[str, str] = {}
        # Ordered monotonic activation sequence for KV-cache-stable tool appending.
        self._active_order: list[str] = []
        self._active_set: set[str] = set()
        self._loaded_from_store = False

    def configure_groups(self, groups: tuple[ToolGroupSpec, ...]) -> None:
        self._groups = tuple(groups)
        self._groups_by_id = {g.id: g for g in self._groups}
        self._tool_to_group = {
            tool_name: g.id
            for g in self._groups
            for tool_name in g.tools
        }

    def group_map(self) -> dict[str, tuple[str, ...]]:
        return {g.id: g.tools for g in self._groups}

    def _anchor_run(self, fallback_run=None):
        runs = self.store.runs(self.session)
        return runs[0]['id'] if runs else fallback_run

    def _load_persisted(self, fallback_run=None):
        anchor = self._anchor_run(fallback_run)
        if anchor is None:
            return
        raw = self.store.hook_state(anchor, ACTIVATION_HOOK_ID, ACTIVATION_REVISION)
        if isinstance(raw, dict):
            for name in raw.get('active', ()):
                if isinstance(name, str) and name not in self._active_set:
                    self._active_set.add(name)
                    self._active_order.append(name)
        self._loaded_from_store = True

    def _save_persisted(self, fallback_run=None):
        anchor = self._anchor_run(fallback_run)
        if anchor is None:
            return
        self.store.set_hook_state(
            anchor, ACTIVATION_HOOK_ID, ACTIVATION_REVISION,
            {'active': list(self._active_order)},
        )

    def _ensure_loaded(self, fallback_run=None):
        if not self._loaded_from_store:
            self._load_persisted(fallback_run)

    def _group_enabled(self, group: ToolGroupSpec) -> bool:
        return _safe_flag(group.enabled, default=True)

    def _group_advertised(self, group: ToolGroupSpec) -> bool:
        return self._group_enabled(group) and _safe_flag(group.advertise, default=True)

    def _group_core_tools(self, group: ToolGroupSpec) -> frozenset[str]:
        if not self._group_enabled(group):
            return frozenset()
        return frozenset(_safe_names(group.core_tools))

    def _group_auto_tools(self, group: ToolGroupSpec) -> tuple[str, ...]:
        if not self._group_enabled(group):
            return ()
        return _safe_names(group.auto_activate)

    def _is_conditionally_deferred(self, tool_name: str) -> bool:
        group_id = self._tool_to_group.get(tool_name)
        if group_id is None:
            return False
        group = self._groups_by_id[group_id]
        if tool_name in self._group_core_tools(group):
            return False
        return True

    def _auto_activate_from_state(self, run=None) -> bool:
        self._ensure_loaded(run)
        changed = False
        for group in self._groups:
            targets = self._group_auto_tools(group)
            if targets:
                changed |= self._activate_names(targets, run=run, persist=False)
        if changed:
            self._save_persisted(run)
        return changed

    def _activate_names(self, names, *, run=None, persist=True) -> bool:
        self._ensure_loaded(run)
        changed = False
        for name in names:
            if name not in self._active_set:
                self._active_set.add(name)
                self._active_order.append(name)
                changed = True
        if changed and persist:
            self._save_persisted(run)
        return changed

    def ensure_tool_active(self, tool_name: str, run=None) -> bool:
        """Activate the owning group monotonically when a deferred tool is invoked."""
        if not self._is_conditionally_deferred(tool_name):
            return False
        group_id = self._tool_to_group.get(tool_name)
        if group_id is None:
            return False
        group = self._groups_by_id[group_id]
        if not self._group_enabled(group):
            return False
        changed = self._activate_names(group.tools, run=run, persist=True)
        if changed and self.controller is not None:
            self.controller.refresh_request_frame()
        return changed

    def is_deferred(self, tool) -> bool:
        self._ensure_loaded()
        name = tool.name
        if not self._is_conditionally_deferred(name):
            return False
        if name in self._active_set:
            return False
        group_id = self._tool_to_group.get(name)
        if group_id is not None:
            group = self._groups_by_id[group_id]
            if name in self._group_auto_tools(group):
                return False
        return True

    def visible_tools(self, available_tools):
        """Return core tools in declared order, followed by activated deferred tools in activation order."""
        self._auto_activate_from_state()
        by_name = {t.name: t for t in available_tools}
        core_by_group = {g.id: self._group_core_tools(g) for g in self._groups}
        core = []
        for t in available_tools:
            gid = self._tool_to_group.get(t.name)
            if gid is None or t.name in core_by_group.get(gid, frozenset()):
                core.append(t)
        core_names = {t.name for t in core}
        extras = []
        for name in self._active_order:
            if name in by_name and name not in core_names:
                extras.append(by_name[name])
        return tuple(core + extras)

    def _catalog_prompt(self, _view) -> str:
        if self.controller is None:
            return ''
        available_names = {t.name for t in self.controller.tools.available_tools()}
        lines = []
        for group in self._groups:
            if not self._group_advertised(group):
                continue
            core_tools = self._group_core_tools(group)
            present = [n for n in group.tools if n in available_names and n not in core_tools]
            if not present:
                continue
            if group.summary is not None:
                listed = str(group.summary(present))
            else:
                listed = ', '.join(present)
            lines.append(f'- {group.id}: {group.description} ({listed})')
        if not lines:
            return ''
        return (
            '以下扩展能力按需通过 activate_tools(groups=[...]) 激活（免审批、可与普通工具并行，会话内持久生效）：\n'
            + '\n'.join(lines)
        )

    def bind(self, controller):
        self.controller = controller

    def close(self):
        self.controller = None

    async def _activate_exec(self, args, ctx):
        self._ensure_loaded(ctx.run_id)
        if self.controller is None:
            return {'activated': [], 'already_active': [], 'unavailable': []}
        available_names = {t.name for t in self.controller.tools.available_tools()}
        requested_tools: list[str] = []
        unavailable: list[str] = []
        for group_id in args.get('groups', ()):
            group = self._groups_by_id.get(group_id)
            if group is None or not self._group_enabled(group):
                unavailable.append(group_id)
                continue
            present = [n for n in group.tools if n in available_names]
            if not present:
                unavailable.append(group_id)
            else:
                requested_tools.extend(present)
        for name in args.get('tools', ()):
            group = self._groups_by_id.get(name)
            if group is not None:
                if not self._group_enabled(group):
                    unavailable.append(name)
                    continue
                present = [n for n in group.tools if n in available_names]
                if not present:
                    unavailable.append(name)
                else:
                    requested_tools.extend(present)
            elif name in available_names:
                gid = self._tool_to_group.get(name)
                if gid is not None:
                    owner = self._groups_by_id[gid]
                    if not self._group_enabled(owner):
                        unavailable.append(name)
                        continue
                    requested_tools.extend(n for n in owner.tools if n in available_names)
                else:
                    requested_tools.append(name)
            else:
                unavailable.append(name)
        seen = set()
        deduped = []
        for n in requested_tools:
            if n not in seen:
                seen.add(n)
                deduped.append(n)
        activated = []
        already_active = []
        for n in deduped:
            if n in self._active_set or not self._is_conditionally_deferred(n):
                already_active.append(n)
            else:
                activated.append(n)
        if activated:
            self._activate_names(activated, run=ctx.run_id, persist=True)
            self.controller.refresh_request_frame()
        result = {'activated': activated}
        if already_active:
            result['already_active'] = already_active
        if unavailable:
            result['unavailable'] = unavailable
        return result

    def _run_event_activators(self, run_id, event_name: str, payload) -> bool:
        changed = False
        for group in self._groups:
            if not self._group_enabled(group) or group.on_event is None:
                continue
            targets = _safe_names(group.on_event, run_id, event_name, payload)
            if targets:
                changed |= self._activate_names(targets, run=run_id, persist=False)
        if changed:
            self._save_persisted(run_id)
        return changed

    async def _on_event(self, event, _ctx):
        changed = self._auto_activate_from_state(event.run_id)
        changed |= self._run_event_activators(event.run_id, event.name, event.payload)
        if changed and self.controller is not None:
            self.controller.refresh_request_frame()
        return Pass()

    def _base_tool_groups(self) -> tuple[ToolGroupSpec, ...]:
        def _has_outputs():
            has_fn = getattr(self.store, 'has_session_code_outputs', None)
            return ('output_read',) if (callable(has_fn) and has_fn(self.session)) else ()

        return (
            ToolGroupSpec(
                'history',
                '搜索与分页回读会话历史及超长归档输出',
                ('output_read',),
                auto_activate=_has_outputs,
            ),
            ToolGroupSpec(
                'workspace_extra',
                '申请工作区外只读授权、CodeGraph符号导航与交付物声明',
                ('request_read_access', 'report_task'),
            ),
        )

    def describe(self):
        activate_tool = bind_approval(
            Tool(
                'activate_tools',
                self._activate_exec,
                may_have_effect=False,
                concurrent_safe=True,
                requires_approval=False,
                description='Activate deferred extension tool group(s) or tool name(s) for this session so their full schemas become available on the next step.',
                schema={
                    'type': 'object',
                    'properties': {
                        'groups': {
                            'type': 'array', 'maxItems': 10,
                            'items': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                        },
                        'tools': {
                            'type': 'array', 'maxItems': 20,
                            'items': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                        },
                    },
                    'anyOf': [{'required': ['groups']}, {'required': ['tools']}],
                    'additionalProperties': False,
                },
            ),
            'workspace_read',
        )
        return PluginSpec(
            self.id,
            tools=(activate_tool,),
            prompts=(
                PromptContribution('tools.deferred_catalog', self._catalog_prompt, required_tools={'activate_tools'}),
            ),
            hooks=(
                HookBinding(HookSpec('tools.activation.run_started', ('run.started',)), self._on_event),
                HookBinding(HookSpec('tools.activation.input_applied', ('input.applied',)), self._on_event),
                HookBinding(HookSpec('tools.activation.after_execute', ('tool.after_execute',)), self._on_event),
            ),
            tool_groups=self._base_tool_groups(),
            tool_visibility=self,
            bind=self.bind,
            lifecycle=Lifecycle(close=self.close),
        )
