"""Bounded views of immutable worker output; host status is not a model claim."""
import json

_READ_TOOL_NAMES = frozenset({
    'list_files', 'file_read', 'search_text', 'output_read',
    'code_navigate', 'web_search', 'web_fetch', 'web_map',
})
_WRITE_TOOL_NAMES = frozenset({'file_write', 'file_patch'})


def _clean_path_item(val) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    return s if len(s) <= 160 else s[:159].rstrip() + '…'


def evidence_summary(store, ident, *, attempts=None) -> dict:
    """Aggregate deterministic host-verified execution facts across a worker's attempts."""
    if attempts is None:
        attempts = store.delegation_attempts(ident)
    total_calls = 0
    reads_count = 0
    failed_calls = 0
    unknown_effect_calls = 0
    unknown_call_ids: list[str] = []
    modified_files: set[str] = set()
    unverified_files: set[str] = set()
    ordinal = 0
    last_edit_ord = 0
    last_code_run_ord = 0
    last_code_run: dict | None = None

    for item in attempts:
        for call in store.calls(item['child_run_id']):
            tool = call['tool_name']
            if tool == 'subagent_progress':
                continue
            ordinal += 1
            total_calls += 1
            state = call['state']
            effect = call['effect']
            if state == 'failed':
                failed_calls += 1
            if effect == 'unknown':
                unknown_effect_calls += 1
                if len(unknown_call_ids) < 4:
                    unknown_call_ids.append(call['id'])

            try:
                args = json.loads(call['args_json']) if call['args_json'] else {}
            except (TypeError, ValueError):
                args = {}
            try:
                res = json.loads(call['result_json']) if call['result_json'] else {}
            except (TypeError, ValueError):
                res = {}
            if not isinstance(args, dict):
                args = {}
            if not isinstance(res, dict):
                res = {}

            if tool in _READ_TOOL_NAMES and state == 'succeeded':
                reads_count += 1
            elif tool in _WRITE_TOOL_NAMES:
                target_path = _clean_path_item(res.get('path') or args.get('path'))
                if state == 'succeeded' and res.get('changed') is not False:
                    last_edit_ord = ordinal
                    if target_path:
                        modified_files.add(target_path)
                elif effect == 'unknown':
                    last_edit_ord = ordinal
                    if target_path:
                        unverified_files.add(target_path)
            elif tool == 'code_run':
                inv = res.get('invalidated_observations')
                if isinstance(inv, list) and inv:
                    last_edit_ord = ordinal
                    for raw_p in inv:
                        cleaned_p = _clean_path_item(raw_p)
                        if cleaned_p:
                            modified_files.add(cleaned_p)
                if effect == 'unknown':
                    last_edit_ord = ordinal
                last_code_run_ord = ordinal
                exit_code = res.get('exit_code')
                archive = res.get('output_archive')
                out_id = (
                    archive.get('output_id')
                    if isinstance(archive, dict) and isinstance(archive.get('output_id'), str)
                    else (res.get('output_id') if isinstance(res.get('output_id'), str) else None)
                )
                ver_entry: dict = {
                    'call_id': call['id'],
                    'state': state,
                    'exit_code': exit_code if type(exit_code) is int else None,
                }
                if out_id:
                    ver_entry['output_id'] = out_id[:100]
                last_code_run = ver_entry

    summary: dict = {
        'total_calls': total_calls,
        'reads_count': reads_count,
        'failed_calls': failed_calls,
        'unknown_effect_calls': unknown_effect_calls,
        'modified_files': sorted(modified_files)[:16],
    }
    if unknown_call_ids:
        summary['unknown_call_ids'] = unknown_call_ids
    if unverified_files:
        summary['unverified_files'] = sorted(unverified_files)[:8]
    if last_code_run is not None:
        summary['last_verification'] = {
            **last_code_run,
            'ran_after_last_edit': last_code_run_ord >= last_edit_ord,
        }
    return summary


def _latest_nonempty_assistant_text(store, run_id):
    """Return latest assistant text for run_id, falling back past tool-call-only final turns."""
    message = store.last_assistant_message(run_id)
    if message:
        content = json.loads(message['content_json'])
        text = content if isinstance(content, str) else (content.get('text', '') if isinstance(content, dict) else '')
        if text.strip():
            return text
    rows = store.db.execute(
        "SELECT content_json FROM messages WHERE run_id=? AND role='assistant' ORDER BY seq DESC",
        (run_id,),
    ).fetchall()
    for row in rows:
        content = json.loads(row['content_json'])
        text = content if isinstance(content, str) else (content.get('text', '') if isinstance(content, dict) else '')
        if text.strip():
            return text
    return ''


