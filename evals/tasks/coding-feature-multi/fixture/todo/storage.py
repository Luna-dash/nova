"""JSON file storage for tasks."""
import json
from pathlib import Path

from .model import Task


def load(path):
    path = Path(path)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding='utf-8'))
    return [Task.from_dict(item) for item in data.get('tasks', [])]


def save(path, tasks):
    path = Path(path)
    payload = {'version': 1, 'tasks': [t.to_dict() for t in tasks]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
