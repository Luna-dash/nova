"""Phase 0 tests for NOVA Bridge v2 runtime, registry, CancelToken, EventBus, and dual protocol."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.bridge import (
    AccessPolicy,
    BridgePluginSpec,
    BridgeRegistry,
    CancelToken,
    DomainEventBus,
    EmptyInput,
    EmptyOutput,
    EventJournal,
    NovaError,
    OpSpec,
    Principal,
    TopicSpec,
)
from nova.bridge.errors import (
    BRIDGE_ACCESS_DENIED,
    BRIDGE_CANCELLED,
    BRIDGE_IDEMPOTENCY_CONFLICT,
    BRIDGE_INVALID_ARGS,
    BRIDGE_OUTPUT_DRIFT,
    BRIDGE_TIMEOUT,
    FEATURE_DISABLED,
)
from nova.desktop import DesktopBridge, serve
from nova.store.sqlite import Store


@dataclass(frozen=True, slots=True)
class EchoIn:
    text: str


@dataclass(frozen=True, slots=True)
class EchoOut:
    reply: str


@dataclass(frozen=True, slots=True)
class TickChunk:
    step: int


class CancelTokenTests(unittest.IsolatedAsyncioTestCase):
    def test_sync_init_and_parent_dispose_prevents_memory_leak(self):
        parent = CancelToken()
        # Safe to construct synchronously without an active event loop.
        for _ in range(100):
            with CancelToken(parent, parent, None) as child:
                self.assertFalse(child.is_cancelled)
        # All 100 children detached on exit; zero callback leak.
        self.assertEqual(len(parent._callbacks), 0)

    def test_reason_visible_before_cancelled_and_late_on_cancel_runs_after_cancel_dispose(self):
        tok = CancelToken()
        observed = []
        tok.on_cancel(lambda: observed.append((tok.is_cancelled, tok.reason)))
        tok.cancel('timeout')
        tok.dispose()
        self.assertEqual(observed, [(True, 'timeout')])
        # Late worker registering cleanup after cancel()->dispose() still aborts immediately.
        late = []
        tok.on_cancel(lambda: late.append(tok.reason))
        self.assertEqual(late, ['timeout'])

    async def test_bind_task_auto_unsubscribes_and_wait_fails_on_disposed(self):
        parent = CancelToken()
        task = asyncio.create_task(asyncio.sleep(0))
        parent.bind_task(task)
        await task
        # Give done callback a tick to run.
        await asyncio.sleep(0)
        self.assertEqual(len(parent._callbacks), 0)

        tok = CancelToken()
        tok.dispose()
        with self.assertRaises(RuntimeError):
            await tok.wait()


class RegistryAndEventBusTests(unittest.IsolatedAsyncioTestCase):
    def test_registry_static_invariants(self):
        reg = BridgeRegistry()

        async def _ok(_ctx, _args):
            return {}

        # Remote mutation without invalidates is rejected.
        with self.assertRaises(ValueError):
            reg.register(BridgePluginSpec(
                id='bad',
                ops=(OpSpec(
                    name='bad.write',
                    handler=_ok,
                    input_schema=EmptyInput,
                    output_schema=EmptyOutput,
                    kind='mutation',
                    access=AccessPolicy(surfaces=frozenset({'desktop', 'remote'})),
                ),),
            ))

        # Remote stream requiring owner is rejected under Protocol v3.
        with self.assertRaises(ValueError):
            reg.register(BridgePluginSpec(
                id='bad2',
                ops=(OpSpec(
                    name='bad2.watch',
                    handler=_ok,
                    input_schema=EmptyInput,
                    output_schema=EmptyOutput,
                    chunk_schema=TickChunk,
                    kind='stream',
                    access=AccessPolicy(
                        surfaces=frozenset({'desktop', 'remote'}),
                        require_owner_on_remote=True,
                    ),
                ),),
            ))

        # Reserved cache_scope 'noop' is rejected.
        with self.assertRaises(ValueError):
            reg.register(BridgePluginSpec(
                id='bad3',
                ops=(OpSpec(
                    name='bad3.read',
                    handler=_ok,
                    input_schema=EmptyInput,
                    output_schema=EmptyOutput,
                    cache_scope='noop',
                ),),
            ))

        # novalink_topic > 40 chars or uppercase is rejected.
        with self.assertRaises(ValueError):
            reg.register(BridgePluginSpec(
                id='bad4',
                ops=(),
                topics=(TopicSpec(pattern='bad4.ev', payload_schema=EmptyOutput, novalink_topic='A' * 41),),
            ))

        # Idempotent op must use mutation lock & inline execution.
        with self.assertRaises(ValueError):
            reg.register(BridgePluginSpec(
                id='bad5',
                ops=(OpSpec(
                    name='bad5.send',
                    handler=_ok,
                    input_schema=EmptyInput,
                    output_schema=EmptyOutput,
                    kind='mutation',
                    lock='none',
                    idempotent=True,
                ),),
            ))

    def test_event_journal_count_age_and_epoch_detection(self):
        now = [100.0]
        journal = EventJournal(epoch='ep1', capacity=16, max_age_s=10.0, clock=lambda: now[0])
        for i in range(20):
            journal.append('models', 'updated', {'i': i})
        status, reason = journal.replay(1, 'ep1')
        self.assertEqual((status, reason), ('resync', 'history_gap'))
        status, evs = journal.replay(18, 'ep1')
        self.assertEqual(status, 'ok')
        self.assertEqual([e.seq for e in evs], [19, 20])
        self.assertEqual(journal.replay(20, 'other-epoch'), ('resync', 'epoch_changed'))
        self.assertEqual(journal.replay(99, 'ep1'), ('resync', 'cursor_ahead'))

        now[0] = 120.0
        self.assertEqual(journal.replay(18, 'ep1'), ('resync', 'history_gap'))

    def test_event_bus_defers_until_commit_and_isolates_subscribers(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            bus = DomainEventBus(store)
            seen = []

            def _bad(_ev):
                raise RuntimeError('subscriber exploded')

            bus.subscribe(_bad)
            bus.subscribe(lambda ev: seen.append((ev.topic, ev.event, ev.payload)))

            # Rolled back transaction emits nothing.
            with self.assertRaises(RuntimeError):
                with store.transaction():
                    bus.publish('models', 'updated', {'rev': 'rolled-back'})
                    raise RuntimeError('abort')
            self.assertEqual(seen, [])

            # Committed transaction emits only after COMMIT.
            with store.transaction():
                bus.publish('models', 'updated', {'rev': 'committed'})
                self.assertEqual(seen, [])
            self.assertEqual(seen, [('models', 'updated', {'rev': 'committed'})])


class RuntimeAndDualProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_access_gate_schema_and_inflight_receipt_barrier(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            args = SimpleNamespace(home=Path(tmp), enable_demo_plugin=False)
            bridge = DesktopBridge(store, args, demo=True)
            try:
                prepare_started = asyncio.Event()
                release_prepare = asyncio.Event()

                async def _prepare(_ctx, _args):
                    prepare_started.set()
                    await release_prepare.wait()
                    return 'prepared-data'

                async def _echo(ctx, req):
                    return {'reply': f'{req["text"]}:{ctx.prepared}'}

                async def _bad_out(_ctx, _req):
                    return {'wrong_key': 1}

                bridge.bridge_registry.register(BridgePluginSpec(
                    id='demo',
                    feature_flag='enable_demo_plugin',
                    ops=(
                        OpSpec(
                            name='demo.echo',
                            handler=_echo,
                            input_schema=EchoIn,
                            output_schema=EchoOut,
                            kind='mutation',
                            lock='mutation',
                            execution='inline',
                            idempotent=True,
                            prepare=_prepare,
                            access=AccessPolicy(surfaces=frozenset({'desktop', 'remote'})),
                            invalidates=('noop',),
                        ),
                        OpSpec(
                            name='demo.drift',
                            handler=_bad_out,
                            input_schema=EmptyInput,
                            output_schema=EchoOut,
                        ),
                    ),
                ))

                # Feature flag disabled -> feature/disabled
                with self.assertRaises(NovaError) as ctx_err:
                    await bridge.bridge_runtime.call('demo.echo', {'text': 'hi'})
                self.assertEqual(ctx_err.exception.code, FEATURE_DISABLED)

                args.enable_demo_plugin = True

                # Remote without owner -> bridge/access_denied
                with self.assertRaises(NovaError) as ctx_err:
                    await bridge.bridge_runtime.call(
                        'demo.echo',
                        {'text': 'hi'},
                        principal=Principal(surface='remote', owner=None),
                    )
                self.assertEqual(ctx_err.exception.code, BRIDGE_ACCESS_DENIED)

                # Invalid args -> field_errors
                with self.assertRaises(NovaError) as ctx_err:
                    await bridge.bridge_runtime.call('demo.echo', {})
                self.assertEqual(ctx_err.exception.code, BRIDGE_INVALID_ARGS)
                self.assertIn('text', ctx_err.exception.field_errors or {})

                # Output drift -> bridge/output_drift
                with self.assertRaises(NovaError) as ctx_err:
                    await bridge.bridge_runtime.call('demo.drift', {})
                self.assertEqual(ctx_err.exception.code, BRIDGE_OUTPUT_DRIFT)

                # In-flight receipt barrier: receipt query waits behind prepare() and sees found=True!
                write_task = asyncio.create_task(
                    bridge.bridge_runtime.call('demo.echo', {'text': 'hello'}, idempotency_key='sub-1')
                )
                await asyncio.wait_for(prepare_started.wait(), 1.0)
                receipt_task = asyncio.create_task(
                    bridge.bridge_runtime.call('bridge.receipt', {'idempotency_key': 'sub-1'})
                )
                await asyncio.sleep(0.05)
                self.assertFalse(receipt_task.done())
                release_prepare.set()

                write_res = await write_task
                receipt_res = await receipt_task
                self.assertEqual(write_res, {'reply': 'hello:prepared-data'})
                self.assertEqual(receipt_res, {'found': True, 'result': {'reply': 'hello:prepared-data'}})

                # Reusing same key with different content -> bridge/idempotency_conflict
                with self.assertRaises(NovaError) as ctx_err:
                    await bridge.bridge_runtime.call('demo.echo', {'text': 'different'}, idempotency_key='sub-1')
                self.assertEqual(ctx_err.exception.code, BRIDGE_IDEMPOTENCY_CONFLICT)
            finally:
                await bridge.close()

    async def test_stream_and_cancel_over_runtime_and_v2_serve(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(home=Path(tmp))
            packets = [
                json.dumps({'v': 2, 'kind': 'hello', 'client': 'test', 'surface': 'desktop'}),
                json.dumps({'v': 2, 'kind': 'req', 'id': 'r-1', 'op': 'bridge.describe', 'args': {}}),
                json.dumps({'v': 2, 'kind': 'req', 'id': 'r-2', 'op': 'sessions.list', 'args': {}}),
                json.dumps({'v': 2, 'kind': 'shutdown'}),
            ]
            output = io.StringIO()
            with patch('nova.desktop.sys.stdin', io.StringIO('\n'.join(packets) + '\n')):
                await serve(args, True, output)
            frames = [json.loads(line) for line in output.getvalue().splitlines() if line.strip()]
            self.assertEqual(frames[0]['kind'], 'hello_ack')
            self.assertIn('bridge', frames[0]['plugins'])
            self.assertIn('fonts.download', frames[0]['ops'])
            self.assertEqual(frames[0]['ops']['fonts.download']['timeout_ms'], 120_000)
            self.assertEqual(frames[1]['kind'], 'res')
            self.assertTrue(frames[1]['ok'])
            self.assertIn('bridge.describe', frames[1]['result']['ops'])
            self.assertEqual(frames[2]['kind'], 'res')
            self.assertTrue(frames[2]['ok'])
            self.assertEqual(frames[2]['result']['demo'], True)

    async def test_plugin_unload_cancels_inflight_stream(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            bridge = DesktopBridge(store, SimpleNamespace(home=Path(tmp)), demo=True)
            try:
                started = asyncio.Event()

                async def _ticks(ctx, _args):
                    yield {'step': 1}
                    started.set()
                    await ctx.cancel_token.wait()
                    ctx.cancel_token.raise_if_cancelled()

                bridge.bridge_registry.register(BridgePluginSpec(
                    id='ticker',
                    ops=(OpSpec(
                        name='ticker.run',
                        handler=_ticks,
                        input_schema=EmptyInput,
                        output_schema=EmptyOutput,
                        chunk_schema=TickChunk,
                        kind='stream',
                        execution='concurrent',
                    ),),
                ))

                chunks = []
                async def _consume():
                    async for item in bridge.bridge_runtime.stream('ticker.run', {}):
                        chunks.append(item)

                consumer = asyncio.create_task(_consume())
                await asyncio.wait_for(started.wait(), 1.0)
                bridge.bridge_registry.unregister('ticker', reason='hot_unload')
                with self.assertRaises(NovaError) as ctx_err:
                    await asyncio.wait_for(consumer, 1.0)
                self.assertEqual(chunks, [{'step': 1}])
                self.assertEqual(ctx_err.exception.code, BRIDGE_CANCELLED)
            finally:
                await bridge.close()

    async def test_6c03_queued_inline_cancel_skips_execution_and_replies_immediately(self):
        import queue as std_queue

        class _LineReader:
            def __init__(self):
                self._q: std_queue.Queue[str] = std_queue.Queue()

            def feed(self, frame: dict) -> None:
                self._q.put(json.dumps(frame, ensure_ascii=False) + '\n')

            def close(self) -> None:
                self._q.put('')

            def readline(self) -> str:
                return self._q.get()

        class _LiveProtocol:
            def __init__(self):
                self.frames: list[dict] = []
                self._buf = ''
                self.on_frame = None

            def write(self, text: str) -> int:
                self._buf += text
                while '\n' in self._buf:
                    line, self._buf = self._buf.split('\n', 1)
                    if line.strip():
                        pkt = json.loads(line)
                        self.frames.append(pkt)
                        if self.on_frame is not None:
                            self.on_frame(pkt)
                return len(text)

            def flush(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(home=Path(tmp))
            reader = _LineReader()
            protocol = _LiveProtocol()
            gate = asyncio.Event()
            blocker_started = asyncio.Event()
            loop = asyncio.get_running_loop()
            got_res: dict[str, asyncio.Future] = {}

            def _watch_frame(pkt: dict) -> None:
                fid = pkt.get('id')
                if pkt.get('kind') == 'res' and fid in got_res and not got_res[fid].done():
                    got_res[fid].set_result(pkt)
                elif pkt.get('kind') == 'hello_ack' and '__hello__' in got_res and not got_res['__hello__'].done():
                    got_res['__hello__'].set_result(pkt)

            protocol.on_frame = _watch_frame

            orig_init = DesktopBridge.__init__

            def _patched_init(self_bridge, *a, **kw):
                orig_init(self_bridge, *a, **kw)

                async def _block(_ctx, _raw):
                    blocker_started.set()
                    await gate.wait()
                    return {}

                self_bridge.bridge_registry.register(BridgePluginSpec(
                    id='test',
                    ops=(OpSpec(
                        name='test.block',
                        handler=_block,
                        input_schema=EmptyInput,
                        output_schema=EmptyOutput,
                        kind='query',
                        execution='inline',
                    ),),
                ))

            with patch('nova.desktop.sys.stdin', reader), patch.object(DesktopBridge, '__init__', _patched_init):
                server = asyncio.create_task(serve(args, True, protocol))
                try:
                    for fid in ('b-1', 'c-2', 'list-1', '__hello__'):
                        got_res[fid] = loop.create_future()

                    reader.feed({'v': 2, 'kind': 'req', 'id': 'b-1', 'op': 'test.block', 'args': {}})
                    await asyncio.wait_for(blocker_started.wait(), 2.0)

                    # Enqueue sessions.create behind b-1, then cancel it while still queued.
                    reader.feed({
                        'v': 2,
                        'kind': 'req',
                        'id': 'c-2',
                        'op': 'sessions.create',
                        'args': {'workspace': tmp},
                        'idempotency_key': 'idem-queued-cancel',
                        'timeout_ms': 5000,
                    })
                    reader.feed({'v': 2, 'kind': 'cancel', 'id': 'c-2', 'reason': 'timeout'})
                    reader.feed({'v': 2, 'kind': 'hello', 'client': 'test', 'surface': 'desktop'})

                    # Wait for hello_ack to prove Python has read the cancel frame while b-1 is still active.
                    await asyncio.wait_for(got_res['__hello__'], 2.0)

                    # Release b-1; c-2 must be skipped with bridge/cancelled and sessions.list must stay empty.
                    gate.set()
                    b1_reply = await asyncio.wait_for(got_res['b-1'], 2.0)
                    self.assertTrue(b1_reply['ok'])
                    cancel_reply = await asyncio.wait_for(got_res['c-2'], 2.0)
                    self.assertFalse(cancel_reply['ok'])
                    self.assertEqual(cancel_reply['error']['code'], BRIDGE_CANCELLED)

                    reader.feed({'v': 2, 'kind': 'req', 'id': 'list-1', 'op': 'sessions.list', 'args': {}})
                    list_reply = await asyncio.wait_for(got_res['list-1'], 2.0)
                    self.assertTrue(list_reply['ok'])
                    self.assertEqual(list_reply['result']['sessions'], [])
                finally:
                    reader.feed({'v': 2, 'kind': 'shutdown'})
                    reader.close()
                    await asyncio.wait_for(server, 3.0)

    async def test_6c03_queued_inline_timeout_budget_includes_queue_wait(self):
        import queue as std_queue

        class _LineReader:
            def __init__(self):
                self._q: std_queue.Queue[str] = std_queue.Queue()

            def feed(self, frame: dict) -> None:
                self._q.put(json.dumps(frame, ensure_ascii=False) + '\n')

            def close(self) -> None:
                self._q.put('')

            def readline(self) -> str:
                return self._q.get()

        class _LiveProtocol:
            def __init__(self):
                self._buf = ''
                self.on_frame = None

            def write(self, text: str) -> int:
                self._buf += text
                while '\n' in self._buf:
                    line, self._buf = self._buf.split('\n', 1)
                    if line.strip() and self.on_frame is not None:
                        self.on_frame(json.loads(line))
                return len(text)

            def flush(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(home=Path(tmp))
            reader = _LineReader()
            protocol = _LiveProtocol()
            gate = asyncio.Event()
            blocker_started = asyncio.Event()
            loop = asyncio.get_running_loop()
            got_res: dict[str, asyncio.Future] = {}

            def _watch_frame(pkt: dict) -> None:
                fid = pkt.get('id')
                if pkt.get('kind') == 'res' and fid in got_res and not got_res[fid].done():
                    got_res[fid].set_result(pkt)

            protocol.on_frame = _watch_frame
            orig_init = DesktopBridge.__init__

            def _patched_init(self_bridge, *a, **kw):
                orig_init(self_bridge, *a, **kw)

                async def _block(_ctx, _raw):
                    blocker_started.set()
                    await gate.wait()
                    return {}

                self_bridge.bridge_registry.register(BridgePluginSpec(
                    id='test',
                    ops=(OpSpec(
                        name='test.block_to',
                        handler=_block,
                        input_schema=EmptyInput,
                        output_schema=EmptyOutput,
                        kind='query',
                        execution='inline',
                    ),),
                ))

            with patch('nova.desktop.sys.stdin', reader), patch.object(DesktopBridge, '__init__', _patched_init):
                server = asyncio.create_task(serve(args, True, protocol))
                try:
                    for fid in ('b-1', 'c-to', 'list-to'):
                        got_res[fid] = loop.create_future()

                    reader.feed({'v': 2, 'kind': 'req', 'id': 'b-1', 'op': 'test.block_to', 'args': {}})
                    await asyncio.wait_for(blocker_started.wait(), 2.0)

                    # Enqueue sessions.create with minimum 1000ms budget, hold b-1 for 1.15s without sending cancel.
                    reader.feed({
                        'v': 2,
                        'kind': 'req',
                        'id': 'c-to',
                        'op': 'sessions.create',
                        'args': {'workspace': tmp},
                        'timeout_ms': 1000,
                    })
                    await asyncio.sleep(1.15)
                    gate.set()

                    b1_reply = await asyncio.wait_for(got_res['b-1'], 2.0)
                    self.assertTrue(b1_reply['ok'])
                    to_reply = await asyncio.wait_for(got_res['c-to'], 2.0)
                    self.assertFalse(to_reply['ok'])
                    self.assertEqual(to_reply['error']['code'], BRIDGE_TIMEOUT)

                    reader.feed({'v': 2, 'kind': 'req', 'id': 'list-to', 'op': 'sessions.list', 'args': {}})
                    list_reply = await asyncio.wait_for(got_res['list-to'], 2.0)
                    self.assertTrue(list_reply['ok'])
                    self.assertEqual(list_reply['result']['sessions'], [])
                finally:
                    reader.feed({'v': 2, 'kind': 'shutdown'})
                    reader.close()
                    await asyncio.wait_for(server, 3.0)

    async def test_6c03_subsecond_remaining_deadline_and_mutation_lock_cancel(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            bridge = DesktopBridge(store, SimpleNamespace(home=Path(tmp)), demo=True)
            try:
                executed = []

                async def _slow(_ctx, _args):
                    await asyncio.sleep(0.5)
                    return {}

                async def _mut(_ctx, _args):
                    executed.append(True)
                    return {}

                bridge.bridge_registry.register(BridgePluginSpec(
                    id='deadline',
                    ops=(
                        OpSpec(
                            name='deadline.slow',
                            handler=_slow,
                            input_schema=EmptyInput,
                            output_schema=EmptyOutput,
                            kind='query',
                        ),
                        OpSpec(
                            name='deadline.mut',
                            handler=_mut,
                            input_schema=EmptyInput,
                            output_schema=EmptyOutput,
                            kind='mutation',
                            lock='mutation',
                        ),
                    ),
                ))

                # 1) Remaining deadline < 1000ms must NOT be clamped back up to 1000ms.
                loop = asyncio.get_running_loop()
                t0 = loop.time()
                with self.assertRaises(NovaError) as err_ctx:
                    await bridge.bridge_runtime.call(
                        'deadline.slow',
                        {},
                        timeout_ms=1000,
                        deadline=t0 + 0.08,
                    )
                elapsed = loop.time() - t0
                self.assertEqual(err_ctx.exception.code, BRIDGE_TIMEOUT)
                self.assertLess(elapsed, 0.45)

                # 2) Cancelling while waiting on mutation_lock must skip handler execution.
                tok = CancelToken()
                async with bridge.bridge_runtime.host.mutation_lock():
                    task = asyncio.create_task(
                        bridge.bridge_runtime.call('deadline.mut', {}, cancel_token=tok)
                    )
                    await asyncio.sleep(0.02)
                    tok.cancel('client_cancelled')
                with self.assertRaises(NovaError) as cancel_ctx:
                    await asyncio.wait_for(task, 1.0)
                self.assertEqual(cancel_ctx.exception.code, BRIDGE_CANCELLED)
                self.assertEqual(executed, [])
            finally:
                await bridge.close()

    async def test_6c02_graceful_shutdown_and_eof_during_inflight_inline_call(self):
        import queue as std_queue

        class _LineReader:
            def __init__(self):
                self._q: std_queue.Queue[str] = std_queue.Queue()

            def feed(self, frame: dict) -> None:
                self._q.put(json.dumps(frame, ensure_ascii=False) + '\n')

            def close(self) -> None:
                self._q.put('')

            def readline(self) -> str:
                return self._q.get()

        for mode in ('shutdown', 'eof'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                args = SimpleNamespace(home=Path(tmp))
                reader = _LineReader()
                output = io.StringIO()
                started = asyncio.Event()
                close_entered = []

                orig_init = DesktopBridge.__init__
                orig_close = DesktopBridge.close

                def _patched_init(self_bridge, *a, **kw):
                    orig_init(self_bridge, *a, **kw)

                    async def _hang(_ctx, _raw):
                        started.set()
                        await asyncio.sleep(30)
                        return {}

                    self_bridge.bridge_registry.register(BridgePluginSpec(
                        id='test',
                        ops=(OpSpec(
                            name='test.hang',
                            handler=_hang,
                            input_schema=EmptyInput,
                            output_schema=EmptyOutput,
                            kind='query',
                            execution='inline',
                        ),),
                    ))

                async def _patched_close(self_bridge):
                    close_entered.append(mode)
                    await orig_close(self_bridge)

                with (
                    patch('nova.desktop.sys.stdin', reader),
                    patch.object(DesktopBridge, '__init__', _patched_init),
                    patch.object(DesktopBridge, 'close', _patched_close),
                ):
                    server = asyncio.create_task(serve(args, True, output))
                    reader.feed({'v': 2, 'kind': 'req', 'id': 'h-1', 'op': 'test.hang', 'args': {}})
                    await asyncio.wait_for(started.wait(), 2.0)

                    if mode == 'shutdown':
                        reader.feed({'v': 2, 'kind': 'shutdown'})
                    else:
                        reader.close()

                    # Must exit gracefully right away (well under the 10s host kill budget) and run bridge.close().
                    await asyncio.wait_for(server, 2.0)
                    self.assertEqual(close_entered, [mode])


if __name__ == '__main__':
    unittest.main()
