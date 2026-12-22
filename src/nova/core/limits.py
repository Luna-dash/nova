"""Leaf configuration for Controller limits; no runtime or CLI dependencies."""
from dataclasses import dataclass, fields, replace
import math

UNSET = object()


def _seconds(value, *, positive=False):
    return (type(value) in (int, float) and math.isfinite(value)
            and (value > 0 if positive else value >= 0))


@dataclass(frozen=True)
class RunLimits:
    max_steps: int = 180
    timeout: float = 0
    question_timeout: float = 300
    model_retries: int = 3
    model_retry_timeout: float = 1200
    tool_batch_chars: int = 12000
    file_read_chars: int = 12000
    code_run_chars: int = 8000
    checkpoint_steps: int = 0
    checkpoint_interval: float = 0

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in
               (self.tool_batch_chars, self.file_read_chars, self.code_run_chars)):
            raise ValueError('Tool character budgets must be positive integers')
        if (type(self.max_steps) is not int or self.max_steps < 0
                or not _seconds(self.timeout) or not _seconds(self.question_timeout, positive=True)):
            raise ValueError('Invalid budgets; zero steps/timeout disables the hard limit')
        if (type(self.checkpoint_steps) is not int or self.checkpoint_steps < 0
                or not _seconds(self.checkpoint_interval)):
            raise ValueError('Invalid checkpoint configuration')
        if (type(self.model_retries) is not int or self.model_retries < 0
                or not _seconds(self.model_retry_timeout, positive=True)):
            raise ValueError('Invalid model retry budget')

    @classmethod
    def from_namespace(cls, args):
        """CLI names differ only for the run deadline, not model network timeout."""
        return cls(**{f.name: getattr(args, 'run_timeout' if f.name == 'timeout' else f.name,
                                      getattr(DEFAULT_LIMITS, f.name)) for f in fields(cls)})


DEFAULT_LIMITS = RunLimits()


def scale_tool_limits(limits: RunLimits, context_trigger: int, *, explicit_fields=frozenset()) -> RunLimits:
    """Scale default tool output preview budgets boundedly (1.0x-2.5x) with effective context_trigger."""
    if type(context_trigger) is not int or context_trigger <= 80000:
        return limits
    scale = min(2.5, max(1.0, context_trigger / 80000.0))
    if scale <= 1.0:
        return limits
    updates = {}
    for name in ('tool_batch_chars', 'file_read_chars', 'code_run_chars'):
        if name not in explicit_fields:
            updates[name] = int(round(getattr(limits, name) * scale))
    return replace(limits, **updates) if updates else limits


def resolve_limits(limits=None, **legacy):
    """Explicit legacy keywords override a grouped value, including zero limits."""
    if limits is None:
        limits = DEFAULT_LIMITS
    if not isinstance(limits, RunLimits):
        raise TypeError('limits must be RunLimits')
    overrides = {k: v for k, v in legacy.items() if v is not UNSET}
    return replace(limits, **overrides) if overrides else limits
