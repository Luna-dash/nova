"""Explicit single-file project conventions, read through the tool path boundary."""
import sys
import threading
from pathlib import Path

from nova.core.types import ToolContext
from nova.tools.workspace import Workspace, ReadError

MAX_RULE_BYTES = 8 * 1024
MAX_RULE_CHARS = 2000
MAX_SECTION_ITEMS = 8
MAX_ITEM_CHARS = 200
RULE_SECTIONS = ('项目概况', '目录入口', '验证方式', '项目约束')

AUTO_RULE_FILES = ('NOVA.md', 'AGENTS.md')
MAX_AUTO_RULE_BYTES = 16 * 1024
MAX_AUTO_RULE_CHARS = 4000


def validate_rules(text):
    """Validate the card's shape and size, not the meaning of natural language."""
    if len(text) > MAX_RULE_CHARS:
        raise ValueError(f'全文 {len(text)} 字符，最多 {MAX_RULE_CHARS}，'
                         f'超出 {len(text) - MAX_RULE_CHARS} 字符')
    section = None
    counts = {}
    for line_no, line in enumerate(text.split('\n'), 1):
        line = line.removesuffix('\r')
        if any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in line):
            raise ValueError(f'第 {line_no} 行：不允许控制字符或制表符')
        if not line.strip():
            continue
        if line.startswith('## '):
            section = line[3:]
            if section not in RULE_SECTIONS:
                raise ValueError(f'第 {line_no} 行：未知栏目 {section!r}；'
                                 f'仅允许 {"、".join(RULE_SECTIONS)}')
            if section in counts:
                raise ValueError(f'第 {line_no} 行：栏目「{section}」重复')
            counts[section] = 0
            continue
        if section is None or not line.startswith('- ') or not line[2:].strip():
            raise ValueError(f'第 {line_no} 行：仅允许固定二级标题及其下的非空单行「- 内容」条目')
        counts[section] += 1
        item = counts[section]
        if item > MAX_SECTION_ITEMS:
            raise ValueError(f'第 {line_no} 行：栏目「{section}」第 {item} 条，'
                             f'最多 {MAX_SECTION_ITEMS} 条，超出 {item - MAX_SECTION_ITEMS} 条')
        size = len(line[2:])
        if size > MAX_ITEM_CHARS:
            raise ValueError(f'第 {line_no} 行：栏目「{section}」第 {item} 条 '
                             f'{size} 字符，最多 {MAX_ITEM_CHARS}，'
                             f'超出 {size - MAX_ITEM_CHARS} 字符')


def load_rules(workspace, binding, denied_paths=()):
    if binding is None:
        return None
    try:
        guard = Workspace(ToolContext(Path(workspace), threading.Event()),
                          denied_paths, threading.Event())
        path = guard.target(binding)
        if path.suffix.casefold() != '.md':
            raise ReadError('expected_markdown')
        try:
            text = guard.text_file(path, max_bytes=MAX_RULE_BYTES)
        except ReadError as exc:
            if str(exc) == 'file_too_large':
                raise ValueError(f'原始文件超过 {MAX_RULE_BYTES} 字节（8 KiB）上限') from exc
            raise
        validate_rules(text)
        return {'path': guard.relative(path), 'sha256': guard.last_sha256,
                'bytes': guard.last_bytes, 'text': text}
    except (OSError, ReadError, ValueError) as exc:
        raise ValueError(f'Project rules unavailable ({binding}): {exc}') from exc


def normalize_binding(workspace, binding, denied_paths=()):
    """Validate the binding boundary independently of file content/existence."""
    if binding is None:
        return None
    try:
        guard = Workspace(ToolContext(Path(workspace), threading.Event()),
                          denied_paths, threading.Event())
        path = guard.target(binding, allow_missing=True)
        if path.suffix.casefold() != '.md':
            raise ReadError('expected_markdown')
        return guard.relative(path)
    except (OSError, ReadError, ValueError) as exc:
        raise ValueError(f'Invalid project rules binding ({binding}): {exc}') from exc


def load_optional_rules(workspace, binding, denied_paths=()):
    """Skip unusable optional context without stopping the user's task."""
    try:
        return load_rules(workspace, binding, denied_paths)
    except ValueError as exc:
        print(f'项目约定已跳过，本轮继续且不使用旧版约定；修复后下一轮重新加载。原因：{exc}',
              file=sys.stderr, flush=True)
        return None


def _has_disallowed_control_chars(text: str) -> bool:
    return any((ord(ch) < 32 and ch not in ('\n', '\r', '\t')) or 127 <= ord(ch) <= 159 for ch in text)


def _truncate_auto_rules(text: str, limit: int = MAX_AUTO_RULE_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    notice = f'\n[... 已截断至 {limit} 字符；需要完整内容请用 file_read 读取 ...]'
    budget = max(0, limit - len(notice))
    clipped = text[:budget]
    last_nl = clipped.rfind('\n')
    if last_nl > budget // 2:
        clipped = clipped[:last_nl]
    return clipped.rstrip() + notice, True


def discover_project_rules(workspace, denied_paths=()):
    """Auto-discover workspace-root NOVA.md or AGENTS.md (standard Markdown, bounded and untrusted)."""
    guard = Workspace(ToolContext(Path(workspace), threading.Event()),
                      denied_paths, threading.Event())
    for candidate in AUTO_RULE_FILES:
        raw_candidate = Path(workspace) / candidate
        try:
            raw_candidate.lstat()
        except OSError:
            continue
        try:
            path = guard.target(candidate)
            text = guard.text_file(path, max_bytes=MAX_AUTO_RULE_BYTES)
            if _has_disallowed_control_chars(text):
                raise ValueError('包含不允许的控制字符')
        except (OSError, ReadError, ValueError) as exc:
            print(f'自动识别项目约定 {candidate} 已跳过：{exc}', file=sys.stderr, flush=True)
            continue
        if not text.strip():
            continue
        bounded, truncated = _truncate_auto_rules(text, MAX_AUTO_RULE_CHARS)
        result = {
            'path': guard.relative(path),
            'sha256': guard.last_sha256,
            'bytes': guard.last_bytes,
            'text': bounded,
            'source': 'auto',
        }
        if truncated:
            result['truncated'] = True
        return result
    return None


def load_effective_rules(workspace, binding, denied_paths=(), *, workspace_kind=None, auto_discover=True):
    """Explicit --project-rules binding takes priority; otherwise auto-discover NOVA.md/AGENTS.md in directory workspaces."""
    if binding is not None:
        return load_optional_rules(workspace, binding, denied_paths)
    if auto_discover and workspace_kind == 'directory':
        return discover_project_rules(workspace, denied_paths)
    return None
