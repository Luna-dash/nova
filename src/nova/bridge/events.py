"""DomainEventBus, bounded EventJournal, and stdlib 3-TOML external config watcher."""
from __future__ import annotations

import asyncio
from collections import deque
import contextlib
from dataclasses import dataclass
from pathlib import Path
import secrets
import time
from typing import Any, Callable

EventSubscriber = Callable[['DomainEvent'], None]


@dataclass(frozen=True, slots=True)
class DomainEvent:
    epoch: str
    seq: int
    topic: str
    event: str
    payload: dict[str, Any]
    invalidate: tuple[str, ...] = ()
    ts: float = 0.0

    def to_wire(self) -> dict[str, Any]:
        return {
            'v': 2,
            'kind': 'event',
            'epoch': self.epoch,
            'seq': self.seq,
            'topic': self.topic,
            'event': self.event,
            'payload': self.payload,
        }


class EventJournal:
    """Count- and age-bounded event replay ring buffer with epoch/restart detection."""

    def __init__(
        self,
        *,
        epoch: str | None = None,
        capacity: int = 512,
        max_age_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.epoch = epoch or secrets.token_hex(6)
        self.capacity = max(16, int(capacity))
        self.max_age_s = max(1.0, float(max_age_s))
        self._clock = clock
        self._seq = 0
        self._oldest_evicted_seq = 0
        self._entries: deque[DomainEvent] = deque()

    @property
    def seq(self) -> int:
        return self._seq

    def _prune(self, now: float) -> None:
        cutoff = now - self.max_age_s
        while self._entries and (len(self._entries) > self.capacity or self._entries[0].ts < cutoff):
            evicted = self._entries.popleft()
            self._oldest_evicted_seq = max(self._oldest_evicted_seq, evicted.seq)

    def append(
        self,
        topic: str,
        event: str,
        payload: dict[str, Any],
        *,
        invalidate: tuple[str, ...] = (),
    ) -> DomainEvent:
        now = self._clock()
        self._seq += 1
        item = DomainEvent(
            epoch=self.epoch,
            seq=self._seq,
            topic=topic,
            event=event,
            payload=dict(payload),
            invalidate=tuple(invalidate),
            ts=now,
        )
        self._entries.append(item)
        self._prune(now)
        return item

    def replay(self, after_seq: int, epoch: str | None) -> tuple[str, list[DomainEvent] | str]:
        """Return ``('ok', events)`` or ``('resync', reason)``."""
        now = self._clock()
        self._prune(now)
        if epoch and epoch != self.epoch:
            return 'resync', 'epoch_changed'
        if after_seq < 0 or after_seq > self._seq:
            return 'resync', 'cursor_ahead'
        if after_seq == self._seq:
            return 'ok', []
        if after_seq < self._oldest_evicted_seq:
            return 'resync', 'history_gap'
        return 'ok', [item for item in self._entries if item.seq > after_seq]


class DomainEventBus:
    """Synchronous, commit-aware, fault-isolated domain event bus.

    - ``publish()`` is strictly synchronous to match ``Store.after_commit()`` constraints.
    - When called inside ``Store.transaction()``, publication is deferred until outer COMMIT;
      rolled-back transactions never emit phantom events.
    - Each subscriber is invoked inside its own ``try/except`` so UI or remote transport errors
      never corrupt persistence or agent execution.
    """

    def __init__(
        self,
        store: Any = None,
        *,
        epoch: str | None = None,
        capacity: int = 512,
        max_age_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self.journal = EventJournal(epoch=epoch, capacity=capacity, max_age_s=max_age_s, clock=clock)
        self._subscribers: list[EventSubscriber] = []

    @property
    def epoch(self) -> str:
        return self.journal.epoch

    @property
    def seq(self) -> int:
        return self.journal.seq

    def subscribe(self, listener: EventSubscriber) -> Callable[[], None]:
        self._subscribers.append(listener)

        def _unsub() -> None:
            with contextlib.suppress(ValueError):
                self._subscribers.remove(listener)

        return _unsub

    def _deliver_now(
        self,
        topic: str,
        event: str,
        payload: dict[str, Any],
        invalidate: tuple[str, ...],
    ) -> DomainEvent:
        item = self.journal.append(topic, event, payload, invalidate=invalidate)
        for listener in tuple(self._subscribers):
            try:
                listener(item)
            except Exception:
                continue
        return item

    def publish(
        self,
        topic: str,
        event: str,
        payload: dict[str, Any] | None = None,
        *,
        invalidate: tuple[str, ...] = (),
        defer_if_in_transaction: bool = True,
    ) -> DomainEvent | None:
        body = dict(payload or {})
        inv = tuple(invalidate)
        if defer_if_in_transaction and self._store is not None and getattr(self._store, 'in_write_transaction', False):
            self._store.after_commit(lambda: self._deliver_now(topic, event, body, inv))
            return None
        return self._deliver_now(topic, event, body, inv)

    def replay(self, after_seq: int, epoch: str | None) -> tuple[str, list[DomainEvent] | str]:
        return self.journal.replay(after_seq, epoch)


class TomlConfigWatcher:
    """Zero-dependency stat poller for channels.toml / models.toml / settings.toml.

    Uses ``note_written(revision)`` echo suppression so our own saves never trigger
    redundant external-change events, and silently ignores half-written/corrupt files.
    """

    def __init__(
        self,
        config_dir: Path,
        filenames: tuple[str, ...],
        read_revision: Callable[[], str | None],
        on_external_change: Callable[[str], Any],
        *,
        interval_s: float = 1.5,
        debounce_s: float = 0.3,
    ) -> None:
        self._dir = Path(config_dir)
        self._filenames = tuple(filenames)
        self._read_revision = read_revision
        self._on_external_change = on_external_change
        self._interval_s = max(0.2, float(interval_s))
        self._debounce_s = max(0.05, float(debounce_s))
        self._last_stat: tuple[tuple[str, int, int], ...] = ()
        self._last_revision: str | None = None
        self._task: asyncio.Task[None] | None = None

    def _snapshot_stat(self) -> tuple[tuple[str, int, int], ...]:
        rows: list[tuple[str, int, int]] = []
        for name in self._filenames:
            path = self._dir / name
            try:
                st = path.stat()
                rows.append((name, st.st_mtime_ns, st.st_size))
            except OSError:
                rows.append((name, 0, -1))
        return tuple(rows)

    def note_written(self, revision: str | None) -> None:
        """Record a self-initiated save so the next poll suppresses echo."""
        self._last_revision = revision
        self._last_stat = self._snapshot_stat()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._last_stat = self._snapshot_stat()
        with contextlib.suppress(Exception):
            self._last_revision = self._read_revision()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def poll_once(self) -> bool:
        """Run one stat check (testable deterministically without sleeping in a loop)."""
        current = self._snapshot_stat()
        if current == self._last_stat:
            return False
        self._last_stat = current
        try:
            rev = self._read_revision()
        except Exception:
            return False
        if not rev or rev == self._last_revision:
            return False
        self._last_revision = rev
        res = self._on_external_change(rev)
        if asyncio.iscoroutine(res):
            await res
        return True

    async def _loop(self) -> None:
        import logging
        logger = logging.getLogger(__name__)
        while True:
            await asyncio.sleep(self._interval_s)
            try:
                current = self._snapshot_stat()
                if current == self._last_stat:
                    continue
                await asyncio.sleep(self._debounce_s)
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning('TomlConfigWatcher poll tick failed', exc_info=True)
