"""Deterministic reversible micro-compaction with frozen watermarks.

Stored history in SQLite is never mutated. Heavy reversible outputs from earlier
runs or older completed batches in the active run — plus superseded file reads
whose files were subsequently modified or re-read — are reduced to compact
re-readable stubs only when cache is cold or when an ROI gate confirms large
runway recovery at the compaction trigger. Once accepted, the pruned call-ID
set is frozen so subsequent steps remain strictly append-only and cache-stable.
"""
from copy import deepcopy
import json
import re

MIN_PRUNE_CHARS = 2_500
MIN_SUPERSEDED_CHARS = 600
MIN_SAVED_TOKENS = 400
DEFAULT_KEEP_RECENT_BATCHES = 3
PREVIEW_CHARS = 220
EXEC_PREVIEW_CHARS = 600
ARG_PREVIEW_CHARS = 600
_METADATA_ARG_KEYS = frozenset({
    'path', 'url', 'summary', 'type', 'mode', 'id', 'record_id', 'output_id',
    'artifact_id', 'call_id', 'query', 'cwd', 'encoding', 'sheet',
})
REVERSIBLE_READ_TOOLS = frozenset({
    'read_attachment', 'file_read', 'read_file',
    'output_read', 'code_run', 'web_scan', 'web_execute_js', 'search_text', 'context_page',
    'web_fetch', 'web_search', 'web_map',
    'gui_uia_snapshot', 'gui_ocr', 'list_files', 'code_navigate',
})
_LINE_PREFIX_RE = re.compile(r'^(\d+):\s?(.*)$')


def _preview_text(text, limit=PREVIEW_CHARS):
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + '…'


def _head_tail_preview(text, limit=EXEC_PREVIEW_CHARS, *, head_ratio=0.35):
    if len(text) <= limit:
        return text
    if limit < 80:
        return _preview_text(text, limit)
    marker_reserve = 44
    avail = max(20, limit - marker_reserve)
    head_len = max(10, int(avail * head_ratio))
    tail_len = max(10, avail - head_len)
    omitted = max(0, len(text) - head_len - tail_len)
    marker = f'\n… [omitted {omitted} chars] …\n'
    return f'{text[:head_len].rstrip()}{marker}{text[-tail_len:].lstrip()}'


def _prune_read_attachment(result, *, min_chars=MIN_PRUNE_CHARS):
    text = result.get('text')
    if not isinstance(text, str) or len(text) <= min_chars or result.get('microcompacted'):
        return None
    artifact_id = result.get('artifact_id')
    if not isinstance(artifact_id, str) or not artifact_id:
        return None
    compact = {k: v for k, v in result.items() if k != 'text'}
    offset = result.get('offset', 0)
    compact['text_preview'] = _preview_text(text)
    compact['microcompacted'] = True
    compact['omitted_chars'] = max(0, len(text) - len(compact['text_preview']))
    extra = ''
    if result.get('page_range'):
        pr = result['page_range']
        if isinstance(pr, list) and len(pr) == 2:
            extra = f', page_start={pr[0]}, page_end={pr[1]}'
    elif result.get('sheet'):
        extra = f", sheet={result['sheet']!r}"
    compact['re_read_hint'] = (
        f'Reversible excerpt pruned from prior run to save context; '
        f'call read_attachment(artifact_id={artifact_id!r}, offset={offset}{extra}) to restore if needed.'
    )
    return compact


def _line_number(item, fallback):
    if not isinstance(item, dict):
        return fallback
    for key in ('number', 'line'):
        val = item.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    return fallback


