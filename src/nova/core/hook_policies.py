"""Host-registered policies; no policy-specific branches in Controller."""
from nova.core.hooks import DenyTool, HookSpec, Pass


class ToolAccessPolicy:
    """An explicit host deny-list, independent of the memory policy."""
    def __init__(self, denied=()):
        self.denied = frozenset(denied)

    def describe(self):
        from nova.core.plugins import HookBinding, PluginSpec
        return PluginSpec('host.tool-access', hooks=(HookBinding(
            HookSpec('tools.access', ('tool.before_execute',), order=-100,
                     capabilities=frozenset({'DenyTool'})), self.handle, frozenset({'DenyTool'})),))

    async def handle(self, event, context):
        if event.payload.get('tool') in self.denied:
            return DenyTool('Tool disabled by host policy')
        return Pass()
