"""Read-only Git identity/evidence. Mutations and tests use managed code_run."""
import json
import os
from pathlib import Path
import subprocess


def git(root, *args):
    env = {**os.environ, 'GIT_OPTIONAL_LOCKS': '0', 'GIT_TERMINAL_PROMPT': '0'}
    value = subprocess.run(['git', '-C', str(root), *args], capture_output=True,
                           text=True, encoding='utf-8', errors='replace', env=env, timeout=5)
    if value.returncode:
        raise ValueError('Git inspection failed: ' + value.stderr[:500])
    return value.stdout.strip()


def snapshot(root):
    root = Path(root).resolve()
    if not (root / '.git').exists():
        return None
    return {'root': str(root),
            'repository': str(Path(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir')).resolve()),
            'head': git(root, 'rev-parse', 'HEAD'),
            'clean': not bool(git(root, 'status', '--porcelain=v1', '--untracked-files=all'))}


def records(store, kind):
    return [json.loads(r[0]) for r in store.db.execute(
        'SELECT payload_json FROM events WHERE kind=? ORDER BY rowid', (kind,))]


def worktree_for(store, attempt):
    return next((r for r in reversed(records(store, 'project_worktree'))
                 if r['attempt'] == attempt), None)


def delegation_workspace(store, record):
    row = store.db.execute('SELECT id FROM work_attempts WHERE delegation_id=?', (record['id'],)).fetchone()
    value = worktree_for(store, row[0]) if row else None
    return value['root'] if value else None


def record_validation(store, session, project, call_id):
    p = store.project(project)
    current = snapshot(p['workspace'])
    if current is None or not current['clean']:
        raise ValueError('Validation requires a clean, conflict-free Git integration workspace')
    rows = store.db.execute(
        'SELECT c.* FROM calls c JOIN steps s ON s.id=c.step_id '
        'JOIN runs r ON r.id=s.run_id WHERE r.session_id=? '
        'AND (c.id=? OR c.provider_call_id=?)', (session, call_id, call_id)).fetchall()
    # Provider IDs are visible to the model but may be reused across steps.
    # Never guess which receipt was intended when an identifier is ambiguous.
    row = rows[0] if len(rows) == 1 else None
    if row is None or row['tool_name'] != 'code_run' or row['state'] != 'succeeded':
        raise ValueError('Validation requires a successful main-session code_run call')
    # Only NULL denotes a legacy call. A present but invalid receipt must never
    # fall back to display content (which may be truncated or untrusted).
    result = json.loads(row['receipt_json'] if row['receipt_json'] is not None
                        else row['result_json'])
    if row['receipt_json'] is not None:
        validate_receipt(result)
    evidence = result.get('git_evidence') if isinstance(result, dict) else None
    if (not isinstance(result, dict) or type(result.get('exit_code')) is not int
            or result['exit_code'] != 0 or evidence != {'before': current, 'after': current}):
        raise ValueError('Validation did not test the current clean integration revision')
    value = {'project': project, 'version': p['version'], 'call_id': row['id'],
             'snapshot': current, 'script': json.loads(row['args_json'])['script']}
    with store.transaction():
        store._event(session, None, 'project_validation', value)
    return value


def validate_receipt(receipt):
    """Bounded host evidence only; never accept display/log metadata here."""
    if (not isinstance(receipt, dict)
            or set(receipt) - {'version', 'exit_code', 'git_evidence'}
            or type(receipt.get('version')) is not int or receipt['version'] != 1
            or 'exit_code' not in receipt
            or (receipt['exit_code'] is not None and type(receipt['exit_code']) is not int)):
        raise ValueError('Invalid execution receipt')
    evidence = receipt.get('git_evidence')
    if evidence is not None:
        if not isinstance(evidence, dict) or set(evidence) != {'before', 'after'}:
            raise ValueError('Invalid Git receipt')
        for value in evidence.values():
            if value is None:
                continue
            if not isinstance(value, dict):
                raise ValueError('Invalid Git snapshot')
            if value.get('code') == 'git_inspection_unavailable':
                valid = (set(value) <= {'code', 'error_type', 'message'}
                         and all(isinstance(v, str) and len(v) <= 500 for v in value.values()))
            else:
                valid = (set(value) == {'root', 'repository', 'head', 'clean'}
                         and type(value['clean']) is bool
                         and all(isinstance(value[k], str) and len(value[k]) <= 32768
                                 for k in ('root', 'repository', 'head')))
            if not valid:
                raise ValueError('Invalid Git snapshot')
