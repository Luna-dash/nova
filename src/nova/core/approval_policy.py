"""Narrow approval policy; controller retains dispatch and durable results."""
from dataclasses import dataclass

from nova.tools.workspace import ReadError


@dataclass(frozen=True)
class Assessment:
    refusal: dict | None = None
    approved_preview: object = None


def delegation_denial_runs(store, session, run):
    """Return all runs whose human denials govern this run (entire delegation tree)."""
    link = store.session_delegation(session)
    root_run_id = link.get('root_run_id') if link is not None else run
    runs = []
    seen = set()

    def _add(ident):
        if ident and ident not in seen:
            seen.add(ident)
            runs.append(ident)

    _add(root_run_id)
    if link is not None:
        _add(link.get('origin_run_id'))
    if root_run_id:
        delegation_rows = store.db.execute(
            'SELECT id, origin_run_id FROM delegations WHERE root_run_id=?',
            (root_run_id,),
        ).fetchall()
        for row in delegation_rows:
            _add(row['origin_run_id'])
            for attempt in store.delegation_attempts(row['id']):
                _add(attempt['child_run_id'])
    _add(run)
    return tuple(runs)


class ApprovalPolicy:
    def __init__(self, mode):
        self.mode = mode

    def augment_schemas(self, schemas, *, tools=None):
        return schemas

    def enabled(self, tool, args):
        return not (self.mode == 'deny' and
                    (tool.requires_approval or tool.needs_user_approval(args)))

    def prepare(self, args):
        return None

    async def assess(self, c, run, call, tool, args, ctx, *, appeal=None):
        card, frozen = None, None
        needs_user = tool.needs_user_approval(args)
        run_has_denial = any(
            row['payload'].get('allow') is False
            for r_id in delegation_denial_runs(c.store, c.session, run)
            for row in c.store.approval_history(r_id, 'approval_decided')
        )
        if self.mode == 'trusted' and not needs_user:
            from nova.core.guardrail import evaluate_guardrail
            card = evaluate_guardrail(tool, args, ctx=ctx, run_has_denial=run_has_denial)
        needs_human = (needs_user or (tool.requires_approval and self.mode == 'ask')
                       or (card and card['decision'] == 'ask'))
        if needs_human:
            from nova.core.approval import request, snapshot
            from nova.core.guardrail import session_grant_spec

            grant_key, grant_label = (None, None)
            if not run_has_denial:
                grant_key, grant_label = session_grant_spec(tool, args, card=card, mode=self.mode, ctx=ctx)
            session_grants = getattr(c, '_session_approval_grants', None)
            if grant_key and session_grants and grant_key in session_grants:
                try:
                    frozen_now = frozen if frozen is not None else snapshot(tool, args, ctx)
                except (ReadError, ValueError, OSError) as exc:
                    return Assessment({'reason': 'approval_preview_failed', 'detail': str(exc)})
                import json as _json
                c.store.smart_approval_event(run, {
                    'id': call['id'],
                    'decision': 'allow',
                    'risk': (card or {}).get('risk', 'routine'),
                    'route': 'session_grant',
                    'summary': f'{tool.name} 命中本会话已授权类别 ({grant_key})',
                    'reason': '已在本会话内由用户显式允许同类操作',
                    'next_step': '',
                    'targets': [],
                    'source_ids': [],
                    'session_grant_key': grant_key,
                })
                return Assessment(approved_preview=_json.loads(frozen_now)['preview'])
            if card is not None and self.mode == 'trusted':
                c.store.smart_approval_event(run, {**card, 'id': call['id']})

            reason, detail = await request(
                c, run, call, tool, args, card=card, frozen=frozen,
                session_grant_key=grant_key, session_grant_label=grant_label,
            )
            if reason:
                return Assessment({'reason': reason, 'detail': detail})
            return Assessment(approved_preview=detail)
        if card is not None and self.mode == 'trusted':
            c.store.smart_approval_event(run, {**card, 'id': call['id']})
        return Assessment()
