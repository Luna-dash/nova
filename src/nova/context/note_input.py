"""Allowlisted fact-aware note input; raw large tool/attachment payloads stay out."""
from copy import deepcopy

from nova.source_material import body_text, source_ref

_SAFE_ARG_KEYS = (
    'path', 'cwd', 'start', 'count', 'query', 'glob', 'mode', 'type',
    'summary', 'switch_tab_id', 'save_to_file', 'artifact_id',
    'page_start', 'page_end', 'sheet', 'action', 'id', 'ids', 'job_id', 'all',
    'title', 'question', 'candidates', 'url', 'symbol', 'groups', 'tools', 'status',
    'command', 'cmd', 'script_preview', 'delegation_id', 'role', 'scenario', 'task',
)
_SAFE_RESULT_SCALARS = (
    'exit_code', 'reason', 'code', 'path', 'total_lines', 'line_range',
    'start_line', 'end_line', 'truncated', 'artifact_id', 'saved_to_file',
    'status', 'changed', 'count', 'total', 'url', 'origin', 'authority',
    'selected_option_id', 'selected_option', 'job_id', 'running',
    'delegation_id', 'child_run_id', 'model_profile', 'completion', 'role', 'scenario',
)
_SAFE_ATTACHMENT_KEYS = ('artifact_id', 'name', 'kind', 'format', 'summary')
_SCRIPT_PREVIEW_CHARS = 220
_STDOUT_HEAD_CHARS = 180
_STDOUT_TAIL_CHARS = 300
_STDERR_HEAD_CHARS = 140
_STDERR_TAIL_CHARS = 240


def _bounded_scalar(value, *, max_chars=160):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        return text if len(text) <= max_chars else text[:max_chars - 1].rstrip() + '…'
    if isinstance(value, list):
        items = []
        for item in value[:8]:
            if isinstance(item, (bool, int, float)):
                items.append(item)
            elif isinstance(item, str) and item.strip():
                s = item.strip()
                items.append(s if len(s) <= 80 else s[:79] + '…')
        return items if items else None
    return None


def _head_tail_preview(text, *, head, tail):
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    limit = head + tail + 16
    if len(cleaned) <= limit:
        return cleaned
    return f'{cleaned[:head].rstrip()}\n…\n{cleaned[-tail:].lstrip()}'


def _compact_script_preview(script, *, max_chars=_SCRIPT_PREVIEW_CHARS):
    if not isinstance(script, str):
        return None
    lines = [line.strip() for line in script.splitlines() if line.strip()]
    if not lines:
        return None
    joined = ' ; '.join(lines[:4])
    if len(lines) > 4:
        joined += f' (+{len(lines) - 4} lines)'
    return joined if len(joined) <= max_chars else joined[:max_chars - 1].rstrip() + '…'


def _project_args(args):
    if not isinstance(args, dict):
        return {}
    brief = {}
    for key in _SAFE_ARG_KEYS:
        if key not in args:
            continue
        max_len = _SCRIPT_PREVIEW_CHARS if key == 'script_preview' else 160
        val = _bounded_scalar(args[key], max_chars=max_len)
        if val is not None:
            brief[key] = val
    if 'script_preview' not in brief and isinstance(args.get('script'), str):
        preview = _compact_script_preview(args['script'])
        if preview:
            brief['script_preview'] = preview
    raw_steps = args.get('steps')
    if isinstance(raw_steps, list) and raw_steps:
        compact_steps = _project_steps(raw_steps)
        if compact_steps:
            brief['steps'] = compact_steps
    return brief


def _project_steps(raw_steps):
    out = []
    for item in raw_steps[:12]:
        if isinstance(item, str) and item.strip():
            s = item.strip()
            out.append(s if len(s) <= 120 else s[:119].rstrip() + '…')
        elif isinstance(item, dict):
            title = item.get('title')
            status = item.get('status')
            if isinstance(title, str) and title.strip():
                t = title.strip()
                t = t if len(t) <= 100 else t[:99].rstrip() + '…'
                st = status.strip() if isinstance(status, str) and status.strip() else 'pending'
                out.append(f'[{st}] {t}')
    return out


