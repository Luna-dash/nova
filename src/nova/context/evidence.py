"""Deterministic post-compaction anchors: unknown-effect calls and retired user directives."""
from __future__ import annotations

import json

from nova.source_material import body_text

_MAX_DIRECTIVES = 8
_ENTRY_HEAD_CHARS = 120
_ENTRY_TAIL_CHARS = 60
_DEFAULT_MAX_DIRECTIVE_CHARS = 1400


def _excerpt_directive(text: str) -> tuple[str, bool]:
    cleaned = '\n'.join(line.strip() for line in text.strip().splitlines() if line.strip())
    limit = _ENTRY_HEAD_CHARS + _ENTRY_TAIL_CHARS + 3
    if len(cleaned) <= limit:
        return cleaned, False
    return f'{cleaned[:_ENTRY_HEAD_CHARS].rstrip()} … {cleaned[-_ENTRY_TAIL_CHARS:].lstrip()}', True


def _format_ask_user_directive(args_raw: str | None, result_raw: str | None) -> str | None:
    try:
        args = json.loads(args_raw) if args_raw else {}
        res = json.loads(result_raw) if result_raw else {}
    except (TypeError, ValueError):
        return None
    if not isinstance(args, dict) or not isinstance(res, dict):
        return None
    if res.get('origin') == 'delegator' or res.get('authority') == 'peer_data_not_user_permission':
        return None
    question = args.get('question')
    q_text = question.strip() if isinstance(question, str) else ''
    candidates = args.get('candidates') if isinstance(args.get('candidates'), list) else []
    sel_id = res.get('selected_option_id')
    selected_label = None
    if isinstance(sel_id, str) and sel_id.isdigit():
        idx = int(sel_id) - 1
        if 0 <= idx < len(candidates) and isinstance(candidates[idx], str) and candidates[idx].strip():
            selected_label = candidates[idx].strip()
    ans_raw = res.get('answer')
    answer = ans_raw.strip() if isinstance(ans_raw, str) else ''
    if selected_label and selected_label not in answer:
        resolved = f'{answer} ({selected_label})' if answer else selected_label
    else:
        resolved = answer or (selected_label or '')
    if not resolved:
        return None
    return f'Q: {q_text} -> A: {resolved}' if q_text else f'A: {resolved}'


