"""Explicitly assembled, synchronous context snapshot contributors.

Contributors own projection/deduplication. Storage owns immutable delivery; the
same read-only projection is used by preview, metering and dispatch.
"""


class ContextContributions:
    def __init__(self, store, contributors=()):
        self.store, self.contributors = store, tuple(contributors)

    def snapshots(self, run, *, trimmed_seq=None):
        return [snapshot for contributor in self.contributors
                for snapshot in contributor.snapshots(run, trimmed_seq=trimmed_seq)]

    def messages(self, run, *, trimmed_seq=None):
        return [snapshot['message'] for snapshot in self.snapshots(run, trimmed_seq=trimmed_seq)]

    def persist(self, run, hook_items=()):
        # Projection and delivery share the transaction: retries cannot observe
        # a partially frozen set of feature snapshots and hook reminders.
        with self.store.transaction():
            self.store.persist_runtime_injections(run, hook_items, snapshots=self.snapshots(run))
