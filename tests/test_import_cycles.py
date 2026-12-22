"""Structural import guard; business tests and warm imports do not replace it.

Include local/conditional imports conservatively, even when the branch is not run.
Dynamic import strings are outside this AST guard; cold imports complement it.
"""
import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'src'


def _modules(root=ROOT):
    found = {}
    for path in (root / 'nova').rglob('*.py'):
        parts = list(path.relative_to(root).with_suffix('').parts)
        if parts[-1] == '__init__':
            parts.pop()
        found['.'.join(parts)] = path
    return found


def _graph(modules):
    edges = {name: set() for name in modules}
    for name, path in modules.items():
        package = name.split('.') if path.name == '__init__.py' else name.split('.')[:-1]
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    base_parts = package[:len(package) - (node.level - 1)]
                    base = '.'.join(base_parts + ([node.module] if node.module else []))
                else:
                    base = node.module or ''
                targets = [base] + [f'{base}.{alias.name}' for alias in node.names]
            elif isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            else:
                continue
            for target in targets:
                # Resolve attributes back to their defining module; keep submodules when known.
                while target and target not in modules:
                    target = target.rpartition('.')[0]
                if target and target != name:
                    edges[name].add(target)
    return edges


def _cycles(edges):
    """Tarjan's SCCs: report cyclic groups, not upstream dependents of a cycle."""
    index, low, stack, on_stack, result = {}, {}, [], set(), []
    counter = [0]

    def visit(node):
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for target in sorted(edges[node]):
            if target not in index:
                visit(target)
                low[node] = min(low[node], low[target])
            elif target in on_stack:
                low[node] = min(low[node], index[target])
        if low[node] == index[node]:
            component = []
            while True:
                item = stack.pop()
                on_stack.discard(item)
                component.append(item)
                if item == node:
                    break
            if len(component) > 1:
                result.append(sorted(component))

    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limit, 10000))
    try:
        for node in sorted(edges):
            if node not in index:
                visit(node)
    finally:
        sys.setrecursionlimit(limit)
    return sorted(result)


class ImportCycleTest(unittest.TestCase):
    def test_package_has_no_import_cycles(self):
        edges = _graph(_modules())
        cycles = _cycles(edges)
        # Show actual internal edges rather than implying sorted SCC members form a path.
        details = {name: sorted(edges[name] & set(group)) for group in cycles for name in group}
        self.assertEqual(cycles, [], f'import cycles found: {cycles}; internal edges: {details}')

    def test_shared_context_layers_do_not_import_task_memory(self):
        edges = _graph(_modules())
        for module in ('nova.store.context', 'nova.context.manager',
                       'nova.core.controller', 'nova.request_inspection',
                       'nova.context.contributions'):
            with self.subTest(module=module):
                self.assertNotIn('nova.core.task_memory', edges[module])

    def test_bridge_layer_does_not_import_desktop(self):
        edges = _graph(_modules())
        bridge_modules = [name for name in edges if name == 'nova.bridge' or name.startswith('nova.bridge.')]
        self.assertTrue(bridge_modules)
        for module in bridge_modules:
            with self.subTest(module=module):
                self.assertNotIn('nova.desktop', edges[module])

    def test_core_layers_do_not_import_host_adapters(self):
        edges = _graph(_modules())
        # Typed capability root must stay a pure stdlib leaf contract.
        self.assertEqual(edges['nova.capabilities'], set())
        core_prefixes = ('nova.core', 'nova.context', 'nova.store', 'nova.model')
        host_exact = {
            'nova.desktop', 'nova.remote_desktop', 'nova.app', 'nova.chat', 'nova.runtime',
            'nova.capabilities', 'nova.bridge_policy',
            'nova.desktop_delegation', 'nova.desktop_recovery',
        }
        host_prefixes = (
            'nova.bridge', 'nova.workbench', 'nova.automation', 'nova.novalink',
        )

        def is_core(name: str) -> bool:
            return any(name == p or name.startswith(p + '.') for p in core_prefixes)

        def is_host(name: str) -> bool:
            return (
                name in host_exact
                or any(name == p or name.startswith(p + '.') or name.startswith(p + '_')
                       for p in host_prefixes)
            )

        core_modules = [name for name in sorted(edges) if is_core(name)]
        self.assertTrue(core_modules)
        for module in core_modules:
            forbidden = sorted(target for target in edges[module] if is_host(target))
            with self.subTest(module=module):
                self.assertEqual(forbidden, [], f'{module} imports host adapter(s): {forbidden}')

    def test_detector_reports_a_known_cycle(self):
        self.assertEqual(_cycles({'a': {'b'}, 'b': {'a'}, 'c': {'a'}}), [['a', 'b']])

    def test_parser_finds_local_conditional_and_relative_submodule_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = {
                'nova/__init__.py': '',
                'nova/a.py': 'def run():\n    from . import b\n',
                'nova/b.py': 'if False:\n    from .pkg import child\n',
                'nova/pkg/__init__.py': '',
                'nova/pkg/child.py': 'from ..a import marker\nimport nova.a as alias\n',
            }
            for relative, text in sources.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding='utf-8')
            modules = _modules(root)
            edges = _graph(modules)
            self.assertEqual(edges, {
                'nova': set(),
                'nova.a': {'nova', 'nova.b'},
                'nova.b': {'nova.pkg', 'nova.pkg.child'},
                'nova.pkg': set(),
                'nova.pkg.child': {'nova.a'},
            })
            self.assertEqual(_cycles(edges), [['nova.a', 'nova.b', 'nova.pkg.child']])
            # Break only the back edge: a dependency chain must not be reported as a cycle.
            modules['nova.pkg.child'].write_text('import pathlib\n', encoding='utf-8')
            self.assertEqual(_cycles(_graph(modules)), [])

    def test_key_entry_points_import_in_fresh_processes(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE='1')
        script = (
            'import importlib, pathlib, sys; '
            'module = importlib.import_module(sys.argv[1]); '
            'assert pathlib.Path(module.__file__).resolve().is_relative_to('
            'pathlib.Path(sys.argv[2]).resolve()), module.__file__'
        )
        for module in (
            'nova.app', 'nova.capabilities', 'nova.chat', 'nova.config', 'nova.model.profiles',
            'nova.model.config_directory', 'nova.store.sqlite', 'nova.project.evidence',
            'nova.delegation.service', 'nova.memory', 'nova.memory_features', 'nova.fts',
        ):
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, '-X', 'utf8', '-c', script, module, str(ROOT)],
                    cwd=ROOT.parent, env=env, capture_output=True, text=True,
                    encoding='utf-8', timeout=30,
                )
                self.assertEqual(result.returncode, 0,
                                 f'{module}:\nstdout: {result.stdout}\nstderr: {result.stderr}')


if __name__ == '__main__':
    unittest.main()
