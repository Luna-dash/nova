"""Bounded request recovery; never retries tools or accepts partial replies."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import random


def retry_after(headers):
    """Return only a finite delay, never provider-controlled header text."""
    if not headers:
        return None
    value = headers.get('retry-after')
    if value is None:
        return None
    try:
        delay = float(value)
    except (ValueError, TypeError):
        try:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            delay = (stamp - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return max(0.0, delay) if math.isfinite(delay) else None


_PRIMARY_RETRY_MAX_WAIT = 10.0
_IMMEDIATE_FALLBACK_CATEGORIES = frozenset({
    'authentication', 'permission', 'quota', 'capability', 'context_window', 'context_limit',
})


async def recover_request(model, request, *, retries, timeout, emit, generate=None):
    generate = generate or model.generate
    # ModelRequest is only shallowly frozen. Copy per attempt so adapters cannot
    # mutate caller state or later retries, without doing two copies on attempt 0.
    from nova.core.errors import ModelError
    loop = asyncio.get_running_loop()
    deadline = None
    attempt = 0
    primary_retries = 0
    post_backoff_retries = 0
    wrap_after_sleep = False
    last_error = None
    switches = 0
    begin = getattr(model, 'begin_recovery', None)
    if begin is not None:
        begin()

    def event(kind, **fields):
        try:
            emit(kind, {'request_id': request.id, 'attempt': attempt + 1,
                        'max_retries': retries, **fields})
        except Exception as exc:
            if last_error is None:
                raise
            # Not a ModelError: the recovery loop must not retry a failed
            # durable event write or dispatch a fallback after it.
            failure = RuntimeError('Model recovery event could not be recorded')
            failure.category = last_error.category
            failure.retryable = False
            failure.diagnostics = {**(last_error.diagnostics or {}),
                                   'recovery_event_failure': type(exc).__name__,
                                   'recovery_event': kind,
                                   'original_retryable': last_error.retryable}
            raise failure from None

    def exhausted(error, reason):
        event('exhausted', reason=reason, retries_used=attempt,
              retry_after=error.retry_after)
        error.diagnostics = {**(error.diagnostics or {}),
                             'retries_used': attempt, 'retry_exhausted': reason,
                             'retry_after': error.retry_after}
        return error

    try:
        while True:
            if wrap_after_sleep:
                wrap_after_sleep = False
                advance = getattr(model, 'advance', None)
                if advance is not None and last_error is not None:
                    try:
                        transition = advance(last_error, allow_wrap=True)
                    except TypeError:
                        transition = None
                    if transition is not None:
                        switches += 1
                        event('fallback', **transition, switches=switches)
            if attempt or switches:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise exhausted(last_error, 'recovery_timeout')
                event('started')
            try:
                if attempt or switches:
                    # A timeout closes the active stream before leaving recovery.
                    async with asyncio.timeout(remaining):
                        reply = await generate(deepcopy(request))
                else:
                    reply = await generate(deepcopy(request))
                mark_success = getattr(model, 'mark_success', None)
                if mark_success is not None:
                    mark_success()
                if attempt or switches:
                    event('succeeded', retries_used=attempt)
                return reply
            except TimeoutError:
                if last_error is None:
                    raise
                raise exhausted(last_error, 'recovery_timeout') from None
            except ModelError as error:
                advance = getattr(model, 'advance', None)
                # On a single transient primary failure, prefer 1 quick in-place retry
                # before switching to fallback so warm KV Prompt Cache and signed
                # thinking replay chains are preserved across brief hiccups.
                can_primary_retry = (
                    advance is not None
                    and switches == 0
                    and primary_retries == 0
                    and error.retryable
                    and error.category not in _IMMEDIATE_FALLBACK_CATEGORIES
                    and retries > 0
                    and attempt < retries
                    and (error.retry_after is None or error.retry_after <= _PRIMARY_RETRY_MAX_WAIT)
                )
                if can_primary_retry:
                    delay = error.retry_after
                    if delay is None:
                        delay = min(30.0, 2.0 ** min(attempt, 5)) * random.uniform(0.9, 1.1)
                    probe_deadline = (loop.time() + timeout) if deadline is None else deadline
                    if delay < probe_deadline - loop.time():
                        last_error = error
                        deadline = probe_deadline
                        primary_retries += 1
                        category = error.category if error.category in {
                            'connection', 'transport', 'timeout', 'rate_limit', 'server',
                            'stream_incomplete', 'empty_response'} else 'transient'
                        event('scheduled', category=category, delay=delay, retry=attempt + 1)
                        await asyncio.sleep(delay)
                        attempt += 1
                        continue
                transition = advance(error) if advance is not None else None
                if transition is not None:
                    last_error = error
                    if deadline is None:
                        deadline = loop.time() + timeout
                    switches += 1
                    event('fallback', **transition, switches=switches)
                    continue
                if not error.retryable or retries == 0:
                    if attempt or switches:
                        event('failed', reason='not_retryable')
                    raise
                last_error = error
                if deadline is None:
                    deadline = loop.time() + timeout
                if attempt >= retries:
                    raise exhausted(error, 'attempt_limit') from error
                delay = error.retry_after
                if delay is None:
                    delay = min(30.0, 2.0 ** min(attempt, 5)) * random.uniform(0.9, 1.1)
                if delay >= deadline - loop.time():
                    raise exhausted(error, 'recovery_timeout') from error
                category = error.category if error.category in {
                    'connection', 'transport', 'timeout', 'rate_limit', 'server',
                    'stream_incomplete', 'empty_response'} else 'transient'
                if advance is not None and post_backoff_retries >= 1:
                    wrap_after_sleep = True
                event('scheduled', category=category, delay=delay, retry=attempt + 1)
                await asyncio.sleep(delay)
                attempt += 1
                post_backoff_retries += 1
    except asyncio.CancelledError:
        if deadline is not None:
            event('cancelled', retries_used=attempt)
        raise
