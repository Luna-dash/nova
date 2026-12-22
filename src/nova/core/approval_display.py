"""Deterministic, zero-LLM human-readable presentation for approval requests.

Translates raw tool snapshots and guardrail/review assessments into plain-language
summaries, impact facts, consequence hints, and clean (non-JSON-escaped) code/diff previews.
"""
from __future__ import annotations

import json
import re

_ROUTE_LABELS = {
    'guardrail': '红线护栏',
    'review': '智能审查',
    'appeal': '人工申诉',
    'review_fallback': '审查回退',
    'local_rule': '本地规则',
    'session_grant': '会话授权',
    'ask': '手动审批',
}

_RISK_LABELS = {
    'high': '高风险',
    'medium': '中风险',
    'low': '低风险',
    'routine': '常规确认',
}

_ACTION_LABELS = {
    'code_run': '执行脚本',
    'bg_start': '后台进程',
    'file_write': '写入文件',
    'file_patch': '修改文件',
    'web_execute_js': '浏览器脚本',
    'credential_request': '外部请求',
    'request_read_access': '只读授权',
    'memory_write': '修改记忆',
    'project_revise': '变更项目范围',
}

_DIFF_MAX_CLI_LINES = 24
_SCRIPT_MAX_CLI_LINES = 20


def _clean_reason(raw: str) -> str:
    text = str(raw or '').strip()
    if text.startswith('护栏拦截：'):
        return text[len('护栏拦截：'):].strip()
    if text.startswith('护栏确认：'):
        return text[len('护栏确认：'):].strip()
    return text


def _infer_script_intent(script: str, assessment_reason: str) -> str:
    """Derive a plain-language one-line title when the model didn't provide args.summary."""
    reason = assessment_reason or ''
    if re.search(r'git\b[^\n]*push[^\n]*(?:--force|-f\b)', script, re.I) or '强制推送' in reason:
        return '强制推送 Git 分支'
    if re.search(r'git\b[^\n]*reset\s+--hard', script, re.I):
        return '强制重置 Git 工作区（reset --hard）'
    if re.search(r'git\b[^\n]*clean\b[^\n]*-[a-zA-Z]*f', script, re.I):
        return '清理未跟踪的 Git 文件'
    if (re.search(r'\b(?:rmtree|remove-item|rmdir|rm)\b', script, re.I)
            or '递归删除' in reason or '批量删除' in reason or '批量清理' in reason):
        return '删除文件或目录'
    if re.search(r'\b(?:unlink|os\.remove)\b', script):
        return '删除文件'
    if re.search(r'\b(?:drop\s+(?:database|table)|truncate\s+table)\b', script, re.I) or '删除数据库' in reason:
        return '删除或清空数据库'
    if re.search(r'\b(?:pip|uv\s+pip|npm|pnpm|yarn)\s+install\b', script, re.I):
        return '安装依赖包'
    if re.search(r'\b(?:curl|wget|Invoke-WebRequest|Invoke-RestMethod|urllib|requests\.)\b', script, re.I):
        return '发起网络请求或下载'
    # Fall back to first meaningful non-comment/non-import line (trimmed).
    for raw_line in script.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(('#', '//', 'import ', 'from ')):
            continue
        compact = re.sub(r'\s+', ' ', line)
        if len(compact) > 48:
            compact = compact[:45] + '...'
        return compact
    return '运行本地脚本'


