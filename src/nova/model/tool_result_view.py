"""Pluggable outbound tool-result views; stored history is never modified.

A custom policy is any object with ``encode_tool_result(content, *, tool_name)``
returning a JSON string and a diagnostic ``mode`` attribute. Inject the same
instance into OAIChatModel and CharacterMeter to keep charging and wire bytes
consistent. Only built-in mode names are accepted from CLI/TOML strings.
"""
from dataclasses import dataclass
import json
from typing import Protocol


MODES = ('off', 'compact', 'table')
# Include the former read_file name for projection of immutable old history.
TABLE_TOOLS = frozenset({'file_read', 'read_file', 'search_text'})
MIN_TABLE_SAVING = 0.10


class ToolResultView(Protocol):
    mode: str

    def encode_tool_result(self, content, *, tool_name=None):
        """Encode one tool message content without modifying it."""
        ...


@dataclass(frozen=True)
class BuiltinToolResultView:
    mode: str = 'off'

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError('tool_result_view must be off, compact or table')

    def encode_tool_result(self, content, *, tool_name=None):
        if self.mode == 'off':
            # This is deliberately byte-for-byte compatible with the old hook.
            return json.dumps(content, ensure_ascii=False, allow_nan=False)
        baseline = _compact(content)
        if (self.mode == 'compact' or tool_name not in TABLE_TOOLS
                or not isinstance(content, dict) or content.get('state') != 'succeeded'
                or 'result' not in content):
            return baseline
        try:
            # Lazy import keeps the default-off path free of table machinery.
            from nova.model.table_view import project_result
            projected = project_result(content['result'])
            if projected is content['result']:
                return baseline
            candidate_content = dict(content)
            candidate_content['result'] = projected
            candidate = _compact(candidate_content)
        except Exception:
            # Projection is optional. Baseline JSON errors above still propagate;
            # deep/hostile structures only disable this optimization.
            return baseline
        if len(baseline) - len(candidate) < len(baseline) * MIN_TABLE_SAVING:
            return baseline
        return candidate


def _compact(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':'))


def resolve_tool_result_view(value=None):
    """Resolve a built-in name or validate an injected policy instance."""
    if value is None:
        value = 'off'
    if isinstance(value, str):
        return BuiltinToolResultView(value)
    if not callable(getattr(value, 'encode_tool_result', None)):
        raise TypeError('tool_result_view must be a built-in mode or policy instance')
    return value


def tool_result_view_mode(value):
    """Safe, non-secret diagnostic label for built-ins and custom policies."""
    return getattr(value, 'mode', type(value).__name__)
