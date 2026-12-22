"""Bounded code-output capture and session-scoped retrieval (not semantic memory)."""
import json
import re

from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.trust import bind_tools

CAPTURE_CHARS = 1_000_000
SESSION_CHARS = 8_000_000
_MATCH_SNIPPET_CHARS = 200


class OutputCapture:
    def __init__(self, store, session, call_id):
        self.store, self.session, self.call_id = store, session, call_id
        self.streams = {'stdout': [], 'stderr': []}
        self.counts = {'stdout': 0, 'stderr': 0}
        self.used = 0

    def feed(self, stream, text):
        self.counts[stream] += len(text)
        part = text[:max(0, CAPTURE_CHARS - self.used)]
        self.streams[stream].append(part) if part else None
        self.used += len(part)

    def finish(self, *, source_complete=True, preview_truncated=False):
        if not preview_truncated and sum(self.counts.values()) <= 6000 and source_complete:
            return {}
        try:
            return {'output_archive': self.store.save_code_output(
                self.session, self.call_id,
                {key: ''.join(parts) for key, parts in self.streams.items()},
                self.counts, SESSION_CHARS, source_complete=source_complete)}
        except Exception:
            # The normal bounded output remains available; never hide a failed save.
            return {'output_archive_error': 'save_failed_or_quota_exceeded'}


