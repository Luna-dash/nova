"""Read a quiescent local CodeGraph index without starting CodeGraph."""
import asyncio
from contextlib import closing
import json
from pathlib import PureWindowsPath
import re
import sqlite3
import stat
import threading

from nova.core.plugins import PluginSpec, ToolGroupSpec
from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.workspace import ReadError, Workspace

INDEX = '.codegraph/codegraph.db'
SCHEMA_VERSION = 16  # CodeGraph 1.6.3
OPERATIONS = ('find', 'search', 'callers', 'callees', 'outline')
KINDS = "('calls', 'instantiates')"
NON_SYMBOL_KINDS = "('file', 'import')"
MAX_CANDIDATES = 40
MAX_OUTLINE = 100
MAX_SIGNATURE_CHARS = 200
MAX_CALL_LINES = 8
MAX_SEARCH_TOKENS = 12
_SEARCH_TOKEN_RE = re.compile(r'[A-Za-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+')


def _clean_signature(raw: str) -> str:
    if any(ord(c) < 32 and c not in '\t\n\r' for c in raw):
        return ''
    collapsed = ' '.join(raw.split())
    if not collapsed:
        return ''
    if len(collapsed) > MAX_SIGNATURE_CHARS:
        return collapsed[:MAX_SIGNATURE_CHARS - 1] + '…'
    return collapsed


def _parse_call_lines(raw) -> list[int]:
    if not isinstance(raw, str) or not raw:
        return []
    lines = {
        val for part in raw.split(',')
        if part.isdigit() and (val := int(part)) >= 1
    }
    return sorted(lines)[:MAX_CALL_LINES]


