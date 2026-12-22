"""Controller-owned output boundary, independent of tool cooperation.

Body allowances are shared by the batch. A bounded 1024-character envelope per
result accommodates status and recovery metadata; the request meter counts both.
"""
import json
from dataclasses import replace

ENVELOPE_CHARS = 1024
ARCHIVE_CHARS = 1000000
SESSION_CHARS = 8000000


def encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _build_preview(raw, mid, *, head_tail):
    if mid <= 0:
        return ''
    if not head_tail or mid >= len(raw):
        return raw[:mid]
    head_len = max(1, int(mid * 0.35))
    tail_len = max(1, mid - head_len)
    omitted = max(0, len(raw) - head_len - tail_len)
    if omitted <= 0:
        return raw
    return f'{raw[:head_len]}\n... [omitted {omitted} chars; use output_read] ...\n{raw[-tail_len:]}'


def bound_result(result, limit, store, session, call_id):
    raw = encoded(result.content)
    # Self-reported body use can reclaim space only after a serialized-size check.
    used = (limit if result.output_chars is None else
            max(result.output_chars, max(0, len(raw) - ENVELOPE_CHARS)))
    if len(raw) <= limit + ENVELOPE_CHARS and used <= limit:
        return replace(result, output_chars=used)

    # A saved-output page must retain its cursor rather than archive itself again.
    page = result.content
    if (isinstance(page, dict) and isinstance(page.get('output_id'), str)
            and isinstance(page.get('text'), str) and type(page.get('offset')) is int
            and type(page.get('saved_chars')) is int):
        saved = store.code_output(session, page['output_id'])
        if saved is not None:
            content = dict(page)
            text = page['text']
            lo, hi = 0, min(len(text), limit)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                content['text'] = text[:mid]
                content['next_offset'] = page['offset'] + mid
                if len(encoded(content)) <= limit + ENVELOPE_CHARS and len(encoded(text[:mid])) - 2 <= limit:
                    lo = mid
                else:
                    hi = mid - 1
            content['text'] = text[:lo]
            end = page['offset'] + lo
            content['next_offset'] = end if end < page['saved_chars'] else None
            return replace(result, content=content,
                           output_chars=max(len(encoded(text[:lo])) - 2,
                                            max(0, len(encoded(content)) - ENVELOPE_CHARS)))

    content = {'truncated': True, 'original_chars': len(raw),
               'preview_format': 'json', 'success': result.success,
               'effect': result.effect}
    original = result.content if isinstance(result.content, dict) else {}
    # Execution state and untrusted-content warnings must survive truncation; never turn
    # successful effects into failures just because their textual result is large.
    for key in (
        'exit_code', 'status', 'state', 'reason', 'timed_out', 'cancelled',
        'process_tree_terminated', 'code', 'warning',
        'job_id', 'stdout_offset', 'stderr_offset',
        'stdout_truncated', 'stderr_truncated',
        'stdout_log_error', 'stderr_log_error', 'log_incomplete',
    ):
        value = original.get(key)
        if value is not None and isinstance(value, (str, int, float, bool)):
            max_len = 160 if key in ('warning', 'stdout_log_error', 'stderr_log_error') else 100
            if len(encoded(value)) <= max_len:
                content[key] = value
    archive = original.get('output_archive')
    # Reuse only a real, session-owned archive. Arbitrary tool claims are not proof.
    if isinstance(archive, dict) and isinstance(archive.get('output_id'), str):
        try:
            saved = store.code_output(session, archive['output_id'])
        except Exception:
            saved = None
        if saved:
            content['output_archive'] = {'output_id': archive['output_id'],
                'complete': saved['complete'], 'read_tool': 'output_read'}
    if 'output_archive' not in content:
        try:
            part = raw[:ARCHIVE_CHARS]
            content['output_archive'] = store.save_code_output(
                session, call_id, {'stdout': part, 'stderr': ''},
                {'stdout': len(raw), 'stderr': 0}, SESSION_CHARS,
                source_complete=len(part) == len(raw))
            content['archive_format'] = 'json'
        except Exception:
            content['output_archive_error'] = 'save_failed_or_quota_exceeded'
    if 'output_archive' in content:
        content['next_read'] = {'tool': 'output_read',
            'output_id': content['output_archive']['output_id'], 'offset': 0}
    # Budget escaped JSON, not only the string's raw length (quotes/CJK/newlines).
    # Use head+tail preview (35% head + 65% tail) when limit allows so errors/summaries
    # at the end of large tool results remain immediately visible alongside output_read.
    use_head_tail = limit >= 240 and len(raw) > 240
    if use_head_tail:
        content['preview_mode'] = 'head_tail'
    lo, hi = 0, min(len(raw), limit)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        content['preview'] = _build_preview(raw, mid, head_tail=use_head_tail)
        if (len(encoded(content['preview'])) - 2 <= limit and
                len(encoded(content)) <= limit + ENVELOPE_CHARS):
            lo = mid
        else:
            hi = mid - 1
    content['preview'] = _build_preview(raw, lo, head_tail=use_head_tail)
    if use_head_tail and lo == 0:
        content.pop('preview_mode', None)
        lo, hi = 0, min(len(raw), limit)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            content['preview'] = raw[:mid]
            if (len(encoded(content['preview'])) - 2 <= limit and
                    len(encoded(content)) <= limit + ENVELOPE_CHARS):
                lo = mid
            else:
                hi = mid - 1
        content['preview'] = raw[:lo]
    used = max(len(encoded(content['preview'])) - 2,
               max(0, len(encoded(content)) - ENVELOPE_CHARS))
    return replace(result, content=content, output_chars=used)
