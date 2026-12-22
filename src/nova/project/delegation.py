"""Project-owned delegation adapter, explicitly composed by the application host."""
from nova.project.git import snapshot, worktree_for, delegation_workspace
from nova.delegation.context import NoWorkContext


class HistoricalWorkContext(NoWorkContext):
    """Maintain durable bindings without granting authority to bind new work."""
    allows_binding = False

    def __init__(self, store):
        self.store = store

    def workspace(self, record):
        return delegation_workspace(self.store, record)

    def settle(self, delegation, status):
        return self.store.settle_work_delegation(delegation, status)


class ProjectWorkContext(HistoricalWorkContext):
    allows_binding = True
    def __init__(self, store, *, project_id=None):
        self.store = store
        self.project_id = project_id

    @staticmethod
    def _check(copy):
        if copy and snapshot(copy['root']) != {k: copy[k] for k in ('root', 'repository', 'head', 'clean')}:
            raise ValueError('Registered worktree changed since registration')

    def prepare(self, attempt, mode):
        if attempt is not None and self.project_id is not None:
            value = self.store.work_attempt(attempt)
            item = self.store.work_item(value['item_id'])
            if item['project_id'] != self.project_id:
                raise ValueError('Work attempt does not belong to the bound project')
        copy = worktree_for(self.store, attempt) if attempt is not None else None
        if copy and mode not in ('writable', 'file_write', 'host_execute', 'execute'):
            raise ValueError('Copy-bound work requires writable mode')
        self._check(copy)
        return copy

    def bind(self, attempt, delegation, prepared):
        # Caller owns the transaction; binding and immutable directory freeze are atomic.
        if attempt is not None:
            self.store.bind_work_delegation(attempt, delegation)
            self._check(prepared)
            if prepared:
                child = self.store.delegation(delegation)['child_session_id']
                self.store.db.execute('UPDATE sessions SET workspace=? WHERE id=?', (prepared['root'], child))

    def task_card(self, attempt):
        if attempt is None:
            return {}
        from nova.project.tools import task_card
        value = self.store.work_attempt(attempt)
        return task_card(self.store, self.store.work_item(value['item_id']), attempt)

    def workspace(self, record):
        return delegation_workspace(self.store, record)

    def settle(self, delegation, status):
        return self.store.settle_work_delegation(delegation, status)


def work_context_for(store, session):
    """Binding authority follows the session; historical maintenance follows records."""
    project = store.session_project(session)
    return (ProjectWorkContext(store, project_id=project['id']) if project
            else HistoricalWorkContext(store))
