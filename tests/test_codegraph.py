import asyncio
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from nova.core.types import ToolContext
from nova.tools.codegraph import codegraph_plugin


class CodeGraphTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / '.codegraph' / 'codegraph.db'
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript('''
                CREATE TABLE schema_versions(version);
                INSERT INTO schema_versions VALUES(16);
                CREATE TABLE files(path, content_hash);
                CREATE TABLE nodes(id, name, qualified_name, kind, file_path, start_line);
                CREATE TABLE edges(source, target, kind);
            ''')
            for i, path, name, qualified in (
                (1, 'main.py', 'run', 'run'), (2, 'worker.py', 'work', 'work'),
                (3, 'other.py', 'work', 'Worker::work'),
            ):
                data = f'def {name}(): pass\n'.encode()
                (self.root / path).write_bytes(data)
                db.execute('INSERT INTO files VALUES (?,?)', (path, hashlib.sha256(data).hexdigest()))
                db.execute('INSERT INTO nodes VALUES (?,?,?,?,?,?)', (i, name, qualified, 'function', path, 1))
            db.executemany('INSERT INTO edges VALUES (?,?,?)', [(1, 2, 'calls'), (1, 3, 'contains')])

    async def lookup(self, symbol='run', *, denied=(), output_limit=None, cancelled=False, **args):
        event = asyncio.Event()
        if cancelled:
            event.set()
        tool, = codegraph_plugin(denied_paths=denied).tools
        return await tool.execute({'symbol': symbol, **args}, ToolContext(self.root, event, output_limit=output_limit))

    async def test_edges_ambiguity_disambiguation_and_no_index_writes(self):
        before = (self.db.read_bytes(), self.db.stat().st_mtime_ns)
        out = await self.lookup(operation='callees')
        self.assertEqual([(m['path'], m['relation']) for m in out.content['matches']], [('worker.py', 'calls')])
        self.assertEqual((await self.lookup('work', operation='callers')).content['status'], 'ambiguous')
        for args in ({'symbol': 'Worker::work'}, {'symbol': 'work', 'path': 'other.py'}):
            self.assertEqual((await self.lookup(**args)).content['matches'][0]['path'], 'other.py')
        out = await self.lookup('work', operation='callers', path='worker.py')
        self.assertEqual(out.content['matches'][0]['path'], 'main.py')
        self.assertEqual((self.db.read_bytes(), self.db.stat().st_mtime_ns), before)
        self.assertEqual(list(self.db.parent.iterdir()), [self.db])

    async def test_denied_and_stale_hits_are_not_returned(self):
        result = await self.lookup(operation='callees', denied=('worker.py',))
        self.assertEqual(result.content['matches'], [])
        self.assertTrue(result.content['partial'])
        (self.root / 'worker.py').write_text('def changed(): pass\n', encoding='utf8')
        result = await self.lookup(operation='callees')
        self.assertEqual(result.content['matches'], [])
        self.assertTrue(result.content['partial'])
        self.assertFalse((await self.lookup(path='../worker.py')).success)

    async def test_busy_incompatible_missing_and_bounds(self):
        sidecar = self.db.with_name('codegraph.db-wal')
        sidecar.touch()
        self.assertEqual((await self.lookup()).content['error'], 'index_busy')
        sidecar.unlink()
        self.assertEqual((await self.lookup(cancelled=True)).content['error'], 'cancelled')
        self.assertEqual((await self.lookup(output_limit=1)).content['error'], 'output_limit')
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE schema_versions SET version=17')
        self.assertEqual((await self.lookup()).content['error'], 'index_incompatible')
        self.db.unlink()
        self.assertEqual((await self.lookup()).content['error'], 'index_missing')

    async def test_unindexed_new_caller_keeps_readonly_contract_and_warns_non_exhaustive(self):
        before = (self.db.read_bytes(), self.db.stat().st_mtime_ns)
        (self.root / 'thirdprobe.py').write_text('from worker import work\nwork()\n', encoding='utf8')
        tool, = codegraph_plugin().tools
        self.assertIn('partial=false', tool.description)
        self.assertIn('not an exhaustive list', tool.description)
        self.assertIn('search_text', tool.description)

        out = await self.lookup('work', operation='callers', path='worker.py')
        self.assertTrue(out.success)
        self.assertEqual(out.content['status'], 'ok')
        self.assertFalse(out.content['partial'])
        self.assertEqual([m['path'] for m in out.content['matches']], ['main.py'])
        self.assertIn('search_text', out.content.get('hint', ''))
        self.assertIn('renames', out.content.get('hint', ''))
        self.assertEqual((self.db.read_bytes(), self.db.stat().st_mtime_ns), before)
        self.assertEqual(list(self.db.parent.iterdir()), [self.db])

    async def test_outline_returns_ordered_file_symbols_and_rejects_stale_or_missing_path(self):
        from nova.tools.registry import argument_error

        multi = b'class Box:\n    pass\n\ndef alpha():\n    pass\n\ndef beta():\n    pass\n'
        (self.root / 'multi.py').write_bytes(multi)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('INSERT INTO files VALUES (?,?)', ('multi.py', hashlib.sha256(multi).hexdigest()))
            db.executemany(
                'INSERT INTO nodes VALUES (?,?,?,?,?,?)',
                [
                    (10, 'beta', 'beta', 'function', 'multi.py', 7),
                    (11, 'Box', 'Box', 'class', 'multi.py', 1),
                    (12, 'alpha', 'alpha', 'function', 'multi.py', 4),
                ],
            )

        tool, = codegraph_plugin(denied_paths=('other.py',)).tools
        self.assertIsNone(argument_error(tool.schema, {'operation': 'outline', 'path': 'multi.py'}))
        before = (self.db.read_bytes(), self.db.stat().st_mtime_ns)

        res = await tool.execute({'operation': 'outline', 'path': 'multi.py'}, ToolContext(self.root, asyncio.Event()))
        self.assertTrue(res.success)
        self.assertEqual(res.content['status'], 'ok')
        self.assertEqual(res.content['path'], 'multi.py')
        self.assertFalse(res.content['partial'])
        self.assertEqual(
            [(m['name'], m['kind'], m['line']) for m in res.content['matches']],
            [('Box', 'class', 1), ('alpha', 'function', 4), ('beta', 'function', 7)],
        )

        missing_path = await tool.execute({'operation': 'outline'}, ToolContext(self.root, asyncio.Event()))
        self.assertFalse(missing_path.success)
        self.assertEqual(missing_path.content['error'], 'invalid_path')

        missing_sym = await tool.execute({'operation': 'find', 'path': 'multi.py'}, ToolContext(self.root, asyncio.Event()))
        self.assertFalse(missing_sym.success)
        self.assertEqual(missing_sym.content['error'], 'invalid_symbol')

        denied = await tool.execute({'operation': 'outline', 'path': 'other.py'}, ToolContext(self.root, asyncio.Event()))
        self.assertFalse(denied.success)

        # Stale disk file must NOT leak outdated symbol line coordinates.
        (self.root / 'multi.py').write_text('def rewritten():\n    pass\n', encoding='utf-8')
        stale = await tool.execute({'operation': 'outline', 'path': 'multi.py'}, ToolContext(self.root, asyncio.Event()))
        self.assertTrue(stale.success)
        self.assertEqual(stale.content['status'], 'no_match')
        self.assertEqual(stale.content['matches'], [])
        self.assertTrue(stale.content['partial'])
        self.assertEqual((self.db.read_bytes(), self.db.stat().st_mtime_ns), before)