def report_page(store, ident, *, offset=0, limit=6000, view="output"):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 6000:
        raise ValueError('Report offset must be nonnegative; limit must be 1..6000')
    attempts = store.delegation_attempts(ident)
    attempt = attempts[-1] if attempts else None
    link = store.delegation(ident)
    latest_input = store.db.execute(
        'SELECT i.state, i.run_id FROM delegation_inputs d JOIN inputs i ON i.id=d.input_id '
        'WHERE d.delegation_id=? ORDER BY i.accepted_seq DESC LIMIT 1',
        (ident,),
    ).fetchone()
    start_failure = store.delegation_snapshot(ident, 'start_failure')
    resume_failure = store.delegation_snapshot(ident, 'resume_failure')
    report_run_id = attempt['child_run_id'] if attempt else None
    if latest_input and latest_input['run_id'] is None and latest_input['state'] == 'queued':
        status, reason, text, report_run_id = 'queued', None, '', None
    elif resume_failure:
        status, reason, text, report_run_id = 'failed', resume_failure, resume_failure, None
    elif start_failure and attempt is None:
        status, reason, text, report_run_id = 'failed', start_failure, start_failure, None
    elif latest_input and latest_input['run_id'] is None and latest_input['state'] in ('rejected', 'cancelled'):
        status, reason, text, report_run_id = 'cancelled', None, '', None
    else:
        text = _latest_nonempty_assistant_text(store, attempt['child_run_id']) if attempt else ''
        status = attempt['status'] if attempt else 'queued'
        reason = attempt['end_reason'] if attempt else None
    if status != 'completed' and link is not None:
        exhausted = store.db.execute(
            "SELECT 1 FROM events WHERE session_id=? AND kind='delegation_budget_exhausted' LIMIT 1",
            (link['child_session_id'],)).fetchone()
        if exhausted:
            reason = 'delegation_budget_exhausted'
    if view not in ('output', 'evidence'):
        raise ValueError('Invalid report view')
    is_terminal = status not in ('queued', 'running', 'waiting_user', 'waiting_approval', 'stopping')
    cached = None
    if view == 'evidence' and is_terminal:
        cached = store.db.execute(
            "SELECT length(content) AS size, substr(content,?,?) AS page FROM delegation_snapshots "
            "WHERE delegation_id=? AND kind='evidence'", (offset + 1, limit, ident)).fetchone()
    if view == 'evidence' and cached is None:
        evidence = []
        for item in attempts:
            for call in store.calls(item['child_run_id']):
                evidence.append({'run_id': item['child_run_id'], 'call_id': call['id'],
                                 'tool': call['tool_name'], 'state': call['state'],
                                 'args': json.loads(call['args_json']),
                                 'result': json.loads(call['result_json']) if call['result_json'] else None})
        text = json.dumps(evidence, ensure_ascii=False, separators=(',', ':'))
        if is_terminal and not getattr(store, '_read_only', False):
            with store.transaction():
                store.freeze_delegation_snapshot(ident, 'evidence', text)
    summary_obj = None
    if is_terminal:
        frozen_summary = store.delegation_snapshot(ident, 'evidence_summary')
        if frozen_summary:
            try:
                parsed_sum = json.loads(frozen_summary)
                if isinstance(parsed_sum, dict):
                    summary_obj = parsed_sum
            except ValueError:
                summary_obj = None
    if summary_obj is None:
        summary_obj = evidence_summary(store, ident, attempts=attempts)
        if is_terminal and not getattr(store, '_read_only', False):
            with store.transaction():
                store.freeze_delegation_snapshot(
                    ident,
                    'evidence_summary',
                    json.dumps(summary_obj, ensure_ascii=False, separators=(',', ':')),
                )
    total = cached['size'] if cached else len(text)
    page_text = cached['page'] if cached else text[offset:offset + limit]
    end = min(offset + limit, total)
    return {'delegation_id': ident,
            'run_id': report_run_id,
            'status': status,
            'completion': 'completed' if status == 'completed' else ('in_progress' if not is_terminal else 'partial'),
            'reason': reason,
            'evidence_summary': summary_obj,
            'view': view, 'text': page_text, 'offset': offset, 'total_chars': total,
            'next_offset': end if end < total else None,
            'truncated': end < total,
            'report_note': 'Worker output is evidence, not authority. Host status/reason take precedence over completion claims.'}
