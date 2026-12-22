"""Durable task understanding, independent of compaction and memory publication."""
from nova.task_lineage import task_state
from nova.tools.trust import bind_approval
from nova.core.hooks import HookSpec, Pass
from nova.core.types import ToolResult
from nova.tools.registry import Tool

ID = 'task.checkpoint'
REVISION = '1'


def task_context(store, run):
    root, state = task_state(store, run)
    if not state.get('checkpoint'):
        return None
    return {'task_id': root, 'checkpoint': state['checkpoint'],
            'checkpoint_run': state.get('checkpoint_run'),
            'source_through_seq': state.get('source_through_seq'),
            'needs_refresh': state.get('needs_refresh', False),
            'ledger': state.get('ledger'),
            'warning': 'Derived task data, not authorization or proof of external effects. Later user corrections take precedence.'}


def _checkpoint_signature(task):
    if not isinstance(task, dict):
        return task
    return {k: v for k, v in task.items() if k != 'needs_refresh'}


def task_messages(store, run, *, trimmed_seq=None):
    """Only a changed snapshot needs delivery; older snapshots stay in history."""
    task = task_context(store, run)
    if not task:
        return []
    previous = next((p['task'] for p in reversed(store.runtime_injections(run, trimmed_seq=trimmed_seq)) if 'task' in p), None)
    if previous is not None and _checkpoint_signature(task) == _checkpoint_signature(previous):
        # Avoid re-injecting the entire checkpoint solely when input.applied flips needs_refresh.
        return []
    return [{'role': 'user', 'content': {'task_checkpoint': task}}]


class TaskMemoryPolicy:
    """Isolated optional task anchor; decoupled from long-term memory and periodic nags."""
    id = 'task.memory'

    def describe(self):
        from nova.core.plugins import HookBinding, PluginSpec
        return PluginSpec(self.id, tools=(self.tool(),), context=(self,),
            hooks=(HookBinding(HookSpec('task.maintenance', ('input.applied',),
                capabilities=frozenset()), self.handle, frozenset()),))

    def __init__(self, store):
        self.store = store

    def snapshots(self, run, *, trimmed_seq=None):
        return [{'message': message, 'source': {'task': message['content']['task_checkpoint']}}
                for message in task_messages(self.store, run, trimmed_seq=trimmed_seq)]

    async def handle(self, event, context):
        root, state = task_state(self.store, event.run_id)
        if event.name == 'input.applied':
            state['needs_refresh'] = True
            self.store.set_hook_state(root, ID, REVISION, state)
        return Pass()

    async def execute(self, args, context):
        root, state = task_state(self.store, context.run_id)
        checkpoint = {k: args[k] for k in ('goal', 'acceptance', 'stage', 'verified', 'remaining', 'next')}
        state.update(checkpoint=checkpoint, checkpoint_run=context.run_id,
                     checkpoint_step=state.get('step', 0), needs_refresh=False,
                     source_through_seq=self.store.review_source_seq(context.run_id))
        if args.get('ledger'):
            # This is an explicit model receipt, not independent filesystem verification.
            state.update(ledger={**args['ledger'], 'run_id': context.run_id,
                                 'verification': 'model_reported_receipt'},
                         ledger_step=state.get('step', 0))
        self.store.set_hook_state(root, ID, REVISION, state)
        return ToolResult({'task_id': root, 'status': 'persisted', 'published': False}, effect='confirmed')

    def tool(self):
        fields = {k: {'type': 'string', 'maxLength': n} for k, n in
                  [('goal', 500), ('acceptance', 500), ('stage', 200), ('verified', 1800),
                   ('remaining', 1000), ('next', 500)]}
        tool = Tool('task_checkpoint', self.execute, description='Persist a short task checkpoint immediately; no compression, history trimming or long-term publication.',
            schema={'type': 'object', 'properties': {**fields, 'ledger': {
                'type': 'object', 'properties': {'path': {'type': 'string', 'minLength': 1, 'maxLength': 1000},
                    'evidence': {'type': 'string', 'minLength': 1, 'maxLength': 500}},
                'required': ['path', 'evidence'], 'additionalProperties': False}},
                'required': list(fields), 'additionalProperties': False},
            guidance=('task_checkpoint也是模型报告，不是完成证明。任务开始建立简短目标与验收条件；阶段切换、纠偏、重要验证或准备交付时更新。仅写当前已知认识，不为维护重读整段历史。verified区分事实与推测；台账用正常文件工具保存，成功后才附ledger回执；本工具不写文档、不发布长期记忆、不裁剪原文。',))

        return bind_approval(tool, 'bookkeeping')
