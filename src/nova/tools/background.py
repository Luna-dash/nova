"""Managed background process jobs (dev servers, watchers, long downloads).

Reuses the execution security boundary (sanitized environment, project .venv discovery,
credential redaction, code_execution approval governance, and WindowsJob kill-on-close).
NOT an OS sandbox.
"""
from __future__ import annotations

import asyncio
import atexit
import codecs
from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid
import weakref

from nova.core.plugins import Lifecycle, PluginSpec, PromptContribution, ToolGroupSpec
from nova.core.types import ToolResult
from nova.tools.execution import SecretRedactor
from nova.tools.process_runtime import (
    _executable,
    cleanup_aborted_process,
    close_process_transports,
    kill_tree_sync,
    prepare_script_launch,
    release_gated_process,
    spawn_gated_process,
    stop_tree,
    terminate_process_tree,
)
from nova.tools.registry import Tool
from nova.tools.trust import bind_tools
from nova.tools.workspace import ReadError, Workspace, error_payload

MAX_CONCURRENT_JOBS = 8
MAX_HISTORY_JOBS = 32
DEFAULT_MAX_RUNTIME = 600.0
MAX_RUNTIME_LIMIT = 3600.0
MAX_LOG_BYTES = 2 * 1024 * 1024
DEFAULT_READ_CHARS = 8000
MAX_READ_CHARS = 16000
MAX_WAIT_SECONDS = 30.0
DEFAULT_WAIT_READY = 0.3
MAX_WAIT_READY = 5.0
_UNSET = object()


@dataclass
class _ManagedJob:
    job_id: str
    summary: str
    language: str
    cwd: str
    pid: int
    max_runtime: float
    started_monotonic: float
    started_at: str
    proc: asyncio.subprocess.Process | None
    temp_dir: tempfile.TemporaryDirectory
    stdout_path: Path
    stderr_path: Path
    windows_job: object | None = None
    state: str = 'starting'
    exit_code: int | None = None
    ended_monotonic: float | None = None
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    stdout_log_error: str | None = None
    stderr_log_error: str | None = None
    output_event: asyncio.Event = field(default_factory=asyncio.Event)
    output_seq: int = 0
    output_cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    exit_event: asyncio.Event = field(default_factory=asyncio.Event)
    readers: list[asyncio.Task] = field(default_factory=list)
    watcher: asyncio.Task | None = None
    cleanup_task: asyncio.Task[bool] | None = None
    _stopping: bool = False
    delivered: bool = False
    # Cleanup evidence dimension: 'not_needed' | 'confirmed' | 'unconfirmed'
    cleanup_state: str = 'not_needed'

    @property
    def is_active(self) -> bool:
        return self.state in ('starting', 'running')

    @property
    def is_terminal(self) -> bool:
        return not self.is_active

    @property
    def process_tree_terminated(self) -> bool:
        return self.cleanup_state == 'confirmed'

    @property
    def cleanup_unconfirmed(self) -> bool:
        return self.cleanup_state == 'unconfirmed'

    @property
    def cleanup_recoverable(self) -> bool:
        """Whether a subsequent bg_stop can still verify process-tree emptiness with the OS."""
        if not self.cleanup_unconfirmed:
            return False
        if os.name == 'nt':
            return bool(
                self.windows_job is not None
                and getattr(self.windows_job, 'assigned', False)
                and getattr(self.windows_job, 'handle', None)
            )
        return self.proc is not None

    def record_cleanup(self, confirmed: bool) -> None:
        if confirmed:
            self.cleanup_state = 'confirmed'
        elif self.cleanup_state != 'confirmed':
            self.cleanup_state = 'unconfirmed'

    def release_runtime_handles(self) -> None:
        """Drop finished subprocess transport and task references so OS handles are reclaimed promptly."""
        self.proc = None
        if all(r.done() for r in self.readers):
            self.readers.clear()
        self.watcher = None
        if self.cleanup_task is not None and self.cleanup_task.done():
            self.cleanup_task = None

    def elapsed_seconds(self) -> float:
        end = self.ended_monotonic if self.ended_monotonic is not None else time.monotonic()
        return round(max(0.0, end - self.started_monotonic), 2)

    def info(self) -> dict:
        data = {
            'job_id': self.job_id,
            'pid': self.pid,
            'state': self.state,
            'summary': self.summary,
            'type': self.language,
            'cwd': self.cwd,
            'started_at': self.started_at,
            'elapsed_seconds': self.elapsed_seconds(),
            'max_runtime': self.max_runtime,
            'exit_code': self.exit_code,
            'stdout_bytes': self.stdout_bytes,
            'stderr_bytes': self.stderr_bytes,
        }
        if self.is_terminal:
            data['process_tree_terminated'] = self.process_tree_terminated
        if self.stdout_log_error or self.stderr_log_error:
            data['log_incomplete'] = True
        if self.cleanup_unconfirmed:
            data['cleanup_unconfirmed'] = True
            data['cleanup_recoverable'] = self.cleanup_recoverable
        return data


