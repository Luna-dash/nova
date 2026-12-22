"""Foreground Controller ownership shared by desktop and CLI.

This is not a scheduler: Store admission gates remain authoritative. All methods
run on the Store owner's event loop; no worker thread may access these maps.
"""
import asyncio


class ExecutionHost:
    def __init__(self):
        self.controllers = {}
        self.tasks = {}
        self.errors = {}
        self._closed = False
        self._closing = None
        self._listeners = set()

    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def _notify(self, session):
        for cb in tuple(self._listeners):
            try:
                cb(session)
            except Exception:
                pass

    def _touch(self, session):
        controller = self.controllers.pop(session, None)
        if controller is not None:
            self.controllers[session] = controller

    def register(self, controller):
        if self._closed:
            raise RuntimeError('Execution host is closed')
        session = controller.session
        if session in self.controllers:
            raise RuntimeError('Session already registered')
        self.controllers[session] = controller
        return controller

    def busy(self, session):
        task = self.tasks.get(session)
        return task is not None and not task.done()

    def start(self, session, input_id=None, *, capture_errors=False, drain_queue=None):
        if self._closed:
            raise RuntimeError('Execution host is closed')
        if self.busy(session):
            self._touch(session)
            return self.tasks[session]
        controller = self.controllers[session]
        self._touch(session)
        self.errors.pop(session, None)

        async def drain():
            try:
                if drain_queue is None or input_id is not None:
                    await controller.drain(input_id)
                else:
                    await drain_queue(controller)
            except Exception as exc:
                self.errors[session] = f'{type(exc).__name__}: {exc}'
                if not capture_errors:
                    raise
            finally:
                self._notify(session)

        task = asyncio.create_task(drain())
        self.tasks[session] = task
        # Observe even when an adapter has no poller. Awaiting still raises.
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return task

    async def _release(self, controller, failures):
        for resource in (getattr(controller, 'plugins', None), controller.context_manager, controller.model):
            close = getattr(resource, 'aclose', None)
            if close:
                try:
                    await close()
                except Exception as exc:
                    failures.append(exc)

    def detach(self, session):
        """Remove an idle controller without awaiting resource cleanup."""
        if self.busy(session):
            raise RuntimeError('Session is busy')
        controller = self.controllers.pop(session, None)
        self.tasks.pop(session, None)
        self.errors.pop(session, None)
        return controller

    @staticmethod
    def _has_live_in_memory_state(controller) -> bool:
        """True only when a controller still holds active in-memory execution or interaction state.

        Idle ``paused`` controllers are intentionally NOT excluded: durable queue holds live in
        Store (``queue_held`` / ``task_released``), so evicting stopped/failed idle controllers
        preserves pause/resume semantics without pinning models and OS handles indefinitely.
        """
        return bool(
            getattr(controller, '_draining', False)
            or getattr(controller, 'active', None) is not None
            or getattr(controller, 'question', None) is not None
            or getattr(controller, 'approval', None) is not None
        )

    def detach_idle_overflow(self, max_idle: int, *, exclude=()) -> list:
        """Synchronously detach least-recently-used idle controllers exceeding ``max_idle``.

        Counts all non-busy controllers against ``max_idle`` while only evicting unprotected
        idle sessions that hold no live in-memory execution or interaction state, so steady-state
        idle controllers remain bounded even when some sessions are temporarily excluded.
        """
        if isinstance(max_idle, bool) or not isinstance(max_idle, int) or max_idle < 0:
            raise ValueError('max_idle must be a non-negative integer')
        excluded = set(exclude)
        non_busy = [sid for sid in self.controllers if not self.busy(sid)]
        overflow = len(non_busy) - max_idle
        if overflow <= 0:
            return []
        evictable = [
            sid for sid in non_busy
            if sid not in excluded and not self._has_live_in_memory_state(self.controllers[sid])
        ]
        detached = []
        for sid in evictable[:overflow]:
            ctrl = self.detach(sid)
            if ctrl is not None:
                detached.append(ctrl)
        return detached

    async def release(self, controller):
        failures = []
        if controller is not None:
            await self._release(controller, failures)
        if failures:
            raise ExceptionGroup('Execution resource cleanup failed', failures)

    async def release_many(self, controllers):
        failures = []
        for controller in controllers:
            if controller is not None:
                await self._release(controller, failures)
        if failures:
            raise ExceptionGroup('Execution resource cleanup failed', failures)

    async def discard(self, session):
        await self.release(self.detach(session))

    async def _shutdown(self, grace):
        failures = []
        for session, controller in self.controllers.items():
            if self.busy(session):
                try:
                    controller.stop()
                except Exception as exc:
                    failures.append(exc)
        tasks = list(self.tasks.values())
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=grace)
            for task in pending:
                task.cancel()
            # Controller cancellation settles the Run before resources close.
            results = await asyncio.gather(*tasks, return_exceptions=True)
            failures.extend(result for result in results if isinstance(result, Exception))
        for controller in self.controllers.values():
            await self._release(controller, failures)
        self.controllers.clear()
        self.tasks.clear()
        if failures:
            raise ExceptionGroup('Execution shutdown failed', failures)

    async def aclose(self, *, grace=None):
        """Stop and join before releasing clients; None waits cooperatively.

        A finite grace cancels asyncio tasks, not arbitrary OS processes. Existing
        tool/runtime reconciliation remains responsible for uncertain effects.
        """
        if self._closing is None:
            self._closed = True
            self._closing = asyncio.create_task(self._shutdown(grace))
        try:
            await asyncio.shield(self._closing)
        except asyncio.CancelledError:
            await self._closing
            raise
