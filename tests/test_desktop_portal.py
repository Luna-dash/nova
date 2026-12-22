import asyncio
from types import SimpleNamespace

import pytest

from nova.desktop import DesktopBridge
from nova.remote_desktop import DesktopPortal, PortalError
from nova.store.sqlite import Store


def test_portal_uses_desktop_session_and_receipts(tmp_path):
    async def scenario():
        home = tmp_path / 'home'
        home.mkdir()
        store = Store(home / 'state.db')
        bridge = DesktopBridge(store, SimpleNamespace(home=home), demo=True)
        portal = DesktopPortal(bridge)

        async def request(method, path, **body):
            return await portal.request(method, '/api/' + path, body, 'test-owner')

        async def wait_idle(sid):
            async with asyncio.timeout(5):
                while bridge.busy(sid):
                    await asyncio.sleep(.01)

        try:
            assert await request('GET', 'sessions') == {'items': []}
            created = await request('POST', 'sessions', request_id='create')
            assert await request('POST', 'sessions', request_id='create') == created
            sid = created['id']
            base = f'sessions/{sid}'
            listed = (await request('GET', 'sessions'))['items']
            assert [row['id'] for row in listed] == [sid]
            assert 'workspace' not in listed[0]
            first = await request('POST', base + '/runs', text='portal hello', request_id='send', upload_ids=[])
            assert first['status'] == 'running'
            await wait_idle(sid)
            assert (await request('GET', base + '/runtime'))['run_id']
            await request('POST', base + '/runs', text='portal hello', request_id='send')
            await bridge.handle(dict(op='send', session=sid, text='desktop hello'))
            await wait_idle(sid)
            history = await request('GET', base + '/messages')
            assert [row['content'] for row in history['items'] if row['role'] == 'user'] == ['portal hello', 'desktop hello']
            assistant_items = [row['content'] for row in history['items'] if row['role'] == 'assistant']
            assert len(assistant_items) >= 2 and all(isinstance(x, str) and x.strip() for x in assistant_items)
            assert (await request('GET', base + '/progress'))['runtime']['status'] == 'idle'
            assert (await request('POST', base + '/abort'))['status'] == 'idle'
            page = await request('GET', base + '/messages?limit=1')
            assert page['has_more']
            previous = await request('GET', base + f"/messages?limit=1&before={page['next_before']}")
            assert previous['items'][0]['ordinal'] < page['items'][0]['ordinal']
            for method, path, body, status in [
                ('POST', 'sessions', dict(request_id='project', project_id='local'), 403),
                ('POST', base + '/runs', dict(request_id='attachment', text='no', upload_ids=['id']), 400),
                ('POST', base + '/approve', {}, 400),
                ('POST', base + '/approve', dict(id='missing', decision='once'), 409),
                ('GET', 'sessions/missing/messages', {}, 404),
                ('POST', base + '/runs', dict(request_id='send', text='changed'), 409),
            ]:
                with pytest.raises(PortalError) as error:
                    await request(method, path, **body)
                assert error.value.status == status
        finally:
            await bridge.close()
            store.close()

    asyncio.run(scenario())