def _infer_consequence(tool: str, args: dict, preview: dict, assessment: dict) -> str:
    route = str(assessment.get('route') or '')
    reason = str(assessment.get('reason') or '')
    summary = str(assessment.get('summary') or '')
    blob = f'{summary} {reason}'

    if route == 'review_fallback':
        return '智能审查模型暂时不可用，改为由你亲自确认本次操作。'
    if route == 'appeal':
        return '智能审查曾建议修改，Agent 申请按原方案执行，请你最终裁决。'
    if '本轮已有人工拒绝' in blob:
        return '你刚才拒绝过相关操作，系统暂停以确认这一步不是换方式绕过重做。'
    if any(k in blob for k in ('递归删除', '批量删除', '批量清理', '删库', '删除数据库', '格式化', '系统或磁盘')):
        return '可能永久删除文件或数据，无法自动撤销。'
    if any(k in blob for k in ('破坏性Git', '破坏性 Git', 'reset --hard', 'force')):
        return '可能覆盖仓库历史或丢失本地未提交改动。'
    if any(k in blob for k in ('系统密钥', '私钥', 'Git 钩子', 'Git 敏感配置', '.ssh', '.aws')):
        return '涉及本机密钥或 Git 自动执行配置，误改可能影响账号与执行安全。'
    if any(k in blob for k in ('凭据', '外传', '外发')) or tool == 'credential_request' or args.get('credential_env'):
        return '将使用保险库中的敏感凭据，请注意确认目标服务与脚本不会泄露凭据。'
    if any(k in blob for k in ('下载并执行', '下载执行', '编码载荷')):
        return '将执行外部下载或编码后的代码，实际行为难以仅凭外观判断。'

    if tool == 'web_execute_js':
        return '将在你已登录的浏览器标签页中运行脚本，可读取当前页面与登录态信息。'
    if tool == 'request_read_access':
        return '批准后本会话可读取该目录/文件（仅只读，无法写入或删除）。'
    if tool == 'bg_start':
        return '将在本机后台持续运行直到主动停止、超时或关闭会话。'
    if tool in ('file_write', 'file_patch'):
        return '将直接修改目标文件内容，建议确认目标路径与改动符合预期。'
    if tool == 'code_run':
        return '将在本机直接执行脚本，可能修改工作区或本机环境。'
    if tool == 'memory_write':
        return '将修改或归档你的长期记忆条目。'
    if tool == 'project_revise':
        return '将变更当前项目的目标或验收标准。'
    return '该操作会产生外部效果，请确认是否继续。'


def _count_diff_changes(diff_text: str) -> tuple[int, int]:
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith('+++') or line.startswith('---') or line.startswith('@@'):
            continue
        if line.startswith('+'):
            added += 1
        elif line.startswith('-'):
            removed += 1
    return added, removed


def _normalize_risk(raw_risk: str | None, tool: str, assessment: dict) -> tuple[str, str]:
    risk = str(raw_risk or '').lower()
    if risk in ('high', 'critical'):
        return 'high', _RISK_LABELS['high']
    if risk == 'medium':
        return 'medium', _RISK_LABELS['medium']
    if risk in ('low', 'routine'):
        return 'low', _RISK_LABELS['routine']
    if assessment.get('route') == 'guardrail':
        return 'high', _RISK_LABELS['high']
    if tool in ('code_run', 'bg_start', 'web_execute_js', 'credential_request'):
        return 'medium', _RISK_LABELS['medium']
    return 'low', _RISK_LABELS['routine']


