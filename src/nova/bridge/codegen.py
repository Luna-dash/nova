"""Deterministic single-source-of-truth TypeScript contract generator.

Usage:
    python -m nova.bridge.codegen            # write desktop/src/generated/bridgeContract.ts
    python -m nova.bridge.codegen --check    # exit non-zero if on-disk file drifted
"""
from __future__ import annotations

import argparse
from dataclasses import MISSING, fields, is_dataclass
import json
from pathlib import Path
import sys
import types
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from nova.bridge.events import DomainEventBus
from nova.bridge.plugins import register_default_plugins
from nova.bridge.registry import BridgeRegistry
from nova.bridge.runtime import BridgeRuntime
from nova.bridge.schema import EmptyInput, EmptyOutput, is_typeddict_type


def default_output_path() -> Path:
    return Path(__file__).resolve().parents[3] / 'desktop' / 'src' / 'generated' / 'bridgeContract.ts'


def build_contract_registry() -> BridgeRegistry:
    """Build a side-effect-free BridgeRegistry containing all built-in plugins."""
    registry = BridgeRegistry()
    bus = DomainEventBus(None, epoch='codegen')

    class _DummyBridge:
        store = None
        args = None
        demo = True

    BridgeRuntime(_DummyBridge(), registry, bus)
    register_default_plugins(registry, None)
    return registry


def _ts_literal(value: Any) -> str:
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


class _TsEmitter:
    def __init__(self) -> None:
        self._named: dict[str, type] = {}
        self._order: list[str] = []

    def _register_named(self, tp: type) -> str:
        name = tp.__name__
        if name in self._named:
            if self._named[name] is not tp:
                raise ValueError(f'Bridge schema name collision: {name} ({self._named[name]} vs {tp})')
            return name
        self._named[name] = tp
        # Recursively discover nested named types first so declarations are cleanly ordered.
        hints = get_type_hints(tp)
        if is_dataclass(tp):
            for f in fields(tp):
                self.ts_type(hints.get(f.name, Any))
        elif is_typeddict_type(tp):
            for ft in hints.values():
                self.ts_type(ft)
        self._order.append(name)
        return name

    def ts_type(self, tp: Any) -> str:
        if tp is EmptyInput or tp is EmptyOutput:
            return 'Record<string, never>'
        if tp is Any or tp is object:
            return 'unknown'
        if tp is type(None):
            return 'null'
        if tp is bool:
            return 'boolean'
        if tp is int or tp is float:
            return 'number'
        if tp is str:
            return 'string'
        if tp is dict:
            return 'Record<string, unknown>'
        if tp is list or tp is tuple:
            return 'unknown[]'

        origin = get_origin(tp)
        args = get_args(tp)

        if origin is Literal:
            return ' | '.join(_ts_literal(v) for v in args)

        if origin in (Union, types.UnionType):
            parts = []
            for a in args:
                t = self.ts_type(a)
                if t not in parts:
                    parts.append(t)
            return ' | '.join(parts)

        if origin in (list, set, frozenset):
            elem = self.ts_type(args[0]) if args else 'unknown'
            return f'({elem})[]' if ' | ' in elem else f'{elem}[]'

        if origin is tuple:
            if not args:
                return 'unknown[]'
            if len(args) == 2 and args[1] is Ellipsis:
                elem = self.ts_type(args[0])
                return f'({elem})[]' if ' | ' in elem else f'{elem}[]'
            return '[' + ', '.join(self.ts_type(a) for a in args) + ']'

        if origin is dict:
            val_t = self.ts_type(args[1]) if len(args) > 1 else 'unknown'
            return f'Record<string, {val_t}>'

        if isinstance(tp, type) and (is_dataclass(tp) or is_typeddict_type(tp)):
            return self._register_named(tp)

        raise TypeError(f'Cannot emit TS type for {tp!r}')

    def emit_interfaces(self) -> list[str]:
        blocks: list[str] = []
        for name in self._order:
            tp = self._named[name]
            hints = get_type_hints(tp)
            lines = [f'export interface {name} {{']
            if is_dataclass(tp):
                for f in fields(tp):
                    ft = self.ts_type(hints.get(f.name, Any))
                    opt = '?' if (f.default is not MISSING or f.default_factory is not MISSING) else ''
                    lines.append(f'  readonly {f.name}{opt}: {ft};')
            elif is_typeddict_type(tp):
                req_keys = getattr(
                    tp,
                    '__required_keys__',
                    frozenset(hints.keys() if getattr(tp, '__total__', True) else ()),
                )
                for fname, ftype in hints.items():
                    ft = self.ts_type(ftype)
                    opt = '' if fname in req_keys else '?'
                    lines.append(f'  readonly {fname}{opt}: {ft};')
            lines.append('}')
            blocks.append('\n'.join(lines))
        return blocks


