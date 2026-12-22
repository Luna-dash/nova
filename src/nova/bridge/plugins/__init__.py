"""Built-in NOVA Bridge domain plugins registry assembly."""
from __future__ import annotations

from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.plugins.automation import build_automation_plugin, register_automation_legacy_compat
from nova.bridge.plugins.codegraph import build_codegraph_plugin, register_codegraph_legacy_compat
from nova.bridge.plugins.credentials import build_credentials_plugin, register_credentials_legacy_compat
from nova.bridge.plugins.extensions import build_extensions_plugin
from nova.bridge.plugins.fonts import build_fonts_plugin, register_fonts_legacy_compat
from nova.bridge.plugins.memory import build_memory_plugin, register_memory_legacy_compat
from nova.bridge.plugins.model_sync import build_model_sync_plugin
from nova.bridge.plugins.models import build_models_plugin, register_models_legacy_compat
from nova.bridge.plugins.novalink import build_novalink_plugin, register_novalink_legacy_compat
from nova.bridge.plugins.projects import build_projects_plugin, register_projects_legacy_compat
from nova.bridge.plugins.runtime import build_runtime_plugin, register_runtime_legacy_compat
from nova.bridge.plugins._sessions_legacy import register_sessions_legacy_compat
from nova.bridge.plugins.sessions import build_sessions_plugin
from nova.bridge.plugins.storage import build_storage_plugin
from nova.bridge.plugins.subagent_scenarios import (
    build_subagent_scenarios_plugin,
    register_subagent_scenarios_legacy_compat,
)
from nova.bridge.plugins.web_search import build_web_search_plugin, register_web_search_legacy_compat
from nova.bridge.plugins.workbench import build_workbench_plugin, register_workbench_legacy_compat
from nova.bridge.registry import BridgeRegistry


def register_default_plugins(
    registry: BridgeRegistry,
    legacy_compat: LegacyCompatTable | None = None,
) -> None:
    """Register all built-in NOVA Bridge domain plugins onto ``registry``."""
    registry.register(build_models_plugin())
    registry.register(build_credentials_plugin())
    registry.register(build_runtime_plugin())
    registry.register(build_model_sync_plugin())
    registry.register(build_fonts_plugin())
    registry.register(build_extensions_plugin())
    registry.register(build_web_search_plugin())
    registry.register(build_subagent_scenarios_plugin())
    registry.register(build_memory_plugin())
    registry.register(build_projects_plugin())
    registry.register(build_codegraph_plugin())
    registry.register(build_automation_plugin())
    registry.register(build_workbench_plugin())
    registry.register(build_novalink_plugin())
    registry.register(build_storage_plugin())
    registry.register(build_sessions_plugin())

    if legacy_compat is not None:
        register_models_legacy_compat(legacy_compat)
        register_credentials_legacy_compat(legacy_compat)
        register_runtime_legacy_compat(legacy_compat)
        register_fonts_legacy_compat(legacy_compat)
        register_web_search_legacy_compat(legacy_compat)
        register_subagent_scenarios_legacy_compat(legacy_compat)
        register_memory_legacy_compat(legacy_compat)
        register_projects_legacy_compat(legacy_compat)
        register_codegraph_legacy_compat(legacy_compat)
        register_automation_legacy_compat(legacy_compat)
        register_workbench_legacy_compat(legacy_compat)
        register_novalink_legacy_compat(legacy_compat)
        register_sessions_legacy_compat(legacy_compat)