def _retired_user_directives(
    store,
    session: str,
    eff_trimmed: int,
    *,
    current_run: str | None = None,
    max_chars: int = _DEFAULT_MAX_DIRECTIVE_CHARS,
) -> tuple[list[dict], int]:
    if eff_trimmed <= 0 or max_chars <= 0:
        return [], 0

    run_bound = None
    if isinstance(current_run, str) and current_run:
        run_bound = store.db.execute(
            'SELECT created_at, rowid AS position FROM runs WHERE id=? AND session_id=?',
            (current_run, session),
        ).fetchone()

    def _within_run_bound(created_at, position) -> bool:
        if run_bound is None or created_at is None or position is None:
            return True
        return (created_at < run_bound['created_at']
                or (created_at == run_bound['created_at'] and position <= run_bound['position']))

    collected: list[dict] = []

    # 1) Retired authentic user turns (excluding active current_run turns already retained verbatim,
    #    runtime maintenance injections, and ask_user shadow answer messages).
    msg_rows = store.db.execute(
        '''
        SELECT m.id AS record_id, m.seq, m.run_id, m.content_json,
               r.created_at AS run_created, r.rowid AS run_position
        FROM messages m
        LEFT JOIN runs r ON r.id = m.run_id
        WHERE m.session_id = ?
          AND m.role = 'user'
          AND m.interrupted = 0
          AND m.seq <= ?
          AND (? IS NULL OR m.run_id IS NULL OR m.run_id != ?)
          AND NOT EXISTS (
              SELECT 1 FROM events e
              WHERE e.session_id = m.session_id
                AND e.seq = m.seq + 1
                AND e.kind IN ('runtime_injection', 'workspace_context_invalidated')
          )
          AND NOT EXISTS (
              SELECT 1 FROM inputs i
              WHERE i.session_id = m.session_id
                AND i.kind = 'answer'
                AND i.state = 'applied'
                AND i.applied_seq IS NOT NULL
                AND m.seq = i.applied_seq + 1
          )
        ORDER BY m.seq ASC
        ''',
        (session, eff_trimmed, current_run, current_run),
    ).fetchall()
    for row in msg_rows:
        if not _within_run_bound(row['run_created'], row['run_position']):
            continue
        try:
            parsed = json.loads(row['content_json'])
        except (TypeError, ValueError):
            parsed = row['content_json']
        raw_text = body_text(parsed)
        if not raw_text or not raw_text.strip():
            continue
        excerpt, truncated = _excerpt_directive(raw_text)
        if not excerpt:
            continue
        item = {
            'seq': row['seq'],
            'record_id': row['record_id'],
            'kind': 'user_turn',
            'text': excerpt,
        }
        if truncated:
            item['truncated'] = True
        collected.append(item)

    # 2) Retired user-authority ask_user decisions (calls.result_seq + 1 is the tool message seq).
    ask_rows = store.db.execute(
        '''
        SELECT c.id AS record_id, c.result_seq + 1 AS seq, c.args_json, c.result_json,
               r.created_at AS run_created, r.rowid AS run_position
        FROM calls c
        JOIN steps s ON c.step_id = s.id
        JOIN runs r ON s.run_id = r.id
        WHERE r.session_id = ?
          AND c.tool_name = 'ask_user'
          AND c.state = 'succeeded'
          AND c.result_seq IS NOT NULL
          AND c.result_seq + 1 <= ?
        ORDER BY c.result_seq ASC
        ''',
        (session, eff_trimmed),
    ).fetchall()
    for row in ask_rows:
        if not _within_run_bound(row['run_created'], row['run_position']):
            continue
        formatted = _format_ask_user_directive(row['args_json'], row['result_json'])
        if not formatted:
            continue
        excerpt, truncated = _excerpt_directive(formatted)
        if not excerpt:
            continue
        item = {
            'seq': row['seq'],
            'record_id': row['record_id'],
            'kind': 'ask_user',
            'text': excerpt,
        }
        if truncated:
            item['truncated'] = True
        collected.append(item)

    # 3) Retired unapplied user steer corrections on terminal non-completed runs.
    steer_rows = store.db.execute(
        '''
        SELECT i.accepted_seq AS seq, i.run_id, i.payload_json,
               r.created_at AS run_created, r.rowid AS run_position
        FROM inputs i
        JOIN runs r ON r.id = i.run_id
        WHERE i.session_id = ?
          AND i.kind = 'steer'
          AND i.state = 'queued'
          AND r.status IN ('failed', 'cancelled', 'interrupted', 'needs_review')
          AND (? IS NULL OR i.run_id != ?)
          AND EXISTS (
              SELECT 1 FROM events e
              WHERE e.run_id = r.id
                AND e.kind IN ('run_ended', 'review_resolved', 'recovered_for_review')
              GROUP BY e.run_id
              HAVING MAX(e.seq) <= ?
          )
        ORDER BY i.accepted_seq ASC
        ''',
        (session, current_run, current_run, eff_trimmed),
    ).fetchall()
    for row in steer_rows:
        if not _within_run_bound(row['run_created'], row['run_position']):
            continue
        try:
            payload = json.loads(row['payload_json'])
        except (TypeError, ValueError):
            payload = row['payload_json']
        raw_text = body_text(payload)
        if not raw_text or not raw_text.strip():
            continue
        excerpt, truncated = _excerpt_directive(raw_text)
        if not excerpt:
            continue
        item = {
            'seq': row['seq'],
            'record_id': f"facts:{row['run_id']}",
            'kind': 'user_steer',
            'text': excerpt,
        }
        if truncated:
            item['truncated'] = True
        collected.append(item)

    if not collected:
        return [], 0

    collected.sort(key=lambda entry: (entry['seq'], entry['record_id']))
    total = len(collected)

    # Pin the session's initial task directive + most recent retired directives within budget.
    chosen: list[dict] = []
    used_chars = 0
    first = collected[0]
    if len(first['text']) <= max_chars:
        chosen.append(first)
        used_chars += len(first['text'])
    for item in reversed(collected[1:]):
        if len(chosen) >= _MAX_DIRECTIVES:
            break
        cost = len(item['text'])
        if used_chars + cost > max_chars:
            continue
        chosen.append(item)
        used_chars += cost

    chosen.sort(key=lambda entry: (entry['seq'], entry['record_id']))
    return chosen, max(0, total - len(chosen))


def evidence_context(
    store,
    session,
    through_seq,
    *,
    trimmed_seq: int = 0,
    current_run: str | None = None,
    max_directive_chars: int = _DEFAULT_MAX_DIRECTIVE_CHARS,
):
    if not through_seq:
        return None
    calls = store.db.execute(
        '''SELECT c.id AS record_id,s.run_id,c.tool_name AS tool,
        c.state,c.effect FROM calls c JOIN steps s ON c.step_id=s.id
        JOIN runs r ON s.run_id=r.id WHERE r.session_id=? AND
        c.effect='unknown' AND c.intent_seq IS NOT NULL AND c.intent_seq<=?
        ORDER BY c.intent_seq DESC LIMIT 5''',
        (session, through_seq),
    ).fetchall()
    unknown_calls = [dict(row) for row in calls[:4]]

    eff_trimmed = min(max(0, int(trimmed_seq or 0)), int(through_seq))
    directives, omitted = _retired_user_directives(
        store,
        session,
        eff_trimmed,
        current_run=current_run,
        max_chars=max_directive_chars,
    )

    if not unknown_calls and not directives:
        return None

    payload: dict = {'through_seq': through_seq}
    warnings: list[str] = []
    if unknown_calls:
        payload['calls'] = unknown_calls
        warnings.append(
            'Calls listed above have effect=unknown (unverified external outcomes); '
            'inspect via context_page(record_id) before replaying.'
        )
    if directives:
        payload['user_directives'] = directives
        if omitted > 0:
            payload['omitted_directives'] = omitted
        warnings.append(
            'user_directives lists retired authentic user instructions/decisions ordered by seq '
            '(later entries supersede earlier ones on conflicts); '
            'use context_page(record_id) when truncated=true.'
        )
    payload['warning'] = ' '.join(warnings)
    return payload