def _project_attachments_meta(attachments):
    if not isinstance(attachments, list):
        return []
    out = []
    for item in attachments[:12]:
        if not isinstance(item, dict):
            continue
        meta = {}
        for key in _SAFE_ATTACHMENT_KEYS:
            if key not in item:
                continue
            val = _bounded_scalar(item[key], max_chars=180)
            if val is not None:
                meta[key] = val
        if meta:
            out.append(meta)
    return out


def _project_tool_meta(result):
    if not isinstance(result, dict):
        return {}
    meta = {}
    for key in _SAFE_RESULT_SCALARS:
        if key not in result:
            continue
        val = _bounded_scalar(result[key], max_chars=160)
        if val is not None:
            meta[key] = val
    if 'error' in result:
        val = _bounded_scalar(result['error'], max_chars=240)
        if val is not None:
            meta['error'] = val
    if 'answer' in result:
        val = _bounded_scalar(result['answer'], max_chars=300)
        if val is not None:
            meta['answer'] = val
    # Bounded stdout/stderr previews let the compaction model verify command/test outcomes
    # (e.g. pytest pass summary or assertion traceback) without admitting multi-KB dumps.
    if isinstance(result.get('stdout_preview'), str) and result['stdout_preview'].strip():
        meta['stdout_preview'] = _head_tail_preview(
            result['stdout_preview'], head=_STDOUT_HEAD_CHARS, tail=_STDOUT_TAIL_CHARS)
    elif isinstance(result.get('stdout'), str):
        preview = _head_tail_preview(result['stdout'], head=_STDOUT_HEAD_CHARS, tail=_STDOUT_TAIL_CHARS)
        if preview:
            meta['stdout_preview'] = preview
    if isinstance(result.get('stderr_preview'), str) and result['stderr_preview'].strip():
        meta['stderr_preview'] = _head_tail_preview(
            result['stderr_preview'], head=_STDERR_HEAD_CHARS, tail=_STDERR_TAIL_CHARS)
    elif isinstance(result.get('stderr'), str):
        preview = _head_tail_preview(result['stderr'], head=_STDERR_HEAD_CHARS, tail=_STDERR_TAIL_CHARS)
        if preview:
            meta['stderr_preview'] = preview
    archive = result.get('output_archive')
    if isinstance(archive, dict) and isinstance(archive.get('output_id'), str) and archive['output_id']:
        meta['output_id'] = archive['output_id'][:100]
    elif isinstance(result.get('output_id'), str) and result['output_id']:
        meta['output_id'] = result['output_id'][:100]
    if isinstance(result.get('matches'), list):
        meta['matches_count'] = len(result['matches'])
        sample = [_bounded_scalar(m, max_chars=100) for m in result['matches'][:3]]
        sample = [s for s in sample if s]
        if sample:
            meta['matches_sample'] = sample
    else:
        if isinstance(result.get('matches_count'), int):
            meta['matches_count'] = result['matches_count']
        if isinstance(result.get('matches_sample'), list):
            sample = [_bounded_scalar(m, max_chars=100) for m in result['matches_sample'][:3]]
            sample = [s for s in sample if s]
            if sample:
                meta['matches_sample'] = sample
    if isinstance(result.get('entries'), list):
        meta['entries_count'] = len(result['entries'])
        entries_sample = []
        for entry in result['entries'][:8]:
            label = entry.get('path') if isinstance(entry, dict) else entry
            s = _bounded_scalar(label, max_chars=60)
            if s:
                entries_sample.append(s)
        if entries_sample:
            meta['entries_sample'] = entries_sample
    else:
        if isinstance(result.get('entries_count'), int):
            meta['entries_count'] = result['entries_count']
        if isinstance(result.get('entries_sample'), list):
            sample = [_bounded_scalar(e, max_chars=60) for e in result['entries_sample'][:8]]
            sample = [s for s in sample if s]
            if sample:
                meta['entries_sample'] = sample
    if isinstance(result.get('results'), list):
        meta['results_count'] = len(result['results'])
        res_sample = []
        for item in result['results'][:3]:
            if isinstance(item, dict):
                title = _bounded_scalar(item.get('title'), max_chars=60) or ''
                url = _bounded_scalar(item.get('url'), max_chars=80) or ''
                combined = f'{title} ({url})'.strip() if title and url else (title or url)
                if combined:
                    res_sample.append(combined)
        if res_sample:
            meta['results_sample'] = res_sample
    else:
        if isinstance(result.get('results_count'), int):
            meta['results_count'] = result['results_count']
        if isinstance(result.get('results_sample'), list):
            sample = [_bounded_scalar(r, max_chars=150) for r in result['results_sample'][:3]]
            sample = [s for s in sample if s]
            if sample:
                meta['results_sample'] = sample
    if isinstance(result.get('evidence_summary'), dict):
        ev_proj = _project_evidence_summary(result['evidence_summary'])
        if ev_proj:
            meta['evidence_summary'] = ev_proj
    raw_rep = result.get('report_preview') if isinstance(result.get('report_preview'), str) else result.get('report')
    if isinstance(raw_rep, str) and raw_rep.strip():
        rep_preview = _head_tail_preview(raw_rep, head=160, tail=240)
        if rep_preview:
            meta['report_preview'] = rep_preview
    if isinstance(result.get('workers'), list):
        workers_proj = _project_workers(result['workers'])
        if workers_proj:
            meta['workers'] = workers_proj
    return meta


