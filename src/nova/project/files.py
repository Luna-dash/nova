"""Bounded workspace evidence reads, independent of the ledger."""
import asyncio
import threading
from pathlib import Path
from nova.core.types import ToolContext
from nova.tools.workspace import Workspace


def read_evidence(workspace, path, *, protected_paths=()):
    context = ToolContext(Path(workspace), asyncio.Event(), protected_paths=protected_paths)
    reader = Workspace(context, (), threading.Event())
    target = reader.target(path)
    content = reader.text_file(target)
    return target.relative_to(Path(workspace)).as_posix(), content, reader.last_sha256, reader.last_bytes