class CodeGraphSchemaV16EnrichmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / '.codegraph' / 'codegraph.db'
        self.db.parent.mkdir()

        a_src = (
            'class TaxCalculator:\n'
            '    def compute_vat(self, amount: float) -> float:\n'
            '        """Calculate value added tax（税率计算）."""\n'
            '        return amount * 0.1\n'
        ).encode('utf-8')
        b_src = (
            'from a import TaxCalculator\n\n'
            'def checkout(total: float) -> float:\n'
            '    calc = TaxCalculator()\n'
            '    first = calc.compute_vat(total)\n'
            '    second = calc.compute_vat(total * 2)\n'
            '    return total + first + second\n'
        ).encode('utf-8')
        (self.root / 'a.py').write_bytes(a_src)
        (self.root / 'b.py').write_bytes(b_src)

        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript('''
                CREATE TABLE schema_versions(version INTEGER PRIMARY KEY);
                INSERT INTO schema_versions VALUES(16);
                CREATE TABLE files(path TEXT PRIMARY KEY, content_hash TEXT NOT NULL);
                CREATE TABLE nodes(
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    qualified_name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    docstring TEXT,
                    signature TEXT
                );
                CREATE TABLE edges(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    target TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    line INTEGER
                );
                CREATE VIRTUAL TABLE nodes_fts USING fts5(
                    id, name, qualified_name, docstring, signature,
                    content='nodes', content_rowid='rowid'
                );
            ''')
            db.executemany(
                'INSERT INTO files VALUES (?, ?)',
                [
                    ('a.py', hashlib.sha256(a_src).hexdigest()),
                    ('b.py', hashlib.sha256(b_src).hexdigest()),
                ],
            )
            long_sig = '(\n    ' + ', '.join(f'arg_{i}: float = 0.0' for i in range(25)) + '\n) -> float'
            nodes = [
                ('file:a.py', 'a.py', 'a.py', 'file', 'a.py', 1, 4, None, None),
                ('cls:tax', 'TaxCalculator', 'TaxCalculator', 'class', 'a.py', 1, 4, None, None),
                ('m:vat', 'compute_vat', 'TaxCalculator::compute_vat', 'method', 'a.py', 2, 4,
                 'Calculate value added tax（税率计算）.', '(self, amount: float) -> float'),
                ('fn:near', 'near_matches', 'near_matches', 'function', 'a.py', 4, 4,
                 'FTS operator keyword safety.', long_sig),
                ('fn:badspan', 'bad_span', 'bad_span', 'function', 'a.py', 4, 2,
                 None, 'bad\x00sig'),
                ('file:b.py', 'b.py', 'b.py', 'file', 'b.py', 1, 7, None, None),
                ('imp:tax', 'a', 'a', 'import', 'b.py', 1, 1, None, 'from a import TaxCalculator'),
                ('fn:checkout', 'checkout', 'checkout', 'function', 'b.py', 3, 7,
                 'Run order settlement.', '(total: float) -> float'),
            ]
            db.executemany('INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?)', nodes)
            db.execute("INSERT INTO nodes_fts(nodes_fts) VALUES('rebuild')")
            db.executemany(
                'INSERT INTO edges(source, target, kind, line) VALUES (?,?,?,?)',
                [
                    ('fn:checkout', 'cls:tax', 'instantiates', 4),
                    ('fn:checkout', 'm:vat', 'calls', 6),
                    ('fn:checkout', 'm:vat', 'calls', 5),
                    ('fn:checkout', 'm:vat', 'calls', 5),
                ],
            )

    async def lookup(self, *, denied=(), **args):
        tool, = codegraph_plugin(denied_paths=denied).tools
        return await tool.execute(args, ToolContext(self.root, asyncio.Event()))

    async def test_end_line_signature_outline_filtering_and_call_site_lines(self):
        # Outline skips 'file' and 'import' clutter and includes end_line + sanitized signature.
        outline = await self.lookup(operation='outline', path='b.py')
        self.assertTrue(outline.success)
        self.assertEqual(
            outline.content['matches'],
            [{
                'name': 'checkout',
                'qualified_name': 'checkout',
                'kind': 'function',
                'path': 'b.py',
                'line': 3,
                'end_line': 7,
                'signature': '(total: float) -> float',
            }],
        )

        # Multiline long signature is collapsed and clipped to <= 200 chars; invalid end_line/ctrl sig omitted.
        near = await self.lookup(symbol='near_matches', operation='find')
        sig = near.content['matches'][0]['signature']
        self.assertNotIn('\n', sig)
        self.assertLessEqual(len(sig), 200)
        self.assertTrue(sig.endswith('…'))

        bad = await self.lookup(symbol='bad_span', operation='find')
        self.assertNotIn('end_line', bad.content['matches'][0])
        self.assertNotIn('signature', bad.content['matches'][0])

        # Callers return deduplicated sorted call_lines inside the caller file.
        callers = await self.lookup(symbol='TaxCalculator::compute_vat', operation='callers')
        self.assertEqual(callers.content['status'], 'ok')
        self.assertEqual(callers.content['symbol']['end_line'], 4)
        self.assertEqual(callers.content['matches'], [{
            'name': 'checkout',
            'qualified_name': 'checkout',
            'kind': 'function',
            'path': 'b.py',
            'line': 3,
            'end_line': 7,
            'signature': '(total: float) -> float',
            'relation': 'calls',
            'call_lines': [5, 6],
        }])

        # Callees return caller_lines (call sites inside anchor symbol.path) alongside callee spans.
        callees = await self.lookup(symbol='checkout', operation='callees')
        self.assertEqual(callees.content['status'], 'ok')
        by_name = {m['name']: m for m in callees.content['matches']}
        self.assertEqual(by_name['TaxCalculator']['caller_lines'], [4])
        self.assertEqual(by_name['compute_vat']['caller_lines'], [5, 6])
        self.assertEqual(by_name['compute_vat']['line'], 2)
        self.assertEqual(by_name['compute_vat']['end_line'], 4)

    async def test_fts_and_substring_symbol_search_with_freshness_guards(self):
        # 1. FTS5 multi-term match across name + docstring.
        vat = await self.lookup(symbol='value added vat', operation='search')
        self.assertEqual(vat.content['status'], 'ok')
        self.assertEqual(vat.content['matches'][0]['qualified_name'], 'TaxCalculator::compute_vat')
        self.assertIn('search_text', vat.content.get('hint', ''))

        # 2. CamelCase suffix ("Calculator") and CJK docstring ("税率") hit via Tier-2 fallback.
        suffix = await self.lookup(symbol='Calculator', operation='search')
        self.assertEqual([m['name'] for m in suffix.content['matches'][:2]], ['TaxCalculator', 'compute_vat'])

        cjk = await self.lookup(symbol='税率计算', operation='search')
        self.assertEqual([m['qualified_name'] for m in cjk.content['matches']], ['TaxCalculator::compute_vat'])

        # 3. FTS5 reserved operator words ("near", "not", "or") never raise syntax errors.
        kw = await self.lookup(symbol='near OR not', operation='search')
        self.assertTrue(kw.success)
        self.assertEqual(kw.content['matches'][0]['name'], 'near_matches')

        # 4. Denied or stale files are strictly excluded and set partial=True.
        denied = await self.lookup(symbol='compute_vat', operation='search', denied=('a.py',))
        self.assertEqual(denied.content['matches'], [])
        self.assertTrue(denied.content['partial'])

        (self.root / 'a.py').write_text('class Rewritten:\n    pass\n', encoding='utf-8')
        stale = await self.lookup(symbol='compute_vat', operation='search')
        self.assertEqual(stale.content['matches'], [])
        self.assertTrue(stale.content['partial'])