def _project_evidence_summary(ev):
    if not isinstance(ev, dict):
        return None
    out = {}
    for int_key in ('total_calls', 'reads_count', 'failed_calls', 'unknown_effect_calls'):
        val = ev.get(int_key)
        if type(val) is int and val >= 0:
            out[int_key] = val
    for list_key, cap in (('modified_files', 16), ('unverified_files', 8), ('unknown_call_ids', 4)):
        items = ev.get(list_key)
        if isinstance(items, list) and items:
            cleaned = []
            for item in items[:cap]:
                s = _bounded_scalar(item, max_chars=160)
                if isinstance(s, str) and s:
                    cleaned.append(s)
            if cleaned:
                out[list_key] = cleaned
    ver = ev.get('last_verification')
    if isinstance(ver, dict):
        v_out = {}
        for sk in ('call_id', 'state', 'output_id'):
            s = _bounded_scalar(ver.get(sk), max_chars=100)
            if isinstance(s, str) and s:
                v_out[sk] = s
        if type(ver.get('exit_code')) is int:
            v_out['exit_code'] = ver['exit_code']
        if isinstance(ver.get('ran_after_last_edit'), bool):
            v_out['ran_after_last_edit'] = ver['ran_after_last_edit']
        if v_out:
            out['last_verification'] = v_out
    return out or None


def _project_workers(workers):
    active_or_current = [w for w in workers if isinstance(w, dict) and not w.get('historical')]
    source = active_or_current if active_or_current else [w for w in workers if isinstance(w, dict)]
    out = []
    for w in source[:6]:
        item = {}
        for key in ('delegation_id', 'child_run_id', 'role', 'scenario', 'model_profile', 'status'):
            val = _bounded_scalar(w.get(key), max_chars=128)
            if val is not None:
                item[key] = val
        if isinstance(w.get('evidence_summary'), dict):
            ev_p = _project_evidence_summary(w['evidence_summary'])
            if ev_p:
                item['evidence_summary'] = ev_p
        raw_rep = w.get('report_preview') if isinstance(w.get('report_preview'), str) else w.get('report')
        if isinstance(raw_rep, str) and raw_rep.strip():
            rp = _head_tail_preview(raw_rep, head=120, tail=180)
            if rp:
                item['report_preview'] = rp
        if item:
            out.append(item)
    return out


def _resolve_ask_user_option(name, args_brief, meta):
    """Deterministically resolve 1-based selected_option_id against ask_user candidates."""
    if name != 'ask_user' or not isinstance(args_brief, dict) or not isinstance(meta, dict):
        return
    if 'selected_option' in meta:
        return
    sel_id = meta.get('selected_option_id')
    candidates = args_brief.get('candidates')
    if isinstance(sel_id, str) and sel_id.isdigit() and isinstance(candidates, list):
        idx = int(sel_id) - 1
        if 0 <= idx < len(candidates) and isinstance(candidates[idx], str) and candidates[idx].strip():
            meta['selected_option'] = candidates[idx].strip()


