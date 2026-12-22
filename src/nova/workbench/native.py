"""Desktop-owned NOVA adapter. No ACP or workbench concepts enter the agent core."""
from typing import Protocol


class NativeAgent(Protocol):
    async def create(self, workspace: str) -> str: ...
    async def send(self, session: str, text: str) -> str | None: ...
    async def stop(self, session: str, input_id: str | None = None) -> None: ...
    def snapshot(self, session: str, input_id: str | None = None) -> dict: ...
    def busy(self, session: str, input_id: str | None = None) -> bool: ...


class DesktopNativeAgent:
    def __init__(self, bridge):
        self.bridge = bridge

    async def _call(self, v2_op: str, legacy_op: str, args: dict):
        runtime = getattr(self.bridge, 'bridge_runtime', None)
        if runtime is not None:
            return await runtime.call(v2_op, args)
        return await self.bridge.handle({'op': legacy_op, **args})

    async def create(self, workspace):
        result = await self._call('sessions.create', 'create', {'workspace': workspace})
        return result['session']['id']

    async def send(self, session, text):
        receipt = await self._call('sessions.send', 'send', {'session': session, 'text': text})
        return receipt['input_id']

    async def stop(self, session, input_id=None):
        if self.busy(session, input_id):
            await self._call('sessions.stop', 'stop', {'session': session})

    def snapshot(self, session, input_id=None):
        # A user can continue the helper session independently. Never share that later turn.
        snap = self.bridge.snapshot(session)
        if input_id is None:
            # Pre-receipt workbenches always created a new session for each helper.
            first = next((i for i in self.bridge.store.inputs(session) if i['kind'] == 'task'), None)
            run = first and first['run_id']
        else:
            run = self.bridge.store.input(session, input_id)['run_id']
        return {
            'runs': self.bridge.store.run_briefs(session, [run]) if run else [],
            'messages': [m for m in snap['messages'] if run and m.get('run') == run],
        }

    def busy(self, session, input_id=None):
        if not self.bridge.busy(session):
            return False
        if input_id is None:
            return True
        # A subsequent turn may already be busy before the monitor's next poll.
        entry = self.bridge.store.input(session, input_id)
        if not entry['run_id']:
            return entry['state'] == 'queued'
        runs = self.bridge.store.run_briefs(session, [entry['run_id']])
        return bool(runs and runs[0]['status'] in ('running', 'waiting_user', 'waiting_approval', 'stopping'))