def _prune_file_read(result, *, min_chars=MIN_PRUNE_CHARS, superseded=False, record_id=None):
    if result.get('microcompacted'):
        return None
    path = result.get('path')
    if not isinstance(path, str) or not path:
        return None
    reason_prefix = (
        'Stale file excerpt pruned (file was later modified or re-read); '
        if superseded else
        'Reversible file excerpt pruned to save context; '
    )
    history_suffix = (
        f', or context_page(record_id={record_id!r}) for the original historical excerpt'
        if superseded and isinstance(record_id, str) and record_id else ''
    )
    restore_target = 'for current file contents' if superseded else 'to restore if needed'
    # Compact content format ("35: ...")
    content = result.get('content')
    if isinstance(content, str) and len(content) > min_chars:
        raw_lines = content.splitlines()
        if not raw_lines:
            return None
        first_line = result.get('start_line')
        if not isinstance(first_line, int) or first_line <= 0:
            m0 = _LINE_PREFIX_RE.match(raw_lines[0])
            first_line = int(m0.group(1)) if m0 else 1
        last_line = result.get('end_line')
        if not isinstance(last_line, int) or last_line < first_line:
            m1 = _LINE_PREFIX_RE.match(raw_lines[-1])
            last_line = int(m1.group(1)) if m1 else first_line + len(raw_lines) - 1
        preview_lines = []
        used = 0
        for idx, raw_line in enumerate(raw_lines[:4]):
            m = _LINE_PREFIX_RE.match(raw_line)
            num = int(m.group(1)) if m else first_line + idx
            snippet = m.group(2) if m else raw_line
            if used + len(snippet) > PREVIEW_CHARS:
                snippet = _preview_text(snippet, max(40, PREVIEW_CHARS - used))
            preview_lines.append({'number': num, 'text': snippet})
            used += len(snippet)
            if used >= PREVIEW_CHARS:
                break
        compact = {k: v for k, v in result.items() if k != 'content'}
        compact['line_range'] = [first_line, last_line]
        compact['lines_preview'] = preview_lines
        compact['microcompacted'] = True
        if superseded:
            compact['superseded'] = True
        compact['omitted_lines'] = max(0, len(raw_lines) - len(preview_lines))
        compact['re_read_hint'] = (
            f'{reason_prefix}'
            f'call file_read(path={path!r}, start={first_line}, count={len(raw_lines)}) '
            f'{restore_target}{history_suffix}.'
        )
        return compact

    # Legacy lines list format (immutable older SQLite history)
    lines = result.get('lines')
    if not isinstance(lines, list) or not lines:
        return None
    total_chars = sum(len(str(item.get('text', ''))) for item in lines if isinstance(item, dict))
    if total_chars <= min_chars:
        return None
    first_line = _line_number(lines[0], 1)
    last_line = _line_number(lines[-1], first_line + len(lines) - 1)
    preview_lines = []
    used = 0
    for idx, item in enumerate(lines[:4]):
        if not isinstance(item, dict):
            continue
        snippet = str(item.get('text', ''))
        if used + len(snippet) > PREVIEW_CHARS:
            snippet = _preview_text(snippet, max(40, PREVIEW_CHARS - used))
        line_key = 'number' if 'number' in item else 'line'
        preview_lines.append({line_key: _line_number(item, first_line + idx), 'text': snippet})
        used += len(snippet)
        if used >= PREVIEW_CHARS:
            break
    compact = {k: v for k, v in result.items() if k != 'lines'}
    compact['line_range'] = [first_line, last_line]
    compact['lines_preview'] = preview_lines
    compact['microcompacted'] = True
    if superseded:
        compact['superseded'] = True
    compact['omitted_lines'] = max(0, len(lines) - len(preview_lines))
    compact['re_read_hint'] = (
        f'{reason_prefix}'
        f'call file_read(path={path!r}, start={first_line}, count={len(lines)}) '
        f'{restore_target}{history_suffix}.'
    )
    return compact


