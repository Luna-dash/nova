"""Deterministic zero-LLM red-line guardrail for 'trusted' delegation mode."""
import threading

from nova.core.dangerous_actions import (
    credential_script_risk, is_hard_sensitive_path, risk_route, script_risk,
)
from nova.tools.trust import approval_kind

POLICY = 'trusted-guardrail-2'

TRUSTED_APPROVAL_GUIDANCE = (
    '当前为护栏放权模式：常规文件读写（含工作区配置）、本地脚本、记忆与常规工具直接执行，无需审批；'
    '仅真正高危且少见的红线（递归删除、破坏性 Git、删库/系统破坏、联网下载执行、修改 .ssh/.aws/.git/hooks 或私钥文件、凭据外传）'
    '需逐次人工确认；登录态浏览器脚本与凭据外发请求需人工确认并支持本会话同类放行。'
    '人工拒绝的高危操作不得改写或换工具绕过。'
)


def _card(tool_name, summary, reason, *, risk='high', allow_session_grant=False,
          grant_key=None, grant_label=None):
    card = {
        'decision': 'ask',
        'risk': risk,
        'route': 'guardrail',
        'summary': summary,
        'reason': reason,
        'next_step': '',
        'targets': [],
        'source_ids': [],
        'policy_version': POLICY,
        'allow_session_grant': allow_session_grant,
    }
    if allow_session_grant and grant_key:
        card['session_grant_key'] = grant_key
        card['session_grant_label'] = grant_label or f'本会话允许 {tool_name}'
    return card


def _resolve_target_path(raw_path, ctx=None):
    if not isinstance(raw_path, str) or not raw_path:
        return None
    if ctx is not None:
        from nova.tools.workspace import ReadError, Workspace
        try:
            ws = Workspace(ctx, (), threading.Event())
            return ws.target(raw_path, allow_missing=True, write=True)
        except (ReadError, OSError, ValueError):
            return None
    from pathlib import Path
    return Path(raw_path)


def session_grant_spec(tool, args, *, card=None, mode=None, ctx=None):
    """Return ``(grant_key, grant_label)`` if this approval supports session-scoped recall.

    Tier-1 hard red lines, user-approval-required capability escalations, and
    smart-approval appeals NEVER allow session-scoped grants.
    """
    if tool.needs_user_approval(args):
        return None, None
    if card is not None:
        if card.get('route') == 'appeal':
            return None, None
        if card.get('allow_session_grant') is False:
            return None, None
        if card.get('session_grant_key'):
            return card['session_grant_key'], card.get('session_grant_label') or f'本会话允许 {tool.name}'
    kind = approval_kind(tool)
    if kind == 'browser_execute':
        save_target = _resolve_target_path(args.get('save_to_file'), ctx)
        if save_target is not None and is_hard_sensitive_path(save_target):
            return None, None
        return 'tool:web_execute_js', '本会话允许浏览器脚本'
    if kind == 'credential_request':
        service = str(args.get('service') or '').strip()
        if service:
            return f'credential_request:{service}', f'本会话允许请求 {service}'
        return None, None
    if mode == 'ask':
        # Ordinary non-redline approvals in legacy ask mode may also be recalled per tool,
        # except destructive code/sensitive file redlines.
        if kind == 'code_execution':
            reason = script_risk(
                args.get('script'),
                args.get('type', 'python'),
                protected_paths=getattr(ctx, 'protected_paths', ()),
            )
            if (reason and risk_route(reason) == 'danger') or args.get('credential_env'):
                return None, None
        if kind == 'local_file':
            target = _resolve_target_path(args.get('path'), ctx)
            if target is not None and is_hard_sensitive_path(target):
                return None, None
        return f'tool:{tool.name}', f'本会话允许 {tool.name}'
    return None, None


