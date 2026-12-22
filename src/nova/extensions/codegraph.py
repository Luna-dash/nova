"""CodeGraph external extension specification, layout resolver, and SQLite schema smoke verifier."""
from __future__ import annotations

import asyncio
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from typing import Any

from nova.extensions.spec import (
    ExtensionError,
    ExtensionSpec,
    PlatformTarget,
    VerificationResult,
    parse_semver,
)
from nova.tools.codegraph import INDEX, SCHEMA_VERSION, _signature

CODEGRAPH_EXTENSION_ID = 'codegraph'
CODEGRAPH_GITHUB_REPO = 'colbymchenry/codegraph'
CODEGRAPH_HOMEPAGE = 'https://github.com/colbymchenry/codegraph'
CODEGRAPH_MIN_VERSION = (1, 6, 0)
CODEGRAPH_MAX_MAJOR = 1

_SUPPORTED_ASSETS: dict[tuple[str, str], str] = {
    ('win32', 'x64'): 'codegraph-win32-x64.zip',
    ('win32', 'arm64'): 'codegraph-win32-arm64.zip',
    ('darwin', 'x64'): 'codegraph-darwin-x64.tar.gz',
    ('darwin', 'arm64'): 'codegraph-darwin-arm64.tar.gz',
    ('linux', 'x64'): 'codegraph-linux-x64.tar.gz',
    ('linux', 'arm64'): 'codegraph-linux-arm64.tar.gz',
}

_PROBE_SOURCE = (
    'def compute_tax(amount):\n'
    '    return amount * 0.1\n'
    '\n'
    'def checkout(amount):\n'
    '    return amount + compute_tax(amount)\n'
)


def match_codegraph_asset(target: PlatformTarget, _tag: str) -> str | None:
    """Map host platform to the official colbymchenry/codegraph self-contained archive name."""
    return _SUPPORTED_ASSETS.get((target.os_name, target.arch))


