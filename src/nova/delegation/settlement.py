"""Durable, idempotent execution settlement; never project acceptance or redispatch."""
import json


class DelegationSettlement:
    def __init__(self, store, settle):
        self.store, self.settle = store, settle

    def state(self, ident, run):
        link = self.store.delegation(ident)
        rows = self.store.db.execute(
            "SELECT payload_json FROM events WHERE session_id=? AND kind='delegation_settlement' ORDER BY seq DESC",
            (link['child_session_id'],))
        for row in rows:
            value = json.loads(row[0])
            if value['delegation_id'] == ident and value['run_id'] == run:
                return value
        return None

    def finish(self, ident, run, status):
        old = self.state(ident, run)
        if old and old['settled']:
            return old
        link = self.store.delegation(ident)
        value = {'delegation_id': ident, 'run_id': run, 'execution_status': status,
                 'settled': False, 'error': None}
        try:
            with self.store.transaction():
                self.settle(ident, status)
                value['settled'] = True
                self.store._event(link['child_session_id'], run, 'delegation_settlement', value)
        except Exception as error:
            value.update(settled=False, error=f'{type(error).__name__}: {error}')
            with self.store.transaction():
                self.store._event(link['child_session_id'], run, 'delegation_settlement', value)
            raise
        return value


def recover_project_settlements(store):
    """After Store.recover under HomeLock: repair ledgers, never run workers."""
    from nova.project.delegation import ProjectWorkContext
    settlement = DelegationSettlement(store, ProjectWorkContext(store).settle)
    result = {}
    rows = store.db.execute('SELECT delegation_id FROM work_attempts WHERE delegation_id IS NOT NULL').fetchall()
    for row in rows:
        ident = row[0]
        attempts = store.delegation_attempts(ident)
        if attempts:
            attempt = attempts[-1]
            run, status = attempt['child_run_id'], attempt['status']
            if status in ('running', 'waiting_user', 'waiting_approval', 'stopping'):
                continue
        else:
            failed = store.db.execute(
                "SELECT 1 FROM delegation_snapshots WHERE delegation_id=? AND kind='start_failure'", (ident,)).fetchone()
            item = store.db.execute('SELECT i.state,i.run_id FROM delegation_inputs d JOIN inputs i ON i.id=d.input_id '
                                    'WHERE d.delegation_id=?', (ident,)).fetchone()
            if not failed and (not item or item[0] != 'rejected' or item[1] is not None):
                continue
            run, status = None, 'failed' if failed else 'cancelled'
        try:
            result[ident] = settlement.finish(ident, run, status)
        except Exception:
            result[ident] = settlement.state(ident, run)
    return result


def recover_application(store):
    recovered = store.recover()
    states = recover_project_settlements(store)
    errors = {
        key: (value.get('error', 'settlement_failed') if isinstance(value, dict) else 'settlement_state_missing')
        for key, value in states.items()
        if not isinstance(value, dict) or not value.get('settled')
    }
    if errors:
        raise RuntimeError('Project settlement recovery failed: ' + json.dumps(errors, ensure_ascii=False))
    return recovered
