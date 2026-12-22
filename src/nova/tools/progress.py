"""Best-effort, bounded display channel; not an execution/event framework."""
import asyncio
import json
import logging
from nova.core.types import ToolProgress


class ProgressChannel:
    MAX_UPDATES = 200
    MAX_TEXT = 2000
    MAX_TOTAL = 32000

    def __init__(self, sink, run_id, call_id, tool_name, cancelled):
        self.sink = sink
        self.identity = (run_id, call_id, tool_name)
        self.cancelled = cancelled
        self.task = None
        self.closed = False
        self.count = self.total = 0
        self.loop = asyncio.get_running_loop()

    def emit(self, text):
        # Tools own their children; this gate only suppresses stale display updates.
        if self.closed or self.cancelled.is_set() or self.sink is None:
            return False
        try:
            if asyncio.get_running_loop() is not self.loop:
                return False
        except RuntimeError:
            return False
        if self.task is None or self.task.done():
            return False
        if not isinstance(text, str) or not text or len(text) > self.MAX_TEXT:
            return False
        if self.count >= self.MAX_UPDATES or self.total + len(text) > self.MAX_TOTAL:
            return False
        self.count += 1
        self.total += len(text)
        try:
            self.sink(ToolProgress(*self.identity, text))
        except Exception:
            # A broken terminal must not turn a completed write into a retry.
            self.closed = True
            logging.getLogger(__name__).warning('Tool progress observer failed; disabled for this call')
            return False
        return True


def format_progress(event: ToolProgress) -> str:
    # Quote newlines and terminal control characters in untrusted tool output.
    return f'[progress {event.tool_name} {event.call_id}] {json.dumps(event.text, ensure_ascii=False)}'
