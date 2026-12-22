"""Controller plugin: model may propose disabled drafts, never grant unattended execution."""
from nova.automation.repository import Repository
from nova.tools.registry import Tool
from nova.tools.trust import bind_approval


class AutomationTools:
    id = 'automation'

    def __init__(self, store, *, session=None):
        self.repo = Repository(store)
        self.session = session
        self.controller = None

    def bind(self, controller):
        if self.controller is not None:
            raise ValueError('Automation tools already bound')
        if self.session is not None and self.session != controller.session:
            raise ValueError('Automation tools session differs from controller')
        self.controller = controller
        self.session = controller.session

    def _session_id(self):
        if self.session is not None:
            return self.session
        if self.controller is not None:
            return self.controller.session
        raise RuntimeError('Automation tools require a bound session')

    def close(self):
        self.controller = None

    def describe(self):
        from nova.core.plugins import Lifecycle, PluginSpec, ToolGroupSpec
        return PluginSpec(
            self.id,
            tools=self.tools(),
            tool_groups=(
                ToolGroupSpec(
                    'automation',
                    '提议或查看定时与文件监控自动化任务',
                    ('automation_draft', 'automation_tasks'),
                ),
            ),
            bind=None if self.session is not None else self.bind,
            lifecycle=Lifecycle(close=self.close),
        )

    async def draft(self, args, ctx):
        spec = dict(args['spec'])
        spec.update(enabled=False, trusted_script=False)
        spec.pop('notify_webhook', None)
        if spec.get('kind') == 'script':
            raise ValueError('Custom scripts must be configured and explicitly trusted in the desktop')
        task = self.repo.save(self._session_id(), spec)
        return {'task': task, 'notice': 'Disabled draft only. User must review and enable in desktop Scheduled Tasks.'}

    async def list_tasks(self, args, ctx):
        session = self._session_id()
        return {'tasks': [task for task in self.repo.tasks()
                          if session in (task['source'], task['session'])]}

    def tools(self):
        spec_schema = {
            'type': 'object',
            'properties': {
                'name': {'type': 'string', 'minLength': 1, 'maxLength': 120, 'description': 'Short human-readable task title'},
                'prompt': {'type': 'string', 'minLength': 1, 'maxLength': 16000, 'description': 'Task instruction or reminder prompt'},
                'kind': {'enum': ['once', 'interval', 'daily', 'weekly', 'cron', 'file'], 'description': 'Trigger type (custom scripts require desktop UI)'},
                'mode': {'enum': ['remind', 'auto'], 'description': 'remind creates a manual trigger; auto enqueues automatically after user enables'},
                'enabled': {'type': 'boolean', 'description': 'Ignored on draft (always saved disabled until user enables)'},
                'max_steps': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                'time_budget': {'type': 'number', 'minimum': 10, 'maximum': 1800},
                'interval': {'type': 'number', 'minimum': 10, 'maximum': 31536000, 'description': 'Seconds between checks for interval/file triggers'},
                'at': {'type': 'number', 'minimum': 0, 'maximum': 253402300799, 'description': 'Unix timestamp seconds for once triggers'},
                'time': {'type': 'string', 'pattern': '^\\d{1,2}:\\d{2}$', 'description': 'Local HH:MM time for daily/weekly triggers'},
                'timezone': {'type': 'string', 'minLength': 1, 'maxLength': 80, 'description': 'IANA timezone name, e.g. Asia/Shanghai or UTC'},
                'weekday': {'type': 'integer', 'minimum': 0, 'maximum': 6, 'description': '0=Monday through 6=Sunday for single-day weekly triggers'},
                'weekdays': {'type': 'array', 'items': {'type': 'integer', 'minimum': 0, 'maximum': 6}, 'minItems': 1, 'maxItems': 7, 'description': 'Multiple weekdays (0=Monday..6=Sunday) for weekly triggers, e.g. [0,1,2,3,4] for Mon-Fri'},
                'cron': {'type': 'string', 'minLength': 9, 'maxLength': 120, 'description': 'Standard 5-field Vixie cron expression: minute hour day-of-month month day-of-week'},
                'path': {'type': 'string', 'minLength': 1, 'maxLength': 512, 'description': 'Workspace-relative path watched by file triggers'},
                'session_policy': {'enum': ['reuse', 'fresh'], 'description': 'reuse keeps one dedicated session; fresh creates a clean isolated session per run'},
                'keep_sessions': {'type': 'integer', 'minimum': 1, 'maximum': 50, 'description': 'Number of recent isolated sessions to keep when session_policy is fresh'},
                'permission_profile': {'enum': ['inherit', 'readonly', 'trusted'], 'description': 'Execution permission level for unattended runs (readonly denies write/exec tools)'},
                'notify_on': {'enum': ['never', 'failed', 'completed', 'always'], 'description': 'When to emit desktop completion notifications'},
                'notify_desktop': {'type': 'boolean', 'description': 'Whether to emit desktop notification toast when notify_on matches'},
                'suppress_noop': {'type': 'boolean', 'description': 'Suppress notifications when completed reply contains [NOOP] or HEARTBEAT_OK'},
            },
            'required': ['name', 'prompt', 'kind', 'mode'],
            'additionalProperties': False,
        }
        return [
            bind_approval(Tool('automation_draft', self.draft, description='Propose a disabled schedule/reflect draft. User must review and enable it in desktop.',
                 schema={'type': 'object', 'properties': {'spec': spec_schema},
                         'required': ['spec'], 'additionalProperties': False}), 'bookkeeping'),
            bind_approval(Tool('automation_tasks', self.list_tasks, description='List automation definitions belonging to this session.', may_have_effect=False,
                 schema={'type': 'object', 'properties': {}, 'additionalProperties': False}), 'workspace_read'),
        ]
