"""Deterministic BridgeRuntime execution pipeline with idempotency barrier & streaming."""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import hashlib
import inspect
import json
import sys
from typing import Any, AsyncIterator, Awaitable, Callable, Literal

from nova.bridge.cancel import CancelToken
from nova.bridge.errors import (
    BRIDGE_ACCESS_DENIED,
    BRIDGE_CANCELLED,
    BRIDGE_CONCURRENCY_LIMIT,
    BRIDGE_DUPLICATE_INFLIGHT,
    BRIDGE_IDEMPOTENCY_CONFLICT,
    BRIDGE_INVALID_ARGS,
    BRIDGE_TIMEOUT,
    BRIDGE_UNKNOWN_OP,
    FEATURE_DISABLED,
    NovaError,
    SESSION_BUSY,
    SESSION_COMPACTING,
    SESSION_DELETED,
    SESSION_GLOBAL_BUSY,
    normalize_error,
)
from nova.bridge.events import DomainEventBus
from nova.bridge.registry import (
    AccessPolicy,
    BridgePluginSpec,
    OpSpec,
    Principal,
    BridgeRegistry,
)
from nova.bridge.schema import EmptyInput, validate_schema


@dataclass(frozen=True, slots=True)
class DescribeOutput:
    plugins: list[str]
    ops: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ReceiptInput:
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class ReceiptOutput:
    found: bool
    result: Any = None


class BridgeHostContext:
    """Thin host facade passed to bridge plugins (zero import back to nova.desktop)."""

    def __init__(self, bridge: Any, event_bus: DomainEventBus, registry: BridgeRegistry) -> None:
        self.bridge = bridge
        self.event_bus = event_bus
        self.registry = registry
        self._plugin_states: dict[str, dict[str, Any]] = {}
        self._fallback_lock: asyncio.Lock | None = None
        self._pending_commits: set[asyncio.Task[Any]] = set()

    @property
    def store(self) -> Any:
        return self.bridge.store

    @property
    def args(self) -> Any:
        return self.bridge.args

    @property
    def demo(self) -> bool:
        return bool(getattr(self.bridge, 'demo', False))

    @property
    def is_serving(self) -> bool:
        if hasattr(self.bridge, 'is_serving'):
            return bool(self.bridge.is_serving)
        return bool(getattr(self.bridge, '_serving', False))

    @property
    def compacting_sessions(self) -> set[str]:
        if hasattr(self.bridge, 'compacting_sessions'):
            return self.bridge.compacting_sessions
        return getattr(self.bridge, '_compacting_sessions', set())

    def plugin_state(self, plugin_id: str) -> dict[str, Any]:
        """Isolated per-plugin mutable state bag (avoids stuffing private handles onto DesktopBridge)."""
        return self._plugin_states.setdefault(plugin_id, {})

    def feature_enabled(self, flag: str) -> bool:
        return bool(getattr(self.bridge.args, flag, False))

    def features(self) -> dict[str, bool]:
        fn = getattr(self.bridge, 'features', None) or getattr(self.bridge, '_features', None)
        return dict(fn()) if callable(fn) else {}

    def default_approval_mode(self) -> str:
        fn = getattr(self.bridge, 'default_approval_mode', None) or getattr(self.bridge, '_default_approval_mode', None)
        return str(fn()) if callable(fn) else 'trusted'

    def mutation_lock(self) -> asyncio.Lock:
        fn = getattr(self.bridge, 'mutation_lock', None) or getattr(self.bridge, '_get_mutation_lock', None)
        if callable(fn):
            return fn()
        if self._fallback_lock is None:
            self._fallback_lock = asyncio.Lock()
        return self._fallback_lock

    async def invalidate_idle_controllers(self) -> None:
        fn = getattr(self.bridge, 'invalidate_idle_controllers', None) or getattr(
            self.bridge, '_discard_idle_controllers', None
        )
        if callable(fn):
            await fn()

    def sync_idle_session_models(self, raw_request: dict[str, Any]) -> tuple[int, list[str]]:
        fn = getattr(self.bridge, 'sync_idle_session_models', None)
        if callable(fn):
            return fn(raw_request)
        legacy_fn = getattr(self.bridge, '_sync_idle_session_models', None)
        if callable(legacy_fn):
            count = int(legacy_fn(raw_request) or 0)
            affected = list(getattr(self.bridge, '_last_synced_session_ids', ()) or ())
            return count, affected
        return 0, []

    def publish_event(
        self,
        topic: str,
        event: str,
        payload: dict[str, Any] | None = None,
        *,
        invalidate: tuple[str, ...] = (),
    ) -> None:
        self.event_bus.publish(topic, event, payload, invalidate=invalidate)

    async def run_uninterruptible_commit(self, fn: Callable[[], Awaitable[Any]]) -> Any:
        """Execute a locked disk commit + host propagation atomically even if the caller is cancelled.

        Acquires ``mutation_lock()`` inside a dedicated tracked task so caller cancellation/timeout
        never releases the lock while a worker thread is still writing disk or skips post-commit
        invalidation and event emission. All pending commits are drained during ``close_all()``.
        """
        async def _runner() -> Any:
            async with self.mutation_lock():
                return await fn()

        task = asyncio.create_task(_runner())
        self._pending_commits.add(task)

        def _on_done(done: asyncio.Task[Any]) -> None:
            self._pending_commits.discard(done)
            if not done.cancelled():
                with contextlib.suppress(Exception):
                    done.exception()

        task.add_done_callback(_on_done)
        return await asyncio.shield(task)

    async def drain_pending_commits(self) -> None:
        """Await all in-flight uninterruptible commit tasks before host shutdown completes."""
        while self._pending_commits:
            pending = list(self._pending_commits)
            await asyncio.gather(*pending, return_exceptions=True)