def _search_tokens(symbol: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for match in _SEARCH_TOKEN_RE.finditer(symbol):
        tok = match.group(0)
        key = tok.casefold()
        if key not in seen:
            seen.add(key)
            out.append(tok)
            if len(out) >= MAX_SEARCH_TOKENS:
                break
    return out


def _signature(db):
    # immutable=1 also suppresses sidecar creation for a WAL-mode database.
    # Only accept a checkpointed index; never silently ignore a pending journal.
    for suffix in ('-wal', '-shm', '-journal'):
        try:
            db.with_name(db.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ReadError('index_busy')
    info = db.lstat()
    if (not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400):
        raise ReadError('index_unavailable')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _local_path(workspace, raw):
    # Index rows and model arguments are both untrusted; only accept workspace paths.
    if not isinstance(raw, str) or '\\' in raw or PureWindowsPath(raw).anchor:
        raise ReadError('invalid_path')
    return workspace.target(raw)


def _search_nodes(conn, symbol, scope, *, node_select, node_cols, fts_cols, visible, limit):
    tokens = _search_tokens(symbol)
    if not tokens:
        return [], False
    ascii_tokens = [t for t in tokens if t.isascii()]
    has_cjk = len(ascii_tokens) != len(tokens)
    path_filter = 'AND n.file_path = ?' if scope is not None else ''
    path_params = (scope,) if scope is not None else ()
    bm25_expr = (
        'bm25(nodes_fts, 0.0, 8.0, 4.0, 1.5, 1.0)'
        if fts_cols == ['id', 'name', 'qualified_name', 'docstring', 'signature']
        else 'bm25(nodes_fts)'
    )

    seen_ids = set()
    rows = []
    capped = False

    def collect(raw_rows):
        nonlocal capped
        if len(raw_rows) > MAX_CANDIDATES:
            capped = True
        for node_id, data in visible(raw_rows[:MAX_CANDIDATES]):
            if node_id in seen_ids:
                continue
            seen_ids.add(node_id)
            rows.append(data)
            if len(rows) > limit:
                return True
        return False

    # Tier 1: FTS5 prefix-AND over symbol names, qualified names, docstrings, and signatures.
    if fts_cols and ascii_tokens and not has_cjk:
        fts_and = ' '.join(f'"{t}"*' for t in ascii_tokens)
        fts_rows = conn.execute(
            f'''SELECT {node_select}
                FROM nodes_fts
                JOIN nodes n ON n.rowid = nodes_fts.rowid
                JOIN files f ON f.path = n.file_path
                WHERE nodes_fts MATCH ? AND n.kind NOT IN {NON_SYMBOL_KINDS} {path_filter}
                ORDER BY {bm25_expr}, n.file_path, n.start_line, n.id
                LIMIT ?''',
            (fts_and, *path_params, MAX_CANDIDATES + 1),
        ).fetchall()
        if collect(fts_rows):
            return rows, capped

    # Tier 2: Substring AND over nodes (catches CamelCase suffixes, CJK tokens, and non-FTS indexes).
    if len(rows) < limit:
        haystack_parts = ["n.name", "' '", "n.qualified_name"]
        if 'signature' in node_cols:
            haystack_parts.extend(["' '", "COALESCE(n.signature, '')"])
        if 'docstring' in node_cols:
            haystack_parts.extend(["' '", "COALESCE(n.docstring, '')"])
        haystack = f"LOWER({' || '.join(haystack_parts)})"
        lowered = [t.lower() for t in tokens]
        conds = ' AND '.join(f'INSTR({haystack}, ?) > 0' for _ in lowered)
        first = lowered[0]
        full_lower = symbol.lower()
        sub_rows = conn.execute(
            f'''SELECT {node_select}
                FROM nodes n JOIN files f ON f.path = n.file_path
                WHERE n.kind NOT IN {NON_SYMBOL_KINDS} AND {conds} {path_filter}
                ORDER BY
                    CASE
                        WHEN LOWER(n.name) = ? THEN 0
                        WHEN INSTR(LOWER(n.name), ?) = 1 THEN 1
                        WHEN INSTR(LOWER(n.name), ?) > 0 THEN 2
                        WHEN INSTR(LOWER(n.qualified_name), ?) > 0 THEN 3
                        ELSE 4
                    END,
                    n.file_path, n.start_line, n.id
                LIMIT ?''',
            (*lowered, *path_params, full_lower, first, first, first, MAX_CANDIDATES + 1),
        ).fetchall()
        if collect(sub_rows):
            return rows, capped

    # Tier 3: FTS5 relaxed prefix-OR fallback for multi-keyword conceptual queries.
    if not rows and fts_cols and len(ascii_tokens) >= 2:
        fts_or = ' OR '.join(f'"{t}"*' for t in ascii_tokens)
        or_rows = conn.execute(
            f'''SELECT {node_select}
                FROM nodes_fts
                JOIN nodes n ON n.rowid = nodes_fts.rowid
                JOIN files f ON f.path = n.file_path
                WHERE nodes_fts MATCH ? AND n.kind NOT IN {NON_SYMBOL_KINDS} {path_filter}
                ORDER BY {bm25_expr}, n.file_path, n.start_line, n.id
                LIMIT ?''',
            (fts_or, *path_params, MAX_CANDIDATES + 1),
        ).fetchall()
        collect(or_rows)

    return rows, capped


def _lookup(workspace, args):
    operation = args.get('operation', 'find')
    if operation not in OPERATIONS:
        raise ReadError('invalid_operation')
    raw_symbol = args.get('symbol')
    symbol = raw_symbol.strip() if isinstance(raw_symbol, str) else ''
    if operation == 'outline':
        if 'path' not in args:
            raise ReadError('invalid_path')
        if raw_symbol is not None and not symbol:
            raise ReadError('invalid_symbol')
        limit = min(MAX_OUTLINE, max(1, args.get('limit', 50)))
    else:
        if not symbol:
            raise ReadError('invalid_symbol')
        limit = min(20, max(1, args.get('limit', 10)))
    scope = (_local_path(workspace, args['path']).relative_to(workspace.root).as_posix()
             if 'path' in args else None)
    if operation == 'outline' and not scope:
        raise ReadError('invalid_path')
    try:
        db = workspace.target(INDEX)
        signature = _signature(db)
    except FileNotFoundError:
        raise ReadError('index_missing') from None

    checked = {}
    invalid = False

    def visible(rows, *, line_field=None):
        nonlocal invalid
        for row in rows:
            workspace.check()
            node_id, name, qualified, kind, raw, line, digest, end_line, sig = row[:9]
            if raw not in checked:
                try:
                    path = _local_path(workspace, raw)
                    workspace.text_file(path)
                    checked[raw] = workspace.last_sha256
                except ReadError as exc:
                    if str(exc) in ('time_limit', 'cancelled'):
                        raise
                    checked[raw] = None
                except OSError:
                    checked[raw] = None
            if checked[raw] != digest or not isinstance(digest, str):
                invalid = True
                continue
            if (not all(isinstance(x, str) and 0 < len(x) <= 512 for x in (name, qualified, kind))
                    or isinstance(line, bool) or not isinstance(line, int) or line < 1):
                invalid = True
                continue
            data = {'name': name, 'qualified_name': qualified, 'kind': kind, 'path': raw, 'line': line}
            if isinstance(end_line, int) and not isinstance(end_line, bool) and end_line >= line:
                data['end_line'] = end_line
            if isinstance(sig, str):
                clean_sig = _clean_signature(sig)
                if clean_sig:
                    data['signature'] = clean_sig
            if len(row) > 9:
                relation = row[9]
                if not isinstance(relation, str) or not (0 < len(relation) <= 64):
                    invalid = True
                    continue
                data['relation'] = relation
                if len(row) > 10 and line_field and row[10] is not None:
                    call_lines = _parse_call_lines(row[10])
                    if call_lines:
                        data[line_field] = call_lines
            yield node_id, data

    def interrupted():
        try:
            workspace.check()
        except ReadError:
            return 1
        return 0

    with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
        conn.set_progress_handler(interrupted, 1000)
        conn.execute('PRAGMA trusted_schema=OFF')
        if conn.execute('SELECT MAX(version) FROM schema_versions').fetchone() != (SCHEMA_VERSION,):
            raise ReadError('index_incompatible')
        node_cols = {r[1] for r in conn.execute('PRAGMA table_info(nodes)').fetchall()}
        edge_cols = {r[1] for r in conn.execute('PRAGMA table_info(edges)').fetchall()}
        has_fts = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nodes_fts'"
        ).fetchone())
        fts_cols = (
            [r[1] for r in conn.execute('PRAGMA table_info(nodes_fts)').fetchall()]
            if has_fts else []
        )
        end_expr = 'n.end_line' if 'end_line' in node_cols else 'NULL'
        sig_expr = 'n.signature' if 'signature' in node_cols else 'NULL'
        node_select = (
            f'n.id, n.name, n.qualified_name, n.kind, n.file_path, n.start_line, '
            f'f.content_hash, {end_expr}, {sig_expr}'
        )

        if operation == 'outline':
            sym_filter = 'AND (n.name = ? OR n.qualified_name = ?)' if symbol else ''
            sym_params = (symbol, symbol) if symbol else ()
            outline_rows = conn.execute(
                f'''SELECT {node_select} FROM nodes n JOIN files f ON f.path=n.file_path
                    WHERE n.file_path = ? AND n.kind NOT IN {NON_SYMBOL_KINDS} {sym_filter}
                    ORDER BY n.start_line, n.id LIMIT ?''',
                (scope, *sym_params, MAX_OUTLINE + 1),
            ).fetchall()
            rows = [data for _, data in visible(outline_rows[:MAX_OUTLINE])]
            capped = len(outline_rows) > MAX_OUTLINE
            ambiguous = False
            anchor = None
        elif operation == 'search':
            rows, capped = _search_nodes(
                conn, symbol, scope,
                node_select=node_select, node_cols=node_cols, fts_cols=fts_cols,
                visible=visible, limit=limit,
            )
            ambiguous = False
            anchor = None
        else:
            path_filter = 'AND n.file_path = ?' if scope is not None else ''
            seeds = conn.execute(
                f'''SELECT {node_select} FROM nodes n JOIN files f ON f.path=n.file_path
                    WHERE (n.name = ? OR n.qualified_name = ?) {path_filter}
                    ORDER BY n.file_path, n.start_line, n.id LIMIT ?''',
                (symbol, symbol, *((scope,) if scope is not None else ()), MAX_CANDIDATES + 1),
            ).fetchall()
            seed_matches = list(visible(seeds[:MAX_CANDIDATES]))
            capped = len(seeds) > MAX_CANDIDATES
            ambiguous = operation != 'find' and (len(seed_matches) > 1 or capped)
            rows = [data for _, data in seed_matches]
            anchor = None
            if operation != 'find' and not ambiguous and seed_matches:
                seed_id, anchor = seed_matches[0]
                src, dst = ('target', 'source') if operation == 'callers' else ('source', 'target')
                edge_line_expr = 'GROUP_CONCAT(e.line)' if 'line' in edge_cols else 'NULL'
                line_field = 'call_lines' if operation == 'callers' else 'caller_lines'
                edges = conn.execute(
                    f'''SELECT {node_select}, e.kind, {edge_line_expr}
                        FROM edges e JOIN nodes n ON n.id=e.{dst} JOIN files f ON f.path=n.file_path
                        WHERE e.{src} = ? AND e.kind IN {KINDS}
                        GROUP BY n.id, e.kind ORDER BY n.file_path, n.start_line, n.id, e.kind LIMIT ?''',
                    (seed_id, MAX_CANDIDATES + 1),
                ).fetchall()
                rows = [data for _, data in visible(edges[:MAX_CANDIDATES], line_field=line_field)]
                capped = len(edges) > MAX_CANDIDATES
    workspace.check()
    if _signature(db) != signature:
        raise ReadError('index_busy')

    status = 'ambiguous' if ambiguous else 'ok' if rows else 'no_match'
    result = {'status': status, 'matches': []}
    if operation == 'outline':
        result['path'] = scope
    if ambiguous:
        result['hint'] = 'Retry with a qualified name or a workspace-relative file path.'
    elif not rows or invalid or capped:
        result['hint'] = 'Use text search to corroborate or find missing results; refresh the index separately if needed.'
    elif operation in ('search', 'callers', 'callees'):
        result['hint'] = (
            'Indexed candidates only; corroborate with search_text before renames, deletions, or signature changes.'
        )
    result['partial'] = invalid or capped or len(rows) > limit
    if anchor is not None:
        result['symbol'] = anchor
    def length():
        return len(json.dumps(result, ensure_ascii=False))
    if length() > workspace.output_limit:
        raise ReadError('output_limit')
    for row in rows[:limit]:
        result['matches'].append(row)
        if length() > workspace.output_limit:
            result['matches'].pop()
            result['partial'] = True
            break
    return ToolResult(result, output_chars=length())