def _required_keys(tp: Any) -> list[str]:
    if tp is EmptyOutput or tp is EmptyInput:
        return []
    if isinstance(tp, type) and is_dataclass(tp):
        return [f.name for f in fields(tp) if f.default is MISSING and f.default_factory is MISSING]
    if is_typeddict_type(tp):
        hints = get_type_hints(tp)
        req_keys = getattr(tp, '__required_keys__', frozenset(hints.keys() if getattr(tp, '__total__', True) else ()))
        return sorted(req_keys)
    return []


def render_typescript_contract(registry: BridgeRegistry | None = None) -> str:
    reg = registry if registry is not None else build_contract_registry()
    emitter = _TsEmitter()

    ops_entries: list[str] = []
    meta_entries: list[str] = []
    req_out_entries: list[str] = []

    for op_name in sorted(reg.ops):
        spec = reg.ops[op_name]
        in_ts = emitter.ts_type(spec.input_schema)
        out_ts = emitter.ts_type(spec.output_schema)
        if spec.kind == 'stream':
            chunk_ts = emitter.ts_type(spec.chunk_schema)
            ops_entries.append(
                f'  {json.dumps(op_name)}: {{ readonly kind: "stream"; readonly input: {in_ts}; readonly chunk: {chunk_ts}; readonly output: {out_ts} }};'
            )
        else:
            ops_entries.append(
                f'  {json.dumps(op_name)}: {{ readonly kind: {json.dumps(spec.kind)}; readonly input: {in_ts}; readonly output: {out_ts} }};'
            )

        surfaces = json.dumps(sorted(spec.access.surfaces))
        meta_entries.append(
            f'  {json.dumps(op_name)}: {{ kind: {json.dumps(spec.kind)}, timeoutMs: {spec.timeout_ms}, '
            f'idempotent: {"true" if spec.idempotent else "false"}, '
            f'cacheable: {"true" if spec.cache_scope else "false"}, surfaces: {surfaces} }},'
        )
        req_keys = _required_keys(spec.output_schema)
        if req_keys:
            req_out_entries.append(f'  {json.dumps(op_name)}: {json.dumps(req_keys)},')

    topic_entries: list[str] = []
    for pattern in sorted(reg.topics):
        tspec = reg.topics[pattern]
        payload_ts = emitter.ts_type(tspec.payload_schema)
        topic_entries.append(f'  {json.dumps(pattern)}: {payload_ts};')

    sections: list[str] = [
        '// GENERATED BY `python -m nova.bridge.codegen` — DO NOT EDIT BY HAND.',
        '// Source of truth: src/nova/bridge/registry.py & src/nova/bridge/plugins/*.py',
        '',
        'export type BridgeOpKind = "query" | "mutation" | "stream";',
        'export type BridgeSurfaceName = "desktop" | "remote" | "cli";',
        '',
        'export interface BridgeOpMeta {',
        '  readonly kind: BridgeOpKind;',
        '  readonly timeoutMs: number;',
        '  readonly idempotent: boolean;',
        '  readonly cacheable: boolean;',
        '  readonly surfaces: readonly BridgeSurfaceName[];',
        '}',
        '',
    ]

    ifaces = emitter.emit_interfaces()
    if ifaces:
        sections.extend(ifaces)
        sections.append('')

    sections.append('export interface BridgeOperations {')
    sections.extend(ops_entries)
    sections.append('}')
    sections.append('')

    sections.append('export type BridgeOpName = keyof BridgeOperations;')
    sections.append('')

    sections.append('export interface BridgeTopics {')
    if topic_entries:
        sections.extend(topic_entries)
    else:
        sections.append('  readonly [topic: string]: Record<string, unknown>;')
    sections.append('}')
    sections.append('')

    sections.append('export const BRIDGE_OPS: Readonly<Record<BridgeOpName, BridgeOpMeta>> = {')
    sections.extend(meta_entries)
    sections.append('} as const;')
    sections.append('')

    sections.append('export const BRIDGE_REQUIRED_OUTPUT_KEYS: Readonly<Record<string, readonly string[]>> = {')
    sections.extend(req_out_entries)
    sections.append('};')
    sections.append('')

    return '\n'.join(sections)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Generate TypeScript contract from NOVA Bridge registry.')
    parser.add_argument('--out', type=Path, default=default_output_path(), help='Output TypeScript file path')
    parser.add_argument('--check', action='store_true', help='Check drift without modifying file')
    args = parser.parse_args(argv)

    rendered = render_typescript_contract()
    if args.check:
        if not args.out.is_file():
            sys.stderr.write(f'Missing generated contract: {args.out}\n')
            return 1
        existing = args.out.read_text(encoding='utf-8').replace('\r\n', '\n')
        if existing != rendered:
            sys.stderr.write(
                f'Bridge contract drift detected in {args.out}. Run `python -m nova.bridge.codegen`.\n'
            )
            return 1
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered, encoding='utf-8', newline='\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
