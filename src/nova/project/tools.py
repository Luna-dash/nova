"""Main-agent project ledger tools. State comes from the Store, never model claims.

A task card is task context for a worker, not authorization. Evidence is read from
the real workspace on explicit evidence requests. Completion is independent of
optional version-bound review.
"""
import asyncio
from dataclasses import replace
from functools import wraps
from nova.project.evidence import ProjectEvidence, ledger_token
from pathlib import Path

from nova.core.types import ToolResult
from nova.tools.workspace import ReadError

from nova.tools.registry import Tool


def recoverable_ledger_error(method):
    """DB/read-only operations only: rollback before reporting no side effects."""
    @wraps(method)
    async def execute(self, args, ctx):
        completed = False
        try:
            evidence = None
            if method.__name__ in ('artifact', 'review', 'rework', 'review_prepare', 'refresh'):
                registration = None
                if method.__name__ == 'artifact':
                    item, attempt = self._claimed(args['item'], args['attempt'])
                    project = self.store.project(item['project_id'])
                    root, protected = self.store.artifact_context(
                        attempt['id'], item['version'], project['version'], context=ctx)
                    registration = (root['workspace'], args['path'], tuple(protected))
                evidence = ProjectEvidence.capture(self.store, self._project(), registration=registration)
                await asyncio.to_thread(evidence.collect)
            with self.store.transaction():
                if evidence:
                    evidence.check(self.store, self._project())
                result = method(self, args, ctx, **({'evidence': evidence} if evidence else {}))
                completed = True
            return result
        except (ValueError, ReadError) as exc:
            # Commit/notification failures are not rejected operations.
            if completed:
                raise
            return ToolResult({'error': str(exc), 'code': 'project_request_rejected', 'recoverable': True,
                               'next_step': 'Read project_status for current versions and attempts; '
                                            'correct the request and retry. Do not bypass access checks.'},
                              success=False, effect='none')
    return execute


def project_summary(store, session, *, evidence=None):
    """Ledger context only. Evidence and optional reviews are queried explicitly."""
    p = store.session_project(session)
    if p is None:
        return None
    items = store.work_items(p['id'])
    state_by_id = {i['id']: i['state'] for i in items}
    ready = (
        [i for i in items
         if i['state'] in ('planned', 'ready')
         and all(state_by_id.get(dep) == 'done' for dep in i['dependencies'])]
        if p['control'] == 'active' else []
    )
    attempts = [
        dict(item=a['item_id'], **a,
             execution_settled=store.work_attempt_execution_settled(a))
        for a in store.project_current_work_attempts(p['id'])
    ]
    reviews = store.project_latest_work_reviews(p['id'])
    return {
        'project': {'id': p['id'], 'version': p['version'], 'goal': p['goal'],
                    'criteria': p['criteria'], 'constraints': p['constraints_text'],
                    'control': p['control'], 'workspace': str(Path(p['workspace']).resolve())},
        'items': items, 'ready': ready,
        'active_attempts': attempts, 'reviews': reviews,
        'blocked': [{'id': i['id'], 'reason': i['blocked_reason'], 'next_step': i['next_step']}
                    for i in items if i['state'] == 'blocked'],
        'awaiting_review': [i['id'] for i in items if i['state'] == 'awaiting_review'],
        'completed': [i['id'] for i in items if i['state'] == 'done'],
        'unfinished': [i['id'] for i in items if i['state'] not in ('done', 'cancelled')],
    }


def task_card(store, item, attempt=None):
    card = {'goal': item['goal'], 'criteria': item['criteria'], 'next_step': item['next_step'],
            'project': item['project_id'], 'attempt': attempt,
            'scope': store.project(item['project_id'])['constraints_text']}
    return card


