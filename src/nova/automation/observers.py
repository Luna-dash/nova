"""Bounded process runner for trusted (not sandboxed) observers."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

from nova.tools.execution import stop_tree
from nova.tools.windows_job import WindowsJob


async def observe(spec, workspace, action='check', context=None, timeout=10):
    root = Path(workspace).resolve()
    path = (root / spec['path']).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Observer must be inside the task workspace')
    request = {'kind': spec['kind'], 'path': str(path), 'prompt': spec['prompt'],
               'action': action, 'context': context or {}}
    worker = Path(__file__).with_name('worker.py')
    proc = await asyncio.create_subprocess_exec(
        sys.executable, '-I', '-X', 'utf8', str(worker), cwd=root,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt'
           else {'start_new_session': True}))
    job = None
    readers = []
    try:
        if os.name == 'nt':
            job = WindowsJob()
            job.assign(proc.pid)
        async def drain(stream):
            kept = bytearray()
            while chunk := await stream.read(8192):
                kept.extend(chunk)
                if len(kept) > 64000:
                    raise ValueError('Observer output exceeds 64 KB')
            return bytes(kept)
        readers = [asyncio.create_task(drain(proc.stdout)), asyncio.create_task(drain(proc.stderr))]
        async with asyncio.timeout(timeout):
            proc.stdin.write(json.dumps(request).encode('utf-8'))
            await proc.stdin.drain()
            proc.stdin.close()
            output, error = await asyncio.gather(*readers)
            await proc.wait()
        if proc.returncode:
            raise ValueError('Observer failed: ' + error.decode('utf-8', errors='replace')[-2000:])
        result = json.loads(output)
        if action == 'check' and result is not None:
            if (not isinstance(result, dict) or not isinstance(result.get('event_key'), str)
                    or not 1 <= len(result['event_key']) <= 512
                    or not isinstance(result.get('prompt'), str) or not 1 <= len(result['prompt']) <= 16000):
                raise ValueError('check must return None or {event_key, prompt, evidence?}')
        return result
    finally:
        if job:
            job.close()
        await stop_tree(proc)
        await proc.wait()
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
