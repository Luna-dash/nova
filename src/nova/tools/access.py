"""User-confirmed, session-scoped read grants. Not a filesystem sandbox."""
from pathlib import Path
import stat

from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.workspace import ReadError, checked_access_path, error_payload


def read_access_tool(store, session, *, denied_paths=()):
    denied_paths = tuple(denied_paths)

    def preview(args, context):
        if store.run(context.run_id)['session_id'] != session:
            raise ReadError('access_session_mismatch')
        raw = Path(args['path'])
        if not raw.is_absolute():
            raise ReadError('invalid_path')
        path = checked_access_path(raw)
        info = path.stat()
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ReadError('not_regular_file')
        if path == Path(path.anchor):
            raise ReadError('access_scope_too_broad')
        denied = tuple(Path(p) if Path(p).is_absolute() else context.workspace / p
                       for p in denied_paths)
        # Do not let a grant cover protected/denied descendants either.
        for reason, roots in (('protected_path', context.protected_paths), ('explicit_deny', denied)):
            if any(path.is_relative_to(p.resolve()) or p.resolve().is_relative_to(path)
                   for p in map(Path, roots)):
                raise ReadError('denied_path', reason=reason, path=str(path),
                                hint='This restriction cannot be removed by a read grant.')
        return {'path': str(path), 'mode': 'read', 'scope': 'session (including resume)',
                'recursive': path.is_dir(), 'reason': args['reason'],
                'identity': [info.st_dev, info.st_ino],
                'notice': 'Grants file-tool reads only, not writes or execution cwd. '
                          'Existing protected/deny/link rules still apply.'}

    async def execute(args, context):
        try:
            grant = preview(args, context)
            if context.cancelled.is_set():
                raise ReadError('cancelled')
            store.grant_paths(session, {grant['path']: 'read'})
            return ToolResult({'granted': True, 'path': grant['path'], 'mode': 'read',
                               'scope': grant['scope']}, effect='confirmed')
        except (ReadError, ValueError, OSError) as exc:
            return ToolResult(error_payload(exc), success=False)

    return Tool('request_read_access', execute, requires_approval=True, requires_user_approval=True,
                preview=preview,
                guidance=('需要只读分析时使用request_read_access申请最小必要文件或目录；批准前不得读取。',),
                description='Ask the user to grant this session read-only access to one existing absolute '
                            'file or directory. Choose the smallest needed scope. Always requires human '
                            'approval, including auto/smart modes; never grants write or execution cwd.',
                schema={'type': 'object', 'properties': {
                    'path': {'type': 'string', 'minLength': 1, 'maxLength': 512},
                    'reason': {'type': 'string', 'minLength': 1, 'maxLength': 1000}},
                    'required': ['path', 'reason'], 'additionalProperties': False})
