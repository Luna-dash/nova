"""Centralized schema capability introspection and read-only compatibility guards."""
from __future__ import annotations

LIFECYCLE_MIN_VERSION = 30
PROJECTS_MIN_VERSION = 14


class SchemaUpgradeRequiredError(ValueError):
    """Raised when a read-only operation requires a newer database schema."""

    def __init__(
        self,
        action: str,
        current_version: int,
        required_version: int,
        *,
        missing: tuple[str, ...] = (),
    ):
        self.action = action
        self.current_version = int(current_version)
        self.required_version = int(required_version)
        self.missing = tuple(missing)
        detail = f' (missing: {", ".join(self.missing)})' if self.missing else ''
        super().__init__(
            f'{action} requires database schema v{self.required_version}+ '
            f'(current: v{self.current_version}){detail}. '
            'This read-only command does not modify the database. '
            "Run a writable command (for example 'nova recover') or launch NOVA once to upgrade first."
        )


class SchemaCapabilities:
    """Single source of truth for table/column presence and versioned schema features.

    Snapshots physical tables once per Store open and caches column sets per table on demand.
    On writable connections, cache misses re-check ``sqlite_master`` once so external tables
    created after Store initialization (for example automation tables) are discovered cleanly.
    """

    def __init__(self, db, schema_version: int, *, read_only: bool = False):
        self._db = db
        self.schema_version = int(schema_version)
        self._read_only = bool(read_only)
        self._tables: set[str] = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        self._columns: dict[str, frozenset[str]] = {}

    def has_table(self, name: str) -> bool:
        if name in self._tables:
            return True
        if not self._read_only:
            found = self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (name,),
            ).fetchone()
            if found is not None:
                self._tables.add(name)
                return True
        return False

    def table_columns(self, table: str) -> frozenset[str]:
        cols = self._columns.get(table)
        if cols is not None:
            return cols
        if not self.has_table(table):
            return frozenset()
        # ``table`` is verified to exist in ``self._tables`` from sqlite_master.
        quoted = table.replace('"', '""')
        cols = frozenset(
            row[1] for row in self._db.execute(f'PRAGMA table_info("{quoted}")').fetchall()
        )
        self._columns[table] = cols
        return cols

    def has_column(self, table: str, column: str) -> bool:
        return column in self.table_columns(table)

    # --- Core versioned schema capabilities ---

    @property
    def workspace_kind(self) -> bool:
        return self.has_column('sessions', 'workspace_kind')

    @property
    def workspace_name(self) -> bool:
        return self.has_column('sessions', 'workspace_name')

    @property
    def artifact_metadata(self) -> bool:
        return self.has_column('artifacts', 'metadata_json')

    @property
    def session_main_model(self) -> bool:
        return self.has_column('sessions', 'main_model_json')

    @property
    def session_title(self) -> bool:
        return self.has_column('sessions', 'title')

    @property
    def delegations(self) -> bool:
        return self.has_table('delegations')

    @property
    def delegation_origin_session(self) -> bool:
        return self.schema_version >= 31 and self.has_column('delegations', 'origin_session_id')

    @property
    def projects(self) -> bool:
        return self.has_table('projects') and self.has_table('session_projects')

    @property
    def work_reviews(self) -> bool:
        return self.has_table('work_reviews')

    @property
    def branches(self) -> bool:
        return self.has_table('session_branches')

    @property
    def file_checkpoints(self) -> bool:
        return self.has_table('file_checkpoints')

    @property
    def file_restore_plans(self) -> bool:
        return self.has_table('file_restore_plans')

    @property
    def soft_delete(self) -> bool:
        return self.has_column('sessions', 'deleted_at')

    @property
    def history_fts(self) -> bool:
        return self.has_table('history_fts_meta') and self.has_table('history_fts')

    @property
    def request_blobs(self) -> bool:
        return self.has_table('request_blobs')

    @property
    def request_blob_created_at(self) -> bool:
        return self.has_column('request_blobs', 'created_at')

    @property
    def workspace_file_invalidations(self) -> bool:
        return self.has_table('workspace_file_invalidations')

    @property
    def session_context_state(self) -> bool:
        return self.has_table('session_context_state')

    @property
    def pinned_sessions(self) -> bool:
        return self.has_column('sessions', 'pinned_at')

    @property
    def skeletonized_sessions(self) -> bool:
        return self.has_column('sessions', 'skeletonized_at')

    @property
    def file_checkpoint_release(self) -> bool:
        return self.has_column('file_checkpoints', 'released_at')

    @property
    def usage_rollups(self) -> bool:
        return self.has_table('usage_rollups')

    @property
    def session_projections(self) -> bool:
        return (
            self.schema_version >= 31
            and self.has_column('sessions', 'updated_at')
            and self.has_column('sessions', 'task_preview')
        )

    @property
    def usage_cache(self) -> bool:
        return (
            self.schema_version >= 31
            and self.has_table('session_usage_state')
            and self.has_table('session_usage_buckets')
        )

    # --- Additive & external subsystem tables ---

    @property
    def session_directories(self) -> bool:
        return self.has_table('session_directories')

    @property
    def code_outputs(self) -> bool:
        return self.has_table('code_outputs')

    @property
    def desktop_receipt_created_at(self) -> bool:
        return self.has_column('desktop_receipts', 'created_at')

    @property
    def automation_tasks(self) -> bool:
        return self.has_table('automation_tasks')

    @property
    def automation_instances(self) -> bool:
        return self.has_table('automation_instances')

    # --- Composite capability gates ---

    def missing_lifecycle_requirements(self) -> tuple[str, ...]:
        missing: list[str] = []
        checks = (
            ('sessions.workspace_kind', self.workspace_kind),
            ('artifacts.metadata_json', self.artifact_metadata),
            ('delegations', self.delegations),
            ('session_branches', self.branches),
            ('file_checkpoints', self.file_checkpoints),
            ('sessions.deleted_at', self.soft_delete),
            ('request_blobs', self.request_blobs),
            ('sessions.pinned_at', self.pinned_sessions),
            ('sessions.skeletonized_at', self.skeletonized_sessions),
            ('file_checkpoints.released_at', self.file_checkpoint_release),
            ('request_blobs.created_at', self.request_blob_created_at),
            ('usage_rollups', self.usage_rollups),
        )
        for label, present in checks:
            if not present:
                missing.append(label)
        return tuple(missing)

    @property
    def lifecycle_maintenance(self) -> bool:
        """True when the full v30+ lifecycle schema is present for accurate maintenance previews."""
        return (
            self.schema_version >= LIFECYCLE_MIN_VERSION
            and not self.missing_lifecycle_requirements()
        )

    def require_lifecycle_maintenance(self, action: str) -> None:
        if not self.lifecycle_maintenance:
            raise SchemaUpgradeRequiredError(
                action,
                self.schema_version,
                LIFECYCLE_MIN_VERSION,
                missing=self.missing_lifecycle_requirements(),
            )

    def require(
        self,
        supported: bool,
        *,
        action: str,
        required_version: int,
        missing: tuple[str, ...] = (),
    ) -> None:
        if not supported:
            raise SchemaUpgradeRequiredError(
                action,
                self.schema_version,
                required_version,
                missing=missing,
            )


def store_capabilities(store) -> SchemaCapabilities:
    """Return the Store's SchemaCapabilities, building one lazily for test shims."""
    caps = getattr(store, 'capabilities', None)
    if isinstance(caps, SchemaCapabilities):
        return caps
    ver = getattr(store, '_schema_version', None)
    if ver is None:
        ver = int(store.db.execute('PRAGMA user_version').fetchone()[0])
    return SchemaCapabilities(store.db, ver, read_only=getattr(store, '_read_only', False))
