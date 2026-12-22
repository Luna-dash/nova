"""Small bidirectional ACP JSON-RPC transport; no shell, token scraping or auto login."""
import asyncio
import json
import logging
import subprocess
import sys
from collections.abc import Awaitable, Callable

from nova.tools.windows_job import WindowsJob

_LOG = logging.getLogger(__name__)


class AcpError(RuntimeError):
    pass


class AcpClient:
    def __init__(self, on_notification: Callable[[str, dict], None],
                 on_request: Callable[[str, dict], Awaitable[dict]], on_exit):
        self.on_notification, self.on_request, self.on_exit = on_notification, on_request, on_exit
        self.process = None
        self._job: WindowsJob | None = None
        self.pending = {}
        self.handlers = set()
        self.serial = 0
        self.writer_lock = asyncio.Lock()
        self.reader = self.stderr = None
        self.closing = False

    async def start(self, command, cwd):
        if self.process is not None:
            raise AcpError('ACP already started')
        if not command or not all(isinstance(x, str) and x for x in command):
            raise ValueError('Invalid ACP command')
        kwargs = {
            'cwd': cwd,
            'stdin': asyncio.subprocess.PIPE,
            'stdout': asyncio.subprocess.PIPE,
            'stderr': asyncio.subprocess.PIPE,
            'limit': 4 * 1024 * 1024,
        }
        if sys.platform == 'win32':
            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
        self.process = await asyncio.create_subprocess_exec(*command, **kwargs)
        job = WindowsJob()
        if job.assign(self.process.pid):
            self._job = job
        else:
            job.close()
        self.reader = asyncio.create_task(self._read())
        self.stderr = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self):
        # Never persist raw stderr: providers can emit credentials and authorization URLs.
        while await self.process.stderr.read(8192):
            pass

    async def write(self, packet, *, queued=None):
        if self.closing or not self.process or self.process.returncode is not None:
            raise AcpError('ACP is disconnected')
        data = (json.dumps(dict(jsonrpc='2.0', **packet), ensure_ascii=False) + '\n').encode()
        async with self.writer_lock:
            self.process.stdin.write(data)
            if queued is not None:
                queued.set()
            await self.process.stdin.drain()

    async def request(self, method, params, timeout=30, *, queued=None):
        self.serial += 1
        ident = self.serial
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        try:
            await self.write(dict(id=ident, method=method, params=params), queued=queued)
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(ident, None)

    async def notify(self, method, params):
        await self.write(dict(method=method, params=params))

    async def _respond(self, packet):
        try:
            result = await self.on_request(packet['method'], packet.get('params', {}))
            reply = dict(id=packet['id'], result=result)
        except asyncio.CancelledError:
            return
        except Exception:
            reply = dict(id=packet['id'], error=dict(code=-32601, message='Unsupported or rejected client request'))
        try:
            await self.write(reply)
        except (AcpError, OSError):
            pass

    async def _read(self):
        reason = 'ACP process disconnected'
        try:
            while line := await self.process.stdout.readline():
                packet = json.loads(line)
                if not isinstance(packet, dict) or packet.get('jsonrpc') != '2.0':
                    raise AcpError('Invalid ACP packet')
                if 'method' in packet:
                    if 'id' in packet:
                        if len(self.handlers) >= 32:
                            raise AcpError('Too many ACP client requests')
                        task = asyncio.create_task(self._respond(packet))
                        self.handlers.add(task)
                        task.add_done_callback(self.handlers.discard)
                    else:
                        try:
                            self.on_notification(packet['method'], packet.get('params', {}))
                        except Exception:
                            _LOG.warning('ACP notification handler failed for %s', packet.get('method'), exc_info=True)
                elif (future := self.pending.get(packet.get('id'))) is not None and not future.done():
                    if 'error' in packet:
                        # Expose code only, not provider-controlled messages with possible secrets.
                        future.set_exception(AcpError(f"ACP request failed ({packet['error'].get('code')})"))
                    else:
                        future.set_result(packet.get('result', {}))
        except asyncio.CancelledError:
            return
        except Exception as exc:
            reason = f'ACP transport failed ({type(exc).__name__})'
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(AcpError(reason))
            if not self.closing:
                self.on_exit(reason)

    async def close(self):
        if self.closing:
            return
        self.closing = True
        for future in self.pending.values():
            if not future.done():
                future.set_exception(AcpError('ACP closed'))
        tasks = [x for x in [self.reader, self.stderr, *self.handlers] if x]
        for task in tasks:
            task.cancel()
        if self.process:
            if self.process.stdin:
                self.process.stdin.close()
            if self._job is not None:
                self._job.close()
                self._job = None
            if self.process.returncode is None:
                try:
                    self.process.terminate()
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except asyncio.TimeoutError:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
                await self.process.wait()
        elif self._job is not None:
            self._job.close()
            self._job = None
        await asyncio.gather(*tasks, return_exceptions=True)
