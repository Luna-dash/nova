"""Native foreground code execution. Explicitly enabled; NOT a sandbox."""
import asyncio
import codecs
import re
import shutil  # noqa: F401 - preserved for tests patching nova.tools.execution.shutil.which
import subprocess
from dataclasses import replace

from nova.tools.process_runtime import (
    _SAFE_ENV_KEYS as _SAFE_ENV_KEYS,
    _discover_project_python as _discover_project_python,
    _executable,
    _is_link_or_reparse as _is_link_or_reparse,
    _resolve_windows_venv_executable as _resolve_windows_venv_executable,
    cleanup_aborted_process,
    close_process_transports,
    prepare_script_launch,
    release_gated_process,
    spawn_gated_process,
    stop_tree as stop_tree,
    terminate_process_tree,
)
from nova.tools.trust import bind_tools
from nova.core.types import ToolResult
from nova.tools.registry import Tool
from nova.tools.workspace import Workspace, ReadError, error_payload
import threading

MAX_OUTPUT = 24000
_PROGRESS_CHUNK_CHARS = 1800
_MAX_FILTER_LINE_BUF = 4096
_MAX_ESC_HOLD = 64
_ANSI_ESCAPE_RE = re.compile(
    r'\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|\([0-9A-Za-z]|[=><78cDMHEZ])'
)
_INCOMPLETE_ESC_RE = re.compile(r'\x1b(?:\[[0-9;?]*[ -/]*|\][^\x07\x1b]{0,60}\x1b?|\()?$')
_LINE_TOKEN_RE = re.compile(r'\r\n|\n|\r')


class _TerminalStreamFilter:
    """Deterministic, O(1)-memory terminal noise filter for preview streams only.

    Strips ANSI escape sequences, collapses in-place ``\\r`` progress overwrites
    (while preserving ``\\r\\n``), and folds runs of >=4 consecutive identical lines
    when doing so strictly shrinks output. Raw archives are never fed through this.
    """

    def __init__(self):
        self._esc_pending = ''
        self._pending_cr = False
        self._line_buf = ''
        self._line_overflowed = False
        self._last_body: str | None = None
        self._last_ending = '\n'
        self._repeat_count = 0
        self._suppressed = 0
        self.filtered_chars = 0

    def _flush_suppressed(self, out: list[str]) -> None:
        if self._suppressed <= 0 or self._last_body is None:
            self._suppressed = 0
            return
        extra = self._suppressed
        self._suppressed = 0
        raw_unit = self._last_body + self._last_ending
        raw_total = extra * len(raw_unit)
        marker = f'[... repeated {extra} identical lines ...]{self._last_ending}'
        if raw_total > len(marker) + 8:
            out.append(marker)
            self.filtered_chars += raw_total - len(marker)
        else:
            out.append(raw_unit * extra)

    def _emit_complete_line(self, body: str, ending: str, out: list[str]) -> None:
        if body and len(body) <= 2000 and body == self._last_body:
            self._repeat_count += 1
            if self._repeat_count <= 3:
                out.append(body + ending)
            else:
                self._suppressed += 1
            return
        self._flush_suppressed(out)
        self._last_body = body if (body and len(body) <= 2000) else None
        self._last_ending = ending
        self._repeat_count = 1 if self._last_body is not None else 0
        out.append(body + ending)

    def _append_fragment(self, fragment: str, out: list[str]) -> None:
        if not fragment:
            return
        if self._line_overflowed:
            out.append(fragment)
            return
        if len(self._line_buf) + len(fragment) > _MAX_FILTER_LINE_BUF:
            self._flush_suppressed(out)
            self._last_body = None
            self._repeat_count = 0
            out.append(self._line_buf)
            out.append(fragment)
            self._line_buf = ''
            self._line_overflowed = True
            return
        self._line_buf += fragment

    def feed(self, text: str, *, final: bool = False) -> str:
        buf = self._esc_pending + text
        self._esc_pending = ''
        if not buf and not self._pending_cr and not final:
            return ''

        if not final and '\x1b' in buf[-_MAX_ESC_HOLD:]:
            tail_start = max(0, len(buf) - _MAX_ESC_HOLD)
            m = _INCOMPLETE_ESC_RE.search(buf, tail_start)
            if m is not None:
                self._esc_pending = buf[m.start():]
                buf = buf[:m.start()]

        if '\x1b' in buf:
            cleaned = _ANSI_ESCAPE_RE.sub('', buf)
            self.filtered_chars += len(buf) - len(cleaned)
            buf = cleaned

        if self._pending_cr:
            buf = '\r' + buf
            self._pending_cr = False

        if not final and buf.endswith('\r'):
            self._pending_cr = True
            buf = buf[:-1]

        out: list[str] = []
        pos = 0
        n = len(buf)
        for m in _LINE_TOKEN_RE.finditer(buf):
            if m.start() > pos:
                self._append_fragment(buf[pos:m.start()], out)
            tok = m.group(0)
            pos = m.end()
            if tok == '\r':
                # Bare \r: in-place overwrite if more text follows on this line; at EOF keep visible line.
                if pos < n:
                    if not self._line_overflowed:
                        self.filtered_chars += len(self._line_buf) + 1
                        self._line_buf = ''
                    else:
                        out.append('\r')
                else:
                    self.filtered_chars += 1
            else:
                if self._line_overflowed:
                    out.append(tok)
                    self._line_overflowed = False
                    self._last_body = None
                    self._repeat_count = 0
                else:
                    line_body = self._line_buf
                    self._line_buf = ''
                    self._emit_complete_line(line_body, tok, out)

        if pos < n:
            self._append_fragment(buf[pos:], out)

        if final:
            if self._line_buf:
                self._flush_suppressed(out)
                out.append(self._line_buf)
                self._line_buf = ''
            else:
                self._flush_suppressed(out)
            self._line_overflowed = False

        return ''.join(out)


