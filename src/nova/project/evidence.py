"""Read-only project evidence collection, separate from SQLite ledger writes.

Capture database inputs on the owning thread, collect filesystem/Git evidence on
any thread, then check the ledger token again inside the committing transaction.
Snapshots are operation-scoped, never persisted or reused as acceptance proofs.
"""
from dataclasses import dataclass, field

from nova.project.git import records, snapshot
from nova.tools.workspace import ReadError


def ledger_token(store, project):
    items = store.work_items(project)
    return (store.project(project), items,
            [(i['id'], store.work_attempts(i['id']), store.work_reviews(i['id'])) for i in items],
            [(a['id'], store.work_artifacts(a['id'])) for i in items
             for a in store.work_attempts(i['id'])],
            [r for r in records(store, 'project_worktree') if r['project'] == project],
            [r for r in records(store, 'project_validation') if r['project'] == project])


@dataclass
class ProjectEvidence:
    project: str
    token: tuple
    workspace: str
    paths: dict
    registration: tuple | None = None
    current: dict = field(default_factory=dict)
    git: dict = field(default_factory=dict)
    registered: tuple | None = None

    @classmethod
    def capture(cls, store, project, *, registration=None):
        """Read SQLite only; no file reads or Git processes here."""
        p = store.project(project)
        paths = {}
        for item in store.work_items(project):
            for attempt in store.work_attempts(item['id']):
                for artifact in store.work_artifacts(attempt['id']):
                    paths[artifact['id']] = (p['workspace'], artifact['path'], artifact['sha256'],
                        artifact['bytes'], tuple(attempt['authority'].get('protected_paths', ())))
        return cls(project, ledger_token(store, project), p['workspace'], paths, registration)

    def collect(self):
        """Slow external inspection only. This method must never access Store."""
        from nova.project.files import read_evidence
        roots = {self.workspace, *(entry[0] for entry in self.paths.values())}
        for root in roots:
            try:
                self.git[root] = snapshot(root)
            except (ValueError, OSError):
                self.git[root] = False
        for ident, (root, path, sha, size, protected) in self.paths.items():
            try:
                value = read_evidence(root, path, protected_paths=protected)
                self.current[ident] = value[2] == sha and value[3] == size
            except (ValueError, ReadError, OSError, RuntimeError):
                self.current[ident] = False
        if self.registration:
            root, path, protected = self.registration
            self.registered = read_evidence(root, path, protected_paths=protected)
        return self

    def check(self, store, project):
        if project != self.project or ledger_token(store, project) != self.token:
            raise ValueError('Project evidence changed while inspecting; refresh and retry')

    def validation_current(self, store, version):
        current = self.git[self.workspace]
        if current is None:
            return True
        return bool(current and current['clean'] and any(
            r['project'] == self.project and r['version'] == version and r['snapshot'] == current
            for r in records(store, 'project_validation')))


def inspect_project(store, project):
    return ProjectEvidence.capture(store, project).collect()
