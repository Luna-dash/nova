"""Read-only explicit task lineage and checkpoint queries."""
import json


def task_root(store, run):
    """Only explicit same-session continuation edges carry task identity."""
    session = store.run(run)['session_id']
    seen = set()
    while run not in seen:
        seen.add(run)
        rows = store.db.execute("SELECT payload_json FROM inputs WHERE run_id=? AND kind='task' ORDER BY accepted_seq", (run,)).fetchall()
        parent = next((json.loads(r['payload_json']).get('continues_run') for r in rows
                       if json.loads(r['payload_json']).get('continues_run')), None)
        if not parent:
            return run
        if store.run(parent)['session_id'] != session:
            raise ValueError('Cross-session task continuation')
        run = parent
    raise ValueError('Cyclic task continuation')


def task_state(store, run):
    root = task_root(store, run)
    return root, store.hook_state(root, 'task.checkpoint', '1')


def task_runs(store, run):
    root = task_root(store, run)
    chain = [run]
    while chain[-1] != root:
        rows = store.db.execute("SELECT payload_json FROM inputs WHERE run_id=? AND kind='task' ORDER BY accepted_seq", (chain[-1],)).fetchall()
        chain.append(next(json.loads(row['payload_json'])['continues_run'] for row in rows
                          if json.loads(row['payload_json']).get('continues_run')))
    return tuple(reversed(chain))
