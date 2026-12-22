"""Thread-safe, loop-agnostic cooperative CancelToken with deterministic cleanup."""
from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import Callable

from nova.bridge.errors import BRIDGE_CANCELLED, NovaError


class CancelToken:
    """Cooperative cancellation token supporting asyncio, worker threads, and raw sockets.

    Invariants:
    - Safe to instantiate synchronously without a running event loop.
    - ``_reason`` is written before ``_cancelled = True`` so lock-free readers never observe
      ``is_cancelled == True`` with ``reason is None``.
    - ``dispose()`` unsubscribes from all parent tokens and clears local callbacks, preventing
      memory leaks on long-lived plugin/connection tokens.
    - ``on_cancel()`` checks ``_cancelled`` BEFORE ``_disposed`` so late worker threads registering
      resource cleanup after a ``cancel() -> dispose()`` sequence still abort immediately.
    """

    def __init__(
        self,
        parent: 'CancelToken | None' = None,
        *extra_parents: 'CancelToken | None',
    ) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._disposed = False
        self._reason: str | None = None
        self.thread_event = threading.Event()
        self._next_cb_id = 0
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._async_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._parent_unsubs: list[Callable[[], None]] = []

        seen = {id(self)}
        for p in (parent, *extra_parents):
            if p is None or id(p) in seen:
                continue
            seen.add(id(p))
            if self._cancelled:
                break
            unsub = p.on_cancel(lambda src=p: self.cancel(src.reason or 'parent_cancelled'))
            with self._lock:
                if self._cancelled or self._disposed:
                    detach_now = True
                else:
                    self._parent_unsubs.append(unsub)
                    detach_now = False
            if detach_now:
                with contextlib.suppress(Exception):
                    unsub()

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    @property
    def is_disposed(self) -> bool:
        return self._disposed

    @property
    def reason(self) -> str | None:
        return self._reason

    def cancel(self, reason: str = 'cancelled') -> None:
        """Idempotently cancel this token; invokes waiters and callbacks outside the lock."""
        with self._lock:
            if self._cancelled:
                return
            self._reason = reason or 'cancelled'
            self._cancelled = True
            callbacks = list(self._callbacks.values())
            self._callbacks.clear()
            waiters = list(self._async_waiters)
            self._async_waiters.clear()
            unsubs = list(self._parent_unsubs)
            self._parent_unsubs.clear()
        self.thread_event.set()
        for loop, ev in waiters:
            with contextlib.suppress(RuntimeError):
                if not loop.is_closed():
                    loop.call_soon_threadsafe(ev.set)
        for unsub in unsubs:
            with contextlib.suppress(Exception):
                unsub()
        for cb in callbacks:
            with contextlib.suppress(Exception):
                cb()

    def dispose(self) -> None:
        """Idempotently detach from parent tokens and drop callback references."""
        with self._lock:
            if self._disposed:
                return
            self._disposed = True
            self._callbacks.clear()
            unsubs = list(self._parent_unsubs)
            self._parent_unsubs.clear()
        for unsub in unsubs:
            with contextlib.suppress(Exception):
                unsub()

    def on_cancel(self, cb: Callable[[], None]) -> Callable[[], None]:
        """O(1) callback registration and unsubscribe."""
        with self._lock:
            if self._cancelled:
                immediate = True
                cb_id = -1
            elif self._disposed:
                return lambda: None
            else:
                immediate = False
                self._next_cb_id += 1
                cb_id = self._next_cb_id
                self._callbacks[cb_id] = cb
        if immediate:
            with contextlib.suppress(Exception):
                cb()
            return lambda: None

        def _unsub() -> None:
            with self._lock:
                self._callbacks.pop(cb_id, None)

        return _unsub

    async def wait(self) -> str:
        """Lazily bind to the active event loop and wait until cancelled."""
        with self._lock:
            if self._cancelled:
                return self._reason or 'cancelled'
            if self._disposed:
                raise RuntimeError('CancelToken already disposed')
            loop = asyncio.get_running_loop()
            ev = asyncio.Event()
            entry = (loop, ev)
            self._async_waiters.append(entry)
        try:
            await ev.wait()
            return self._reason or 'cancelled'
        finally:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._async_waiters.remove(entry)

    def bind_task(self, task: asyncio.Task[object]) -> Callable[[], None]:
        """Cancel ``task`` when this token cancels; auto-unsubscribes when ``task`` completes."""
        if task.done():
            return lambda: None
        loop = task.get_loop()

        def _abort() -> None:
            with contextlib.suppress(RuntimeError):
                if not loop.is_closed() and not task.done():
                    loop.call_soon_threadsafe(task.cancel)

        unsub = self.on_cancel(_abort)
        task.add_done_callback(lambda _t: unsub())
        return unsub

    def raise_if_cancelled(self) -> None:
        if self._cancelled:
            raise NovaError(
                BRIDGE_CANCELLED,
                '操作已取消',
                retryable=False,
                details={'reason': self._reason or 'cancelled'},
            )

    def __enter__(self) -> 'CancelToken':
        return self

    def __exit__(self, *_exc: object) -> None:
        self.dispose()

    async def __aenter__(self) -> 'CancelToken':
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.dispose()
