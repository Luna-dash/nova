"""Lightweight parallel progress-checklist tool (`update_steps`) for run observability."""
from __future__ import annotations

import json

from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.trust import bind_approval

STEPS_POLICY = 'run.steps'
STEPS_REVISION = '1'
STEP_STATUSES = ('pending', 'in_progress', 'done', 'skipped', 'failed')


def session_run_steps(store, session: str, run_ids=None) -> dict[str, list[dict]]:
    """Read persisted step checklists for runs in this session."""
    if run_ids is not None:
        ids = [rid for rid in run_ids if isinstance(rid, str) and rid]
        if not ids:
            return {}
        rows = store.db.execute(
            'SELECT h.run_id, h.value_json FROM hook_state h '
            'JOIN runs r ON r.id = h.run_id '
            'WHERE r.session_id=? AND h.policy=? AND h.revision=? '
            'AND h.run_id IN (' + ','.join('?' for _ in ids) + ')',
            (session, STEPS_POLICY, STEPS_REVISION, *ids),
        ).fetchall()
    else:
        rows = store.db.execute(
            'SELECT h.run_id, h.value_json FROM hook_state h '
            'JOIN runs r ON r.id = h.run_id '
            'WHERE r.session_id=? AND h.policy=? AND h.revision=?',
            (session, STEPS_POLICY, STEPS_REVISION),
        ).fetchall()
    result: dict[str, list[dict]] = {}
    for row in rows:
        try:
            state = json.loads(row['value_json'])
        except (TypeError, ValueError):
            continue
        steps = state.get('steps') if isinstance(state, dict) else None
        if isinstance(steps, list) and steps:
            result[row['run_id']] = steps
    return result


def steps_tool(store, session: str) -> Tool:
    """Built-in approval-free progress checklist tool (callable in parallel with work tools)."""

    async def execute(args, ctx):
        normalized = [
            {'title': item['title'].strip(), 'status': item['status']}
            for item in args['steps']
            if isinstance(item.get('title'), str) and item['title'].strip()
        ]
        if not normalized:
            return ToolResult({'ok': False, 'error': 'empty_steps'}, success=False, output_chars=0)
        with store.transaction():
            store.set_hook_state(ctx.run_id, STEPS_POLICY, STEPS_REVISION, {'steps': normalized})
            store._event(session, ctx.run_id, 'run_steps_updated', {'count': len(normalized)})
        return ToolResult({'ok': True, 'count': len(normalized)}, output_chars=0)

    tool = Tool(
        'update_steps',
        execute,
        may_have_effect=False,
        concurrent_safe=True,
        requires_approval=False,
        description='Update the live 3-8 step progress checklist for multi-stage tasks (full list replacement; callable in parallel with other tools).',
        schema={
            'type': 'object',
            'properties': {
                'steps': {
                    'type': 'array',
                    'minItems': 1,
                    'maxItems': 12,
                    'items': {
                        'type': 'object',
                        'properties': {
                            'title': {'type': 'string', 'minLength': 1, 'maxLength': 60},
                            'status': {'type': 'string', 'enum': list(STEP_STATUSES)},
                        },
                        'required': ['title', 'status'],
                        'additionalProperties': False,
                    },
                },
            },
            'required': ['steps'],
            'additionalProperties': False,
        },
        guidance=('3步以上多阶段任务可用 update_steps 维护 3–8 项简短阶段清单（可与业务工具并行，阶段切换和完成时更新）。',),
    )
    return bind_approval(tool, 'bookkeeping')
