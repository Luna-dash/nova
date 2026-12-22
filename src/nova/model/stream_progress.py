"""Task-local progress observation; headers, pings and reasoning are not first text."""
import asyncio
from contextvars import ContextVar
from contextlib import contextmanager

_observer = ContextVar('stream_progress_observer', default=None)
_preview = ContextVar('stream_text_preview', default=None)
_thinking_preview = ContextVar('stream_thinking_preview', default=None)


@contextmanager
def observe_text(callback):
    # Scope belongs to one attempt/task; inherited late callbacks cannot revive it.
    scope = [asyncio.current_task(), callback, True]
    token = _preview.set(scope)
    try:
        yield
    finally:
        # Clear references so TimerHandles/Contexts captured during model I/O cannot pin Task/Controller.
        scope[0] = None
        scope[1] = None
        scope[2] = False
        _preview.reset(token)


@contextmanager
def observe_thinking(callback):
    # Separate from text_progress so reasoning never counts as first-text observer activity.
    scope = [asyncio.current_task(), callback, True]
    token = _thinking_preview.set(scope)
    try:
        yield
    finally:
        scope[0] = None
        scope[1] = None
        scope[2] = False
        _thinking_preview.reset(token)


def thinking_progress(text):
    scope = _thinking_preview.get()
    if (scope and scope[2] and scope[0] is asyncio.current_task()
            and isinstance(text, str) and text):
        try:
            scope[1](text)
        except Exception:
            pass  # Preview failures cannot change model execution.


def text_progress(text):
    scope = _preview.get()
    if (scope and scope[2] and scope[0] is asyncio.current_task()
            and isinstance(text, str) and text):
        try:
            scope[1](text)
        except Exception:
            pass  # Preview failures cannot change model execution.
    observer = _observer.get()
    callback = observer[0] if isinstance(observer, list) else observer
    if callback is not None and isinstance(text, str) and text:
        callback()


async def bounded_text_call(call, *, first_timeout, stall_timeout=5):
    loop = asyncio.get_running_loop()
    changed = asyncio.Event()
    deadline = loop.time() + first_timeout

    def progress():
        nonlocal deadline
        deadline = loop.time() + stall_timeout
        changed.set()

    observer_slot = [progress]
    token = _observer.set(observer_slot)
    task = asyncio.create_task(call())
    _observer.reset(token)
    waiter = None
    try:
        while not task.done():
            changed.clear()
            waiter = asyncio.create_task(changed.wait())
            done, _ = await asyncio.wait((task, waiter), timeout=max(0, deadline-loop.time()),
                                         return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
            waiter = None
            if not done:
                raise TimeoutError('selector_stream_deadline')
        return task.result()
    finally:
        observer_slot[0] = None
        if waiter is not None:
            waiter.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, *([waiter] if waiter else []), return_exceptions=True)