def describe_approval(snapshot_data: dict, assessment: dict | None = None) -> dict:
    """Build a plain-language display payload for Desktop and CLI approval views."""
    snap = snapshot_data if isinstance(snapshot_data, dict) else {}
    assess = assessment if isinstance(assessment, dict) else {}
    tool = str(snap.get('tool') or 'unknown')
    args = snap.get('arguments') if isinstance(snap.get('arguments'), dict) else {}
    preview = snap.get('preview') if isinstance(snap.get('preview'), dict) else {}

    action_label = _ACTION_LABELS.get(tool, tool)
    risk_level, risk_label = _normalize_risk(assess.get('risk'), tool, assess)
    route = str(assess.get('route') or 'ask')
    route_label = _ROUTE_LABELS.get(route, route)

    why = _clean_reason(assess.get('reason') or '')
    if not why:
        why = _clean_reason(assess.get('summary') or '') or '当前审批策略要求执行前由你确认。'

    consequence = _infer_consequence(tool, args, preview, assess)
    facts: list[dict[str, str]] = []
    title = ''
    detail_kind = 'json'
    detail_label = f'查看技术详情（{tool}）'
    detail_text = ''

    if tool in ('code_run', 'bg_start'):
        script = str(preview.get('script') or args.get('script') or '')
        lang = str(preview.get('type') or args.get('type') or 'python')
        lang_label = 'Python' if lang == 'python' else 'PowerShell'
        user_summary = str(args.get('summary') or '').strip()
        intent = user_summary or _infer_script_intent(script, why)
        prefix = '启动后台进程' if tool == 'bg_start' else '执行脚本'
        title = f'{prefix}：{intent}'
        cwd = str(preview.get('cwd') or args.get('cwd') or '.')
        facts.append({'label': '执行目录', 'value': cwd})
        if tool == 'bg_start':
            max_rt = preview.get('max_runtime') or args.get('max_runtime') or 600
            facts.append({'label': '运行环境', 'value': f'{lang_label}（后台最长 {int(float(max_rt))} 秒）'})
        else:
            timeout = preview.get('timeout') or args.get('timeout') or 60
            facts.append({'label': '运行环境', 'value': f'{lang_label}（超时 {int(float(timeout))} 秒）'})
        creds = preview.get('credentials')
        if isinstance(creds, dict) and creds.get('bindings'):
            vars_desc = ', '.join(
                f"{b.get('variable')}←{b.get('service')}" for b in creds['bindings'] if isinstance(b, dict)
            )
            if vars_desc:
                facts.append({'label': '注入凭据', 'value': vars_desc})
        elif isinstance(args.get('credential_env'), dict) and args['credential_env']:
            facts.append({'label': '注入凭据', 'value': ', '.join(args['credential_env'].keys())})
        line_count = len(script.splitlines()) if script else 0
        detail_kind = 'script'
        detail_label = f'查看 {lang_label} 脚本源码（{line_count} 行）'
        detail_text = script

    elif tool in ('file_write', 'file_patch'):
        target = str(preview.get('path') or args.get('path') or '')
        if tool == 'file_patch':
            verb = '局部修改文件'
        else:
            mode = str(args.get('mode') or 'create')
            verb = {
                'create': '新建文件',
                'overwrite': '覆盖写入文件',
                'append': '向文件末尾追加',
                'prepend': '向文件开头插入',
            }.get(mode, '写入文件')
        title = f'{verb}：{target}' if target else verb
        if target:
            facts.append({'label': '目标路径', 'value': target})
        diff_text = str(preview.get('diff') or '')
        if diff_text:
            added, removed = _count_diff_changes(diff_text)
            facts.append({'label': '改动规模', 'value': f'+{added} 行 / -{removed} 行'})
            detail_kind = 'diff'
            detail_label = f'查看文件改动 Diff（+{added} / -{removed} 行）'
            detail_text = diff_text
        else:
            size = preview.get('bytes')
            if isinstance(size, int):
                facts.append({'label': '文件大小', 'value': f'{size} 字节'})
            detail_text = json.dumps(preview or args, ensure_ascii=False, indent=2)

    elif tool == 'web_execute_js':
        script = str(args.get('script') or preview.get('script') or '')
        save_to = str(args.get('save_to_file') or '')
        title = f'在浏览器中执行脚本并保存到 {save_to}' if save_to else '在已登录浏览器中执行脚本'
        tab_id = args.get('tab_id') or preview.get('tab_id')
        if tab_id:
            facts.append({'label': '目标标签页', 'value': str(tab_id)})
        if save_to:
            facts.append({'label': '保存结果到', 'value': save_to})
        line_count = len(script.splitlines()) if script else 0
        detail_kind = 'script'
        detail_label = f'查看浏览器 JS 脚本（{line_count} 行）'
        detail_text = script

    elif tool == 'credential_request':
        service = str(args.get('service') or preview.get('service') or '?')
        method = str(args.get('method') or preview.get('method') or 'GET').upper()
        url = str(args.get('url') or preview.get('url') or '')
        title = f'携带凭据请求 {service}（{method}）'
        facts.append({'label': '凭据服务', 'value': service})
        if url:
            facts.append({'label': '请求地址', 'value': f'{method} {url}'})
        detail_kind = 'json'
        detail_label = '查看请求参数详情'
        detail_text = json.dumps(preview or args, ensure_ascii=False, indent=2)

    elif tool == 'request_read_access':
        target = str(args.get('path') or preview.get('path') or '')
        title = f'申请只读访问工作区外路径：{target}' if target else '申请工作区外只读访问'
        if target:
            facts.append({'label': '申请路径', 'value': target})
        facts.append({'label': '权限范围', 'value': '仅只读（不可修改或删除）'})
        detail_kind = 'json'
        detail_label = '查看申请详情'
        detail_text = json.dumps(preview or args, ensure_ascii=False, indent=2)

    elif tool == 'memory_write':
        action = str(args.get('action') or 'update')
        label = {'archive': '归档长期记忆', 'create': '写入长期记忆', 'update': '更新长期记忆'}.get(action, '修改长期记忆')
        item_title = str(args.get('title') or args.get('id') or '')
        title = f'{label}：{item_title}' if item_title else label
        if args.get('id'):
            facts.append({'label': '记忆条目', 'value': str(args['id'])})
        detail_kind = 'json'
        detail_label = '查看记忆变更详情'
        detail_text = json.dumps(preview or args, ensure_ascii=False, indent=2)

    elif tool == 'project_revise':
        reason_arg = str(args.get('reason') or '').strip()
        title = f'修改项目范围：{reason_arg}' if reason_arg else '修改项目目标或验收标准'
        detail_kind = 'json'
        detail_label = '查看项目变更详情'
        detail_text = json.dumps(preview or args, ensure_ascii=False, indent=2)

    else:
        summary = str(assess.get('summary') or '').strip()
        title = summary or f'执行操作：{tool}'
        detail_kind = 'json'
        detail_label = f'查看操作参数（{tool}）'
        detail_text = json.dumps(preview or args, ensure_ascii=False, indent=2)

    return {
        'title': title,
        'action_label': action_label,
        'risk_level': risk_level,
        'risk_label': risk_label,
        'route_label': route_label,
        'why': why,
        'consequence': consequence,
        'facts': facts[:5],
        'detail_kind': detail_kind,
        'detail_label': detail_label,
        'detail_text': detail_text,
        'tool': tool,
    }


