"""Optional on-demand Skills plugin: zero new tools, catalog-only prompt injection.

Each skill lives in ``<skills_root>/<skill-name>/SKILL.md`` with optional YAML-style
frontmatter (``name``, ``description``). When enabled, NOVA injects only a compact catalog
of available skills and their exact paths into the session prompt; the model loads the full
``SKILL.md`` on demand with the existing ``file_read`` tool.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from nova.core.plugins import PluginSpec, PromptContribution
from nova.directories import temp_root

MAX_SKILLS = 32
MAX_SCAN_BYTES = 16 * 1024
MAX_NAME_CHARS = 64
MAX_DESC_CHARS = 240
_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')


@dataclass(frozen=True)
class SkillEntry:
    name: str
    description: str
    path: Path
    scope: str


def _clean_text(text: str, limit: int) -> str:
    cleaned = ''.join(ch if (ord(ch) >= 32 and not (127 <= ord(ch) <= 159)) else ' ' for ch in text)
    cleaned = ' '.join(cleaned.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + '…'


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def parse_skill_frontmatter(text: str) -> tuple[str | None, str | None]:
    """Parse ``name`` and ``description`` from optional YAML frontmatter without external deps."""
    text = text.lstrip('\ufeff')
    lines = text.splitlines()
    name: str | None = None
    description: str | None = None
    body_start = 0

    if lines and lines[0].strip() == '---':
        end = None
        for idx in range(1, len(lines)):
            if lines[idx].strip() in ('---', '...'):
                end = idx
                break
        if end is not None:
            fm = lines[1:end]
            body_start = end + 1
            i = 0
            while i < len(fm):
                line = fm[i]
                if not line.strip() or line.lstrip().startswith('#') or line[0].isspace():
                    i += 1
                    continue
                if ':' not in line:
                    i += 1
                    continue
                key, raw = line.split(':', 1)
                key = key.strip().lower()
                raw = raw.strip()
                if raw in ('>', '>-', '>+', '|', '|-', '|+'):
                    block = []
                    i += 1
                    while i < len(fm) and (not fm[i].strip() or fm[i][0].isspace()):
                        if fm[i].strip():
                            block.append(fm[i].strip())
                        i += 1
                    value = ' '.join(block)
                else:
                    value = _unquote(raw)
                    i += 1
                if key == 'name' and value:
                    name = value
                elif key == 'description' and value:
                    description = value

    if not description:
        for line in lines[body_start:]:
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            description = stripped
            break

    return (
        _clean_text(name, MAX_NAME_CHARS) if name else None,
        _clean_text(description, MAX_DESC_CHARS) if description else None,
    )


def _is_blocked(path: Path, blocked: tuple[Path, ...]) -> bool:
    for root in blocked:
        try:
            if path == root or path.is_relative_to(root):
                return True
        except ValueError:
            continue
    return False


def discover_skills(
    roots: tuple[tuple[str, Path], ...],
    *,
    denied_paths: tuple[Path, ...] = (),
    protected_paths: tuple[Path, ...] = (),
) -> tuple[SkillEntry, ...]:
    """Discover ``<root>/<skill>/SKILL.md`` entries safely; earlier roots win on name collision."""
    blocked = tuple(Path(p).resolve() for p in (*denied_paths, *protected_paths) if p)
    seen: set[str] = set()
    entries: list[SkillEntry] = []

    for scope, raw_root in roots:
        if len(entries) >= MAX_SKILLS:
            break
        try:
            root = Path(raw_root).resolve(strict=True)
        except OSError:
            continue
        if not root.is_dir() or _is_blocked(root, blocked):
            continue
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            continue
        for child in children:
            if len(entries) >= MAX_SKILLS:
                break
            if child.name.startswith('.'):
                continue
            try:
                resolved_dir = child.resolve(strict=True)
                if not resolved_dir.is_dir() or not resolved_dir.is_relative_to(root):
                    continue
                skill_file = (resolved_dir / 'SKILL.md').resolve(strict=True)
                if not skill_file.is_file() or not skill_file.is_relative_to(resolved_dir):
                    continue
            except OSError:
                continue
            if _is_blocked(skill_file, blocked):
                continue
            try:
                with skill_file.open('rb') as handle:
                    raw = handle.read(MAX_SCAN_BYTES)
                text = raw.decode('utf-8')
            except (OSError, UnicodeDecodeError):
                continue
            parsed_name, description = parse_skill_frontmatter(text)
            skill_name = parsed_name or child.name
            if not _NAME_RE.fullmatch(skill_name):
                skill_name = child.name if _NAME_RE.fullmatch(child.name) else ''
            if not skill_name:
                continue
            key = skill_name.casefold()
            if key in seen:
                continue
            seen.add(key)
            entries.append(SkillEntry(
                name=skill_name,
                description=description or '按需读取该 SKILL.md 获取操作步骤。',
                path=skill_file,
                scope=scope,
            ))
    return tuple(entries)


def default_global_skills_dir(args, store=None) -> Path:
    configured = getattr(args, 'skills_dir', None)
    if configured:
        return Path(configured).expanduser().resolve()
    return (temp_root(args, store) / 'skills').resolve()


def skills_roots(args, workspace, store=None) -> tuple[tuple[str, Path], ...]:
    """Workspace skills take precedence over the user's global skills directory."""
    ws_root = Path(workspace).resolve() / '.nova' / 'skills'
    global_root = default_global_skills_dir(args, store)
    if ws_root == global_root:
        return (('global', global_root),)
    return (('workspace', ws_root), ('global', global_root))


class SkillsPlugin:
    """Explicit opt-in Skills catalog plugin (0 new tools; model loads via file_read)."""

    id = 'skills'

    def __init__(
        self,
        roots: tuple[tuple[str, Path], ...],
        *,
        denied_paths: tuple[Path, ...] = (),
        protected_paths: tuple[Path, ...] = (),
    ):
        self.roots = tuple((scope, Path(path)) for scope, path in roots)
        self.entries = discover_skills(
            self.roots,
            denied_paths=denied_paths,
            protected_paths=protected_paths,
        )
        # Only grant read-only access to existing global roots that actually contain skills.
        active_global = []
        for scope, root in self.roots:
            if scope == 'workspace':
                continue
            try:
                resolved = root.resolve(strict=True)
            except OSError:
                continue
            if resolved.is_dir() and any(e.scope == scope for e in self.entries):
                active_global.append(resolved)
        self.readonly_paths: tuple[Path, ...] = tuple(dict.fromkeys(active_global))
        self._catalog_text = self._render_catalog()

    def _render_catalog(self) -> str:
        if not self.entries:
            return ''
        lines = [
            '可用技能（仅在当前任务匹配时用 file_read 读取对应 SKILL.md，技能只提供流程与约定，不授予额外权限）：',
        ]
        for entry in self.entries:
            lines.append(f'- {entry.name} [{entry.scope}] ({entry.path}): {entry.description}')
        return '\n'.join(lines)

    def prompt_text(self, _view) -> str:
        return self._catalog_text

    def describe(self) -> PluginSpec:
        prompts = (
            (PromptContribution('skills.catalog', self.prompt_text, required_tools={'file_read'}),)
            if self._catalog_text else ()
        )
        return PluginSpec(self.id, prompts=prompts)
