"""Dedicated request-files boundary; not a general plugin lifecycle.

Start precedes execution; before_tool runs after dispatch intent, before execution.
Finish runs after all managed children/plugins and run.finished observers settle.
Implementations provide synchronous start/before_tool/finish and may optionally
expose start_async/finish_async coroutines for off-loop filesystem scanning.
Concrete implementations own their failure policy (checkpoint failures are audited).
"""
from typing import Protocol


class RequestFiles(Protocol):
    def start(self, session, run): ...
    def before_tool(self, session, run, tool, args): ...
    def finish(self, session, run): ...
    # Optional async counterparts invoked by Controller when present:
    # async def start_async(self, session, run): ...
    # async def finish_async(self, session, run): ...


class NullRequestFiles:
    def start(self, session, run):
        pass

    def before_tool(self, session, run, tool, args):
        pass

    def finish(self, session, run):
        pass
