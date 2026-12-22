"""Static declarative registry of NOVA-supported external extensions."""
from __future__ import annotations

from nova.extensions.codegraph import codegraph_extension_spec
from nova.extensions.spec import ExtensionError, ExtensionSpec


class ExtensionRegistry:
    """Explicit static registry mapping extension IDs to their ExtensionSpec."""

    def __init__(self, specs: tuple[ExtensionSpec, ...] = ()) -> None:
        self._specs: dict[str, ExtensionSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ExtensionSpec) -> None:
        if spec.id in self._specs:
            raise ValueError(f'Duplicate extension registration: {spec.id}')
        self._specs[spec.id] = spec

    def get(self, extension_id: str) -> ExtensionSpec:
        spec = self._specs.get(str(extension_id or '').strip())
        if spec is None:
            raise ExtensionError('extension/not_found', f'未注册的外置扩展：{extension_id}')
        return spec

    def all(self) -> tuple[ExtensionSpec, ...]:
        return tuple(self._specs.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._specs.keys())


def default_extension_registry() -> ExtensionRegistry:
    """Return the built-in static registry of external extensions supported by NOVA."""
    return ExtensionRegistry((codegraph_extension_spec(),))