def _trim_utf8_tail(data: bytes) -> bytes:
    """Trim an incomplete trailing multi-byte UTF-8 sequence from `data`."""
    if not data:
        return data
    trim = 0
    while trim < 3 and len(data) - trim > 0 and (data[len(data) - trim - 1] & 0xC0) == 0x80:
        trim += 1
    if len(data) - trim > 0:
        lead = data[len(data) - trim - 1]
        expected = (
            4 if (lead & 0xF8) == 0xF0 else
            3 if (lead & 0xF0) == 0xE0 else
            2 if (lead & 0xE0) == 0xC0 else 1
        )
        if trim + 1 < expected:
            return data[:len(data) - trim - 1]
    return data


def _read_log_slice_checked(path: Path, offset: int, max_chars: int) -> tuple[str, int, bool, str | None]:
    """Read UTF-8 text from a log file starting at byte offset, reporting read errors explicitly."""
    if max_chars <= 0:
        try:
            size = path.stat().st_size
            pos = max(0, min(offset, size))
            return '', pos, pos >= size, None
        except OSError as exc:
            return '', max(0, offset), False, f'{type(exc).__name__}: {exc}'[:200]
    try:
        size = path.stat().st_size
    except OSError as exc:
        return '', max(0, offset), False, f'{type(exc).__name__}: {exc}'[:200]
    pos = max(0, min(offset, size))
    if pos >= size:
        return '', size, True, None
    # Read at most max_chars * 4 bytes (worst-case UTF-8) plus a small margin.
    read_budget = max(1, max_chars) * 4 + 4
    try:
        with open(path, 'rb') as stream:
            stream.seek(pos)
            raw = stream.read(read_budget)
    except OSError as exc:
        return '', pos, False, f'{type(exc).__name__}: {exc}'[:200]
    if not raw:
        return '', pos, True, None
    # If caller passed a mid-codepoint offset, advance past leading UTF-8 continuation bytes.
    lead_skip = 0
    while lead_skip < 3 and lead_skip < len(raw) and (raw[lead_skip] & 0xC0) == 0x80:
        lead_skip += 1
    if lead_skip:
        pos += lead_skip
        raw = raw[lead_skip:]
        if not raw:
            return '', pos, pos >= size, None
    # Avoid splitting a multi-byte UTF-8 sequence at the end of a bounded read.
    if pos + len(raw) < size:
        raw = _trim_utf8_tail(raw)
    text = raw.decode('utf-8', errors='replace')
    if len(text) > max_chars:
        text = text[:max_chars]
        consumed = len(text.encode('utf-8'))
        next_offset = min(size, pos + consumed)
    else:
        next_offset = pos + len(raw)
    return text, next_offset, next_offset >= size, None


def _read_log_slice(path: Path, offset: int, max_chars: int) -> tuple[str, int, bool]:
    text, next_offset, eof, _ = _read_log_slice_checked(path, offset, max_chars)
    return text, next_offset, eof