class _OutputPreview:
    """At most MAX_OUTPUT characters per stream, independent of output volume."""
    def __init__(self):
        self.head = ''
        self.tail = ''
        self.count = 0

    def feed(self, text):
        self.count += len(text)
        split = min(len(text), MAX_OUTPUT // 2 - len(self.head))
        self.head += text[:split]
        self.tail = (self.tail + text[split:])[-(MAX_OUTPUT // 2):]

    def render(self, limit, recovery):
        if self.count <= limit:
            return self.head + self.tail
        marker = f'\n[... output omitted; {recovery} ...]\n'
        if limit <= len(marker):
            return (self.head + self.tail)[:max(0, limit)]
        available = limit - len(marker)
        head_size = (available + 1) // 2
        tail_size = available // 2
        retained = self.head + self.tail
        return retained[:head_size] + marker + (retained[-tail_size:] if tail_size else '')


def _recovery_notice(archive):
    record = archive.get('output_archive')
    if record is not None:
        if record['complete']:
            return 'archive complete; use output_read with output_archive.output_id'
        return 'archive partial; use output_read for saved text only; unsaved text unavailable'
    if 'output_archive_error' in archive:
        return 'archive save failed; omitted text unavailable'
    return 'not archived; omitted text unavailable'


class SecretRedactor:
    """Exact-value redaction before preview, progress and archive; chunk-safe and O(N)."""
    def __init__(self, secrets=()):
        self.secrets = tuple(sorted(set(x for x in secrets if x), key=len, reverse=True))
        self._pattern = (
            re.compile('|'.join(re.escape(s) for s in self.secrets))
            if self.secrets else None
        )
        self._max_len = len(self.secrets[0]) if self.secrets else 0
        self._prefixes = frozenset(
            s[:k] for s in self.secrets for k in range(1, len(s))
        )
        self.pending = ''

    def feed(self, text, *, final=False):
        if not self._pattern:
            return text
        buf = self.pending + text
        if not buf:
            return ''
        if final:
            self.pending = ''
            return self._pattern.sub('[REDACTED]', buf)

        out = []
        pos = 0
        safe_end = len(buf) - (self._max_len - 1)
        if safe_end > 0:
            for m in self._pattern.finditer(buf):
                if m.start() >= safe_end:
                    break
                if m.start() > pos:
                    out.append(buf[pos:m.start()])
                out.append('[REDACTED]')
                pos = m.end()
            if pos < safe_end:
                out.append(buf[pos:safe_end])
                pos = safe_end

        # Resolve bounded tail (< max_len chars) with exact prefix-hold semantics.
        tail = buf[pos:]
        tpos = 0
        tlen = len(tail)
        while tpos < tlen:
            rem = tail[tpos:]
            if rem in self._prefixes:
                break
            m = self._pattern.match(tail, tpos)
            if m:
                out.append('[REDACTED]')
                tpos = m.end()
            else:
                out.append(tail[tpos])
                tpos += 1
        self.pending = tail[tpos:]
        return ''.join(out)


async def execute_code(args, ctx, denied_paths=(), capture_factory=None, credential_vault=None, *, session=None):
    proc = None
    job = None
    temp_dir = None
    readers = []
    waiter = cancelled = None
    release_attempted = False
    output = {name: _OutputPreview() for name in ('stdout', 'stderr')}
    used = 0
    truncated = False
    capture = capture_factory(ctx.call_id) if capture_factory is not None else None
    try:
        ws = Workspace(ctx, denied_paths, threading.Event())
        prepared = prepare_script_launch(
            args, ctx, ws,
            credential_vault=credential_vault,
            session=session,
            temp_prefix='nova-code-',
        )
        if isinstance(prepared, ToolResult):
            return prepared
        temp_dir = prepared.temp_dir
        cwd = prepared.cwd
        secret_values = prepared.secret_values
        proc, job = await spawn_gated_process(
            prepared, ws, ctx, emit_text=f'Starting {prepared.language}',
        )
        # Point of no return: once we attempt to write the release token, the user script may run.
        release_attempted = True
        await release_gated_process(proc)

        async def drain(name, stream, cleaner):
            nonlocal used
            decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
            redactor = SecretRedactor(secret_values)
            while True:
                chunk = await stream.read(4096)
                eof = not chunk
                text = redactor.feed(decoder.decode(chunk, final=eof), final=eof)
                if capture is not None:
                    capture.feed(name, text)
                cleaned = cleaner.feed(text, final=eof)
                output[name].feed(cleaned)
                # Progress remains a bounded live prefix, chunked under ProgressChannel.MAX_TEXT.
                shown = cleaned[:max(0, MAX_OUTPUT - used)]
                if shown:
                    for pos in range(0, len(shown), _PROGRESS_CHUNK_CHARS):
                        piece = shown[pos:pos + _PROGRESS_CHUNK_CHARS]
                        if ctx.emit(f'{name}: {piece}'):
                            used += len(piece)
                        else:
                            break
                if eof:
                    return

        cleaners = {name: _TerminalStreamFilter() for name in ('stdout', 'stderr')}
        readers = [asyncio.create_task(drain('stdout', proc.stdout, cleaners['stdout'])),
                   asyncio.create_task(drain('stderr', proc.stderr, cleaners['stderr']))]
        async def wait_exit():
            # Process.wait() may also wait for inherited pipe handles to close.
            # Observe the parent's status first, then close its owned tree.
            while proc.returncode is None:
                await asyncio.sleep(0.02)
            return proc.returncode

        waiter = asyncio.create_task(wait_exit())
        cancelled = asyncio.create_task(ctx.cancelled.wait())
        done, _ = await asyncio.wait([waiter, cancelled], timeout=args.get('timeout', 60),
                                     return_when=asyncio.FIRST_COMPLETED)
        reason = ('cancelled' if cancelled in done else 'timeout' if not done else 'exited')
        active_job, job = job, None
        process_terminated = await terminate_process_tree(
            proc, active_job, require_terminate=(reason != 'exited'),
        )
        try:
            await asyncio.wait_for(asyncio.gather(*readers), 2)
        except asyncio.TimeoutError:
            truncated = True
        source_complete = all(task.done() and not task.cancelled() and task.exception() is None
                              for task in readers)
        requested = getattr(ctx, 'output_limit', None)
        limit = MAX_OUTPUT if requested is None else min(MAX_OUTPUT, max(0, requested))
        counts = {name: preview.count for name, preview in output.items()}
        # Each stream gets half; a short/empty peer lends its unused share.
        limits = {name: limit - min(counts[other], limit // 2)
                  for name, other in (('stdout', 'stderr'), ('stderr', 'stdout'))}
        if sum(min(counts[name], limits[name]) for name in counts) > limit:
            limits['stderr'] -= 1  # odd allowance shared by two large streams
        clipped = sum(counts.values()) > limit
        archive = capture.finish(source_complete=source_complete,
                                 preview_truncated=clipped) if capture is not None else {}
        recovery = _recovery_notice(archive)
        content = {name: preview.render(limits[name], recovery)
                   for name, preview in output.items()}
        content.update(exit_code=proc.returncode, reason=reason,
                       truncated=truncated or clipped,
                       cwd=ws.relative(cwd), **archive)
        filtered_total = sum(c.filtered_chars for c in cleaners.values())
        if filtered_total > 0:
            content['terminal_filtered'] = True
        if reason == 'timeout':
            content['timed_out'] = True
            content['process_tree_terminated'] = process_terminated
            if process_terminated:
                content['recovery_hint'] = (
                    '进程树已确认终止，但超时前可能已产生部分副作用；请先只读核查现场，'
                    '再决定调大 timeout 重试或向用户汇报。'
                )
        if not source_complete:
            content['output_notice'] = 'Source incomplete; unread output unavailable. ' + recovery
        from nova.core.file_observations import (
            attach_invalidated_observations,
            reconcile_observed_files,
        )
        # Confirmed means the managed execution completed, NOT the user's goal.
        res = ToolResult(content, success=reason == 'exited' and proc.returncode == 0,
                         effect='confirmed' if reason == 'exited' else 'unknown',
                         output_chars=sum(min(counts[name], limits[name]) for name in counts))
        invalidated = reconcile_observed_files(getattr(ctx, 'observed_file_hashes', None), ctx.workspace)
        return attach_invalidated_observations(res, invalidated)
    except asyncio.CancelledError:
        raise
    except (ReadError, OSError) as exc:
        err_res = ToolResult(error_payload(exc) if isinstance(exc, ReadError) else {'code': type(exc).__name__},
                             success=False, effect='unknown' if release_attempted else 'none')
        if release_attempted:
            from nova.core.file_observations import (
                attach_invalidated_observations,
                reconcile_observed_files,
            )
            inv = reconcile_observed_files(getattr(ctx, 'observed_file_hashes', None), ctx.workspace)
            err_res = attach_invalidated_observations(err_res, inv)
        return err_res
    finally:
        active_job, job = job, None
        if active_job is not None or (proc is not None and proc.returncode is None):
            await cleanup_aborted_process(proc, active_job)
        tasks = [t for t in [*readers, waiter, cancelled] if t is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if proc is not None:
            await close_process_transports(proc)
        if temp_dir is not None:
            try:
                temp_dir.cleanup()
            except OSError:
                pass


def execution_tools(*, denied_paths=(), capture_factory=None, access_check=None, credential_vault=None, git_evidence=None, session=None):
    def preview(args, ctx):
        if access_check:
            access_check()
        ws = Workspace(ctx, denied_paths, threading.Event())
        cwd = ws.target(args.get('cwd', '.'), write=True)
        if not cwd.is_dir():
            raise ValueError('not_directory')
        credentials = None
        if args.get('credential_env'):
            if credential_vault is None:
                raise ValueError('credential_vault_unavailable')
            credentials = credential_vault._execution_bindings(args['credential_env'])
        return {'credentials': credentials, 'cwd': ws.relative(cwd), 'type': args.get('type', 'python'),
                'script': args['script'], 'timeout': args.get('timeout', 60),
                'warning': 'Host code execution, NOT a sandbox; may affect resources outside workspace.'}

    async def code_run(args, ctx):
        # Approval/reviewer callbacks may yield after tool hooks have run.
        if access_check:
            try:
                access_check()
            except ValueError as exc:
                return ToolResult({'code': 'execution_access_revoked', 'message': str(exc)},
                                  success=False, effect='none')
        from nova.project.git import snapshot

        async def evidence_snapshot():
            try:
                return await asyncio.to_thread(snapshot, ctx.workspace)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                # Optional inspection must not prevent execution or mask its
                # result. This deliberately cannot match a validation snapshot.
                return {'code': 'git_inspection_unavailable',
                        'error_type': type(exc).__name__, 'message': str(exc)[:500]}

        collect_git = (git_evidence() if callable(git_evidence) else git_evidence) if git_evidence is not None else True
        before = await evidence_snapshot() if collect_git else None
        result = await execute_code(args, ctx, denied_paths, capture_factory, credential_vault, session=session)
        receipt = {'version': 1, 'exit_code': result.content.get('exit_code')}
        if before is not None:
            after = await evidence_snapshot()
            receipt['git_evidence'] = {'before': before, 'after': after}
        return replace(result, receipt=receipt)

    powershell = 'available' if _executable('powershell') else 'unavailable'
    tools = [Tool('code_run', code_run, requires_approval=True, preview=preview,
        description=(
        f'Run Python (default UTF-8; uses project .venv) or PowerShell (NoProfile) in foreground; '
        f'defaults cwd=workspace, timeout=60s (max 900s). PowerShell {powershell} at tool initialization.'),
        schema={'type': 'object', 'properties': {
            'script': {'type': 'string', 'minLength': 1, 'maxLength': 60000},
            'type': {'enum': ['python', 'powershell']},
            'python_env': {'enum': ['auto', 'project', 'nova']},
            'cwd': {'type': 'string', 'maxLength': 512},
            'summary': {'type': 'string', 'maxLength': 60, 'description': 'Short intent label.'},
            'credential_env': {'type': 'object', 'minProperties': 1, 'maxProperties': 32,
                'description': 'Map env var name to credential:// ref.',
                'propertyNames': {'pattern': '^[A-Za-z_][A-Za-z0-9_]{0,63}$'},
                'additionalProperties': {'type': 'string', 'pattern': '^credential://[a-z][a-z0-9_-]{0,63}/[a-z][a-z0-9_-]{0,63}$'}},
            'timeout': {'type': 'number', 'minimum': 0.1, 'maximum': 900}},
            'required': ['script'], 'additionalProperties': False},
        guidance=('按耗时估算 timeout（轻脚本 30-60s，编译/测试 180-600s）；勿在 code_run 启脱离进程（长服务激活 background 用 bg_start）；'
                  '仅打结论或必要尾部（超长归档用 output_read）；重试前先核验现场。',))]

    return bind_tools(tools, 'code_execution')
