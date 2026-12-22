"""Provider-neutral contracts. Snapshots contain JSON values, never live state."""
from dataclasses import dataclass, field
from typing import Callable, Protocol
import asyncio
from pathlib import Path


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    args: dict = field(default_factory=dict)
    raw_arguments: str | None = None
    parse_error: str | None = None


@dataclass(frozen=True)
class ModelReply:
    text: str = ''
    calls: tuple[ToolCall, ...] = ()
    usage: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ModelRequest:
    id: str
    messages: tuple[dict, ...]
    tools: tuple[dict, ...]
    # Set only after context management and projection have both committed.
    prepared_context: bool = False
    context_projection: dict = field(default_factory=dict, compare=False, repr=False)
    # Durable conversation scope, not the per-request or per-run identity.
    session_id: str | None = None


class Model(Protocol):
    async def generate(self, request: ModelRequest) -> ModelReply: ...


@dataclass(frozen=True)
class ToolResult:
    """An expected outcome, independent of whether an external effect occurred."""
    content: dict
    success: bool = True
    effect: str = 'none'
    # Trusted producer accounting; None reserves the full assigned allowance.
    output_chars: int | None = None
    # Host-produced evidence; persisted separately, never projected to the model.
    receipt: dict | None = None

    def __post_init__(self):
        if not isinstance(self.content, dict) or type(self.success) is not bool:
            raise ValueError('Invalid tool result')
        if self.output_chars is not None and (type(self.output_chars) is not int or self.output_chars < 0):
            raise ValueError('Invalid output accounting')
        if self.effect not in ('none', 'confirmed', 'unknown'):
            raise ValueError('Invalid tool effect')


@dataclass(frozen=True)
class ToolProgress:
    """Ephemeral display data, never a durable result or model message."""
    run_id: str
    call_id: str
    tool_name: str
    text: str


def _ignore_progress(text: str) -> bool:
    return False


@dataclass(frozen=True)
class ToolContext:
    workspace: Path
    cancelled: asyncio.Event
    run_id: str = ''
    call_id: str = ''
    tool_name: str = ''
    files_dir: Path | None = None
    runtime_dir: Path | None = None
    memory_dir: Path | None = None
    protected_paths: tuple = ()
    access_paths: tuple = ()
    file_scope: str = 'workspace'
    access_paths_provider: Callable[[], tuple] | None = field(default=None, repr=False, compare=False)
    directory_binding_provider: Callable[[], dict] | None = field(default=None, repr=False, compare=False)
    # Trusted dispatch snapshot; never contains resolved credentials.
    approved_preview: dict | None = field(default=None, repr=False, compare=False)
    # Preview body characters; None preserves standalone tool defaults.
    output_limit: int | None = None
    # Host-tracked sha256 per resolved file path observed in this session (read/write/patch).
    observed_file_hashes: dict[str, str] | None = field(default=None, repr=False, compare=False)
    # Synchronous, event-loop-thread only. False means not delivered.
    emit: Callable[[str], bool] = field(default=_ignore_progress, repr=False, compare=False)


class BudgetExceeded(RuntimeError):
    pass


class ContextBudgetExceeded(BudgetExceeded):
    """Context cannot fit safely; distinct from execution step limits."""
    pass