class BridgeCallContext:
    """Per-invocation context injected into every plugin op handler."""

    def __init__(
        self,
        host: BridgeHostContext,
        principal: Principal,
        cancel_token: CancelToken,
        *,
        prepared: Any = None,
        idempotency_key: str | None = None,
        extras: dict[str, Any] | None = None,
    ) -> None:
        self.host = host
        self.principal = principal
        self.cancel_token = cancel_token
        self.prepared = prepared
        self.idempotency_key = idempotency_key
        self.extras: dict[str, Any] = dict(extras) if extras else {}
        self._cleanups: list[tuple[Callable[[], Any], Literal['always', 'commit', 'rollback']]] = []

    @property
    def bridge(self) -> Any:
        return self.host.bridge

    @property
    def store(self) -> Any:
        return self.host.store

    @property
    def args(self) -> Any:
        return self.host.args

    def defer_cleanup(
        self,
        fn: Callable[[], Any],
        *,
        on: Literal['always', 'commit', 'rollback'] = 'always',
    ) -> None:
        self._cleanups.append((fn, on))

    def emit_event(
        self,
        topic: str,
        event: str,
        payload: dict[str, Any] | None = None,
        *,
        invalidate: tuple[str, ...] = (),
    ) -> None:
        self.host.publish_event(topic, event, payload, invalidate=invalidate)

    async def _run_cleanups(self, committed: bool) -> None:
        for fn, when in self._cleanups:
            if when == 'always' or (committed and when == 'commit') or ((not committed) and when == 'rollback'):
                if committed and when == 'commit':
                    res = fn()
                    if inspect.isawaitable(res):
                        await res
                else:
                    with contextlib.suppress(Exception):
                        res = fn()
                        if inspect.isawaitable(res):
                            await res


def _validate_idempotency_key(key: Any) -> str:
    if (
        not isinstance(key, str)
        or not 1 <= len(key) <= 128
        or not all(c.isascii() and (c.isalnum() or c in '-_') for c in key)
    ):
        raise NovaError(BRIDGE_IDEMPOTENCY_CONFLICT, 'invalid_submission_id', retryable=False)
    return key


def _run_sync_in_transaction(result_or_coro: Any, op_name: str) -> Any:
    """Enforce zero event-loop suspension while holding an open SQLite write transaction."""
    if not inspect.iscoroutine(result_or_coro):
        return result_or_coro
    try:
        yielded = result_or_coro.send(None)
    except StopIteration as done:
        return done.value
    except BaseException:
        result_or_coro.close()
        raise
    result_or_coro.close()
    raise RuntimeError(
        f'Idempotent op {op_name!r} suspended inside SQLite transaction (yielded {type(yielded).__name__}); '
        'move async I/O into OpSpec.prepare or ctx.defer_cleanup'
    )


