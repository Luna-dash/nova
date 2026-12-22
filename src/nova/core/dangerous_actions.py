"""Best-effort local destructive-action detection, not a sandbox or code verifier.

Inspired by Kiki's dangerous-command policy; extended for NOVA's Python/PowerShell
runner. Never execute code to classify it. Indirect/imported code can evade this
policy. Uncertain execution is a review hint, not proof of a dangerous action.
"""
import ast
import os
from pathlib import Path
import re
import shlex


_SQL = re.compile(r'\b(?:drop\s+(?:database|schema|table)|truncate\s+(?:table\s+)?\w+|delete\s+from\b)', re.I)
_BRIDGE_LOOPBACK_RE = re.compile(r'(?:127\.0\.0\.1|localhost|\[::1\]):(?:18765|18766)\b', re.I)


def _active_bridge_ports() -> frozenset[int]:
    ports = {18765, 18766}
    raw = os.environ.get('NOVA_WEB_BRIDGE_PORT', '').strip()
    if raw:
        try:
            p = int(raw)
            if 1024 <= p <= 65534:
                ports.add(p)
                ports.add(p + 1)
        except ValueError:
            pass
    return frozenset(ports)


def _matches_bridge_loopback(source: str) -> bool:
    if _BRIDGE_LOOPBACK_RE.search(source):
        return True
    extra = _active_bridge_ports() - {18765, 18766}
    if not extra:
        return False
    alt = '|'.join(str(p) for p in sorted(extra))
    return bool(re.search(rf'(?:127\.0\.0\.1|localhost|\[::1\]):(?:{alt})\b', source, re.I))
_SHELL_HARD_SENSITIVE_RE = re.compile(
    r'(?:^|[\s"\'=:,;(])(?:'
    r'(?:~|[A-Za-z]:)?[\\/][^"\'\s;|&]*[\\/]\.(?:ssh|aws|gnupg)(?:[\\/]|$|\b)'
    r'|\.(?:ssh|aws|gnupg)[\\/]'
    r'|\.git[\\/](?:hooks|config(?:\.worktree)?)\b'
    r'|id_(?:rsa|ed25519)\b'
    r')',
    re.I,
)


