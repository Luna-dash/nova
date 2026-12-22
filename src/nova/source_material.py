"""Read-only source projections. Views share identities, never completion cursors.

seq is a session event sequence, not a message count. Synthetic execution-fact
records retain their facts:<run> identity and must not masquerade as messages.
"""
from copy import deepcopy
from dataclasses import dataclass
import json


def source_ref(record):
    keys = record.keys()
    return {key: deepcopy(record[key]) for key in ('id', 'seq', 'run_id') if key in keys}


def message_record(row):
    return {**source_ref(row), 'message': {
        'role': row['role'], 'content': json.loads(row['content_json']),
        'interrupted': bool(row['interrupted'])}}


def body_text(content):
    text = content if isinstance(content, str) else content.get('text', '') if isinstance(content, dict) else ''
    return text if isinstance(text, str) else ''


@dataclass(frozen=True)
class ReviewMaterial:
    text: str
    through_seq: int
    step_count: int
    sources: tuple

    def references(self, offset=0, through=None):
        """References overlapping a character page; offsets are not token counts."""
        through = len(self.text) if through is None else through
        if through <= offset:
            return []
        return [deepcopy(ref) for start, end, ref in self.sources
                if start < through and end > offset]


def review_material(records, after, ignored):
    """Replay maintenance state before `after`, but emit only new task material.

    Text formatting is stable: deferred-window digests depend on it.
    Tool results remain in this view, never in the body-only note view.
    """
    parts, end, steps, refs = [], after, set(), []
    maintenance_tail, offset = False, 0
    for row in records:
        end = max(end, row['seq'])
        calls = row.get('tool_names', ())
        role = row['message']['role']
        if calls and all(name in ignored for name in calls):
            # Checkpoints describe task progress, not a memory-only episode.
            # Hide their protocol rows without hiding the following delivery.
            maintenance_tail = 'task_checkpoint' not in calls
            continue
        if role == 'user' or calls:
            maintenance_tail = False
        elif maintenance_tail and role == 'assistant':
            continue
        if row['seq'] <= after:
            continue
        content = row['message']['content']
        if isinstance(content, dict):
            text = content.get('text') or content.get('content')
            if role == 'tool':
                text = content.get('result', content)
            text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
        else:
            text = content if isinstance(content, str) else ''
        if not text or text == 'null':
            continue
        if row.get('step_id'):
            steps.add(row['step_id'])
        part = role + ': ' + text
        if parts:
            offset += 1
        refs.append((offset, offset + len(part), source_ref(row)))
        offset += len(part)
        parts.append(part)
    return ReviewMaterial('\n'.join(parts), end, len(steps), tuple(refs))