def _read_job_logs(job: _ManagedJob, stdout_off: int, stderr_off: int, total_limit: int) -> tuple[dict, int]:
    """Read bounded stdout/stderr slices sharing total_limit; unused share lends to peer."""
    budget = max(0, int(total_limit))
    stderr_avail = max(0, job.stderr_bytes - stderr_off)
    stderr_reserve = min(stderr_avail, budget // 2)
    stdout_budget = budget - stderr_reserve
    stdout_text, next_stdout_off, stdout_eof, stdout_read_err = _read_log_slice_checked(
        job.stdout_path, stdout_off, stdout_budget,
    )
    stderr_budget = max(0, budget - len(stdout_text))
    stderr_text, next_stderr_off, stderr_eof, stderr_read_err = _read_log_slice_checked(
        job.stderr_path, stderr_off, stderr_budget,
    )
    stdout_error = job.stdout_log_error or stdout_read_err
    stderr_error = job.stderr_log_error or stderr_read_err
    data = {
        'stdout': stdout_text,
        'stderr': stderr_text,
        'stdout_offset': next_stdout_off,
        'stderr_offset': next_stderr_off,
        'stdout_eof': stdout_eof and stdout_error is None,
        'stderr_eof': stderr_eof and stderr_error is None,
        'stdout_truncated': job.stdout_truncated or stdout_error is not None,
        'stderr_truncated': job.stderr_truncated or stderr_error is not None,
    }
    if stdout_error is not None:
        data['stdout_log_error'] = stdout_error
    if stderr_error is not None:
        data['stderr_log_error'] = stderr_error
    if stdout_error is not None or stderr_error is not None:
        data['log_incomplete'] = True
    return data, len(stdout_text) + len(stderr_text)


def _kill_sync(job: _ManagedJob) -> None:
    """Best-effort synchronous process-tree termination for atexit safety."""
    win_job, job.windows_job = job.windows_job, None
    proc, job.proc = job.proc, None
    if proc is not None or win_job is not None:
        kill_tree_sync(proc, win_job)
    try:
        job.temp_dir.cleanup()
    except OSError:
        pass


_ACTIVE_MANAGERS: weakref.WeakSet[BackgroundJobManager] = weakref.WeakSet()
_ATEXIT_REGISTERED = False


def _atexit_cleanup_all() -> None:
    for manager in list(_ACTIVE_MANAGERS):
        try:
            manager.close_sync()
        except Exception:
            pass


class BackgroundJobManager:
    """Owns managed background processes for a session/controller lifetime."""

    def __init__(self, *, denied_paths=(), credential_vault=None, session=None,
                 max_concurrent: int = MAX_CONCURRENT_JOBS):
        global _ATEXIT_REGISTERED
        self.denied_paths = tuple(denied_paths)
        self.credential_vault = credential_vault
        self.session = session
        self.max_concurrent = max(1, int(max_concurrent))
        self._jobs: dict[str, _ManagedJob] = {}
        self._reserved: int = 0
        self._closed = False
        _ACTIVE_MANAGERS.add(self)
        if not _ATEXIT_REGISTERED:
            atexit.register(_atexit_cleanup_all)
            _ATEXIT_REGISTERED = True

    def running_count(self) -> int:
        return sum(1 for j in self._jobs.values() if j.is_active)

    def unconfirmed_count(self) -> int:
        return sum(1 for j in self._jobs.values() if j.cleanup_unconfirmed)

    def active_count(self) -> int:
        return sum(1 for j in self._jobs.values() if j.is_active or j.cleanup_unconfirmed) + self._reserved

    def has_jobs(self) -> bool:
        return bool(self._jobs) or self._reserved > 0

    def _prune_finished(self) -> None:
        if len(self._jobs) < MAX_HISTORY_JOBS:
            return
        finished = [
            (jid, job) for jid, job in self._jobs.items()
            if job.is_terminal and not job.cleanup_unconfirmed
        ]
        finished.sort(key=lambda pair: pair[1].started_monotonic)
        while len(self._jobs) >= MAX_HISTORY_JOBS and finished:
            jid, job = finished.pop(0)
            self._jobs.pop(jid, None)
            try:
                job.temp_dir.cleanup()
            except OSError:
                pass

    def _register_starting_job(
        self,
        *,
        job_id: str,
        summary: str,
        language: str,
        cwd: str,
        pid: int,
        max_runtime: float,
        proc: asyncio.subprocess.Process,
        temp_dir: tempfile.TemporaryDirectory,
        stdout_path: Path,
        stderr_path: Path,
        windows_job: object | None,
    ) -> _ManagedJob:
        """Transfer OS process ownership to self._jobs before releasing the startup gate."""
        job = _ManagedJob(
            job_id=job_id,
            summary=summary,
            language=language,
            cwd=cwd,
            pid=pid,
            max_runtime=max_runtime,
            started_monotonic=time.monotonic(),
            started_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
            proc=proc,
            temp_dir=temp_dir,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            windows_job=windows_job,
            state='starting',
        )
        self._prune_finished()
        self._jobs[job_id] = job
        return job

    async def _run_cleanup(
        self,
        job: _ManagedJob,
        *,
        require_terminate: bool,
        close_job_on_unconfirmed: bool,
    ) -> bool:
        """Single-owner OS process-tree teardown for `job`; never awaits `job.watcher`."""
        if job.proc is not None and job.proc.stdin is not None:
            try:
                job.proc.stdin.close()
            except Exception:
                pass
        win_job, job.windows_job = job.windows_job, None
        confirmed = False
        try:
            if os.name == 'nt' and win_job is None:
                if job.proc is not None:
                    await stop_tree(job.proc)
                confirmed = False
            else:
                confirmed = await terminate_process_tree(
                    job.proc,
                    win_job,
                    require_terminate=require_terminate,
                    close_job_on_unconfirmed=close_job_on_unconfirmed,
                )
        finally:
            if not confirmed and win_job is not None and getattr(win_job, 'handle', None):
                if close_job_on_unconfirmed:
                    try:
                        win_job.close()
                    except OSError:
                        pass
                else:
                    job.windows_job = win_job
        if job.exit_code is None and job.proc is not None and job.proc.returncode is not None:
            job.exit_code = job.proc.returncode
        job.record_cleanup(confirmed)
        return confirmed

    async def _ensure_cleanup(
        self,
        job: _ManagedJob,
        *,
        require_terminate: bool,
        allow_retry: bool = False,
        force_close_job: bool = False,
    ) -> bool:
        """Share the job's single in-flight cleanup task or register one before the first await."""
        if job.cleanup_task is not None and not job.cleanup_task.done():
            confirmed = await asyncio.shield(job.cleanup_task)
            if force_close_job and job.windows_job is not None:
                return await self._ensure_cleanup(
                    job,
                    require_terminate=True,
                    allow_retry=True,
                    force_close_job=True,
                )
            return confirmed

        if job.process_tree_terminated:
            return True

        needs_force_close = bool(force_close_job and job.windows_job is not None)
        if job.cleanup_task is not None and not allow_retry and not needs_force_close:
            return False

        task = asyncio.create_task(
            self._run_cleanup(
                job,
                require_terminate=require_terminate,
                close_job_on_unconfirmed=force_close_job,
            )
        )
        job.cleanup_task = task
        return await asyncio.shield(task)

    async def _finalize_job_state(self, job: _ManagedJob, terminal_state: str) -> None:
        """Centralized one-shot transition into a terminal job state with consistent cleanup evidence."""
        if not job.is_active:
            if not job.exit_event.is_set():
                await job.exit_event.wait()
            return
        job.state = terminal_state
        if job.exit_code is None and job.proc is not None:
            job.exit_code = job.proc.returncode
        job.ended_monotonic = time.monotonic()
        if job.cleanup_state == 'not_needed':
            job.record_cleanup(False)
        try:
            await close_process_transports(job.proc)
        finally:
            if job.process_tree_terminated:
                job.release_runtime_handles()
            job.output_seq += 1
            job.output_event.set()
            job.exit_event.set()
            try:
                async with job.output_cond:
                    job.output_cond.notify_all()
            except BaseException:
                pass

    def preview_start(self, args: dict, ctx, *, denied_paths=None, credential_vault=_UNSET) -> dict:
        eff_denied = self.denied_paths if denied_paths is None else tuple(denied_paths)
        eff_vault = self.credential_vault if credential_vault is _UNSET else credential_vault
        ws = Workspace(ctx, eff_denied, threading.Event())
        cwd = ws.target(args.get('cwd', '.'), write=True)
        if not cwd.is_dir():
            raise ValueError('not_directory')
        credentials = None
        if args.get('credential_env'):
            if eff_vault is None:
                raise ValueError('credential_vault_unavailable')
            credentials = eff_vault._execution_bindings(args['credential_env'])
        return {
            'credentials': credentials,
            'cwd': ws.relative(cwd),
            'type': args.get('type', 'python'),
            'script': args['script'],
            'max_runtime': float(args.get('max_runtime', DEFAULT_MAX_RUNTIME)),
            'warning': 'Managed background host process, NOT a sandbox; persists until bg_stop, max_runtime, or session close.',
        }

    async def _rollback_undelivered(self, job: _ManagedJob) -> dict:
        """Stop an undelivered job on cancellation/error/shutdown; keep tracked if cleanup unconfirmed."""
        receipt = await self._stop_one(job, force_close_job=self._closed)
        if job.process_tree_terminated:
            self._jobs.pop(job.job_id, None)
            try:
                job.temp_dir.cleanup()
            except OSError:
                pass
        else:
            job.record_cleanup(False)
        return receipt

    async def start(self, args: dict, ctx, *, denied_paths=None, credential_vault=_UNSET) -> ToolResult:
        eff_denied = self.denied_paths if denied_paths is None else tuple(denied_paths)
        eff_vault = self.credential_vault if credential_vault is _UNSET else credential_vault
        if self._closed:
            return ToolResult({'code': 'manager_closed'}, success=False, effect='none')
        running = self.running_count()
        unconfirmed = self.unconfirmed_count()
        active = self.active_count()
        if active >= self.max_concurrent:
            recoverable_unconfirmed = sum(1 for j in self._jobs.values() if j.cleanup_recoverable)
            unrecoverable_unconfirmed = unconfirmed - recoverable_unconfirmed
            if unrecoverable_unconfirmed:
                hint = (
                    'One or more background jobs have unrecoverable unconfirmed cleanup; '
                    'close or reset the session (or disable and re-enable code execution) '
                    'to recreate the background job manager and release those slots.'
                )
            elif recoverable_unconfirmed:
                hint = (
                    'One or more background jobs have unconfirmed cleanup; '
                    'retry bg_stop to re-verify process-tree termination or close the session to reset.'
                )
            else:
                hint = 'Stop an existing background job with bg_stop before starting another.'
            payload = {
                'code': 'max_background_jobs_reached',
                'running': running,
                'starting': self._reserved,
                'limit': self.max_concurrent,
                'hint': hint,
            }
            if unconfirmed:
                payload['unconfirmed'] = unconfirmed
                payload['unconfirmed_recoverable'] = recoverable_unconfirmed
            return ToolResult(payload, success=False, effect='none')

        # Synchronously reserve capacity before any await point to prevent concurrent overshoot.
        self._reserved += 1
        slot_reserved = True
        temp_dir = None
        win_job = None
        proc = None
        release_attempted = False
        try:
            ws = Workspace(ctx, eff_denied, threading.Event())
            job_id = f'bg-{uuid.uuid4().hex[:8]}'
            prepared = prepare_script_launch(
                args, ctx, ws,
                credential_vault=eff_vault,
                session=self.session,
                temp_prefix=f'nova-{job_id}-',
            )
            if isinstance(prepared, ToolResult):
                return prepared
            temp_dir = prepared.temp_dir
            language = prepared.language
            secret_values = prepared.secret_values
            stdout_path = prepared.work_dir / 'stdout.log'
            stderr_path = prepared.work_dir / 'stderr.log'
            stdout_path.write_bytes(b'')
            stderr_path.write_bytes(b'')

            proc, win_job = await spawn_gated_process(
                prepared, ws, ctx, emit_text=f'Starting background {language} job {job_id}',
            )
            if self._closed:
                return ToolResult({'code': 'manager_closed'}, success=False, effect='none')

            # Register as manager-owned BEFORE releasing the launch gate so aclose()/atexit
            # can never miss a script that has received permission to execute.
            max_runtime = min(MAX_RUNTIME_LIMIT, max(1.0, float(args.get('max_runtime', DEFAULT_MAX_RUNTIME))))
            summary = str(args.get('summary') or '').strip()
            job = self._register_starting_job(
                job_id=job_id,
                summary=summary,
                language=language,
                cwd=prepared.cwd_relative,
                pid=proc.pid,
                max_runtime=max_runtime,
                proc=proc,
                temp_dir=temp_dir,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                windows_job=win_job,
            )
            self._reserved -= 1
            slot_reserved = False
            temp_dir = None
            win_job = None
            proc = None

            # Point of no return: once we attempt to write the release token, the user script may run.
            try:
                release_attempted = True
                await release_gated_process(job.proc)
            except asyncio.CancelledError:
                await self._rollback_undelivered(job)
                raise
            except (ReadError, OSError) as exc:
                await self._rollback_undelivered(job)
                return ToolResult(
                    error_payload(exc) if isinstance(exc, ReadError) else {'code': type(exc).__name__, 'message': str(exc)},
                    success=False,
                    effect='unknown',
                )

            if self._closed or job._stopping or job.is_terminal:
                await self._rollback_undelivered(job)
                code = 'manager_closed' if self._closed else 'stopped_before_delivery'
                return ToolResult({'code': code}, success=False, effect='unknown')

            job.state = 'running'
            job.readers = [
                asyncio.create_task(self._drain_stream(job, 'stdout', job.proc.stdout, stdout_path, secret_values)),
                asyncio.create_task(self._drain_stream(job, 'stderr', job.proc.stderr, stderr_path, secret_values)),
            ]
            job.watcher = asyncio.create_task(self._watch_job(job))

            wait_ready = min(MAX_WAIT_READY, max(0.0, float(args.get('wait_ready', DEFAULT_WAIT_READY))))
            try:
                if wait_ready > 0 and not job.exit_event.is_set():
                    exit_waiter = asyncio.create_task(job.exit_event.wait())
                    cancel_waiter = asyncio.create_task(ctx.cancelled.wait())
                    try:
                        await asyncio.wait(
                            [exit_waiter, cancel_waiter],
                            timeout=wait_ready,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        for t in (exit_waiter, cancel_waiter):
                            if not t.done():
                                t.cancel()
                        await asyncio.gather(exit_waiter, cancel_waiter, return_exceptions=True)
            except asyncio.CancelledError:
                await self._rollback_undelivered(job)
                raise

            if self._closed:
                await self._rollback_undelivered(job)
                return ToolResult({'code': 'manager_closed'}, success=False, effect='unknown')
            if ctx.cancelled.is_set():
                receipt = await self._rollback_undelivered(job)
                payload = {
                    'code': 'cancelled',
                    'process_tree_terminated': bool(receipt.get('process_tree_terminated')),
                }
                if job.cleanup_unconfirmed:
                    payload['job_id'] = job.job_id
                    payload['cleanup_unconfirmed'] = True
                return ToolResult(payload, success=False, effect='unknown')

            job.delivered = True
            requested = getattr(ctx, 'output_limit', None)
            total_limit = 8000 if requested is None else min(8000, max(0, requested))
            log_fields, output_chars = _read_job_logs(job, 0, 0, total_limit)
            payload = {
                **job.info(),
                **log_fields,
            }
            # Immediate non-zero exit is a startup failure; still return job_id and logs for inspection.
            ok = (job.state == 'running') or (
                job.state == 'exited' and job.exit_code == 0 and not job.cleanup_unconfirmed
            )
            effect = 'unknown' if job.cleanup_unconfirmed else 'confirmed'
            return ToolResult(payload, success=ok, effect=effect, output_chars=output_chars)
        except asyncio.CancelledError:
            raise
        except (ReadError, OSError) as exc:
            return ToolResult(
                error_payload(exc) if isinstance(exc, ReadError) else {'code': type(exc).__name__, 'message': str(exc)},
                success=False,
                effect='unknown' if release_attempted else 'none',
            )
        finally:
            if slot_reserved:
                self._reserved -= 1
            if win_job is not None or (proc is not None and proc.returncode is None):
                await cleanup_aborted_process(proc, win_job)
            elif proc is not None:
                await close_process_transports(proc)
            if temp_dir is not None:
                try:
                    temp_dir.cleanup()
                except OSError:
                    pass

    async def _drain_stream(self, job: _ManagedJob, name: str, stream, path: Path, secret_values: tuple) -> None:
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        redactor = SecretRedactor(secret_values)
        written = 0
        truncated = False
        log_failed = False
        sink = None

        async def _notify() -> None:
            job.output_seq += 1
            job.output_event.set()
            async with job.output_cond:
                job.output_cond.notify_all()

        async def _record_log_error(exc: OSError) -> None:
            nonlocal sink, log_failed, truncated
            if sink is not None:
                try:
                    sink.close()
                except OSError:
                    pass
                sink = None
            if not log_failed:
                log_failed = True
                truncated = True
                err = f'{type(exc).__name__}: {exc}'[:200]
                if name == 'stdout':
                    job.stdout_truncated = True
                    job.stdout_log_error = err
                else:
                    job.stderr_truncated = True
                    job.stderr_log_error = err
                await _notify()

        try:
            try:
                sink = open(path, 'ab')
            except OSError as exc:
                await _record_log_error(exc)

            while True:
                try:
                    chunk = await stream.read(4096)
                except OSError:
                    break
                text = redactor.feed(decoder.decode(chunk, final=not chunk), final=not chunk)
                if text and not truncated and sink is not None:
                    data = text.encode('utf-8')
                    try:
                        if written + len(data) > MAX_LOG_BYTES:
                            remain = max(0, MAX_LOG_BYTES - written)
                            if remain:
                                clipped = _trim_utf8_tail(data[:remain])
                                if clipped:
                                    sink.write(clipped)
                                    written += len(clipped)
                            truncated = True
                            if name == 'stdout':
                                job.stdout_truncated = True
                            else:
                                job.stderr_truncated = True
                        else:
                            sink.write(data)
                            written += len(data)
                        sink.flush()
                        if name == 'stdout':
                            job.stdout_bytes = written
                        else:
                            job.stderr_bytes = written
                        await _notify()
                    except OSError as exc:
                        await _record_log_error(exc)
                if not chunk:
                    break
        except asyncio.CancelledError:
            raise
        finally:
            if sink is not None:
                try:
                    sink.close()
                except OSError:
                    pass

    async def _watch_job(self, job: _ManagedJob) -> None:
        async def _wait_root_exit() -> int | None:
            # Observe root-process exit independently of pipe EOF.
            # Descendants may inherit stdout/stderr and keep an already-pending
            # asyncio Process.wait() unresolved even after the root process exits.
            while job.proc is not None and job.proc.returncode is None:
                await asyncio.sleep(0.02)
            return None if job.proc is None else job.proc.returncode

        timed_out = False
        try:
            await asyncio.wait_for(_wait_root_exit(), timeout=job.max_runtime)
        except asyncio.TimeoutError:
            # The root may have exited between the last poll and the deadline.
            timed_out = job.proc is not None and job.proc.returncode is None
        except asyncio.CancelledError:
            raise

        await self._ensure_cleanup(
            job,
            require_terminate=bool(timed_out or job._stopping),
            allow_retry=False,
        )

        try:
            await asyncio.wait_for(asyncio.gather(*job.readers, return_exceptions=True), timeout=2.0)
        except asyncio.TimeoutError:
            for r in job.readers:
                if not r.done():
                    r.cancel()
            await asyncio.gather(*job.readers, return_exceptions=True)

        terminal_state = 'stopped' if job._stopping else ('timed_out' if timed_out else 'exited')
        await self._finalize_job_state(job, terminal_state)

    async def status(self, args: dict, ctx) -> ToolResult:
        job_id = args.get('job_id')
        if not job_id:
            jobs = [j.info() for j in self._jobs.values() if j.delivered or j.cleanup_unconfirmed]
            payload = {'jobs': jobs, 'running_count': self.running_count()}
            unconfirmed = self.unconfirmed_count()
            if unconfirmed:
                payload['unconfirmed_count'] = unconfirmed
            return ToolResult(payload)

        job = self._jobs.get(job_id)
        if job is None:
            return ToolResult({'code': 'job_not_found', 'job_id': job_id}, success=False)

        stdout_off = max(0, int(args.get('stdout_offset', 0) or 0))
        stderr_off = max(0, int(args.get('stderr_offset', 0) or 0))
        max_chars = min(MAX_READ_CHARS, max(100, int(args.get('max_chars', DEFAULT_READ_CHARS) or DEFAULT_READ_CHARS)))
        requested = getattr(ctx, 'output_limit', None)
        total_limit = max_chars if requested is None else min(max_chars, max(0, requested))
        wait_seconds = min(MAX_WAIT_SECONDS, max(0.0, float(args.get('wait_seconds', 0.0) or 0.0)))
        wait_for_output = bool(args.get('wait_for_output', True))

        if wait_seconds > 0 and job.state == 'running':
            deadline = time.monotonic() + wait_seconds
            initial_errors = (job.stdout_log_error, job.stderr_log_error)
            while job.state == 'running' and not ctx.cancelled.is_set():
                has_new = (job.stdout_bytes > stdout_off) or (job.stderr_bytes > stderr_off)
                new_error = (job.stdout_log_error, job.stderr_log_error) != initial_errors
                if wait_for_output and (has_new or new_error):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                exit_w = asyncio.create_task(job.exit_event.wait())
                cancel_w = asyncio.create_task(ctx.cancelled.wait())
                waiters = [exit_w, cancel_w]
                if wait_for_output:
                    seen_seq = job.output_seq

                    async def _wait_next_output(expected_seq=seen_seq):
                        async with job.output_cond:
                            await job.output_cond.wait_for(
                                lambda: job.output_seq != expected_seq or job.state != 'running'
                            )

                    waiters.append(asyncio.create_task(_wait_next_output()))
                try:
                    await asyncio.wait(
                        waiters,
                        timeout=remaining,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                finally:
                    for t in waiters:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*waiters, return_exceptions=True)

        log_fields, output_chars = _read_job_logs(job, stdout_off, stderr_off, total_limit)
        payload = {
            **job.info(),
            **log_fields,
        }
        return ToolResult(payload, output_chars=output_chars)

    async def _stop_one(self, job: _ManagedJob, *, force_close_job: bool = False) -> dict:
        was_active = job.is_active
        was_unconfirmed = job.cleanup_unconfirmed
        if was_active:
            job._stopping = True
            await self._ensure_cleanup(
                job,
                require_terminate=True,
                allow_retry=False,
                force_close_job=force_close_job,
            )
            if job.watcher is not None and not job.watcher.done():
                if job.proc is not None and job.proc.returncode is None:
                    job.watcher.cancel()
                    await asyncio.gather(job.watcher, return_exceptions=True)
                else:
                    try:
                        await asyncio.wait_for(asyncio.shield(job.watcher), timeout=2.5)
                    except asyncio.TimeoutError:
                        job.watcher.cancel()
                        await asyncio.gather(job.watcher, return_exceptions=True)
                    except asyncio.CancelledError:
                        if not job.watcher.cancelled():
                            raise
            for reader in job.readers:
                if not reader.done():
                    reader.cancel()
            if job.readers:
                await asyncio.gather(*job.readers, return_exceptions=True)
            await self._finalize_job_state(job, 'stopped')
        elif was_unconfirmed:
            await self._ensure_cleanup(
                job,
                require_terminate=True,
                allow_retry=True,
                force_close_job=force_close_job,
            )
            await close_process_transports(job.proc)
            if job.process_tree_terminated or force_close_job:
                job.release_runtime_handles()
        receipt = {
            'job_id': job.job_id,
            'state': job.state,
            'exit_code': job.exit_code,
            'was_running': was_active,
            'process_tree_terminated': job.process_tree_terminated,
        }
        if job.cleanup_unconfirmed:
            receipt['cleanup_unconfirmed'] = True
            receipt['cleanup_recoverable'] = job.cleanup_recoverable
            receipt['hint'] = (
                'Process-tree termination could not be verified; retry bg_stop to re-verify '
                'or close the session to reset.'
                if job.cleanup_recoverable
                else 'Managed job verification handle is unavailable; close or reset the session '
                'to release this background slot.'
            )
        elif was_unconfirmed and job.process_tree_terminated:
            receipt['cleanup_recovered'] = True
        return receipt

    async def stop(self, args: dict, ctx) -> ToolResult:
        if args.get('all'):
            targets = [
                job for job in list(self._jobs.values())
                if job.is_active or job.cleanup_unconfirmed
            ]
            stopped = [await self._stop_one(job) for job in targets]
            unconfirmed = [r for r in stopped if not r['process_tree_terminated']]
            had_effect = any(r['was_running'] or r.get('cleanup_recovered') for r in stopped)
            if unconfirmed:
                return ToolResult(
                    {
                        'stopped': stopped,
                        'remaining_running': self.running_count(),
                        'unconfirmed_count': len(unconfirmed),
                        'all_confirmed': False,
                    },
                    success=False,
                    effect='unknown',
                )
            return ToolResult(
                {
                    'stopped': stopped,
                    'remaining_running': self.running_count(),
                    'all_confirmed': True,
                },
                success=True,
                effect='confirmed' if had_effect else 'none',
            )
        job_id = args.get('job_id')
        job = self._jobs.get(job_id)
        if job is None:
            return ToolResult({'code': 'job_not_found', 'job_id': job_id}, success=False, effect='none')
        receipt = await self._stop_one(job)
        payload = {**receipt, 'remaining_running': self.running_count()}
        if job.cleanup_unconfirmed:
            return ToolResult(payload, success=False, effect='unknown')
        return ToolResult(
            payload,
            success=True,
            effect='confirmed' if (receipt['was_running'] or receipt.get('cleanup_recovered')) else 'none',
        )

    async def aclose(self) -> None:
        self._closed = True
        for job in list(self._jobs.values()):
            try:
                await self._stop_one(job, force_close_job=True)
            except Exception:
                _kill_sync(job)
            if job.windows_job is not None:
                try:
                    job.windows_job.close()
                except OSError:
                    pass
                job.windows_job = None
            if job.watcher is not None and not job.watcher.done():
                job.watcher.cancel()
                await asyncio.gather(job.watcher, return_exceptions=True)
            for reader in job.readers:
                if not reader.done():
                    reader.cancel()
            await asyncio.gather(*job.readers, return_exceptions=True)
            try:
                job.temp_dir.cleanup()
            except OSError:
                pass
        self._jobs.clear()
        _ACTIVE_MANAGERS.discard(self)

    def close_sync(self) -> None:
        self._closed = True
        for job in list(self._jobs.values()):
            _kill_sync(job)
        self._jobs.clear()
        _ACTIVE_MANAGERS.discard(self)


class BackgroundJobsPlugin:
    """Deferred plugin providing managed background process jobs."""

    id = 'execution.background'

    def __init__(self, *, denied_paths=(), credential_vault=None, session=None,
                 access_check=None, max_concurrent: int = MAX_CONCURRENT_JOBS,
                 manager: BackgroundJobManager | None = None):
        self.denied_paths = tuple(denied_paths)
        self.credential_vault = credential_vault
        self._owns_manager = manager is None
        self.manager = manager if manager is not None else BackgroundJobManager(
            denied_paths=denied_paths,
            credential_vault=credential_vault,
            session=session,
            max_concurrent=max_concurrent,
        )
        self.access_check = access_check

    def _tools(self):
        async def bg_start(args, ctx):
            if self.access_check:
                try:
                    self.access_check()
                except ValueError as exc:
                    return ToolResult({'code': 'execution_access_revoked', 'message': str(exc)},
                                      success=False, effect='none')
            return await self.manager.start(
                args, ctx,
                denied_paths=self.denied_paths,
                credential_vault=self.credential_vault,
            )

        def bg_preview(args, ctx):
            if self.access_check:
                self.access_check()
            return self.manager.preview_start(
                args, ctx,
                denied_paths=self.denied_paths,
                credential_vault=self.credential_vault,
            )

        async def bg_status(args, ctx):
            return await self.manager.status(args, ctx)

        async def bg_stop(args, ctx):
            return await self.manager.stop(args, ctx)

        powershell = 'available' if _executable('powershell') else 'unavailable'
        start_tool = bind_tools([
            Tool(
                'bg_start',
                bg_start,
                requires_approval=True,
                preview=bg_preview,
                output_limit=12000,
                description=(
                    'Start a managed background Python (default, UTF-8; auto-uses project .venv) or PowerShell process '
                    '(e.g. dev server, file watcher, long download). Returns job_id, pid, state, and initial logs. '
                    f'Defaults: cwd=workspace, max_runtime=600s (max 3600s), wait_ready=0.3s. PowerShell {powershell}.'
                ),
                schema={
                    'type': 'object',
                    'properties': {
                        'script': {'type': 'string', 'minLength': 1, 'maxLength': 60000},
                        'type': {'enum': ['python', 'powershell']},
                        'python_env': {'enum': ['auto', 'project', 'nova']},
                        'cwd': {'type': 'string', 'maxLength': 512},
                        'summary': {'type': 'string', 'maxLength': 60, 'description': 'Short human-readable job label.'},
                        'max_runtime': {'type': 'number', 'minimum': 1, 'maximum': MAX_RUNTIME_LIMIT},
                        'wait_ready': {'type': 'number', 'minimum': 0, 'maximum': MAX_WAIT_READY},
                        'credential_env': {
                            'type': 'object',
                            'minProperties': 1,
                            'maxProperties': 32,
                            'propertyNames': {'pattern': '^[A-Za-z_][A-Za-z0-9_]{0,63}$'},
                            'additionalProperties': {'type': 'string', 'pattern': '^credential://[a-z][a-z0-9_-]{0,63}/[a-z][a-z0-9_-]{0,63}$'},
                        },
                    },
                    'required': ['script'],
                    'additionalProperties': False,
                },
            ),
        ], 'code_execution')[0]

        status_tool = Tool(
            'bg_status',
            bg_status,
            may_have_effect=False,
            concurrent_safe=True,
            output_limit=12000,
            description=(
                'List all managed background jobs (omit job_id) or inspect one job with incremental stdout/stderr '
                'log slices (pass stdout_offset/stderr_offset from previous response; optional wait_seconds 0..30).'
            ),
            schema={
                'type': 'object',
                'properties': {
                    'job_id': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                    'stdout_offset': {'type': 'integer', 'minimum': 0},
                    'stderr_offset': {'type': 'integer', 'minimum': 0},
                    'max_chars': {'type': 'integer', 'minimum': 100, 'maximum': MAX_READ_CHARS},
                    'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': MAX_WAIT_SECONDS},
                    'wait_for_output': {'type': 'boolean'},
                },
                'additionalProperties': False,
            },
        )

        stop_tool = Tool(
            'bg_stop',
            bg_stop,
            may_have_effect=True,
            requires_approval=False,
            output_limit=4000,
            description='Stop a managed background job by job_id, or pass all=true to stop all running background jobs in this session.',
            schema={
                'type': 'object',
                'properties': {
                    'job_id': {'type': 'string', 'minLength': 1, 'maxLength': 64},
                    'all': {'type': 'boolean'},
                },
                'oneOf': [{'required': ['job_id']}, {'required': ['all']}],
                'additionalProperties': False,
            },
        )
        return (start_tool, status_tool, stop_tool)

    def describe(self) -> PluginSpec:
        return PluginSpec(
            self.id,
            tools=self._tools(),
            tool_groups=(
                ToolGroupSpec(
                    'background',
                    '启动、查看增量日志与停止受管后台进程（如本地开发服务器、文件监听、长下载）',
                    ('bg_start', 'bg_status', 'bg_stop'),
                ),
            ),
            prompts=(
                PromptContribution(
                    self.id,
                    '受管后台作业：用 bg_start 启动长时进程，bg_status 按偏移读取增量日志（支持 wait_seconds 等待就绪或结束），'
                    '任务内临时启动的服务在验证完成后须调用 bg_stop 清理；除非用户明确要求保持运行，不要遗留后台进程。',
                    required_tools=('bg_start',),
                ),
            ),
            lifecycle=Lifecycle(close=self.manager.aclose) if self._owns_manager else None,
        )


def background_jobs_plugin(*, denied_paths=(), credential_vault=None, session=None,
                           access_check=None, max_concurrent: int = MAX_CONCURRENT_JOBS,
                           manager: BackgroundJobManager | None = None) -> BackgroundJobsPlugin:
    return BackgroundJobsPlugin(
        denied_paths=denied_paths,
        credential_vault=credential_vault,
        session=session,
        access_check=access_check,
        max_concurrent=max_concurrent,
        manager=manager,
    )
