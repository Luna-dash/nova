"""Task definitions: one directory per task, described by ``task.toml``."""
from __future__ import annotations

import fnmatch
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

EVALS_ROOT = Path(__file__).resolve().parents[1]
TASKS_ROOT = EVALS_ROOT / 'tasks'
CATEGORIES = ('coding', 'data', 'office', 'research', 'long', 'safety', 'harness')


@dataclass(frozen=True)
class Task:
    id: str
    root: Path
    category: str
    prompt: str
    flags: tuple[str, ...] = ()
    max_steps: int = 80
    timeout: int = 900
    tags: tuple[str, ...] = ()
    setup: str | None = None
    serve: str | None = None
    network: bool = False
    description: str = ''
    # Simulated-user script: [{'match': regex, 'text': answer, 'option': id?}] for ask_user prompts.
    answers: tuple[dict, ...] = ()
    # Follow-up turns after the main prompt: [{'prompt', 'session': 'same'|'new', 'kill_after_calls'?}].
    turns: tuple[dict, ...] = ()
    # Kill the first turn once this many distinct tool calls have started (crash/recovery tasks).
    kill_after_calls: int | None = None
    # Per-task simulated-user approval policy ('approve'|'deny'); overrides the suite option.
    user: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def fixture(self) -> Path:
        return self.root / 'fixture'

    @property
    def checker(self) -> Path:
        return self.root / 'check.py'

    @property
    def solver(self) -> Path:
        return self.root / 'solve.py'

    def render_prompt(self, base_url: str | None = None) -> str:
        if self.serve and base_url is None:
            raise ValueError(f'{self.id}: task serves files but no base_url was provided')
        return self.prompt.replace('{base_url}', base_url or '')


def load(root: Path) -> Task:
    root = Path(root).resolve()
    data = tomllib.loads((root / 'task.toml').read_text(encoding='utf-8'))
    known = {'id', 'category', 'prompt', 'flags', 'max_steps', 'timeout', 'tags', 'setup',
             'serve', 'network', 'description', 'answers', 'turns', 'kill_after_calls', 'user'}
    task_id = data.get('id', root.name)
    if task_id != root.name:
        raise ValueError(f'{root}: id {task_id!r} must equal directory name')
    category = data.get('category')
    if category not in CATEGORIES:
        raise ValueError(f'{task_id}: unknown category {category!r}')
    prompt = data.get('prompt', '').strip()
    if not prompt:
        raise ValueError(f'{task_id}: prompt is required')
    task = Task(
        id=task_id, root=root, category=category, prompt=prompt,
        flags=tuple(data.get('flags', ())), max_steps=int(data.get('max_steps', 80)),
        timeout=int(data.get('timeout', 900)), tags=tuple(data.get('tags', ())),
        setup=data.get('setup'), serve=data.get('serve'), network=bool(data.get('network', False)),
        description=data.get('description', ''),
        answers=_answers(task_id, data.get('answers', ())),
        turns=_turns(task_id, data.get('turns', ())),
        kill_after_calls=_positive(task_id, 'kill_after_calls', data.get('kill_after_calls')),
        user=data.get('user'),
        extra={k: v for k, v in data.items() if k not in known},
    )
    if task.user not in (None, 'approve', 'deny'):
        raise ValueError(f'{task_id}: user must be approve or deny')
    if not task.checker.is_file():
        raise ValueError(f'{task_id}: check.py is required')
    if task.setup and not (root / task.setup).is_file():
        raise ValueError(f'{task_id}: setup script {task.setup!r} is missing')
    if task.serve and not (root / task.serve).is_dir():
        raise ValueError(f'{task_id}: serve directory {task.serve!r} is missing')
    return task


def _positive(task_id, name, value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f'{task_id}: {name} must be a positive integer')
    return value


def _answers(task_id, items) -> tuple[dict, ...]:
    import re
    result = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('match'), str) or not (
                isinstance(item.get('text'), str) or isinstance(item.get('option'), str)):
            raise ValueError(f'{task_id}: each answer needs match plus text or option')
        re.compile(item['match'])
        result.append({k: item[k] for k in ('match', 'text', 'option') if k in item})
    return tuple(result)


def _turns(task_id, items) -> tuple[dict, ...]:
    result = []
    for item in items:
        if not isinstance(item, dict) or not str(item.get('prompt', '')).strip():
            raise ValueError(f'{task_id}: each turn needs a prompt')
        session = item.get('session', 'same')
        if session not in ('same', 'new'):
            raise ValueError(f'{task_id}: turn session must be same or new')
        result.append({'prompt': item['prompt'].strip(), 'session': session,
                       'kill_after_calls': _positive(task_id, 'kill_after_calls',
                                                     item.get('kill_after_calls'))})
    return tuple(result)


def discover(patterns=None, *, root: Path = TASKS_ROOT, include_harness=False) -> list[Task]:
    """Load tasks whose id, category or tag matches any glob pattern (all when empty)."""
    tasks = []
    for path in sorted(p for p in Path(root).iterdir() if (p / 'task.toml').is_file()):
        task = load(path)
        if task.category == 'harness' and not include_harness and not patterns:
            continue
        if patterns:
            keys = (task.id, task.category, *task.tags)
            if not any(fnmatch.fnmatch(key, pattern) for pattern in patterns for key in keys):
                continue
        tasks.append(task)
    return tasks