def _is_safe_regular_file(path: Path, root: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return False
    try:
        return path.resolve(strict=True).is_relative_to(root.resolve(strict=True))
    except OSError:
        return False


def resolve_codegraph_command(version_dir: Path, target: PlatformTarget) -> tuple[str, ...]:
    """Resolve direct executable invocation inside a managed CodeGraph version directory.

    Never invokes a Windows .cmd shim so subprocess cancellation cannot orphan child processes.
    """
    version_dir = Path(version_dir)
    cli = version_dir / 'lib' / 'dist' / 'bin' / 'codegraph.js'
    if target.os_name == 'win32':
        node = version_dir / 'node.exe'
        if _is_safe_regular_file(node, version_dir) and _is_safe_regular_file(cli, version_dir):
            return (
                str(node),
                '--liftoff-only',
                '--disable-warning=ExperimentalWarning',
                '--max-semi-space-size=16',
                str(cli),
            )
        exe = version_dir / 'codegraph.exe'
        if _is_safe_regular_file(exe, version_dir):
            return (str(exe),)
        raise ExtensionError(
            'extension/layout_invalid',
            '压缩包缺少 CodeGraph Windows 可执行入口（需要 node.exe + lib/dist/bin/codegraph.js 或 codegraph.exe）',
        )

    node = version_dir / 'node'
    if _is_safe_regular_file(node, version_dir) and _is_safe_regular_file(cli, version_dir):
        return (
            str(node),
            '--liftoff-only',
            '--disable-warning=ExperimentalWarning',
            '--max-semi-space-size=16',
            str(cli),
        )
    for candidate in (version_dir / 'bin' / 'codegraph', version_dir / 'codegraph'):
        if _is_safe_regular_file(candidate, version_dir):
            return (str(candidate),)
    raise ExtensionError(
        'extension/layout_invalid',
        '压缩包缺少 CodeGraph 可执行入口（需要 node + lib/dist/bin/codegraph.js 或 bin/codegraph）',
    )


def _codegraph_env() -> dict[str, str]:
    env = dict(os.environ, CODEGRAPH_TELEMETRY='0', CODEGRAPH_DIR='.codegraph', CODEGRAPH_NO_DOWNLOAD='1')
    env.pop('CODEGRAPH_NO_WATCH', None)
    env['CODEGRAPH_FORCE_WATCH'] = '1'
    env.pop('NODE_OPTIONS', None)
    env.pop('NODE_PATH', None)
    return env


async def _run_codegraph(command: tuple[str, ...], cwd: Path, *args: str, timeout: float = 60.0) -> str:
    kwargs: dict[str, Any] = {}
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    try:
        proc = await asyncio.create_subprocess_exec(
            *command,
            *args,
            cwd=cwd,
            env=_codegraph_env(),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **kwargs,
        )
    except OSError as exc:
        raise ExtensionError('extension/verify_exec_failed', f'无法启动 CodeGraph 进行验签：{exc}') from None

    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        raise ExtensionError('extension/verify_timeout', 'CodeGraph 验签超时，已中止并保留旧版', retryable=True) from None
    except BaseException:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        raise

    if proc.returncode != 0:
        detail = (err or out).decode('utf-8', errors='replace').strip()[:240]
        raise ExtensionError(
            'extension/verify_failed',
            f'CodeGraph 冒烟校验失败（退出码 {proc.returncode}）' + (f'：{detail}' if detail else ''),
        )
    return (out or b'').decode('utf-8', errors='replace').strip()


def _inspect_probe_db(probe_root: Path) -> tuple[int, int]:
    db = probe_root / INDEX
    if not db.is_file():
        raise ExtensionError('extension/verify_failed', 'CodeGraph 冒烟建图未生成 .codegraph/codegraph.db')
    try:
        _signature(db)
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
            conn.execute('PRAGMA trusted_schema=OFF')
            row = conn.execute('SELECT MAX(version) FROM schema_versions').fetchone()
            schema_ver = int(row[0]) if row and row[0] is not None else -1
            files_count = int(conn.execute('SELECT COUNT(*) FROM files').fetchone()[0])
    except Exception as exc:
        raise ExtensionError('extension/schema_incompatible', f'无法读取 CodeGraph 冒烟索引：{exc}') from None
    return schema_ver, files_count


async def verify_codegraph_command(command: tuple[str, ...]) -> VerificationResult:
    """Smoke-test a CodeGraph executable in an isolated temp dir and enforce Schema v16 compatibility."""
    with tempfile.TemporaryDirectory(prefix='nova-cg-verify-') as tmp:
        probe_root = Path(tmp)
        raw_version = await _run_codegraph(command, probe_root, '--version', timeout=20.0)
        parsed = parse_semver(raw_version)
        if parsed is None or parsed.major > CODEGRAPH_MAX_MAJOR or parsed.as_tuple() < CODEGRAPH_MIN_VERSION:
            raise ExtensionError(
                'extension/version_incompatible',
                f'CodeGraph 版本不兼容（检测到 {raw_version or "unknown"}，要求 1.6.x 及以上 1.x）',
                details={'raw_version': raw_version},
            )

        (probe_root / 'probe.py').write_text(_PROBE_SOURCE, encoding='utf-8')
        await _run_codegraph(command, probe_root, 'init', '--local-only', timeout=60.0)
        schema_ver, files_count = await asyncio.to_thread(_inspect_probe_db, probe_root)
        if schema_ver != SCHEMA_VERSION:
            raise ExtensionError(
                'extension/schema_incompatible',
                f'CodeGraph 索引协议不兼容（检测到 Schema v{schema_ver}，当前 NOVA 要求 v{SCHEMA_VERSION}），已拒绝切换并保留现有版本。',
                details={'found_schema': schema_ver, 'expected_schema': SCHEMA_VERSION},
            )
        if files_count < 1:
            raise ExtensionError(
                'extension/verify_failed',
                'CodeGraph 冒烟建图结果为空（files=0），已拒绝激活。',
            )
        return VerificationResult(
            version=str(parsed),
            protocol_label=f'Schema v{schema_ver}',
            metadata={'schema_version': schema_ver, 'probe_files': files_count},
        )


async def verify_codegraph_install(version_dir: Path, target: PlatformTarget) -> VerificationResult:
    command = resolve_codegraph_command(version_dir, target)
    return await verify_codegraph_command(command)


def detect_system_codegraph(target: PlatformTarget) -> dict[str, Any] | None:
    """Detect a fallback CodeGraph installation on system PATH without modifying environment."""
    command: tuple[str, ...] | None = None
    for entry in os.get_exec_path():
        folder = Path(entry)
        if not folder.is_absolute():
            continue
        if target.os_name != 'win32':
            exe = shutil.which('codegraph', path=str(folder))
            if exe:
                command = (exe,)
                break
            continue
        bundles = (
            folder.parent,
            folder / 'node_modules' / '@colbymchenry' / f'codegraph-win32-{target.arch}',
        )
        for bundle in bundles:
            node = bundle / 'node.exe'
            cli = bundle / 'lib' / 'dist' / 'bin' / 'codegraph.js'
            if node.is_file() and cli.is_file():
                command = (str(node), '--liftoff-only', '--disable-warning=ExperimentalWarning', str(cli))
                break
        if command is not None:
            break
        exe = folder / 'codegraph.exe'
        if exe.is_file():
            command = (str(exe),)
            break

    if command is None:
        return None

    kwargs: dict[str, Any] = {}
    if os.name == 'nt':
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            [*command, '--version'],
            env=_codegraph_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return {'version': None, 'compatible': False, 'path': command[0]}
    raw = (proc.stdout or b'').decode('utf-8', errors='replace').strip()
    parsed = parse_semver(raw)
    compatible = bool(
        proc.returncode == 0
        and parsed is not None
        and parsed.major <= CODEGRAPH_MAX_MAJOR
        and parsed.as_tuple() >= CODEGRAPH_MIN_VERSION
    )
    return {
        'version': str(parsed) if parsed is not None else (raw or None),
        'compatible': compatible,
        'path': command[0],
    }


def codegraph_extension_spec() -> ExtensionSpec:
    """Build the declarative ExtensionSpec registering CodeGraph on the shared extension service."""
    return ExtensionSpec(
        id=CODEGRAPH_EXTENSION_ID,
        name='CodeGraph 代码图引擎',
        description='本地离线静态代码图写入器，供中大型仓库按需初始化只读符号导航（不启动 MCP 后台进程）。',
        homepage_url=CODEGRAPH_HOMEPAGE,
        github_repo=CODEGRAPH_GITHUB_REPO,
        runtime_flag='enable_codegraph_plugin',
        protocol_label=f'Schema v{SCHEMA_VERSION}',
        min_version=CODEGRAPH_MIN_VERSION,
        max_major=CODEGRAPH_MAX_MAJOR,
        asset_matcher=match_codegraph_asset,
        resolve_command=resolve_codegraph_command,
        verify_install=verify_codegraph_install,
        detect_system=detect_system_codegraph,
    )