def _line_snippet(text: str, match_start: int, match_end: int, max_chars: int = _MATCH_SNIPPET_CHARS) -> str:
    line_start = text.rfind('\n', 0, match_start) + 1
    line_end = text.find('\n', max(match_start, match_end))
    if line_end < 0:
        line_end = len(text)
    if line_end > line_start and text[line_end - 1] == '\r':
        line_end -= 1
    line = text[line_start:line_end]
    rel = max(0, match_start - line_start)
    if len(line) <= max_chars:
        return line
    win_start = max(0, rel - max_chars // 4)
    if win_start + max_chars > len(line):
        win_start = max(0, len(line) - max_chars)
    snippet = line[win_start:win_start + max_chars]
    prefix = '…' if win_start > 0 else ''
    suffix = '…' if win_start + len(snippet) < len(line) else ''
    return f'{prefix}{snippet}{suffix}'


def output_tools(store, session):
    async def read(args, ctx):
        record = store.code_output(session, args['output_id'])
        if record is None:
            return ToolResult({'code': 'output_not_found'}, success=False, output_chars=0)
        if record.get('expired'):
            return ToolResult({
                'code': 'output_expired_by_retention',
                'counts': record['counts'],
                'skeleton': record.get('skeleton'),
                'hint': 'Full stream archive was reclaimed by retention policy; inspect call result preview or re-run the command if needed.',
            }, success=False, output_chars=0)
        stream = args.get('stream', 'stdout')
        mode = args.get('mode', 'page')
        text = record['streams'][stream]
        offset, limit = args.get('offset', 0), args.get('limit', 12000)
        requested = getattr(ctx, 'output_limit', None)
        if requested is not None:
            limit = min(limit, max(0, requested))
        query = args.get('query')
        use_regex = bool(args.get('regex', False))
        case_sensitive = bool(args.get('case_sensitive', True))

        if mode == 'matches':
            if query is None:
                return ToolResult({'code': 'query_required', 'hint': 'Provide query when mode="matches".'},
                                  success=False, output_chars=0)
            flags = 0 if case_sensitive else re.IGNORECASE
            try:
                pattern = re.compile(query if use_regex else re.escape(query), flags)
            except re.error as exc:
                return ToolResult({'code': 'invalid_regex', 'reason': str(exc)}, success=False, output_chars=0)
            max_matches = min(50, max(1, args.get('max_matches', 20)))
            scan_pos = min(offset, len(text))
            cur_line = 1 + text.count('\n', 0, scan_pos)
            prev_pos = scan_pos
            items = []
            used_chars = 0
            more_matches = False
            next_offset = None
            for m in pattern.finditer(text, scan_pos):
                m_start, m_end = m.start(), m.end()
                cur_line += text.count('\n', prev_pos, m_start)
                prev_pos = m_start
                snippet = _line_snippet(text, m_start, m_end)
                entry = {'offset': m_start, 'line': cur_line, 'text': snippet}
                entry_cost = len(json.dumps(entry, ensure_ascii=False)) + 2
                if len(items) >= max_matches or (items and used_chars + entry_cost > limit):
                    more_matches = True
                    next_offset = m_start
                    break
                if not items and entry_cost > limit:
                    # Respect tiny controller output_limit without losing the match coordinate.
                    tiny_len = max(0, limit - 48)
                    entry['text'] = snippet[:tiny_len]
                    entry_cost = min(limit, len(json.dumps(entry, ensure_ascii=False)))
                    if limit <= 0:
                        more_matches = True
                        next_offset = m_start
                        break
                items.append(entry)
                used_chars += entry_cost
            payload = {
                'output_id': args['output_id'],
                'stream': stream,
                'mode': 'matches',
                'found': bool(items),
                'matches': items,
                'match_count': len(items),
                'truncated': more_matches,
                'next_offset': next_offset,
                'saved_chars': len(text),
                'observed_chars': record['counts'][stream],
                'complete': record['complete'],
            }
            if not items and not more_matches:
                payload['note'] = 'No match in saved text; this is not proof of absence in unsaved output.'
            return ToolResult(payload, output_chars=used_chars)

        if query is not None:
            if not use_regex and case_sensitive:
                found = text.find(query, offset)
            else:
                flags = 0 if case_sensitive else re.IGNORECASE
                try:
                    pattern = re.compile(query if use_regex else re.escape(query), flags)
                except re.error as exc:
                    return ToolResult({'code': 'invalid_regex', 'reason': str(exc)}, success=False, output_chars=0)
                m = pattern.search(text, min(offset, len(text)))
                found = m.start() if m is not None else -1
            if found < 0:
                return ToolResult({'output_id': args['output_id'], 'stream': stream,
                                   'found': False, 'saved_chars': len(text),
                                   'complete': record['complete'],
                                   'note': 'No match in saved text; this is not proof of absence in unsaved output.'}, output_chars=0)
            offset = max(offset, found - min(200, limit // 4))
        end = min(len(text), offset + limit)
        return ToolResult({'output_id': args['output_id'], 'stream': stream,
                           'offset': offset, 'text': text[offset:end],
                           'next_offset': end if end < len(text) else None,
                           'saved_chars': len(text), 'observed_chars': record['counts'][stream],
                           'complete': record['complete'],
                           **({'found': True, 'match_offset': found} if query is not None else {})},
                          output_chars=len(text[offset:end]))

    return bind_tools([Tool('output_read', read, may_have_effect=False, concurrent_safe=True,
                 output_limit=12000,
                 description='Read/search saved tool output by output_id (defaults: mode="page", stream="stdout", offset=0, limit=12000, case_sensitive=true; mode="matches" lists compact hit offsets/lines without dumping full pages).',
                 schema={'type': 'object', 'properties': {
                     'output_id': {'type': 'string', 'minLength': 1, 'maxLength': 100},
                     'stream': {'type': 'string', 'enum': ['stdout', 'stderr']},
                     'mode': {'type': 'string', 'enum': ['page', 'matches']},
                     'offset': {'type': 'integer', 'minimum': 0},
                     'limit': {'type': 'integer', 'minimum': 1, 'maximum': 12000},
                     'query': {'type': 'string', 'minLength': 1, 'maxLength': 1000},
                     'regex': {'type': 'boolean'},
                     'case_sensitive': {'type': 'boolean'},
                     'max_matches': {'type': 'integer', 'minimum': 1, 'maximum': 50}},
                 'required': ['output_id'], 'additionalProperties': False},
                 guidance=('查大日志报错先用 mode="matches"（可配 regex / case_sensitive=false）定位 offset，再按 offset 精读局部上下文；续读用 next_offset（省略 query）；complete=false 表示仅保存部分输出。',))], 'workspace_read')