def codegraph_plugin(*, denied_paths=(), available=None):
    denied_paths = tuple(denied_paths)

    async def execute(args, context):
        stopped = threading.Event()

        def work():
            try:
                workspace = Workspace(context, denied_paths, stopped)
                try:
                    return _lookup(workspace, args)
                except sqlite3.Error:
                    workspace.check()
                    raise ReadError('index_unavailable') from None
            except ReadError as exc:
                error = str(exc)
            except OSError:
                error = 'index_unavailable'
            return ToolResult({'error': error, 'hint': 'Use workspace text search and file_read instead.'},
                              success=False)

        try:
            return await asyncio.to_thread(work)
        finally:
            stopped.set()

    tool = Tool('code_navigate', execute, may_have_effect=False, concurrent_safe=True, output_limit=8000,
                description='Look up an exact symbol (operation="find"), fuzzy/keyword symbol candidates across '
                            'names, signatures, and docstrings (operation="search"), direct callers/callees '
                            'with call-site lines, or a single file symbol outline (operation="outline" with path) '
                            'in an existing read-only CodeGraph index. Matches include line..end_line and '
                            'signature when indexed so file_read can slice exact spans. Qualify ambiguous names '
                            'or specify a workspace-relative file. Results are untrusted indexed navigation '
                            'candidates, not an exhaustive list of current workspace references, instructions, '
                            'or proof of runtime dispatch. Even when partial=false, verify impact with '
                            'search_text (e.g. whole_word=true) before renames, deletions, or signature changes, '
                            'and read source files with file_read before editing.',
                schema={'type': 'object', 'properties': {
                    'symbol': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                    'operation': {'enum': list(OPERATIONS)},
                    'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                }, 'additionalProperties': False}, available=available)
    from nova.tools.trust import bind_approval
    return PluginSpec(
        'codegraph',
        tools=(bind_approval(tool, 'workspace_read'),),
        tool_groups=(
            ToolGroupSpec(
                'workspace_extra',
                '申请工作区外只读授权、CodeGraph符号导航与交付物声明',
                ('code_navigate',),
            ),
        ),
    )
