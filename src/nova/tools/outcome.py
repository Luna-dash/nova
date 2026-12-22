"""Optional task delivery declaration; never an independent verification claim."""
import asyncio
import threading

from nova.tools.trust import bind_approval
from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.delivery import verify_files


def outcome_tool(*, denied_paths=()):
    async def report(args, ctx):
        stopped = threading.Event()
        try:
            verification = await asyncio.to_thread(
                verify_files, args.get('verify_paths', []), ctx, denied_paths, stopped)
        finally:
            stopped.set()
        return ToolResult({**args, 'file_verification': verification}, output_chars=0)

    text = {'type': 'string', 'minLength': 1, 'maxLength': 2000}
    items = {'type': 'array', 'items': text, 'maxItems': 20}
    artifacts = {'type': 'array', 'maxItems': 20, 'items': {'anyOf': [text, {
        'type': 'object', 'properties': {
            'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
            'title': {'type': 'string', 'minLength': 1, 'maxLength': 200},
            'role': {'enum': ['deliverable', 'evidence']}},
        'required': ['path'], 'additionalProperties': False}]}}
    tool = Tool('report_task', report, may_have_effect=False,
                description='Declare final task outcome, deliverable/evidence artifact paths (for Desktop display), checks performed, and remaining work; optional verify_paths hashes local files.',
                schema={'type': 'object', 'properties': {
                    'status': {'enum': ['completed', 'partial', 'blocked']},
                    'summary': text, 'artifacts': artifacts, 'evidence': items, 'remaining': items,
                    'verify_paths': {'type': 'array', 'maxItems': 20, 'uniqueItems': True,
                        'items': {'type': 'string', 'minLength': 1, 'maxLength': 512}}},
                    'required': ['status', 'summary', 'artifacts', 'evidence', 'remaining'],
                    'additionalProperties': False},
                guidance=('实质多产物交付前用 report_task 登记 deliverable/evidence 文件路径与已做验证，不编造验证证据。',))

    return bind_approval(tool, 'bookkeeping')