def _prune_output_read(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    output_id = result.get('output_id')
    if not isinstance(output_id, str) or not output_id:
        return None
    stream = result.get('stream', 'stdout')
    offset = result.get('offset', 0)
    text = result.get('text')
    if isinstance(text, str):
        if len(text) <= min_chars:
            return None
        compact = {k: v for k, v in result.items() if k != 'text'}
        compact['text_preview'] = _head_tail_preview(text)
        compact['microcompacted'] = True
        compact['omitted_chars'] = max(0, len(text) - len(compact['text_preview']))
        compact['re_read_hint'] = (
            f'Reversible output slice pruned from prior run; '
            f'call output_read(output_id={output_id!r}, stream={stream!r}, offset={offset}) to restore if needed.'
        )
        return compact
    matches = result.get('matches')
    if isinstance(matches, list) and matches:
        raw_len = len(json.dumps(matches, ensure_ascii=False))
        if raw_len <= min_chars:
            return None
        preview = matches[:6]
        compact = {k: v for k, v in result.items() if k != 'matches'}
        compact['match_count'] = len(matches)
        compact['matches_preview'] = preview
        compact['omitted_matches'] = max(0, len(matches) - len(preview))
        compact['microcompacted'] = True
        compact['re_read_hint'] = (
            f'Reversible output match index pruned from prior run; '
            f'call output_read(output_id={output_id!r}, stream={stream!r}, mode=\'matches\', query=...) to restore if needed.'
        )
        return compact
    return None


def _prune_archived_execution(result, *, min_chars=MIN_PRUNE_CHARS):
    """Prune oversized stdout/stderr/html/text ONLY when output_archive.output_id is persisted."""
    if result.get('microcompacted'):
        return None
    archive = result.get('output_archive')
    if not isinstance(archive, dict) or not isinstance(archive.get('output_id'), str) or not archive['output_id']:
        return None
    output_id = archive['output_id']
    heavy_fields = [k for k in ('stdout', 'stderr', 'html', 'text', 'preview')
                    if isinstance(result.get(k), str) and len(result[k]) > min_chars]
    if not heavy_fields:
        return None
    compact = dict(result)
    omitted = 0
    for key in heavy_fields:
        raw = compact.pop(key)
        preview = _head_tail_preview(raw)
        compact[key + '_preview'] = preview
        omitted += max(0, len(raw) - len(preview))
    compact['microcompacted'] = True
    compact['omitted_chars'] = omitted
    compact['re_read_hint'] = (
        f'Reversible archived output pruned from prior run; '
        f'call output_read(output_id={output_id!r}) to restore if needed.'
    )
    return compact


def _prune_search_text(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    files = result.get('files')
    if isinstance(files, list) and files:
        raw_len = len(json.dumps(files, ensure_ascii=False))
        if raw_len <= min_chars:
            return None
        preview = [str(f) for f in files[:12]]
        compact = {k: v for k, v in result.items() if k != 'files'}
        compact['file_count'] = len(files)
        compact['files_preview'] = preview
        compact['omitted_files'] = max(0, len(files) - len(preview))
        compact['microcompacted'] = True
        compact['re_read_hint'] = 'Reversible file search results pruned from prior run; re-run search_text(output_mode="files", ...) to restore if needed.'
        return compact
    counts = result.get('counts')
    if isinstance(counts, list) and counts:
        raw_len = len(json.dumps(counts, ensure_ascii=False))
        if raw_len <= min_chars:
            return None
        preview = counts[:12]
        compact = {k: v for k, v in result.items() if k != 'counts'}
        compact['file_count'] = len(counts)
        compact['counts_preview'] = preview
        compact['omitted_files'] = max(0, len(counts) - len(preview))
        compact['microcompacted'] = True
        compact['re_read_hint'] = 'Reversible search counts pruned from prior run; re-run search_text(output_mode="counts", ...) to restore if needed.'
        return compact
    matches = result.get('matches')
    if not isinstance(matches, list) or not matches:
        return None
    total_chars = sum(len(m) if isinstance(m, str) else len(str(m)) for m in matches)
    if total_chars <= min_chars:
        return None
    preview = []
    used = 0
    for item in matches[:4]:
        s = item if isinstance(item, str) else str(item)
        if used + len(s) > PREVIEW_CHARS:
            s = _preview_text(s, max(40, PREVIEW_CHARS - used))
        preview.append(s)
        used += len(s)
        if used >= PREVIEW_CHARS:
            break
    compact = {k: v for k, v in result.items() if k != 'matches'}
    compact['match_count'] = len(matches)
    compact['matches_preview'] = preview
    compact['microcompacted'] = True
    compact['omitted_matches'] = max(0, len(matches) - len(preview))
    compact['re_read_hint'] = 'Reversible search results pruned from prior run; re-run search_text with the same query to restore if needed.'
    return compact


def _prune_context_page(result, *, min_chars=MIN_PRUNE_CHARS):
    text = result.get('text')
    if not isinstance(text, str) or len(text) <= min_chars or result.get('microcompacted'):
        return None
    record_id = result.get('record_id') or (result.get('source') or {}).get('record_id')
    compact = {k: v for k, v in result.items() if k != 'text'}
    compact['text_preview'] = _head_tail_preview(text)
    compact['microcompacted'] = True
    compact['omitted_chars'] = max(0, len(text) - len(compact['text_preview']))
    offset = result.get('offset', 0)
    if isinstance(record_id, str) and record_id:
        compact['re_read_hint'] = (
            f'Reversible history page pruned from prior run; '
            f'call context_page(record_id={record_id!r}, offset={offset}) to restore if needed.'
        )
    else:
        compact['re_read_hint'] = 'Reversible history page pruned from prior run; re-call context_page to restore if needed.'
    return compact


def _prune_web_fetch(result, *, min_chars=MIN_PRUNE_CHARS):
    content = result.get('content')
    if not isinstance(content, str) or len(content) <= min_chars or result.get('microcompacted'):
        return None
    url = result.get('final_url') or result.get('url') or ''
    compact = {k: v for k, v in result.items() if k not in ('content', 'attempts')}
    preview = _preview_text(content)
    compact['content_preview'] = preview
    compact['microcompacted'] = True
    compact['omitted_chars'] = max(0, len(content) - len(preview))
    compact['re_read_hint'] = (
        f'Reversible web page content pruned from prior run; '
        f'call web_fetch(url={url!r}) to restore if needed.'
        if url else 'Reversible web page content pruned from prior run; re-call web_fetch to restore if needed.'
    )
    return compact


def _prune_web_search(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    items = result.get('results')
    if not isinstance(items, list) or not items:
        return None
    raw_len = len(json.dumps(items, ensure_ascii=False))
    if raw_len <= min_chars:
        return None
    preview = []
    for item in items[:6]:
        if isinstance(item, dict):
            entry = {}
            if item.get('title'):
                entry['title'] = _preview_text(str(item['title']), 80)
            if item.get('url'):
                entry['url'] = str(item['url'])
            if entry:
                preview.append(entry)
    compact = {k: v for k, v in result.items() if k not in ('results', 'attempts')}
    compact['result_count'] = len(items)
    compact['results_preview'] = preview
    compact['microcompacted'] = True
    compact['omitted_chars'] = max(0, raw_len - len(json.dumps(preview, ensure_ascii=False)))
    query = result.get('query') or ''
    compact['re_read_hint'] = (
        f'Reversible web search snippets pruned from prior run; '
        f'call web_search(query={query!r}) or web_fetch(url=...) to restore if needed.'
        if query else 'Reversible web search snippets pruned from prior run; re-call web_search to restore if needed.'
    )
    return compact


def _prune_web_map(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    links = result.get('links')
    if not isinstance(links, list) or not links:
        return None
    raw_len = len(json.dumps(links, ensure_ascii=False))
    if raw_len <= min_chars:
        return None
    preview = []
    for link in links[:8]:
        if isinstance(link, dict) and link.get('url'):
            entry = str(link['url'])
            if link.get('title'):
                entry = f"{entry} ({_preview_text(str(link['title']), 60)})"
            preview.append(entry)
        else:
            preview.append(str(link)[:200])
    compact = {k: v for k, v in result.items() if k not in ('links', 'attempts')}
    compact['count'] = len(links)
    compact['links_preview'] = preview
    compact['omitted_links'] = max(0, len(links) - len(preview))
    compact['microcompacted'] = True
    url = result.get('url') or ''
    compact['re_read_hint'] = (
        f'Reversible site map pruned from prior run; call web_map(url={url!r}) to restore if needed.'
        if url else 'Reversible site map pruned from prior run; re-call web_map to restore if needed.'
    )
    return compact


def _prune_gui_uia_snapshot(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    tree = result.get('tree') if isinstance(result.get('tree'), str) else ''
    elements = result.get('elements') if isinstance(result.get('elements'), list) else None
    raw_len = len(tree) + (len(json.dumps(elements, ensure_ascii=False)) if elements else 0)
    if raw_len <= min_chars:
        return None
    compact = {k: v for k, v in result.items() if k not in ('tree', 'elements')}
    preview = _preview_text(tree) if tree else ''
    if preview:
        compact['tree_preview'] = preview
    compact['microcompacted'] = True
    compact['omitted_chars'] = max(0, raw_len - len(preview))
    hwnd = result.get('hwnd')
    compact['re_read_hint'] = (
        f'Reversible UIA snapshot pruned from prior run; call gui_uia_snapshot(hwnd={hwnd!r}) to inspect live UI if needed.'
        if hwnd is not None else 'Reversible UIA snapshot pruned from prior run; re-call gui_uia_snapshot if needed.'
    )
    return compact


def _prune_gui_ocr(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    text = result.get('text') if isinstance(result.get('text'), str) else ''
    details = result.get('details') if isinstance(result.get('details'), list) else None
    raw_len = len(text) + (len(json.dumps(details, ensure_ascii=False)) if details else 0)
    if raw_len <= min_chars:
        return None
    compact = {k: v for k, v in result.items() if k not in ('text', 'details')}
    preview = _preview_text(text) if text else ''
    if preview:
        compact['text_preview'] = preview
    if details is not None:
        compact['details_count'] = len(details)
    compact['microcompacted'] = True
    compact['omitted_chars'] = max(0, raw_len - len(preview))
    compact['re_read_hint'] = 'Reversible OCR text pruned from prior run; re-call gui_ocr to restore if needed.'
    return compact


def _prune_web_scan(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    archived = _prune_archived_execution(result, min_chars=min_chars)
    if archived is not None:
        return archived
    content = result.get('content')
    if not isinstance(content, str) or len(content) <= min_chars:
        return None
    compact = {k: v for k, v in result.items() if k != 'content'}
    preview = _preview_text(content)
    compact['content_preview'] = preview
    compact['microcompacted'] = True
    compact['omitted_chars'] = max(0, len(content) - len(preview))
    compact['re_read_hint'] = 'Reversible browser page snapshot pruned from prior run; call web_scan again to inspect live DOM if needed.'
    return compact


def _prune_list_files(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    entries = result.get('entries')
    if not isinstance(entries, list) or not entries:
        return None
    raw_len = len(json.dumps(entries, ensure_ascii=False))
    if raw_len <= min_chars:
        return None
    preview = [
        (e.get('path') if isinstance(e, dict) and isinstance(e.get('path'), str) else str(e))
        for e in entries[:12]
    ]
    compact = {k: v for k, v in result.items() if k != 'entries'}
    compact['entry_count'] = len(entries)
    compact['entries_preview'] = preview
    compact['omitted_entries'] = max(0, len(entries) - len(preview))
    compact['microcompacted'] = True
    compact['re_read_hint'] = 'Reversible directory listing pruned from prior run; re-call list_files to restore if needed.'
    return compact


def _prune_code_navigate(result, *, min_chars=MIN_PRUNE_CHARS):
    if result.get('microcompacted'):
        return None
    matches = result.get('matches')
    if not isinstance(matches, list) or not matches:
        return None
    raw_len = len(json.dumps(matches, ensure_ascii=False))
    if raw_len <= min_chars:
        return None
    preview = matches[:10]
    compact = {k: v for k, v in result.items() if k != 'matches'}
    compact['match_count'] = len(matches)
    compact['matches_preview'] = preview
    compact['omitted_matches'] = max(0, len(matches) - len(preview))
    compact['microcompacted'] = True
    path = result.get('path')
    hint_target = f'code_navigate(operation="outline", path={path!r})' if isinstance(path, str) and path else 'code_navigate'
    compact['re_read_hint'] = f'Reversible symbol navigation results pruned from prior run; call {hint_target} to restore if needed.'
    return compact


def _normalize_path_key(path):
    if not isinstance(path, str):
        return None
    cleaned = path.strip().replace('\\', '/')
    while cleaned.startswith('./'):
        cleaned = cleaned[2:]
    return cleaned or None


def _prune_tool_result(tool_name, result, *, superseded=False, min_chars=MIN_PRUNE_CHARS, record_id=None):
    if tool_name == 'read_attachment':
        replacement = _prune_read_attachment(result, min_chars=min_chars)
    elif tool_name in ('file_read', 'read_file'):
        replacement = _prune_file_read(
            result,
            min_chars=min(MIN_SUPERSEDED_CHARS, min_chars) if superseded else min_chars,
            superseded=superseded,
            record_id=record_id,
        )
    elif tool_name == 'output_read':
        replacement = _prune_output_read(result, min_chars=min_chars)
    elif tool_name in ('code_run', 'web_execute_js'):
        replacement = _prune_archived_execution(result, min_chars=min_chars)
    elif tool_name == 'web_scan':
        replacement = _prune_web_scan(result, min_chars=min_chars)
    elif tool_name == 'search_text':
        replacement = _prune_search_text(result, min_chars=min_chars)
    elif tool_name == 'context_page':
        replacement = _prune_context_page(result, min_chars=min_chars)
    elif tool_name == 'web_fetch':
        replacement = _prune_web_fetch(result, min_chars=min_chars)
    elif tool_name == 'web_search':
        replacement = _prune_web_search(result, min_chars=min_chars)
    elif tool_name == 'web_map':
        replacement = _prune_web_map(result, min_chars=min_chars)
    elif tool_name == 'gui_uia_snapshot':
        replacement = _prune_gui_uia_snapshot(result, min_chars=min_chars)
    elif tool_name == 'gui_ocr':
        replacement = _prune_gui_ocr(result, min_chars=min_chars)
    elif tool_name == 'list_files':
        replacement = _prune_list_files(result, min_chars=min_chars)
    elif tool_name == 'code_navigate':
        replacement = _prune_code_navigate(result, min_chars=min_chars)
    else:
        replacement = None
    if replacement is None and tool_name not in ('code_run', 'web_execute_js'):
        # Fallback for results truncated and archived by controller output_boundary (`preview` + `output_archive`).
        replacement = _prune_archived_execution(result, min_chars=min_chars)
    return replacement


def _completed_call_ids(rows):
    """Collect call IDs that already have a paired tool result row (never touch in-flight calls)."""
    completed = set()
    for row in rows:
        message = row.get('message')
        if not isinstance(message, dict) or message.get('role') != 'tool':
            continue
        content = message.get('content')
        if isinstance(content, dict) and isinstance(content.get('call_id'), str):
            completed.add(content['call_id'])
    return completed


def _prune_call_args(call, *, record_id, min_chars=MIN_PRUNE_CHARS):
    """View-only head+tail fold for oversized string tool arguments (e.g. file_write/file_patch/code_run)."""
    args = call.get('args')
    if not isinstance(args, dict):
        return None
    updated = None
    for key, val in args.items():
        if key in _METADATA_ARG_KEYS or not isinstance(val, str) or len(val) <= min_chars:
            continue
        if val.startswith('[microcompacted arg:'):
            continue
        preview = _head_tail_preview(val, limit=ARG_PREVIEW_CHARS, head_ratio=0.40)
        omitted = max(0, len(val) - len(preview))
        if updated is None:
            updated = dict(args)
        updated[key] = (
            f'[microcompacted arg: {omitted} chars omitted; '
            f'call context_page(record_id={record_id!r}) to inspect full args]\n{preview}'
        )
    return updated


def _index_calls_and_batches(rows, active_run):
    """Map call IDs to tool metadata and collect active-run assistant tool batches."""
    tool_names = {}
    call_args = {}
    active_batches = []
    for row in rows:
        message = row.get('message')
        if not isinstance(message, dict) or message.get('role') != 'assistant':
            continue
        content = message.get('content')
        if not isinstance(content, dict):
            continue
        batch_ids = []
        for call in content.get('calls', ()):
            if isinstance(call, dict) and isinstance(call.get('id'), str) and isinstance(call.get('name'), str):
                cid = call['id']
                tool_names[cid] = call['name']
                if isinstance(call.get('args'), dict):
                    call_args[cid] = call['args']
                batch_ids.append(cid)
        if batch_ids and active_run is not None and row.get('run_id') == active_run:
            active_batches.append(batch_ids)
    return tool_names, call_args, active_batches


def _extract_file_read_range(result):
    """Return inclusive ``(start_line, end_line)`` for a file_read result, or ``None`` if unknown."""
    if not isinstance(result, dict):
        return None
    s = result.get('start_line')
    e = result.get('end_line')
    if (isinstance(s, int) and not isinstance(s, bool) and s > 0
            and isinstance(e, int) and not isinstance(e, bool) and e >= s):
        return (s, e)
    content = result.get('content')
    if isinstance(content, str) and content.strip():
        raw_lines = [ln for ln in content.splitlines() if ln.strip()]
        if raw_lines:
            m0 = _LINE_PREFIX_RE.match(raw_lines[0])
            m1 = _LINE_PREFIX_RE.match(raw_lines[-1])
            if m0 and m1:
                lo, hi = int(m0.group(1)), int(m1.group(1))
                if lo > 0 and hi >= lo:
                    return (lo, hi)
    lines = result.get('lines')
    if isinstance(lines, list) and lines:
        first = _line_number(lines[0], 0)
        last = _line_number(lines[-1], 0)
        if first > 0 and last >= first:
            return (first, last)
    return None


def _find_superseded_read_ids(rows, tool_names, call_args, *, latest_batch_ids=frozenset()):
    """Identify earlier file_read calls fully covered by a later read range or confirmed full overwrite.

    - Only ``file_write`` with explicit ``mode='overwrite'`` marks earlier reads of the same path superseded.
    - Non-overwrite writes (``append``/``prepend``/``create``/unspecified) and ``file_patch`` clear accumulated
      later line ranges for that path so post-edit line numbers never falsely supersede pre-edit reads.
    - Paths keep case by default so case-sensitive filesystems never merge distinct files like ``A.py`` and ``a.py``.
    """
    events = []  # (call_id, tool_name, path_key, line_range, write_mode)
    for row in rows:
        if row.get('pinned'):
            continue
        message = row.get('message')
        if not isinstance(message, dict) or message.get('role') != 'tool':
            continue
        content = message.get('content')
        if not isinstance(content, dict):
            continue
        cid = content.get('call_id')
        result = content.get('result')
        if isinstance(result, dict) and isinstance(result.get('invalidated_observations'), list):
            for inv_raw in result['invalidated_observations']:
                inv_key = _normalize_path_key(inv_raw)
                if inv_key:
                    events.append((cid or '', '__invalidated__', inv_key, None, None))
        if content.get('state') != 'succeeded':
            continue
        name = tool_names.get(cid)
        if name not in ('file_read', 'read_file', 'file_write', 'file_patch'):
            continue
        args = call_args.get(cid) or {}
        path_raw = (result.get('path') if isinstance(result, dict) else None) or args.get('path')
        key = _normalize_path_key(path_raw)
        if not key:
            continue
        line_range = _extract_file_read_range(result) if name in ('file_read', 'read_file') else None
        write_mode = args.get('mode') if name == 'file_write' else None
        events.append((cid, name, key, line_range, write_mode))

    overwritten_paths: set[str] = set()
    later_read_ranges: dict[str, list[tuple[int, int]]] = {}
    superseded = set()
    for cid, name, key, line_range, write_mode in reversed(events):
        if name in ('file_read', 'read_file'):
            covered_by_write = key in overwritten_paths
            covered_by_read = (
                line_range is not None
                and any(lo <= line_range[0] and hi >= line_range[1]
                        for lo, hi in later_read_ranges.get(key, ()))
            )
            if (covered_by_write or covered_by_read) and cid not in latest_batch_ids:
                superseded.add(cid)
            if line_range is not None:
                later_read_ranges.setdefault(key, []).append(line_range)
        elif name == '__invalidated__':
            overwritten_paths.add(key)
            later_read_ranges.pop(key, None)
        elif name == 'file_write' and write_mode == 'overwrite':
            overwritten_paths.add(key)
        else:
            # Partial edit (file_patch) or non-overwrite write (append/prepend/create/unknown)
            # may shift or alter line coordinates; do not project later read ranges across it.
            later_read_ranges.pop(key, None)
    return superseded


def apply_microcompaction(
    rows,
    pruned_call_ids,
    *,
    superseded_ids=frozenset(),
    min_chars=MIN_PRUNE_CHARS,
    fold_call_args=True,
):
    """Deterministically apply a frozen set of pruned call IDs without mutating ``rows``."""
    if not pruned_call_ids:
        return rows, 0
    tool_names, _, _ = _index_calls_and_batches(rows, active_run=None)
    completed_ids = _completed_call_ids(rows) if fold_call_args else frozenset()
    pruned_seen = set()
    output = []
    for row in rows:
        if row.get('pinned'):
            output.append(row)
            continue
        message = row.get('message')
        if not isinstance(message, dict):
            output.append(row)
            continue
        role = message.get('role')
        content = message.get('content')
        if role == 'assistant' and fold_call_args and isinstance(content, dict):
            calls = content.get('calls')
            if isinstance(calls, list) and calls:
                cloned = None
                for idx, call in enumerate(calls):
                    if not isinstance(call, dict):
                        continue
                    call_id = call.get('id')
                    if call_id not in pruned_call_ids or call_id not in completed_ids:
                        continue
                    record_id = row.get('id') or call_id
                    new_args = _prune_call_args(call, record_id=record_id, min_chars=min_chars)
                    if new_args is None:
                        continue
                    if cloned is None:
                        cloned = deepcopy(row)
                    cloned['message']['content']['calls'][idx]['args'] = new_args
                    pruned_seen.add(call_id)
                output.append(cloned if cloned is not None else row)
                continue
            output.append(row)
            continue
        if role != 'tool':
            output.append(row)
            continue
        if not isinstance(content, dict) or content.get('state') != 'succeeded':
            output.append(row)
            continue
        call_id = content.get('call_id')
        if call_id not in pruned_call_ids:
            output.append(row)
            continue
        tool_name = tool_names.get(call_id)
        result = content.get('result')
        if tool_name not in REVERSIBLE_READ_TOOLS or not isinstance(result, dict):
            output.append(row)
            continue
        replacement = _prune_tool_result(
            tool_name,
            result,
            superseded=(call_id in superseded_ids),
            min_chars=min_chars,
            record_id=row.get('id') or call_id,
        )
        if replacement is None:
            output.append(row)
            continue
        cloned = deepcopy(row)
        cloned['message']['content']['result'] = replacement
        output.append(cloned)
        pruned_seen.add(call_id)
    return output, len(pruned_seen)


def plan_microcompaction(
    rows,
    *,
    active_run=None,
    keep_recent_batches=DEFAULT_KEEP_RECENT_BATCHES,
    fold_superseded_reads=True,
    fold_call_args=True,
    include_active_run=True,
    min_chars=MIN_PRUNE_CHARS,
    already_pruned=frozenset(),
    already_superseded=frozenset(),
):
    """Plan a frozen set of foldable call IDs across prior runs and older active-run batches.

    Returns ``(compacted_rows, pruned_call_ids, superseded_call_ids)``.
    The last ``keep_recent_batches`` tool batches of ``active_run`` stay verbatim
    (except earlier superseded reads that are not in the very latest batch).
    """
    tool_names, call_args, active_batches = _index_calls_and_batches(rows, active_run)
    completed_ids = _completed_call_ids(rows) if fold_call_args else frozenset()
    if not include_active_run:
        protected_ids = {cid for batch in active_batches for cid in batch}
        latest_batch_ids = protected_ids
    elif keep_recent_batches > 0:
        protected_ids = {cid for batch in active_batches[-keep_recent_batches:] for cid in batch}
        latest_batch_ids = set(active_batches[-1]) if active_batches else set()
    else:
        protected_ids = set()
        latest_batch_ids = set()

    superseded_candidates = (
        _find_superseded_read_ids(rows, tool_names, call_args, latest_batch_ids=latest_batch_ids)
        if fold_superseded_reads else set()
    )

    pruned_ids = set()
    superseded_ids = set()
    output = []
    for row in rows:
        if row.get('pinned'):
            output.append(row)
            continue
        message = row.get('message')
        if not isinstance(message, dict):
            output.append(row)
            continue
        role = message.get('role')
        content = message.get('content')
        in_active_run = active_run is not None and row.get('run_id') == active_run
        if role == 'assistant' and fold_call_args and isinstance(content, dict):
            calls = content.get('calls')
            if isinstance(calls, list) and calls:
                cloned = None
                for idx, call in enumerate(calls):
                    if not isinstance(call, dict):
                        continue
                    call_id = call.get('id')
                    if call_id not in completed_ids:
                        continue
                    is_already = call_id in already_pruned
                    eligible = is_already or (not in_active_run) or (call_id not in protected_ids)
                    if not eligible:
                        continue
                    record_id = row.get('id') or call_id
                    new_args = _prune_call_args(call, record_id=record_id, min_chars=min_chars)
                    if new_args is None:
                        continue
                    if cloned is None:
                        cloned = deepcopy(row)
                    cloned['message']['content']['calls'][idx]['args'] = new_args
                    pruned_ids.add(call_id)
                output.append(cloned if cloned is not None else row)
                continue
            output.append(row)
            continue
        if role != 'tool':
            output.append(row)
            continue
        if not isinstance(content, dict) or content.get('state') != 'succeeded':
            output.append(row)
            continue
        call_id = content.get('call_id')
        tool_name = tool_names.get(call_id)
        if tool_name not in REVERSIBLE_READ_TOOLS:
            output.append(row)
            continue
        result = content.get('result')
        if not isinstance(result, dict):
            output.append(row)
            continue
        is_already = call_id in already_pruned
        is_superseded = (call_id in already_superseded) or (call_id in superseded_candidates)
        eligible = is_already or (not in_active_run) or (call_id not in protected_ids) or is_superseded
        if not eligible:
            output.append(row)
            continue
        replacement = _prune_tool_result(
            tool_name,
            result,
            superseded=is_superseded,
            min_chars=min_chars,
            record_id=row.get('id') or call_id,
        )
        if replacement is None:
            output.append(row)
            continue
        cloned = deepcopy(row)
        cloned['message']['content']['result'] = replacement
        output.append(cloned)
        pruned_ids.add(call_id)
        if is_superseded:
            superseded_ids.add(call_id)
    return output, frozenset(pruned_ids), frozenset(superseded_ids)


def microcompact_prior_runs(rows, active_run):
    """Return ``(compacted_rows, pruned_count)`` for prior-run reversible outputs only."""
    compacted, pruned_ids, _ = plan_microcompaction(
        rows,
        active_run=active_run,
        include_active_run=False,
        fold_superseded_reads=False,
    )
    return compacted, len(pruned_ids)