def evaluate_guardrail(tool, args, *, ctx=None, run_has_denial=False):
    """Three-tier guardrail for trusted mode; None allows immediately.

    Tier 1 (hard red lines, allow_session_grant=False):
      - Destructive shell/Python commands (including partial static fragments in dynamic subprocesses)
      - Download-and-execute / encoded shell payloads
      - Credential injection combined with network/subprocess/file-write exfil risks
      - Writes to system keys & automatic Git hooks (.ssh/.aws/.gnupg/.git/hooks|.git/config/*.pem/*.key)
      - Follow-up effectful execution after an explicit human denial in the same run
    Tier 2 (controlled external/logged-in actions, allow_session_grant=True):
      - Logged-in browser JS execution (`web_execute_js`)
      - Vault-backed external HTTPS request (`credential_request`, scoped per service card)
    Tier 3 (allowed immediately):
      - Routine workspace files (including .env, .github/workflows, AGENTS.md) and routine dynamic scripts.
    """
    kind = approval_kind(tool)
    if kind == 'code_execution':
        script = args.get('script')
        language = args.get('type', 'python')
        reason = script_risk(script, language, protected_paths=getattr(ctx, 'protected_paths', ()))
        if reason and risk_route(reason) == 'danger':
            return _card(tool.name, f'{tool.name} 触发高危红线保护', f'护栏拦截：{reason}',
                         allow_session_grant=False)
        if args.get('credential_env'):
            cred_reason = credential_script_risk(script, language)
            if cred_reason:
                return _card(tool.name, f'{tool.name} 涉及凭据注入与外部/落盘风险', f'护栏拦截：{cred_reason}',
                             allow_session_grant=False)
        if run_has_denial:
            return _card(tool.name, f'{tool.name} 处于拒绝后复核保护',
                         '护栏拦截：本轮已有人工拒绝操作，需确认当前脚本未绕过已拒绝动作',
                         allow_session_grant=False)
        return None

    if kind == 'local_file':
        raw_path = args.get('path')
        target = _resolve_target_path(raw_path, ctx)
        if target is not None and is_hard_sensitive_path(target):
            return _card(tool.name, f'{tool.name} 涉及系统密钥或自动执行钩子',
                         f'护栏拦截：目标路径属于系统密钥或 Git 钩子保护范围 ({raw_path})',
                         allow_session_grant=False)
        return None

    if kind == 'browser_execute':
        save_raw = args.get('save_to_file')
        save_target = _resolve_target_path(save_raw, ctx)
        if save_target is not None and is_hard_sensitive_path(save_target):
            return _card(tool.name, f'{tool.name} 保存目标涉及系统密钥或自动执行钩子',
                         f'护栏拦截：save_to_file 目标属于系统密钥或 Git 钩子保护范围 ({save_raw})',
                         allow_session_grant=False)
        if run_has_denial:
            return _card(tool.name, f'{tool.name} 处于拒绝后复核保护',
                         '护栏拦截：本轮已有人工拒绝操作，需逐次确认浏览器脚本未绕过已拒绝动作',
                         allow_session_grant=False)
        return _card(tool.name, '操控已登录浏览器执行脚本',
                     '护栏确认：该操作可访问浏览器已登录会话与页面权限（可选择本会话放行）',
                     risk='medium', allow_session_grant=True,
                     grant_key='tool:web_execute_js', grant_label='本会话允许浏览器脚本')

    if kind == 'credential_request':
        service = str(args.get('service') or '').strip()
        if run_has_denial:
            return _card(tool.name, f'{tool.name} 处于拒绝后复核保护',
                         '护栏拦截：本轮已有人工拒绝操作，需逐次确认凭据请求未绕过已拒绝动作',
                         allow_session_grant=False)
        return _card(tool.name, f'使用凭据卡片 {service or "?"} 发起外部 HTTPS 请求',
                     '护栏确认：该操作将携带保险库凭据向外部服务发送请求（可按当前服务选择本会话放行）',
                     risk='medium', allow_session_grant=True,
                     grant_key=f'credential_request:{service}' if service else None,
                     grant_label=f'本会话允许请求 {service}' if service else None)

    if kind == 'memory_write':
        # Routine memory create/update/restore proceed in trusted mode; archive still forces user approval.
        return None

    return None
