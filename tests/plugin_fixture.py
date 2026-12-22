"""Explicit declarations for tests that exercise low-level registries in isolation."""
from nova.core.plugins import HookBinding, PluginSpec as PluginSpec


def hook_bindings(registry):
    return tuple(HookBinding(spec, handler, spec.capabilities)
                 for spec, handler in registry.snapshot())


def register_policy(policy, registry):
    for binding in policy.describe().hooks:
        registry.register(binding.spec, binding.handler, granted=binding.granted)


def feature(controller, ident):
    return controller.plugins.get(ident)