def _receipt_db_key(owner: str | None, key: str) -> str:
    if not owner:
        return key
    digest = hashlib.sha256(f'{owner}:{key}'.encode('utf-8')).hexdigest()[:32]
    return f'o:{digest}:{key}'[:128]


class BridgeRuntime:
    """Executes registered OpSpecs through one deterministic governance pipeline."""

    def __init__(self, bridge: Any, registry: BridgeRegistry, event_bus: DomainEventBus) -> None:
        self.bridge = bridge
        self.registry = registry
        self.event_bus = event_bus
        self.host = BridgeHostContext(bridge, event_bus, registry)
        self._inflight_counts: dict[str, int] = {}
        self._inflight_dedupes: set[tuple[str, str]] = set()
        self._inflight_receipts: dict[tuple[str | None, str], asyncio.Event] = {}
        self._receipt_writes = 0
        self._register_builtin_plugin()

    def _register_builtin_plugin(self) -> None:
        if self.registry.get_op('bridge.describe') is not None:
            return

        async def _handle_describe(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
            return self.registry.describe(surface=ctx.principal.surface)

        async def _handle_receipt(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
            key = _validate_idempotency_key(args.get('idempotency_key'))
            barrier_key = (ctx.principal.owner, key)
            db_key = _receipt_db_key(ctx.principal.owner, key)
            # Linearize receipt lookup behind any in-flight prepare() WITHOUT holding _mutation_lock.
            while True:
                ev = self._inflight_receipts.get(barrier_key)
                if ev is not None:
                    await ev.wait()
                    continue
                async with self.host.mutation_lock():
                    ev = self._inflight_receipts.get(barrier_key)
                    if ev is None:
                        row = self.bridge.store.db.execute(
                            'SELECT result_json FROM desktop_receipts WHERE id=?',
                            (db_key,),
                        ).fetchone()
                        return {'found': row is not None, 'result': json.loads(row['result_json']) if row else None}
                await ev.wait()

        builtin = BridgePluginSpec(
            id='bridge',
            ops=(
                OpSpec(
                    name='bridge.describe',
                    handler=_handle_describe,
                    input_schema=EmptyInput,
                    output_schema=DescribeOutput,
                    kind='query',
                    access=AccessPolicy(surfaces=frozenset({'desktop', 'remote', 'cli'})),
                    cache_scope='bridge',
                    cache_ttl=300,
                    description='Describe registered bridge plugins and operation metadata',
                ),
                OpSpec(
                    name='bridge.receipt',
                    handler=_handle_receipt,
                    input_schema=ReceiptInput,
                    output_schema=ReceiptOutput,
                    kind='query',
                    lock='none',  # Acquires _mutation_lock internally after awaiting in-flight barrier.
                    execution='inline',
                    access=AccessPolicy(
                        surfaces=frozenset({'desktop', 'remote', 'cli'}),
                        require_owner_on_remote=True,
                    ),
                    description='Query durable SQLite submission receipt (linearized with in-flight writes)',
                ),
            ),
        )
        self.registry.register(builtin)

    def _check_access_and_gate(
        self,
        plugin: BridgePluginSpec,
        spec: OpSpec,
        principal: Principal,
    ) -> None:
        if principal.surface not in spec.access.surfaces:
            raise NovaError(
                BRIDGE_ACCESS_DENIED,
                f'操作 {spec.name} 不支持从 {principal.surface} 访问',
                retryable=False,
            )
        if principal.surface == 'remote' and spec.effective_require_owner_on_remote:
            if not (isinstance(principal.owner, str) and principal.owner.strip()):
                raise NovaError(
                    BRIDGE_ACCESS_DENIED,
                    f'远程操作 {spec.name} 缺少有效的会话身份标识',
                    retryable=False,
                )
        if plugin.feature_flag and not self.host.feature_enabled(plugin.feature_flag):
            raise NovaError(
                FEATURE_DISABLED,
                f'功能未启用（{plugin.feature_flag}），请在设置中开启',
                retryable=False,
                details={'feature_flag': plugin.feature_flag},
            )

    def _check_session_guard(
        self,
        spec: OpSpec,
        args: dict[str, Any],
        principal: Principal,
    ) -> None:
        sid = args.get(spec.session_field) if isinstance(args.get(spec.session_field), str) else None
        if principal.surface == 'remote' and spec.access.require_globally_idle_on_remote:
            other = self.bridge._other_active_session(sid)
            if other is not None:
                raise NovaError(
                    SESSION_GLOBAL_BUSY,
                    '桌面端另一会话正在执行任务，请等待其结束后再操作',
                    retryable=True,
                )
        if spec.session_guard == 'none':
            return
        if not sid:
            raise NovaError(BRIDGE_INVALID_ARGS, '缺少会话编号', retryable=False, field_errors={spec.session_field: '不能为空'})
        info = self.bridge.store.session_info(sid)
        if info.get('deleted_at') is not None:
            raise NovaError(SESSION_DELETED, 'session_deleted: 会话已删除', retryable=False)
        if spec.session_guard == 'idle':
            compacting = getattr(self.bridge, '_compacting_sessions', ())
            if sid in compacting:
                raise NovaError(SESSION_COMPACTING, '当前会话正在整理上下文，请等待完成后再操作', retryable=True)
            if self.bridge.busy(sid):
                raise NovaError(SESSION_BUSY, '当前会话正在执行任务，请等待空闲后再操作', retryable=True)

    def _acquire_concurrency(self, spec: OpSpec, args: dict[str, Any]) -> tuple[str | None]:
        cur = self._inflight_counts.get(spec.name, 0)
        if cur >= spec.max_concurrency:
            raise NovaError(
                BRIDGE_CONCURRENCY_LIMIT,
                f'并发请求过多（{spec.name}），请稍后重试',
                retryable=True,
            )
        dedupe_val: str | None = None
        if spec.dedupe_key is not None:
            dedupe_val = str(spec.dedupe_key(args))
            pair = (spec.name, dedupe_val)
            if pair in self._inflight_dedupes:
                raise NovaError(
                    BRIDGE_DUPLICATE_INFLIGHT,
                    f'相同操作正在进行中（{spec.name}），请等待完成',
                    retryable=False,
                )
            self._inflight_dedupes.add(pair)
        self._inflight_counts[spec.name] = cur + 1
        return (dedupe_val,)

    def _release_concurrency(self, spec: OpSpec, dedupe_val: str | None) -> None:
        remaining = self._inflight_counts.get(spec.name, 1) - 1
        if remaining <= 0:
            self._inflight_counts.pop(spec.name, None)
        else:
            self._inflight_counts[spec.name] = remaining
        if dedupe_val is not None:
            self._inflight_dedupes.discard((spec.name, dedupe_val))

    def _capture_host_checkpoint(self) -> Any:
        fn = getattr(self.bridge, 'capture_receipt_checkpoint', None)
        return fn() if callable(fn) else None

    def _restore_host_checkpoint(self, snap: Any) -> None:
        if snap is None:
            return
        fn = getattr(self.bridge, 'restore_receipt_checkpoint', None)
        if callable(fn):
            fn(snap)

    async def _execute_idempotent(
        self,
        spec: OpSpec,
        args: dict[str, Any],
        principal: Principal,
        idempotency_key: str,
        cancel_token: CancelToken,
        *,
        extras: dict[str, Any] | None = None,
        fingerprint_override: str | None = None,
    ) -> Any:
        key = _validate_idempotency_key(idempotency_key)
        db_key = _receipt_db_key(principal.owner, key)
        if fingerprint_override is not None:
            fingerprint = fingerprint_override
        else:
            fp_body = {'op': spec.name, 'args': args, 'owner': principal.owner}
            fingerprint = hashlib.sha256(
                json.dumps(fp_body, sort_keys=True, ensure_ascii=False).encode('utf-8')
            ).hexdigest()
        barrier_key = (principal.owner, key)

        # Wait if an identical key is already in-flight (even during prepare()).
        while True:
            existing_ev = self._inflight_receipts.get(barrier_key)
            if existing_ev is None:
                break
            await existing_ev.wait()

        barrier = asyncio.Event()
        self._inflight_receipts[barrier_key] = barrier
        ctx = BridgeCallContext(self.host, principal, cancel_token, idempotency_key=key, extras=extras)
        committed = False
        barrier_released = False

        def _release_barrier() -> None:
            nonlocal barrier_released
            if not barrier_released:
                barrier_released = True
                self._inflight_receipts.pop(barrier_key, None)
                barrier.set()

        try:
            # Fast-path pre-check before running expensive prepare().
            old = self.bridge.store.db.execute(
                'SELECT fingerprint, result_json FROM desktop_receipts WHERE id=?',
                (db_key,),
            ).fetchone()
            if old is not None:
                if old['fingerprint'] != fingerprint:
                    raise NovaError(
                        BRIDGE_IDEMPOTENCY_CONFLICT,
                        'Submission id reused with different content',
                        retryable=False,
                    )
                return json.loads(old['result_json'])

            cancel_token.raise_if_cancelled()
            if spec.prepare is not None:
                ctx.prepared = await spec.prepare(ctx, args)
                cancel_token.raise_if_cancelled()

            async with self.host.mutation_lock():
                cancel_token.raise_if_cancelled()
                checkpoint = self._capture_host_checkpoint()
                try:
                    with self.bridge.store.transaction():
                        old = self.bridge.store.db.execute(
                            'SELECT fingerprint, result_json FROM desktop_receipts WHERE id=?',
                            (db_key,),
                        ).fetchone()
                        if old is not None:
                            if old['fingerprint'] != fingerprint:
                                raise NovaError(
                                    BRIDGE_IDEMPOTENCY_CONFLICT,
                                    'Submission id reused with different content',
                                    retryable=False,
                                )
                            return json.loads(old['result_json'])

                        self._check_session_guard(spec, args, principal)
                        result = _run_sync_in_transaction(spec.handler(ctx, args), spec.name)
                        wire_result = validate_schema(result, spec.output_schema, direction='output')
                        from nova.store.records import now as _store_now

                        self.bridge.store.db.execute(
                            'INSERT INTO desktop_receipts (id, fingerprint, result_json, created_at) VALUES (?,?,?,?)',
                            (db_key, fingerprint, json.dumps(wire_result, ensure_ascii=False), _store_now()),
                        )
                        self._receipt_writes += 1
                        if self._receipt_writes % 50 == 1 and hasattr(self.bridge.store, 'prune_desktop_receipts'):
                            self.bridge.store.prune_desktop_receipts()
                    committed = True
                except BaseException:
                    self._restore_host_checkpoint(checkpoint)
                    raise
            # Release the in-flight barrier immediately after DB commit so concurrent receipt
            # queries observe the durable receipt even while slow post-commit cleanup runs.
            _release_barrier()
            await ctx._run_cleanups(True)
            return wire_result
        except BaseException:
            _release_barrier()
            if not committed:
                await ctx._run_cleanups(False)
            raise
        finally:
            _release_barrier()

    async def call(
        self,
        op: str,
        raw_args: dict[str, Any] | None = None,
        *,
        principal: Principal | None = None,
        idempotency_key: str | None = None,
        cancel_token: CancelToken | None = None,
        timeout_ms: int | None = None,
        deadline: float | None = None,
        extras: dict[str, Any] | None = None,
        fingerprint_override: str | None = None,
    ) -> Any:
        """Execute a unary query or mutation OpSpec through the unified pipeline."""
        who = principal or Principal()
        entry = self.registry.get_op(op)
        if entry is None:
            raise NovaError(BRIDGE_UNKNOWN_OP, f'未知操作：{op}', retryable=False)
        plugin, spec, plugin_token = entry
        if spec.kind == 'stream':
            raise NovaError(BRIDGE_INVALID_ARGS, f'流式操作 {op} 必须使用 stream 调用', retryable=False)

        self._check_access_and_gate(plugin, spec, who)
        args_obj = {} if raw_args is None else raw_args
        if not isinstance(args_obj, dict):
            raise NovaError(BRIDGE_INVALID_ARGS, '请求参数必须是 JSON 对象', retryable=False)

        if idempotency_key is not None and not spec.idempotent:
            raise NovaError(BRIDGE_INVALID_ARGS, f'操作 {op} 不支持幂等回执', retryable=False)

        effective_timeout_ms = spec.timeout_ms if timeout_ms is None else max(1000, min(int(timeout_ms), 300_000))
        if who.surface == 'remote':
            effective_timeout_ms = min(effective_timeout_ms, 115_000)

        loop = asyncio.get_running_loop()
        wait_timeout_s = effective_timeout_ms / 1000.0

        with CancelToken(plugin_token, cancel_token) as req_token:
            req_token.raise_if_cancelled()
            if deadline is not None:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    req_token.cancel('timeout')
                    raise NovaError(BRIDGE_TIMEOUT, f'操作 {op} 超时', retryable=(spec.kind == 'query'))
                wait_timeout_s = min(wait_timeout_s, remaining)

            temp_ctx = BridgeCallContext(self.host, who, req_token, idempotency_key=idempotency_key)
            if who.surface == 'remote' and spec.access.remote_input_adapter is not None:
                args_obj = spec.access.remote_input_adapter(dict(args_obj), temp_ctx)
            args = validate_schema(args_obj, spec.input_schema, direction='input')

            (dedupe_val,) = self._acquire_concurrency(spec, args)
            try:
                async def _run() -> Any:
                    req_token.raise_if_cancelled()
                    if spec.idempotent and idempotency_key is not None:
                        wire_res = await self._execute_idempotent(
                            spec,
                            args,
                            who,
                            idempotency_key,
                            req_token,
                            extras=extras,
                            fingerprint_override=fingerprint_override,
                        )
                    else:
                        ctx = BridgeCallContext(self.host, who, req_token, extras=extras)
                        committed = False
                        try:
                            if spec.prepare is not None:
                                ctx.prepared = await spec.prepare(ctx, args)
                                req_token.raise_if_cancelled()
                            if spec.lock == 'mutation':
                                async with self.host.mutation_lock():
                                    req_token.raise_if_cancelled()
                                    self._check_session_guard(spec, args, who)
                                    res = await spec.handler(ctx, args)
                            else:
                                req_token.raise_if_cancelled()
                                self._check_session_guard(spec, args, who)
                                res = await spec.handler(ctx, args)
                            wire_res = validate_schema(res, spec.output_schema, direction='output')
                            committed = True
                        finally:
                            await ctx._run_cleanups(committed)
                    if who.surface == 'remote' and spec.access.remote_output_adapter is not None:
                        wire_res = spec.access.remote_output_adapter(wire_res, temp_ctx)
                    return wire_res

                try:
                    return await asyncio.wait_for(_run(), timeout=wait_timeout_s)
                except TimeoutError:
                    req_token.cancel('timeout')
                    raise NovaError(BRIDGE_TIMEOUT, f'操作 {op} 超时', retryable=(spec.kind == 'query')) from None
                except asyncio.CancelledError:
                    req_token.cancel('cancelled')
                    raise NovaError(BRIDGE_CANCELLED, '操作已取消', retryable=False) from None
            except NovaError:
                raise
            except Exception as exc:
                raise normalize_error(exc) from None
            finally:
                self._release_concurrency(spec, dedupe_val)

    async def stream(
        self,
        op: str,
        raw_args: dict[str, Any] | None = None,
        *,
        principal: Principal | None = None,
        cancel_token: CancelToken | None = None,
        timeout_ms: int | None = None,
        deadline: float | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Execute a server-streaming OpSpec, yielding validated chunk dicts."""
        who = principal or Principal()
        entry = self.registry.get_op(op)
        if entry is None:
            raise NovaError(BRIDGE_UNKNOWN_OP, f'未知操作：{op}', retryable=False)
        plugin, spec, plugin_token = entry
        if spec.kind != 'stream' or spec.chunk_schema is None:
            raise NovaError(BRIDGE_INVALID_ARGS, f'操作 {op} 不是流式操作', retryable=False)

        self._check_access_and_gate(plugin, spec, who)
        args_obj = {} if raw_args is None else raw_args
        if not isinstance(args_obj, dict):
            raise NovaError(BRIDGE_INVALID_ARGS, '请求参数必须是 JSON 对象', retryable=False)

        effective_timeout_ms = spec.timeout_ms if timeout_ms is None else max(1000, min(int(timeout_ms), 300_000))
        loop = asyncio.get_running_loop()
        eff_deadline = loop.time() + (effective_timeout_ms / 1000.0)
        if deadline is not None:
            eff_deadline = min(eff_deadline, deadline)
        req_token = CancelToken(plugin_token, cancel_token)
        temp_ctx = BridgeCallContext(self.host, who, req_token)
        try:
            req_token.raise_if_cancelled()
            if eff_deadline - loop.time() <= 0:
                req_token.cancel('timeout')
                raise NovaError(BRIDGE_TIMEOUT, f'流式操作 {op} 超时', retryable=True)
            if who.surface == 'remote' and spec.access.remote_input_adapter is not None:
                args_obj = spec.access.remote_input_adapter(dict(args_obj), temp_ctx)
            args = validate_schema(args_obj, spec.input_schema, direction='input')
            self._check_session_guard(spec, args, who)
            (dedupe_val,) = self._acquire_concurrency(spec, args)
        except BaseException:
            req_token.dispose()
            raise

        ctx = BridgeCallContext(self.host, who, req_token)
        committed = False
        try:
            gen = spec.handler(ctx, args)
            if inspect.isawaitable(gen):
                gen = await gen
            ait = gen.__aiter__()
            try:
                while True:
                    req_token.raise_if_cancelled()
                    remaining = eff_deadline - loop.time()
                    if remaining <= 0:
                        req_token.cancel('timeout')
                        raise NovaError(BRIDGE_TIMEOUT, f'流式操作 {op} 超时', retryable=True)
                    try:
                        raw_chunk = await asyncio.wait_for(ait.__anext__(), timeout=remaining)
                    except StopAsyncIteration:
                        committed = True
                        break
                    except TimeoutError:
                        req_token.cancel('timeout')
                        raise NovaError(BRIDGE_TIMEOUT, f'流式操作 {op} 超时', retryable=True) from None
                    except asyncio.CancelledError:
                        req_token.cancel('cancelled')
                        raise NovaError(BRIDGE_CANCELLED, '操作已取消', retryable=False) from None
                    wire_chunk = validate_schema(raw_chunk, spec.chunk_schema, direction='chunk')
                    if who.surface == 'remote' and spec.access.remote_output_adapter is not None:
                        wire_chunk = spec.access.remote_output_adapter(wire_chunk, ctx)
                    yield wire_chunk
            finally:
                aclose = getattr(ait, 'aclose', None)
                if callable(aclose):
                    with contextlib.suppress(Exception):
                        await aclose()
        except NovaError:
            raise
        except asyncio.CancelledError:
            req_token.cancel('cancelled')
            raise NovaError(BRIDGE_CANCELLED, '操作已取消', retryable=False) from None
        except Exception as exc:
            raise normalize_error(exc) from None
        finally:
            if not committed and not req_token.is_cancelled:
                req_token.cancel('stream_closed')
            try:
                await ctx._run_cleanups(committed)
            finally:
                req_token.dispose()
                self._release_concurrency(spec, dedupe_val)

    async def startup_all(self) -> None:
        for plugin in self.registry.plugins:
            if plugin.startup is not None:
                res = plugin.startup(self.host)
                if inspect.isawaitable(res):
                    await res

    async def notify_runtime_change(self, changed: dict[str, Any]) -> None:
        for plugin in self.registry.plugins:
            if plugin.feature_flag and plugin.feature_flag in changed and not changed[plugin.feature_flag]:
                self.registry.cancel_plugin(plugin.id, reason='feature_disabled')
            if plugin.on_runtime_change is not None:
                res = plugin.on_runtime_change(self.host, changed)
                if inspect.isawaitable(res):
                    await res

    async def close_all(self) -> None:
        for plugin in reversed(self.registry.plugins):
            self.registry.cancel_plugin(plugin.id, reason='shutdown')
            if plugin.close is not None:
                try:
                    res = plugin.close(self.host)
                    if inspect.isawaitable(res):
                        await res
                except Exception as exc:
                    with contextlib.suppress(OSError):
                        sys.stderr.write(
                            f'[nova.bridge] close plugin {plugin.id} failed: {type(exc).__name__}: {exc}\n'
                        )
                        sys.stderr.flush()
        await self.host.drain_pending_commits()
