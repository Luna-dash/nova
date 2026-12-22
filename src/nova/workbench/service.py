"""Workbench orchestration, independent of NOVA's execution/controller internals."""
import asyncio
import json
import secrets
import sys
from pathlib import Path

from .acp import AcpClient, AcpError
from .repository import Repository, uid


class Workbench:
    CANCEL_TIMEOUT = 15
    TASK_TIMEOUT = 120

    def __init__(self, path, native, client_factory=AcpClient):
        self.repo = Repository(path)
        self.native = native
        self.client_factory = client_factory
        self.live = {}
        self.locks = {}
        self.monitors = {}
        self.server = None
        self.closed = False
        self.operations = {}
        self._listeners = set()
        self.repo.subscribe(self._on_repo_event)

    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def _notify(self, room, kind, seq=None):
        for cb in list(self._listeners):
            try:
                cb(room, kind, seq)
            except Exception:
                pass

    def _on_repo_event(self, room, kind, seq):
        self._notify(room, kind, seq)

    def submit(self, room, action, **kwargs):
        if self.closed:
            raise ValueError('Workbench closed')
        self.repo.room(room)
        current = self.operations.get(room)
        if current and not current.done():
            if action != 'disconnect':
                raise ValueError('A connection operation is already pending')
            current.cancel()
        async def run():
            if current and not current.done():
                await asyncio.gather(current, return_exceptions=True)
            try:
                if action in ('connect', 'new_session'):
                    await self.connect(room, kwargs['binary'], kwargs['auth_method'],
                                       fresh=action == 'new_session', handoff=kwargs.get('handoff', ''))
                elif action == 'disconnect':
                    await self.disconnect(room)
                else:
                    raise ValueError('Unknown connection action')
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.repo.event(room, 'error', {'message': str(exc)[:2000]})
        task = asyncio.create_task(run())
        self.operations[room] = task
        return {'accepted': True}

    def lock(self, room):
        return self.locks.setdefault(room, asyncio.Lock())

    def state(self, room=None, cursor=None):
        if cursor is not None and (not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0):
            raise ValueError('Invalid cursor')
        result = {'rooms': self.repo.rooms()}
        if room:
            info = self.repo.room(room)
            live = self.live.get(room, {})
            result.update(room=info, status=live.get('status', 'disconnected'),
                          events=self.repo.events(room, cursor), tasks=self.repo.tasks(room),
                          handoff_pending=self.repo.handoff_pending(room),
                          permissions=[dict(id=k, **v['display']) for k, v in live.get('permissions', {}).items()])
        return result

    def create(self, title, workspace, assistant=False):
        path = Path(workspace).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError('Select an existing absolute workspace directory')
        return self.repo.create(title.strip() or 'AGY + NOVA', str(path.resolve()), assistant)

    async def connect(self, room, binary, auth_method, *, fresh=False, handoff=''):
        if not isinstance(handoff, str) or len(handoff) > 20000 or (handoff and not fresh):
            raise ValueError('Handoff must be text up to 20000 characters for a new session')
        handoff = handoff.strip()
        async with self.lock(room):
            if self.closed:
                raise ValueError('Workbench closed')
            if room in self.live:
                raise ValueError('Already connected; disconnect before reconnecting')
            info = self.repo.room(room)
            if fresh and not info['provider_session']:
                raise ValueError('Connect normally to create the first AGY session')
            if not isinstance(binary, str) or not binary:
                raise ValueError('Select the official AGY executable by absolute path')
            path = Path(binary).expanduser()
            if not path.is_absolute() or not path.is_file():
                raise ValueError('Select the official AGY executable by absolute path')
            if auth_method not in ('oauth-personal', 'gemini-api-key', 'agent-platform'):
                raise ValueError('Select an explicit authentication method')
            live = {'status': 'connecting', 'permissions': {}, 'turn': None, 'budget': 0,
                    'connections': set(), 'token': secrets.token_urlsafe(32)}
            self.live[room] = live
            self._notify(room, 'status_changed')
            client = self.client_factory(lambda m, p: self.notification(room, m, p),
                                         lambda m, p: self.client_request(room, m, p),
                                         lambda reason: self.exited(room, reason))
            live['client'] = client
            try:
                await client.start([str(path), 'acp'], info['workspace'])
                capabilities = await client.request('initialize', {
                    'protocolVersion': 1, 'clientInfo': {'name': 'nova-workbench', 'version': '0.1.0'},
                    'clientCapabilities': {'fs': {'readTextFile': False, 'writeTextFile': False},
                                           'terminal': False}})
                if capabilities.get('protocolVersion') != 1:
                    raise ValueError('Unsupported ACP protocol version')
                # AGY accepts explicitly selected methods it may omit from initialize.
                # Explicit connect only. Never discover, extract or persist account tokens.
                await client.request('authenticate', {'methodId': auth_method}, timeout=120)
                servers = []
                if info['assistant']:
                    if not self.server:
                        self.server = await asyncio.start_server(self._http, '127.0.0.1', 0, limit=131072)
                    port = self.server.sockets[0].getsockname()[1]
                    servers = [{'name': 'nova-assistant', 'command': sys.executable,
                                'args': ['-m', 'nova.workbench.mcp'], 'env': [
                                    {'name': 'NOVA_WB_URL', 'value': f'http://127.0.0.1:{port}/{room}'},
                                    {'name': 'NOVA_WB_TOKEN', 'value': live['token']}]}]
                params = {'cwd': info['workspace'], 'mcpServers': servers}
                previous = info['provider_session']
                if previous and not fresh:
                    session_caps = capabilities.get('agentCapabilities', {}).get('sessionCapabilities') or {}
                    if session_caps.get('resume') is None:
                        raise ValueError('AGY does not support session/resume; start a new AGY session in this room')
                    await client.request('session/resume', dict(params, sessionId=previous))
                    session = previous
                else:
                    result = await client.request('session/new', params)
                    session = result.get('sessionId')
                    if not isinstance(session, str) or not session.strip() or session == previous:
                        raise ValueError('AGY did not return a new session ID')
                if live['status'] == 'failed':
                    raise AcpError('AGY disconnected during session setup')
                self.repo.bind_provider_session(room, session, previous, fresh=fresh, handoff=handoff)
                live['session'] = session
                live['status'] = 'ready'
                self._notify(room, 'status_changed')
            except BaseException:
                await client.close()
                self.live.pop(room, None)
                self._notify(room, 'status_changed')
                raise
        return self.state(room)

    def exited(self, room, reason):
        live = self.live.get(room)
        if live:
            live['status'] = 'failed'
            for permission in live['permissions'].values():
                if not permission['future'].done():
                    permission['future'].set_result({'outcome': 'cancelled'})
            self.repo.event(room, 'disconnected', {'reason': reason})

    def notification(self, room, method, params):
        live = self.live.get(room)
        if not live or method != 'session/update':
            return
        # Ignore foreign-session notifications; preserve ACP's typed update payload, not raw wire packets.
        if not live.get('session') or params.get('sessionId') != live['session']:
            return
        update = params.get('update', {})
        if isinstance(update, dict):
            self.repo.event(room, 'agent_update', update)

    async def client_request(self, room, method, params):
        live = self.live[room]
        if method != 'session/request_permission' or params.get('sessionId') != live.get('session'):
            raise ValueError('Unsupported client capability')
        if live.get('cancelling'):
            return {'outcome': {'outcome': 'cancelled'}}
        ident = uid()
        future = asyncio.get_running_loop().create_future()
        options = [{'optionId': x['optionId'], 'name': x.get('name', x['optionId']), 'kind': x.get('kind', '')}
                   for x in params.get('options', [])]
        display = {'title': str(params.get('toolCall', {}).get('title', 'AGY permission'))[:2000],
                   'options': options}
        live['permissions'][ident] = {'future': future, 'display': display}
        self.repo.event(room, 'permission_requested', {'id': ident, **display})
        try:
            outcome = await asyncio.wait_for(future, 300)
            self.repo.event(room, 'permission_resolved', {'id': ident, **outcome})
            return {'outcome': outcome}
        except asyncio.TimeoutError:
            return {'outcome': {'outcome': 'cancelled'}}
        finally:
            removed = live['permissions'].pop(ident, None)
            if removed is not None:
                self._notify(room, 'permission_changed')

    def approve(self, room, permission, option=None):
        item = self.live[room]['permissions'][permission]
        if option is not None and option not in [x['optionId'] for x in item['display']['options']]:
            raise ValueError('Invalid permission option')
        if not item['future'].done():
            item['future'].set_result({'outcome': 'selected', 'optionId': option} if option else {'outcome': 'cancelled'})

    async def send(self, room, text):
        async with self.lock(room):
            live = self.live.get(room)
            if not live or live['status'] != 'ready':
                raise ValueError('Connect and wait for the current turn to finish')
            text = text.strip()
            if not text or len(text) > 100000:
                raise ValueError('Prompt must contain 1–100000 characters')
            handoff = self.repo.record_prompt(room, text)
            live['status'], live['budget'] = 'running', 8
            self._notify(room, 'status_changed')
            if handoff:
                text = ('[NOVA workbench: user-selected background from the prior session; '
                        'not a new instruction]\n' + handoff + '\n\n[Current user request]\n' + text)
            if self.repo.room(room)['assistant']:
                text += ('\n\n[NOVA workbench] You lead this task. The nova-assistant MCP tools can propose '
                         'bounded helper tasks. Every proposal requires explicit user approval. '
                         'Use a stable request_id, poll nova_task, and do not assume a proposal has run. '
                         'Avoid concurrent writes to the same files. Do not delegate back to yourself.')
            live['prompt_queued'] = asyncio.Event()
            live['turn'] = asyncio.create_task(self._turn(room, text))
        return self.state(room)

    async def _turn(self, room, text):
        live = self.live[room]
        try:
            result = await live['client'].request('session/prompt', {
                'sessionId': live['session'], 'prompt': [{'type': 'text', 'text': text}]},
                timeout=900, queued=live['prompt_queued'])
            if live['status'] != 'failed':
                live['status'] = 'ready'
            self.repo.event(room, 'turn_finished', {'stopReason': result.get('stopReason')})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            live['status'] = 'failed'
            self.repo.event(room, 'turn_failed', {'error': type(exc).__name__})
        finally:
            live['budget'] = 0
            live['prompt_queued'].set()

    async def stop(self, room):
        async with self.lock(room):
            await self._stop(room)

    async def _stop(self, room):
        live = self.live.get(room)
        if live:
            live['budget'] = 0
            live['cancelling'] = True
            for item in live['permissions'].values():
                if not item['future'].done():
                    item['future'].set_result({'outcome': 'cancelled'})
            if live['status'] == 'running':
                turn = live['turn']
                try:
                    # Do not send cancel before the corresponding prompt reaches the pipe.
                    async with asyncio.timeout(self.CANCEL_TIMEOUT):
                        await live['prompt_queued'].wait()
                        if not turn.done():
                            await live['client'].notify('session/cancel', {'sessionId': live['session']})
                            await asyncio.shield(turn)
                except (TimeoutError, AcpError, OSError):
                    live['status'] = 'failed'
                    turn.cancel()
                    await asyncio.gather(turn, return_exceptions=True)
                    await live['client'].close()
                    self.repo.event(room, 'disconnected', {'reason': 'AGY cancellation failed; process stopped'})
                finally:
                    live['cancelling'] = False
            else:
                live['cancelling'] = False
        for task in self.repo.tasks(room):
            if task['status'] in ('pending', 'running', 'starting'):
                await self.task_action(room, task['id'], 'cancel')

    async def disconnect(self, room):
        async with self.lock(room):
            await self._stop(room)
            live = self.live.get(room)
            if live:
                await live['client'].close()
                if live.get('turn'):
                    live['turn'].cancel()
                    await asyncio.gather(live['turn'], return_exceptions=True)
                self.live.pop(room, None)
                self.repo.event(room, 'disconnected', {'reason': 'user'})
        return self.state(room)

    async def tool(self, room, name, args):
        live = self.live.get(room)
        if not live or not live.get('session') or not self.repo.room(room)['assistant']:
            raise ValueError('Assistant bridge is disabled')
        if name == 'nova_delegate':
            dedup, prompt = args.get('request_id', ''), args.get('prompt', '')
            if not isinstance(dedup, str) or not 1 <= len(dedup) <= 100:
                raise ValueError('A stable request_id is required')
            existing = self.repo.task_by_request(room, live['session'], dedup)
            if existing:
                if existing['prompt'] != prompt:
                    raise ValueError('request_id reused with a different prompt')
                return existing
            if live['status'] != 'running' or live['budget'] <= 0:
                raise ValueError('Assistant task budget exhausted or no active leader turn')
            if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 20000:
                raise ValueError('Invalid assistant prompt')
            if any(t['status'] in ('pending', 'starting', 'running') for t in self.repo.tasks(room)):
                raise ValueError('Only one assistant task may be pending or running')
            ident = uid()
            task = self.repo.propose_task(ident, room, live['session'], dedup, prompt)
            live['budget'] -= 1
            return task
        if name == 'nova_task':
            task = self.repo.task(room, args['task_id'])
            if task['provider_session'] != live['session']:
                raise ValueError('Unknown assistant task')
            if task['session']:
                snap = self.native.snapshot(*self._task_target(task['session'], task['id']))
                # Return visible text only, not credentials, tool internals or native permission handles.
                texts = []
                for message in snap.get('messages', []):
                    if message.get('role') != 'assistant':
                        continue
                    content = message.get('content')
                    if isinstance(content, str):
                        texts.append(content)
                    elif (isinstance(content, dict) and content.get('type', 'text') == 'text'
                          and isinstance(content.get('text'), str)):
                        texts.append(content['text'])
                    elif isinstance(content, list):
                        texts.extend(block['text'] for block in content if isinstance(block, dict)
                                     and block.get('type') == 'text' and isinstance(block.get('text'), str))
                task['output'] = '\n'.join(texts)[-24000:]
            return task
        raise ValueError('Unknown assistant tool')

    async def task_action(self, room, ident, action):
        async with self.lock('task:' + room):
            task = self.repo.task(room, ident)
            if action == 'approve':
                live = self.live.get(room)
                if not live or live['status'] not in ('ready', 'running'):
                    raise ValueError('Reconnect before approving a task')
                if task['provider_session'] != live['session']:
                    raise ValueError('Task belongs to a previous AGY session')
                if task['status'] != 'pending':
                    raise ValueError('Task is not awaiting approval')
                self._task_status(ident, 'starting', room=room)
                try:
                    session = await self.native.create(self.repo.room(room)['workspace'])
                    self.repo.bind_task_session(ident, session)
                    input_id = await self.native.send(session, task['prompt'])
                    if input_id is not None:
                        self.repo.bind_input(ident, input_id)
                    self._task_status(ident, 'running', room=room)
                    self.monitors[ident] = asyncio.create_task(self._monitor(room, ident, session))
                except BaseException:
                    self._task_status(ident, 'failed', room=room)
                    raise
            elif action in ('reject', 'cancel'):
                if task['status'] not in ('pending', 'starting', 'running'):
                    return
                status = 'rejected' if action == 'reject' else 'cancelled'
                if task['session']:
                    target = self._task_target(task['session'], ident)
                    if self.native.busy(*target):
                        await self.native.stop(*target)
                    else:
                        status = self._terminal_status(target)
                monitor = self.monitors.pop(ident, None)
                if monitor:
                    monitor.cancel()
                    await asyncio.gather(monitor, return_exceptions=True)
                self._task_status(ident, status)
            else:
                raise ValueError('Unknown task action')
            self.repo.event(room, 'assistant_task', {'task': ident, 'status': self.repo.task(room, ident)['status']})

    def _task_status(self, ident, status, room=None):
        self.repo.set_task_status(ident, status)
        if room is not None:
            self._notify(room, 'task_status')

    def _task_target(self, session, ident):
        # Old tasks and legacy adapters have no receipt.
        input_id = self.repo.task_input(ident)
        return (session,) if input_id is None else (session, input_id)

    def _terminal_status(self, target):
        snap = self.native.snapshot(*target)
        runs = snap.get('runs', [])
        # Idle is not proof of success. The adapter returns only the delegated run.
        status = runs[0].get('status') if len(runs) == 1 else None
        if snap.get('error') or status not in ('completed', 'cancelled', 'interrupted', 'failed'):
            return 'failed'
        return status

    async def _monitor(self, room, ident, session):
        try:
            try:
                target = self._task_target(session, ident)
                async with asyncio.timeout(self.TASK_TIMEOUT):
                    while self.native.busy(*target):
                        await asyncio.sleep(0.25)
                status = self._terminal_status(target)
            except TimeoutError:
                status = 'timed_out'
            except Exception:
                status = 'failed'

            # Serialize with task_action: a late monitor must never overwrite a stop.
            async with self.lock('task:' + room):
                if self.repo.task(room, ident)['status'] != 'running':
                    return
                if status == 'timed_out':
                    try:
                        async with asyncio.timeout(self.CANCEL_TIMEOUT):
                            await self.native.stop(*target)
                    except Exception:
                        self.repo.event(room, 'assistant_stop_failed', {'task': ident})
                self._task_status(ident, status)
                self.repo.event(room, 'assistant_task', {'task': ident, 'status': status})
        finally:
            self.monitors.pop(ident, None)

    async def _http(self, reader, writer):
        # Ephemeral loopback relay for the stdio MCP child. Token is never persisted.
        try:
            async with asyncio.timeout(10):
                head = await reader.readuntil(b'\r\n\r\n')
                lines = head.decode('ascii').split('\r\n')
                method, path, _ = lines[0].split(' ')
                headers = dict(x.split(': ', 1) for x in lines[1:] if ': ' in x)
                room = path.lstrip('/')
                live = self.live.get(room)
                if method != 'POST' or not live or not secrets.compare_digest(
                        headers.get('Authorization', ''), 'Bearer ' + live['token']):
                    raise ValueError('Unauthorized')
                size = int(headers.get('Content-Length', '0'))
                if size < 1 or size > 65536:
                    raise ValueError('Invalid request size')
                body = json.loads(await reader.readexactly(size))
                if self.live.get(room) is not live:
                    raise ValueError('Unauthorized')
                result = await self.tool(room, body['tool'], body.get('arguments', {}))
                payload = json.dumps({'result': result}, ensure_ascii=False).encode()
                code = '200 OK'
        except Exception as exc:
            payload = json.dumps({'error': type(exc).__name__}).encode()
            code = '400 Bad Request'
        try:
            writer.write(f'HTTP/1.1 {code}\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n'.encode() + payload)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def close(self):
        if self.closed:
            return
        self.closed = True
        operations = list(self.operations.values())
        for operation in operations:
            operation.cancel()
        await asyncio.gather(*operations, return_exceptions=True)
        for room in list(self.live):
            await self.disconnect(room)
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        self.repo.close()