def _literal_sensitive_path_reason(raw, protected_paths=()):
    """Zero-false-positive check for hardcoded sensitive/protected path literals in scripts."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or '\n' in text or len(text) > 1024:
        return None
    normalized = text.replace('\\', '/')
    path_obj = Path(normalized)
    parts = [p.lower() for p in path_obj.parts]
    # Hard sensitive paths (excluding bare '.git' so routine repo checks do not false-positive).
    if any(p in {'.ssh', '.aws', '.gnupg'} for p in parts):
        return f'脚本访问系统密钥目录 ({text})'
    name = path_obj.name.lower()
    if name in {'id_rsa', 'id_ed25519'} or name.endswith(('.pem', '.key', '.p12', '.pfx')):
        return f'脚本访问私钥/证书文件 ({text})'
    for idx, part in enumerate(parts[:-1]):
        if part == '.git':
            rest = parts[idx + 1:]
            if rest[0] in {'hooks', 'config', 'config.worktree'}:
                return f'脚本访问 Git 敏感配置或钩子 ({text})'
            if len(rest) >= 3 and rest[0] == 'worktrees' and rest[-1] in {'config', 'gitdir', 'commondir'}:
                return f'脚本访问 Git 敏感配置或钩子 ({text})'
    if protected_paths:
        expanded = os.path.expanduser(text) if text.startswith('~') else text
        candidate = Path(expanded)
        if candidate.is_absolute():
            try:
                resolved = candidate.resolve()
            except OSError:
                resolved = candidate
            for base in protected_paths:
                try:
                    p_base = Path(base).resolve()
                    if resolved == p_base or resolved.is_relative_to(p_base):
                        return f'脚本访问宿主受保护目录 ({text})'
                except OSError:
                    continue
    return None


def command_risk(source, depth=0, *, protected_paths=()):
    """Inspect command text, including literal nested shell/Python payloads."""
    if not isinstance(source, str) or depth > 4 or len(source) > 100_000:
        return '执行载荷无法完整分析'
    # Keep literal arguments out of the command rules. Restore them only at
    # execution boundaries (interpreters, SQL clients, PS call operator).
    literals, expansions = {}, []

    def hide(match):
        token = match.group()
        if token.startswith('#'):
            return ''
        key = f'__nova_literal_{len(literals)}__'
        literals[key] = token[1:-1].replace(token[0] * 2, token[0])
        if token[0] == '"':
            expansions.extend(re.findall(r'(?<![`\\])\$\((.*?)\)', literals[key], re.S))
        return key

    text = re.sub(r'''(?m)\#.*$|\x27(?:\x27\x27|[^\x27])*\x27|"(?:`.|\\.|""|[^"\\])*"''', hide, source)
    def restore(value):
        return re.sub(r'__nova_literal_\d+__', lambda m: literals.get(m[0], m[0]), value)

    text = re.sub(r'([&.]\s*)(__nova_literal_\d+__)',
                  lambda m: m[1] + restore(m[2]), text)
    # Quoting an option does not make it inert (e.g. rm '-rf' work).
    text = re.sub(r'__nova_literal_\d+__',
                  lambda m: literals[m[0]] if re.fullmatch(r'[-/][\w-]+', literals[m[0]]) else m[0], text)
    text = re.sub(r'(^|[;|&\n]\s*)(__nova_literal_\d+__)',
                  lambda m: m[1] + restore(m[2]), text)
    uncertain = None
    for payload in expansions:
        reason = command_risk(payload, depth + 1, protected_paths=protected_paths)
        if reason and risk_route(reason) == 'danger':
            return reason
        uncertain = reason or uncertain
    rules = (
        (r'\brm(?:\.exe)?\s+[^\n;&|]*(?:--recursive\b|-[a-zA-Z]*[rR][a-zA-Z]*\b)', '递归删除文件'),
        (r'\b(?:rmdir|rd)(?:\.exe)?\s+[^\n;&|]*/s\b', '递归删除目录'),
        (r'\b(?:remove-item|ri|del|erase)\s+[^\n;|]*-(?:recurse|r)\b', '递归删除文件'),
        (r'\b(?:del|erase)(?:\.exe)?\s+[^\n;&|]*/[sq]\b', '批量删除文件'),
        (r'\b(?:find\b[^\n;|]*-delete|git\s+(?:[^\n;|]*\s)?clean\s+[^\n;|]*-[a-zA-Z]*f)', '批量清理文件'),
        (r'\b(?:dropdb|dropuser|redis-cli\b[^\n;|]*\sflush(?:all|db))\b', '删除数据库或清空数据'),
        (r'\b(?:shutdown|halt|poweroff|reboot|bcdedit|diskpart|wipefs|mkfs(?:\.\w+)?|restart-computer|stop-computer)\b', '系统或磁盘破坏性操作'),
        (r'\bformat(?:\.com|\.exe)?\s+[a-z]:', '格式化磁盘'),
        (r'\bdd\b[^\n;|]*\bof=/dev/(?!null\b|zero\b|stdout\b|stderr\b)', '写入磁盘设备'),
        (r'\bsystemctl\b[^\n;|]*\b(?:poweroff|reboot|halt|kexec)\b', '关闭或重启系统'),
        (r'\bgit\b[^\n;|]*\b(?:reset\s+--hard|push\b[^\n;|]*(?:--force\b|-[a-zA-Z]*f\b))', '破坏性Git操作'),
        (r'\b(?:chmod\s+(?:-[a-zA-Z]+\s+)*777|icacls\b[^\n;|]*/grant\b)', '扩大文件权限'),
        (r'\b(?:docker|podman)\b[^\n;|]*\b(?:system|volume)\s+prune\b', '批量删除容器数据'),
    )
    for pattern, reason in rules:
        if re.search(pattern, text, re.I):
            return reason
    if _SQL.search(text):
        return '删除数据库对象或数据'
    if re.search(r'\b(?:invoke-expression|iex)\b|-(?:encodedcommand|enc)\b|\b(?:curl|wget)\b[^\n]*\|\s*(?:sh|bash|pwsh|powershell)\b', text, re.I):
        return '从网络下载执行或混淆编码执行代码'
    if _SHELL_HARD_SENSITIVE_RE.search(source):
        return '命令访问系统密钥或 Git 敏感配置/钩子'
    if _matches_bridge_loopback(source):
        return '命令访问 NOVA 本地浏览器桥接控制端口'
    if protected_paths:
        src_norm = source.replace('\\', '/').lower()
        for base in protected_paths:
            try:
                p_norm = str(Path(base).resolve()).replace('\\', '/').rstrip('/').lower()
            except OSError:
                continue
            if p_norm and len(p_norm) >= 4 and p_norm in src_norm:
                return '命令访问宿主受保护目录'
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=';&|()')
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return '命令引号不完整，无法分析'
    for i, word in enumerate(words):
        executable = restore(word).replace('\\', '/').rsplit('/', 1)[-1].lower().removesuffix('.exe')
        tail = words[i + 1:]
        if executable in {'sqlite3', 'psql', 'mysql', 'sqlcmd'}:
            for arg in tail:
                if arg in {';', '&', '&&', '|', '||'}:
                    break
                if _SQL.search(restore(arg)):
                    return '删除数据库对象或数据'
        if not (re.fullmatch(r'python[\d.]*', executable)
                or executable in {'sh', 'bash', 'zsh', 'pwsh', 'powershell', 'cmd'}):
            continue
        for j, arg in enumerate(tail[:-1]):
            if arg in {';', '&', '&&', '|', '||'}:
                break
            if restore(arg).lower() not in {'-c', '-command', '/c'}:
                continue
            payload = restore(tail[j + 1])
            if re.fullmatch(r'python[\d.]*', executable):
                reason = python_risk(payload, depth + 1, protected_paths=protected_paths)
            else:
                reason = command_risk(payload, depth + 1, protected_paths=protected_paths)
            if reason and risk_route(reason) == 'danger':
                return reason
            uncertain = reason or uncertain
            break
    return uncertain


def python_risk(source, depth=0, *, protected_paths=()):
    if depth > 4 or not isinstance(source, str) or len(source) > 100_000:
        return '执行载荷无法完整分析'
    if _matches_bridge_loopback(source):
        return '脚本访问 NOVA 本地浏览器桥接控制端口'
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return 'Python代码无法解析'
    has_loopback_literal = False
    has_bridge_port = False
    bridge_ports = _active_bridge_ports()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str) and node.value.strip().lower() in ('127.0.0.1', 'localhost', '::1'):
                has_loopback_literal = True
            elif isinstance(node.value, int) and not isinstance(node.value, bool) and node.value in bridge_ports:
                has_bridge_port = True
    if has_loopback_literal and has_bridge_port:
        return '脚本访问 NOVA 本地浏览器桥接控制端口'
    aliases, values = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                aliases[alias.asname or alias.name] = f'{node.module}.{alias.name}'
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = node.value

    def name(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return name(node.value) + '.' + node.attr
        return ''

    def literal(node, seen=()):
        if isinstance(node, ast.Name) and node.id in values and node.id not in seen:
            return literal(values[node.id], (*seen, node.id))
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            return None

    uncertain = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = name(node.func)
        short = func.rsplit('.', 1)[-1]
        if short in {'rmtree', 'removedirs', 'RemoveAll', 'drop_database', 'drop_collection', 'drop_all', 'flushall', 'flushdb'}:
            return '递归删除或删除数据库数据'
        if short in {'unlink', 'remove', 'rmdir'}:
            # Single-file cleanup is routine; loops and database files are not.
            if any(isinstance(parent, (ast.For, ast.AsyncFor, ast.While, ast.ListComp,
                                       ast.SetComp, ast.DictComp, ast.GeneratorExp))
                   and node in ast.walk(parent) for parent in ast.walk(tree)):
                return '循环批量删除文件'
            targets = [literal(x) for x in node.args]
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call):
                targets += [literal(x) for x in node.func.value.args]
            if any(isinstance(x, str) and x.lower().endswith(('.db', '.sqlite', '.sqlite3', '.mdb')) for x in targets):
                return '删除数据库文件'
        if short in {'execute', 'executescript', 'executemany', 'query', 'sql'}:
            for arg in node.args:
                value = literal(arg)
                if isinstance(value, str) and _SQL.search(value):
                    return '删除数据库对象或数据'
                if value is None and isinstance(arg, (ast.JoinedStr, ast.BinOp)):
                    uncertain = '动态SQL无法完整分析'
        if func in {'eval', 'exec', 'builtins.eval', 'builtins.exec'}:
            value = literal(node.args[0]) if node.args else None
            risk = python_risk(value, depth + 1, protected_paths=protected_paths) if isinstance(value, str) else '动态执行代码无法完整分析'
            if risk:
                if risk_route(risk) == 'danger':
                    return risk
                uncertain = risk
        if (func in {'open', 'builtins.open', 'io.open', 'pathlib.Path', 'Path',
                     'pathlib.PurePath', 'PurePath', 'sqlite3.connect',
                     'os.open', 'os.replace', 'os.rename', 'os.link', 'os.symlink',
                     'os.chmod', 'os.chown', 'os.remove', 'os.unlink', 'os.rmdir',
                     'shutil.copy', 'shutil.copy2', 'shutil.copyfile', 'shutil.copytree', 'shutil.move'}
                or short in {'open', 'Path', 'connect', 'replace', 'copyfile', 'copytree', 'move'}):
            path_vals = [literal(a) for a in node.args[:2]]
            path_vals.extend(literal(kw.value) for kw in node.keywords if kw.arg in {'file', 'path', 'src', 'dst', 'database'})
            for pv in path_vals:
                path_reason = _literal_sensitive_path_reason(pv, protected_paths=protected_paths)
                if path_reason:
                    return path_reason
            # Also handle Path('a') / '.ssh' / 'id_rsa' chained via BinOp(Div) or Path('a', '.ssh', 'id_rsa').
            str_parts = [literal(a) for a in node.args if isinstance(literal(a), str)]
            if len(str_parts) >= 2:
                joined = '/'.join(str_parts)
                path_reason = _literal_sensitive_path_reason(joined, protected_paths=protected_paths)
                if path_reason:
                    return path_reason

        def partial_str(node, seen=()):
            if isinstance(node, ast.Name) and node.id in values and node.id not in seen:
                return partial_str(values[node.id], (*seen, node.id))
            val = literal(node, seen)
            if isinstance(val, (str, int, float)):
                return str(val)
            if isinstance(node, ast.JoinedStr):
                pieces = []
                for part in node.values:
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        pieces.append(part.value)
                    else:
                        pieces.append('__NOVA_VAR__')
                return ''.join(pieces)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left = partial_str(node.left, seen)
                right = partial_str(node.right, seen)
                return (left or '__NOVA_VAR__') + (right or '__NOVA_VAR__')
            return None

        if func in {'subprocess.run', 'subprocess.Popen', 'subprocess.call',
                    'subprocess.check_call', 'subprocess.check_output', 'subprocess.getoutput',
                    'subprocess.getstatusoutput', 'os.system', 'os.popen',
                    'asyncio.create_subprocess_exec', 'asyncio.create_subprocess_shell'} or func.startswith(('os.exec', 'os.spawn')):
            args = list(node.args)
            if not args:
                args = [kw.value for kw in node.keywords if kw.arg in {'args', 'cmd', 'program'}]
            if not args:
                uncertain = '子进程载荷无法完整分析'
                continue
            parts = [literal(arg) for arg in args]
            if any(x is None for x in parts):
                # Inspect static fragments with placeholders so e.g. ['rm', '-rf', var]
                # or f'git push --force {branch}' still catches deterministic danger without
                # false-positiving on routine dynamic commands like ['pytest', var].
                candidate_cmd = None
                argv = args[0]
                if len(args) == 1 and isinstance(argv, (ast.List, ast.Tuple)):
                    tokens = [partial_str(item) or '__NOVA_VAR__' for item in argv.elts]
                    candidate_cmd = shlex.join(tokens) if tokens else None
                elif len(args) == 1:
                    candidate_cmd = partial_str(argv)
                elif len(args) > 1:
                    tokens = [partial_str(item) or '__NOVA_VAR__' for item in args]
                    candidate_cmd = shlex.join(tokens)
                if candidate_cmd:
                    partial_risk = command_risk(candidate_cmd, depth + 1, protected_paths=protected_paths)
                    if partial_risk and risk_route(partial_risk) == 'danger':
                        return partial_risk
                if len(args) == 1 and isinstance(argv, (ast.List, ast.Tuple)):
                    prefix = [literal(item) for item in argv.elts]
                    shell = any(k.arg == 'shell' and literal(k.value) is not False for k in node.keywords)
                    if routine_argv(prefix) and not shell:
                        continue
                uncertain = '动态子进程载荷无法完整分析'
                continue
            if len(parts) == 1 and isinstance(parts[0], (list, tuple)):
                parts = list(parts[0])
            if any(not isinstance(x, (str, int, float)) for x in parts):
                uncertain = '子进程载荷无法完整分析'
                continue
            # Preserve argument boundaries when interpreting nested interpreter code.
            command = parts[0] if len(parts) == 1 else shlex.join([str(x) for x in parts])
            risk = command_risk(command, depth + 1, protected_paths=protected_paths)
            if risk:
                if risk_route(risk) == 'danger':
                    return risk
                uncertain = risk
    return uncertain


def routine_argv(parts):
    """Recognize ordinary argv with dynamic paths, never evaluate their values."""
    if not parts or not isinstance(parts[0], str):
        return False
    command = parts[0].replace('\\', '/').rsplit('/', 1)[-1].lower().removesuffix('.exe')
    rest = parts[1:]
    # Dynamic options must not replace the operation/embedded code position.
    if command in {'node', 'nodejs'}:
        return len(rest) >= 2 and rest[0] in {'--check', '-c'}
    if command in {'python', 'python3', 'py'}:
        return len(rest) >= 2 and rest[:2] in [['-m', 'pytest'], ['-m', 'compileall']]
    if command == 'git':
        return bool(rest) and rest[0] in {'status', 'diff', 'log', 'show', 'ls-files'}
    return command in {'rg', 'grep', 'findstr', 'pytest', 'ruff', 'mypy', 'tsc', 'es',
                       'ls', 'dir', 'cat', 'head', 'tail', 'wc'}


def risk_route(reason):
    """Separate evidence of destruction from inability to resolve code locally."""
    return 'review' if reason and any(hint in reason for hint in ('无法完整分析', '无法分析', '无法解析', '嵌套执行层数过深')) else 'danger'


_CRED_NET_MODULES = frozenset({
    'urllib', 'http', 'requests', 'httpx', 'aiohttp', 'socket', 'ssl',
    'smtplib', 'ftplib', 'paramiko', 'websocket', 'websockets', 'grpc',
    'xmlrpc', 'curl_cffi', 'cloudscraper', 'httplib2', 'pycurl',
    'tencentcloud', 'boto3', 'botocore', 'openai', 'anthropic', 'google',
    'subprocess', 'shutil', 'importlib',
})
_CRED_SHELL_EXFIL_RE = re.compile(
    r'(?i)(?:\b(?:invoke-webrequest|invoke-restmethod|iwr|irm|curl(?:\.exe)?|wget(?:\.exe)?'
    r'|ssh(?:\.exe)?|scp(?:\.exe)?|set-content|add-content|out-file|start-bitstransfer)\b'
    r'|net\.webclient|httpclient|tcpclient|writealltext|writeallbytes|[12]?>>?\s*\S)'
)


def is_hard_sensitive_path(path):
    """Return True only for truly critical system keys and automatic Git hooks.

    Routine workspace configs such as .env, .github/workflows, and AGENTS.md are
    deliberately NOT classified here so trusted mode stays frictionless.
    """
    parts = [p.lower() for p in path.parts]
    if any(p in {'.ssh', '.aws', '.gnupg'} for p in parts):
        return True
    name = path.name.lower()
    if name == '.git':
        return True
    for idx, part in enumerate(parts[:-1]):
        if part == '.git':
            rest = parts[idx + 1:]
            if rest[0] in {'hooks', 'config', 'config.worktree'}:
                return True
            if len(rest) >= 3 and rest[0] == 'worktrees' and rest[-1] in {'config', 'gitdir', 'commondir'}:
                return True
    return name in {'id_rsa', 'id_ed25519'} or name.endswith(('.pem', '.key', '.p12', '.pfx'))


def credential_script_risk(script, language='python'):
    """Flag scripts that combine credential_env injection with network I/O, subprocesses, or file writes."""
    if not isinstance(script, str):
        return '凭据脚本载荷无法分析'
    if language != 'python':
        if _CRED_SHELL_EXFIL_RE.search(script):
            return '凭据注入脚本含网络请求或文件写入，需独立审查目标并防止密值外传或落盘'
        return None
    try:
        tree = ast.parse(script)
    except (SyntaxError, ValueError, RecursionError):
        return 'Python代码无法解析'
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f'{node.module}.{alias.name}'

    def _full_name(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            base = _full_name(node.value)
            return f'{base}.{node.attr}' if base else node.attr
        return ''

    def _mode_writes(node, mode_pos):
        mode_arg = node.args[mode_pos] if len(node.args) > mode_pos else next(
            (kw.value for kw in node.keywords if kw.arg == 'mode'), None)
        if mode_arg is None:
            return False
        try:
            mode = ast.literal_eval(mode_arg)
        except (ValueError, TypeError, SyntaxError):
            return True
        return isinstance(mode, str) and any(ch in mode for ch in ('w', 'a', 'x', '+'))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split('.', 1)[0]
                if root in _CRED_NET_MODULES:
                    return '凭据注入脚本含网络、子进程或动态导入操作，需独立审查防止密值外传或落盘'
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split('.', 1)[0]
            if root in _CRED_NET_MODULES:
                return '凭据注入脚本含网络、子进程或动态导入操作，需独立审查防止密值外传或落盘'
        elif isinstance(node, ast.Call):
            full = _full_name(node.func)
            short = full.rsplit('.', 1)[-1]
            if full in {'__import__', 'builtins.__import__'}:
                return '凭据注入脚本含动态导入，需独立审查防止密值外传'
            if full in {'os.system', 'os.popen', 'os.open'} or full.startswith(('os.exec', 'os.spawn')):
                return '凭据注入脚本含子进程或底层文件操作，需独立审查防止密值外传或落盘'
            if isinstance(node.func, ast.Attribute):
                if node.func.attr in {'write_text', 'write_bytes', 'urlopen'}:
                    return '凭据注入脚本含网络或文件写入，需独立审查防止密值外传或落盘'
                if node.func.attr == 'open' and _mode_writes(node, 0):
                    return '凭据注入脚本含文件写入，需独立审查防止密值落盘'
            if full in {'open', 'builtins.open', 'io.open'} or (isinstance(node.func, ast.Name) and short == 'open'):
                if _mode_writes(node, 1):
                    return '凭据注入脚本含文件写入，需独立审查防止密值落盘'
    return None


def script_risk(script, language='python', *, protected_paths=()):
    return (python_risk(script, protected_paths=protected_paths)
            if language == 'python'
            else command_risk(script, protected_paths=protected_paths))