def _project_call_entry(call):
    if not isinstance(call, dict):
        return None
    ident = call.get('id')
    name = call.get('name')
    if not isinstance(ident, str) or not ident or not isinstance(name, str) or not name:
        return None
    entry = {'id': ident, 'name': name}
    args_brief = _project_args(call.get('args'))
    if args_brief:
        entry['args'] = args_brief
    for key in ('state', 'effect'):
        if isinstance(call.get(key), str) and call[key]:
            entry[key] = call[key]
    if isinstance(call.get('meta'), dict):
        meta = _project_tool_meta(call['meta'])
        if meta:
            _resolve_ask_user_option(name, args_brief, meta)
            entry['meta'] = meta
    return entry


def project_note_job(job):
    """Idempotent projection for both in-process and subprocess note builders.

    Retains user/assistant text, allowlisted attachment metadata, structured
    call coordinates paired with objective tool outcomes (including ask_user
    answers and output/artifact IDs), and interrupted execution_facts — while
    excluding large untrusted tool bodies, raw scripts, and attachment bytes.
    """
    projected = {key: deepcopy(job[key]) for key in (
        'id', 'version', 'old_note', 'note_budget', 'note_limit',
        'revision', 'revision_feedback') if key in job}
    if isinstance(job.get('active_steps'), list) and job['active_steps']:
        steps = _project_steps(job['active_steps'])
        if steps:
            projected['active_steps'] = steps
    records = []
    calls_by_id = {}
    for row in job.get('records', ()):
        message = row.get('message', {})
        role = message.get('role')
        content = message.get('content', {})
        if role == 'tool':
            if not isinstance(content, dict):
                continue
            call_id = content.get('call_id')
            target = calls_by_id.get(call_id) if isinstance(call_id, str) else None
            if target is None:
                continue
            state = content.get('state')
            effect = content.get('effect')
            if isinstance(state, str) and state:
                target['state'] = state
            if isinstance(effect, str) and effect:
                target['effect'] = effect
            meta = _project_tool_meta(content.get('result'))
            if meta:
                _resolve_ask_user_option(target.get('name'), target.get('args'), meta)
                target['meta'] = meta
            continue
        if role not in ('user', 'assistant'):
            continue
        text = body_text(content)
        body = {'text': text} if isinstance(text, str) and text else {}
        if role == 'user' and isinstance(content, dict):
            att_meta = _project_attachments_meta(content.get('attachments_meta') or content.get('attachments'))
            if att_meta:
                body['attachments_meta'] = att_meta
        if role == 'assistant' and isinstance(content, dict):
            raw_calls = content.get('calls')
            if isinstance(raw_calls, list):
                projected_calls = []
                for raw_call in raw_calls:
                    entry = _project_call_entry(raw_call)
                    if entry is not None:
                        projected_calls.append(entry)
                        calls_by_id[entry['id']] = entry
                if projected_calls:
                    body['calls'] = projected_calls
        # Historical interrupted runs carry user corrections and durable effect
        # states here. Keep those, but never raw tool arguments or result payloads.
        facts = content.get('execution_facts') if isinstance(content, dict) else None
        if isinstance(facts, dict):
            retained = {key: deepcopy(facts[key]) for key in (
                'run_id', 'status', 'reason', 'interrupted_assistant_text',
                'omitted_assistant_text_count', 'unapplied_user_corrections',
                'review_note', 'effect_counts', 'omitted_effect_counts',
                'omitted_call_count', 'guidance') if key in facts}
            retained['calls'] = [
                {key: deepcopy(call[key]) for key in ('id', 'name', 'state', 'effect') if key in call}
                for call in facts.get('calls', ())]
            body['execution_facts'] = retained
        if not body:
            continue
        record = source_ref(row)
        record['message'] = {'role': role, 'content': body}
        records.append(record)
    projected['records'] = records
    return projected