def format_approval_cli(payload: dict) -> str:
    """Format a pending approval payload cleanly for terminal/CLI users."""
    snap = payload.get('snapshot') or {}
    assessment = payload.get('assessment') or {}
    display = payload.get('display') or describe_approval(snap, assessment)
    call_id = payload.get('id', '?')

    lines = [
        f"[approval {call_id}] [{display['risk_label']} · {display['route_label']}] {display['title']} ({display['tool']})",
        f"原因：{display['why']}",
        f"说明：{display['consequence']}",
    ]
    for fact in display.get('facts') or ():
        lines.append(f"  - {fact['label']}：{fact['value']}")

    # Preserve full appeal / fallback diagnostic context when present.
    raw_reason = str(assessment.get('reason') or '').strip()
    if (assessment.get('appeal') or assessment.get('route') == 'review_fallback') and raw_reason and raw_reason != display['why']:
        lines.append(raw_reason)

    detail_text = str(display.get('detail_text') or '').strip()
    if detail_text:
        detail_lines = detail_text.splitlines()
        cap = _DIFF_MAX_CLI_LINES if display.get('detail_kind') == 'diff' else _SCRIPT_MAX_CLI_LINES
        shown = detail_lines[:cap]
        lines.append(f"--- {display['detail_label']} ---")
        lines.extend(shown)
        if len(detail_lines) > cap:
            lines.append(f"...（其余 {len(detail_lines) - cap} 行已省略）")

    lines.append(f"Use /approve {call_id} or /deny {call_id}")
    return '\n'.join(lines)