class ProjectTools:
    id = 'projects'

    def __init__(self, store, *, session=None, source='main', reviewer=None):
        self.store = store
        self.session = session
        self.source = source
        self.reviewer = reviewer or 'main'
        self.parent = None

    def bind(self, parent):
        if self.parent is not None:
            raise ValueError('Project tools already bound')
        if self.session is not None and self.session != parent.session:
            raise ValueError('Project tools session differs from controller')
        self.parent = parent
        self.session = parent.session

    def close(self):
        self.parent = None

    def describe(self):
        from nova.core.plugins import Lifecycle, PluginSpec, ToolGroupSpec
        declared = self.tools()
        return PluginSpec(
            self.id,
            tools=declared,
            tool_groups=(
                ToolGroupSpec(
                    'project',
                    '项目多轮账本规划、认领、证据与独立评审',
                    tuple(t.name for t in declared),
                    summary=lambda present: f'{len(present)}个project_*工具',
                ),
            ),
            bind=self.bind,
            lifecycle=Lifecycle(close=self.close),
        )

    def _project(self):
        project = self.store.session_project(self.session)
        if project is None:
            raise ValueError('Session has no project')
        return project['id']

    def _claimed(self, item, attempt):
        value, current = self.store.claimed_work_item(item, self._project())
        if current['id'] != attempt:
            raise ValueError('Attempt is no longer current')
        return value, current

    async def worktree(self, args, ctx):
        if self.parent is None or self.parent.tools.get('code_run') is None:
            raise ValueError('Worktree registration requires parent code_run permission')
        return self.store.register_project_worktree(
            self.session, self._project(), args['item'], args['version'], args['project_version'],
            args['path'], args['baseline'], workspace=ctx.workspace, run_id=ctx.run_id or None)

    async def validation(self, args, ctx):
        from nova.project.git import record_validation
        return record_validation(self.store, self.session, self._project(), args['call_id'])

    async def summary(self, args, ctx):
        project = self.store.session_project(self.session)
        if project is None:
            return None
        return project_summary(self.store, self.session)

    @recoverable_ledger_error
    def review_prepare(self, args, ctx, *, evidence):
        return self.store.prepare_work_review(args['item'], self._project(), evidence=evidence)

    @recoverable_ledger_error
    def plan(self, args, ctx):
        return self.store.add_work_item(
            self._project(), args['project_version'], args['goal'], args['criteria'],
            dependencies=args.get('dependencies'), priority=args.get('priority', 0),
            next_step=args.get('next_step', ''), source=self.source, reason=args['reason'])

    @recoverable_ledger_error
    def adjust(self, args, ctx):
        item = self.store.work_item(args['item'])
        if item['project_id'] != self._project():
            raise ValueError('Work item belongs to another project')
        updates = {key: args[key] for key in ('goal', 'dependencies', 'priority', 'state',
                                              'blocked_reason', 'next_step') if key in args}
        if 'criteria' in args:
            updates['acceptance'] = args['criteria']
        return self.store.revise_work_item(
            item['id'], args['version'], args['project_version'],
            source=self.source, reason=args['reason'], **updates)

    @recoverable_ledger_error
    def claim(self, args, ctx):
        item = self.store.work_item(args['item'])
        if item['project_id'] != self._project():
            raise ValueError('Work item belongs to another project')
        parent = ctx.run_id
        attempt = self.store.claim_work_item(
            item['id'], args['version'], args['project_version'], owner=args['owner'],
            session_id=self.session, run_id=parent, authority=args.get('authority'),
            source=self.source, reason=args['reason'])
        current = self.store.work_item(item['id'])
        return {'attempt': attempt['id'], 'item': item['id'],
                'version': current['version'], 'project_version': current['project_version'],
                'task_card': task_card(self.store, current, attempt['id'])}

    @recoverable_ledger_error
    def artifact(self, args, ctx, *, evidence):
        item, attempt = self._claimed(args['item'], args['attempt'])
        value = self.store.register_work_artifact(
            attempt['id'], item['version'], item['project_version'], args['path'],
            source=self.source, reason=args['reason'], context=ctx, evidence=evidence)
        return value

    @recoverable_ledger_error
    def settle(self, args, ctx):
        item, attempt = self._claimed(args['item'], args['attempt'])
        return self.store.settle_work_attempt(
            attempt['id'], item['version'], item['project_version'],
            outcome=args['outcome'], source=self.source, reason=args['reason'])

    @recoverable_ledger_error
    def review(self, args, ctx, *, evidence):
        item = self.store.work_item(args['item'])
        if item['project_id'] != self._project():
            raise ValueError('Work item belongs to another project')
        if self.store.work_attempt(args['attempt'])['item_id'] != item['id']:
            raise ValueError('Attempt belongs to another work item')
        return self.store.review_work_attempt(
            args['attempt'], args['version'], args['project_version'],
            decision=args['decision'], criteria=args['criteria'],
            reviewer=self.reviewer, reason=args['reason'], evidence=evidence)

    @recoverable_ledger_error
    def rework(self, args, ctx, *, evidence):
        item = self.store.work_item(args['item'])
        if item['project_id'] != self._project():
            raise ValueError('Work item belongs to another project')
        value = self.store.revise_work_item(
            item['id'], args['version'], args['project_version'], state='ready',
            next_step=args['next_step'], source=self.source, reason=args['reason'])
        evidence = replace(evidence, token=ledger_token(self.store, item['project_id']))
        attempt = self.store.claim_work_item(
            item['id'], value['version'], value['project_version'], owner=args['owner'],
            session_id=self.session,
            run_id=getattr(ctx, 'run_id', None) or (self.parent.active if self.parent is not None else None),
            source=self.source, reason=args['reason'], evidence=evidence)
        current = self.store.work_item(item['id'])
        return {'attempt': attempt['id'], 'item': item['id'],
                'version': current['version'], 'project_version': current['project_version'],
                'task_card': task_card(self.store, current, attempt['id'])}

    @recoverable_ledger_error
    def revise(self, args, ctx):
        project = self.store.project(self._project())
        return self.store.revise_project(
            project['id'], args['project_version'], goal=args.get('goal'),
            acceptance=args.get('criteria'), constraints=args.get('constraints'),
            source=self.source, reason=args['reason'])

    def revise_preview(self, args, ctx):
        project = self.store.project(self._project())
        if args['project_version'] != project['version']:
            raise ValueError('Stale project version; refresh the project summary before requesting approval')
        return {'project': project['id'], 'current_version': project['version'],
                'requested_version': args['project_version'], 'current_goal': project['goal'],
                'current_criteria': project['criteria'],
                'current_constraints': project['constraints_text'],
                'proposed_goal': args.get('goal', project['goal']),
                'proposed_criteria': args.get('criteria', project['criteria']),
                'proposed_constraints': args.get('constraints', project['constraints_text']),
                'reason': args['reason'],
                'effect': 'Increment project version; supersede active attempts; reopen work items.'}

    @recoverable_ledger_error
    def refresh(self, args, ctx, *, evidence):
        return {'items': self.store.refresh_project_evidence(
            self._project(), source=self.source, evidence=evidence)}

    def tools(self):
        def schema(properties, required=()):
            return {'type': 'object', 'properties': properties, 'required': list(required),
                    'additionalProperties': False}
        ident = {'type': 'string', 'minLength': 1, 'maxLength': 128}
        integer = {'type': 'integer', 'minimum': 1}
        reason = {'type': 'string', 'minLength': 1, 'maxLength': 2000}
        criteria = {'type': 'array', 'minItems': 1, 'maxItems': 64,
                    'items': {'type': 'string', 'minLength': 1}}
        fields = {'goal': reason, 'criteria': criteria,
                  'dependencies': {'type': 'array', 'items': ident, 'uniqueItems': True,
                                   'description': 'Existing work item IDs returned by project_plan, not goals or names. '
                                                  'Dependencies must be done before this item can be claimed; '
                                                  'leave independent parallel tasks without ledger dependencies.'},
                  'priority': {'type': 'integer'}, 'next_step': reason}
        from nova.tools.trust import bind_approval
        return [
            Tool('project_revise', self.revise, requires_approval=True, requires_user_approval=True,
                 description='Change user-approved project scope only after one-call approval. '
                             'The preview shows current and proposed criteria; version changes supersede active attempts. '
                             'Never infer permission to weaken acceptance from implementation convenience.',
                 schema=schema({'project_version': integer, 'goal': reason,
                                'criteria': criteria, 'constraints': reason, 'reason': reason},
                               ['project_version', 'reason']), preview=self.revise_preview),
            bind_approval(Tool('project_worktree', self.worktree, may_have_effect=True,
                 description='Register an existing clean Git worktree for an active claimed attempt before subagent_run. '
                             'Create it via code_run; path may be outside the main workspace. Requires parent code_run. '
                             'Worker modifications/tests/commits stay there; main integrates via code_run. Not a sandbox.',
                 schema=schema({'item': ident, 'version': integer, 'project_version': integer,
                                'path': reason, 'baseline': reason},
                               ['item', 'version', 'project_version', 'path', 'baseline'])), 'bookkeeping'),
            bind_approval(Tool('project_validation', self.validation, may_have_effect=True,
                 description='Bind a successful main code_run test call to the current clean Git integration commit. '
                             'This receipt proves successful execution and an unchanged repository snapshot, not that the script meaningfully tests the changes; choose an appropriate test and review its script independently. '
                             'Commit integrated changes first, run independent tests, then supply call_id. '
                             'Optional for version-bound Git reviews; not required for task completion.',
                 schema=schema({'call_id': ident}, ['call_id'])), 'bookkeeping'),
            bind_approval(Tool('project_plan', self.plan, may_have_effect=True,
                 description='Plan a durable work item with criteria and dependencies in the current project. '
                             'Independent ready items may be dispatched in parallel under existing permissions.',
                 schema=schema({**fields, 'project_version': integer, 'reason': reason},
                               ['goal', 'criteria', 'project_version', 'reason'])), 'bookkeeping'),
            bind_approval(Tool('project_adjust', self.adjust, may_have_effect=True,
                 description='Revise, complete or cancel a task. Completion does not require a review or Git receipt. '
                             'Record a concrete blocker or next step; project scope remains user controlled.',
                 schema=schema({**fields, 'item': ident, 'version': integer,
                                'project_version': integer, 'reason': reason,
                                'state': {'type': 'string', 'enum': ['planned', 'ready', 'blocked', 'cancelled', 'done']},
                                'blocked_reason': reason},
                               ['item', 'version', 'project_version', 'reason'])), 'bookkeeping'),
            bind_approval(Tool('project_status' , self.summary, may_have_effect=False,
                 description='Current goal, ready and active work, blockers and review results. '
                             'State is read from the ledger; summaries do not copy worker dialogs.',
                 schema=schema({})), 'workspace_read'),
            bind_approval(Tool('project_claim', self.claim, may_have_effect=False,
                 description='Start the current version of a ready task on this session Run and return its work attempt and role-neutral task card.',
                 schema=schema({'item': ident, 'version': integer, 'project_version': integer,
                                'owner': {'type': 'string', 'minLength': 1, 'maxLength': 256},
                                'reason': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
                                'authority': {'type': 'object'}},
                               ['item', 'version', 'project_version', 'owner', 'reason'])), 'bookkeeping'),
            bind_approval(Tool('project_artifact', self.artifact, may_have_effect=True,
                 description='Read a real workspace file and record immutable evidence for the claimed attempt ID. '
                             'Register source edits and test files separately; this call alone does not complete the task.',
                 schema=schema({'item': ident, 'attempt': ident,
                                'path': {'type': 'string', 'minLength': 1, 'maxLength': 1024},
                                'reason': {'type': 'string', 'minLength': 1, 'maxLength': 2000}},
                               ['item', 'attempt', 'path', 'reason'])), 'bookkeeping'),
            bind_approval(Tool('project_settle', self.settle, may_have_effect=True,
                 description='Report the claimed attempt ID as done, awaiting independent review or blocked. completed/partial prose cannot mark the work done.',
                 schema=schema({'item': ident, 'attempt': ident,
                                'outcome': {'type': 'string', 'enum': ['done', 'awaiting_review', 'blocked']},
                                'reason': {'type': 'string', 'minLength': 1, 'maxLength': 4000}},
                               ['item', 'attempt', 'outcome', 'reason'])), 'bookkeeping'),
            bind_approval(Tool('project_review_prepare', self.review_prepare, may_have_effect=False,
                 description='Get current versions, exact criteria and registered artifact IDs for independent review. '
                             'Files still require independent inspection and acceptance rechecks. A current validation receipt proves execution and snapshot identity, not test adequacy; inspect its script in run history.',
                 schema=schema({'item': ident}, ['item'])), 'workspace_read'),
            bind_approval(Tool('project_review', self.review, may_have_effect=True,
                 description='Record an independent review of an awaiting attempt against every current criterion. '
                             'Call project_review_prepare first. Evidence entries must be registered artifact IDs, '
                             'not paths or prose; put analysis in reason. Acceptance re-reads files.',
                 schema=schema({'item': ident, 'attempt': ident, 'version': integer,
                                'project_version': integer,
                                'decision': {'type': 'string', 'enum': ['accept', 'rework', 'blocked']},
                                'criteria': {'type': 'array', 'minItems': 1, 'maxItems': 64,
                                             'items': schema({'criterion': {'type': 'string', 'minLength': 1},
                                                              'passed': {'type': 'boolean'},
                                                              'evidence': {'type': 'array', 'items': ident},
                                                              'reason': {'type': 'string', 'minLength': 1}},
                                                             ['criterion', 'passed', 'evidence', 'reason'])},
                                'reason': {'type': 'string', 'minLength': 1, 'maxLength': 4000}},
                               ['item', 'attempt', 'version', 'project_version', 'decision',
                                'criteria', 'reason'])), 'bookkeeping'),
            bind_approval(Tool('project_rework', self.rework, may_have_effect=True,
                 description='Reopen a task after rework and start a new attempt with directed next_step; old evidence and approval do not carry over.',
                 schema=schema({'item': ident, 'version': integer, 'project_version': integer,
                                'owner': {'type': 'string', 'minLength': 1, 'maxLength': 256},
                                'next_step': {'type': 'string', 'minLength': 1, 'maxLength': 4000},
                                'reason': {'type': 'string', 'minLength': 1, 'maxLength': 4000}},
                               ['item', 'version', 'project_version', 'owner', 'next_step', 'reason'])), 'bookkeeping'),
            bind_approval(Tool('project_refresh', self.refresh, may_have_effect=False,
                 description='Read current work items and re-inspect workspace evidence without rewriting task completion or review history.',
                 schema=schema({})), 'bookkeeping'),
        ]
