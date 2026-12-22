"""Shared stateless process launch preparation, fail-closed gating, and tree termination.

Foreground execution (`execution.py`) and session-scoped background jobs (`background.py`)
keep separate lifecycle policies while sharing physical OS launch and teardown primitives.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

from nova.core.types import ToolResult
from nova.tools.workspace import ReadError

_SAFE_ENV_KEYS = frozenset({
    'PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'TEMP', 'TMP',
    'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'USERDOMAIN',
    'LOCALAPPDATA', 'APPDATA', 'PROGRAMDATA', 'PROCESSOR_ARCHITECTURE',
    'LANG', 'LC_ALL', 'PATHEXT', 'COMSPEC', 'PSMODULEPATH',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
    'VIRTUAL_ENV', 'CONDA_PREFIX', 'CONDA_DEFAULT_ENV',
    'JAVA_HOME', 'GOPATH', 'GOROOT', 'CARGO_HOME', 'RUSTUP_HOME',
    'NVM_HOME', 'NODE_PATH',
})

_PYTHON_GATE_CODE = (
    'import os,sys,runpy; '
    'sys.exit(1) if sys.stdin.buffer.readline() != b"go\\n" else None; '
    'p=sys.argv.pop(2); cwd=os.getcwd(); '
    '(sys.path.insert(0, cwd) if cwd and cwd not in sys.path else None); '
    '(sys.path.append(p) if p and p not in sys.path else None); '
    'runpy.run_path(sys.argv[1], run_name="__main__")'
)

_POWERSHELL_GATE_SCRIPT = (
    "if ([Console]::In.ReadLine() -ne 'go') { exit 1 }\n"
    '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n'
    '$OutputEncoding = [Console]::OutputEncoding\n'
    "& (Join-Path $PSScriptRoot 'run.ps1')\n"
    '$ok = $?\n'
    'if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }\n'
    'if (-not $ok) { exit 1 }\n'
)


@dataclass(frozen=True)
class PreparedScriptLaunch:
    language: str
    cwd: Path
    cwd_relative: str
    command: list[str]
    env: dict[str, str]
    secret_values: tuple[str, ...]
    temp_dir: tempfile.TemporaryDirectory
    work_dir: Path


def _is_link_or_reparse(path: Path) -> bool:
    """Return True if path is a symlink or Windows reparse point/junction."""
    try:
        if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
            return True
        st = os.lstat(path)
        attrs = getattr(st, 'st_file_attributes', 0)
        return bool(attrs & 0x400)
    except OSError:
        return True


def _discover_project_python(cwd: Path, workspace: Path) -> str | None:
    """Locate a project-local .venv interpreter inside cwd or workspace without following symlinks/junctions."""
    candidates = [cwd]
    if workspace != cwd:
        candidates.append(workspace)
    rel_bins = (('Scripts', 'python.exe'),) if os.name == 'nt' else (('bin', 'python'), ('bin', 'python3'))
    nova_prefix = Path(sys.prefix).resolve()
    for base in candidates:
        try:
            base_resolved = base.resolve()
        except OSError:
            continue
        for venv_name in ('.venv', 'venv'):
            venv_dir = base / venv_name
            try:
                if not venv_dir.is_dir() or _is_link_or_reparse(venv_dir):
                    continue
                venv_resolved = venv_dir.resolve()
                if venv_resolved == nova_prefix or not venv_resolved.is_relative_to(base_resolved):
                    continue
            except OSError:
                continue
            for rel in rel_bins:
                cur = venv_dir
                safe = True
                for seg in rel[:-1]:
                    cur = cur / seg
                    if not cur.is_dir() or _is_link_or_reparse(cur):
                        safe = False
                        break
                if not safe:
                    continue
                exe = cur / rel[-1]
                try:
                    if not exe.is_file():
                        continue
                    if not cur.resolve().is_relative_to(venv_resolved):
                        continue
                    if os.name == 'nt':
                        if _is_link_or_reparse(exe) or not exe.resolve().is_relative_to(venv_resolved):
                            continue
                except OSError:
                    continue
                return str(exe)
    return None


def _executable(language, *, cwd=None, workspace=None, python_env='auto'):
    if language == 'python':
        if python_env in ('auto', 'project') and cwd is not None and workspace is not None:
            proj = _discover_project_python(cwd, workspace)
            if proj:
                return proj
            if python_env == 'project':
                return None
        return sys.executable
    return shutil.which('pwsh') or shutil.which('powershell')


def _resolve_windows_venv_executable(executable: str, env: dict[str, str]) -> str:
    """Bypass Windows venv redirector stubs so spawned Python joins WindowsJob directly."""
    if os.name != 'nt':
        return executable
    exe_path = Path(executable)
    try:
        resolved = exe_path.resolve()
        if resolved == Path(sys.executable).resolve():
            if sys.prefix != sys.base_prefix and getattr(sys, '_base_executable', None):
                env['__PYVENV_LAUNCHER__'] = executable
                return sys._base_executable
            return executable
        cfg = exe_path.parent.parent / 'pyvenv.cfg'
        if not cfg.is_file():
            return executable
        home_dir = None
        base_exe = None
        for line in cfg.read_text(encoding='utf-8', errors='ignore').splitlines():
            if '=' not in line:
                continue
            key, val = line.split('=', 1)
            k = key.strip().lower()
            v = val.strip()
            if k == 'executable' and v:
                base_exe = Path(v)
            elif k == 'home' and v:
                home_dir = Path(v)
        cand = base_exe if (base_exe and base_exe.is_file()) else (home_dir / 'python.exe' if home_dir else None)
        if cand is not None and cand.is_file() and cand.resolve() != resolved:
            env['__PYVENV_LAUNCHER__'] = executable
            return str(cand)
    except OSError:
        return executable
    return executable


def prepare_script_launch(
    args: dict,
    ctx,
    ws,
    *,
    credential_vault=None,
    session=None,
    temp_prefix: str = 'nova-code-',
) -> PreparedScriptLaunch | ToolResult:
    """Resolve cwd, interpreter, sanitized env, credentials, temp script, and fail-closed gate command."""
    cwd = ws.target(args.get('cwd', '.'), write=True)
    if not cwd.is_dir():
        raise ReadError('not_directory')
    language = args.get('type', 'python')
    python_env = args.get('python_env', 'auto')
    executable = _executable(language, cwd=cwd, workspace=ws.root, python_env=python_env)
    if not executable:
        raise ReadError('project_venv_not_found' if language == 'python' else 'powershell_not_found')

    # Do not pass API keys/configuration to child processes via the environment.
    env = {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}
    env.update(PYTHONIOENCODING='utf-8', PYTHONUTF8='1', PYTHONUNBUFFERED='1')
    if language == 'python':
        executable = _resolve_windows_venv_executable(executable, env)

    secret_values = ()
    if args.get('credential_env'):
        from nova.credential_vault import VaultError
        if credential_vault is None:
            return ToolResult(
                {
                    'code': 'credential_unavailable',
                    'message': 'Credential vault is not configured for this execution.',
                },
                success=False,
                effect='none',
            )
        try:
            # Auto/trusted allow has no human preview. Capture current metadata
            # and resolve synchronously, with no await between these checks.
            expected = (
                ctx.approved_preview.get('credentials')
                if ctx.approved_preview is not None else
                credential_vault._execution_bindings(args['credential_env'])
            )
            audit_context = {
                'session_id': session or '',
                'run_id': getattr(ctx, 'run_id', ''),
                'call_id': getattr(ctx, 'call_id', ''),
            }
            resolved_preview, material = credential_vault._execution_bindings(
                args['credential_env'], resolve=True, expected=expected, audit_context=audit_context,
            )
        except VaultError as exc:
            return ToolResult({'code': exc.code, 'message': str(exc)}, success=False, effect='none')
        env.update(material)
        secret_values = tuple(
            material[item['variable']]
            for item in resolved_preview['bindings']
            if item.get('sensitive', True) and item['variable'] in material
        )
        material.clear()

    if ctx.runtime_dir is not None:
        from nova.directories import checked_directory
        checked_directory(ctx.runtime_dir)

    temp_dir = tempfile.TemporaryDirectory(prefix=temp_prefix, dir=ctx.runtime_dir)
    try:
        work_dir = Path(temp_dir.name)
        script = work_dir / ('run.py' if language == 'python' else 'run.ps1')
        script.write_text(args['script'], encoding='utf-8-sig' if language != 'python' else 'utf-8')
        if language == 'python':
            nova_pkg_root = str(Path(__file__).resolve().parents[2])
            command = [
                executable, '-I', '-X', 'utf8', '-u', '-c',
                _PYTHON_GATE_CODE,
                str(script), nova_pkg_root,
            ]
        else:
            wrapper = work_dir / 'gate.ps1'
            wrapper.write_text(_POWERSHELL_GATE_SCRIPT, encoding='utf-8-sig')
            command = [executable, '-NoLogo', '-NoProfile', '-NonInteractive', '-File', str(wrapper)]
        return PreparedScriptLaunch(
            language=language,
            cwd=cwd,
            cwd_relative=ws.relative(cwd),
            command=command,
            env=env,
            secret_values=secret_values,
            temp_dir=temp_dir,
            work_dir=work_dir,
        )
    except BaseException:
        try:
            temp_dir.cleanup()
        except OSError:
            pass
        raise


async def spawn_gated_process(
    launch: PreparedScriptLaunch,
    ws,
    ctx,
    *,
    emit_text: str,
):
    """Spawn a gated subprocess and attach it to WindowsJob before releasing the launch token."""
    job = None
    proc = None
    try:
        if os.name == 'nt':
            from nova.tools.windows_job import WindowsJob
            job = WindowsJob()
        ws.check()
        ctx.emit(emit_text)
        proc = await asyncio.create_subprocess_exec(
            *launch.command,
            cwd=launch.cwd,
            env=launch.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt'
               else {'start_new_session': True}),
        )
        if job is not None:
            job.assign(proc.pid)
        ws.check()
        return proc, job
    except BaseException:
        await cleanup_aborted_process(proc, job)
        raise


async def release_gated_process(proc) -> None:
    """Deliver the explicit 'go\\n' release token and close stdin; caller tracks release_attempted before calling."""
    proc.stdin.write(b'go\n')
    await proc.stdin.drain()
    proc.stdin.close()


async def close_process_transports(proc) -> None:
    """Close subprocess pipe transports on the live event loop to avoid GC/loop-close warnings."""
    if proc is None:
        return
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except Exception:
            pass
    transport = getattr(proc, '_transport', None)
    if transport is not None:
        try:
            transport.close()
        except Exception:
            pass
        await asyncio.sleep(0)


async def cleanup_aborted_process(proc, job=None, *, timeout: float = 2.0) -> bool:
    """Centralized teardown for pre-release or mid-handoff aborted subprocesses."""
    if proc is None:
        if job is not None:
            try:
                job.terminate(1)
            except OSError:
                pass
            job.close()
        return True
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except Exception:
            pass
    confirmed = await terminate_process_tree(proc, job, timeout=timeout, require_terminate=True)
    await close_process_transports(proc)
    return confirmed


async def stop_tree(proc, *, timeout: float = 3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.1, float(timeout))
    if os.name == 'nt':
        if proc.returncode is None:
            killer = None
            try:
                killer = await asyncio.create_subprocess_exec(
                    'taskkill', '/PID', str(proc.pid), '/T', '/F',
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                rem = max(0.1, deadline - loop.time())
                try:
                    await asyncio.wait_for(killer.wait(), timeout=rem)
                except asyncio.TimeoutError:
                    try:
                        killer.kill()
                    except OSError:
                        pass
                    try:
                        await asyncio.wait_for(killer.wait(), timeout=0.5)
                    except asyncio.TimeoutError:
                        pass
            except OSError:
                pass
            finally:
                if killer is not None:
                    await close_process_transports(killer)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    if proc.returncode is None:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
    if proc.returncode is None:
        rem = max(0.1, deadline - loop.time())
        try:
            await asyncio.wait_for(proc.wait(), timeout=rem)
        except asyncio.TimeoutError:
            pass


async def terminate_process_tree(
    proc,
    job=None,
    *,
    timeout: float = 2.0,
    require_terminate: bool = True,
    close_job_on_unconfirmed: bool = True,
) -> bool:
    """Terminate managed process tree and confirm zero remaining managed processes within timeout.

    Separates three distinct facts: termination requested, main process exited, and managed tree
    confirmed empty. Returns True only when both main process exit and an empty managed process set
    are positively verified.

    When `close_job_on_unconfirmed=False` on Windows, a still-usable Job handle is kept open if
    verification fails so a caller with explicit lifecycle ownership (e.g. BackgroundJobManager)
    can re-verify on retry and must guarantee eventual close on shutdown.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.05, float(timeout))
    if os.name == 'nt':
        tree_empty = False
        confirmed = False
        completed_normally = False
        job_usable = bool(job is not None and getattr(job, 'assigned', False) and getattr(job, 'handle', None))
        try:
            if job_usable:
                if not require_terminate:
                    try:
                        if job.active_processes() == 0:
                            tree_empty = True
                    except OSError:
                        pass
                if not tree_empty:
                    terminated = False
                    try:
                        terminated = bool(job.terminate(1))
                    except OSError:
                        terminated = False
                    if terminated:
                        while True:
                            try:
                                active = job.active_processes()
                            except OSError:
                                active = None
                            if active == 0:
                                tree_empty = True
                                break
                            if active is None:
                                break
                            remaining = deadline - loop.time()
                            if remaining <= 0:
                                break
                            await asyncio.sleep(min(0.02, remaining))
            if proc is not None:
                if tree_empty and proc.returncode is None:
                    remaining = max(0.05, deadline - loop.time())
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
                if not tree_empty or proc.returncode is None:
                    remaining = max(0.2, deadline - loop.time())
                    await stop_tree(proc, timeout=remaining)
            confirmed = bool(tree_empty and proc is not None and proc.returncode is not None)
            completed_normally = True
        finally:
            if job is not None and (
                not completed_normally
                or confirmed
                or close_job_on_unconfirmed
                or not job_usable
            ):
                try:
                    closed = job.close()
                    if closed is False:
                        confirmed = False
                except OSError:
                    confirmed = False
        return confirmed

    pg_empty = False
    if proc is not None:
        if require_terminate or proc.returncode is None:
            await stop_tree(proc, timeout=max(0.2, deadline - loop.time()))
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        while True:
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                pg_empty = True
                break
            except (PermissionError, OSError):
                break
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pg_empty = True
                break
            except (PermissionError, OSError):
                pass
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.02, remaining))
    return bool(pg_empty and proc is not None and proc.returncode is not None)


def kill_tree_sync(proc, job=None) -> None:
    """Best-effort synchronous process-tree termination for atexit safety."""
    if job is not None:
        try:
            job.terminate(1)
        except Exception:
            pass
        try:
            job.close()
        except Exception:
            pass
    if proc is not None and proc.returncode is None:
        if os.name == 'nt':
            try:
                subprocess.run(
                    ['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
                )
            except Exception:
                pass
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            proc.kill()
        except OSError:
            pass
