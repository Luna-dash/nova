"""Single independent model requests; no controller, history, retries or tool execution."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import math

from nova.model.profiles import ModelConfigError, _parameters
from nova.model.resolve import resolve_model
from nova.model.thinking import THINKING_FIELDS, Thinking, apply_thinking

__all__ = ['IndependentRequester', 'Thinking', 'request_spec', 'resolve_independent']


def resolve_independent(config, profile_id, *, preset=None, overrides=None):
    """Explicit profile + local presets/overrides. Never reads main run settings."""
    return resolve_model(config, purpose='independent', profile_id=profile_id,
                         overrides={**(preset or {}), **(overrides or {})})


_DEFAULT_THINKING = Thinking()


def request_spec(spec, *, thinking=_DEFAULT_THINKING, max_tokens=None, parameters=None):
    """Compile a fresh request snapshot, keeping source profile and callers immutable."""
    spec = deepcopy(spec)
    tokens = spec.max_tokens if max_tokens is None else max_tokens
    if type(tokens) is not int or tokens <= 0:
        raise ModelConfigError('Independent max_tokens must be a positive integer')
    if spec.max_output_tokens is not None and tokens > spec.max_output_tokens:
        raise ModelConfigError('request max_tokens exceeds model max_tokens envelope')
    supplied = {} if parameters is None else _parameters(parameters, 'independent.parameters')
    if THINKING_FIELDS.intersection(supplied):
        raise ModelConfigError('Use Thinking intent instead of raw thinking parameters')
    values = {**spec.parameters, **deepcopy(supplied)}
    spec = replace(spec, max_tokens=tokens, output_reserve=max(tokens, spec.output_reserve), parameters=values)
    return apply_thinking(spec, thinking)


def low_thinking_spec(spec, *, text_tokens=1024):
    """Local auxiliary policy: off first, otherwise the lowest supported intent.

    A manual budget needs separate room for text; never inherit the main task's
    high effort or its budget. Failed compilation never causes a network call.
    """
    from nova.model.thinking_auto import automatic_format, EFFORT_LEVELS
    base = replace(deepcopy(spec), output_reserve=text_tokens)
    try:
        return request_spec(base, thinking=Thinking('off'), max_tokens=text_tokens)
    except ModelConfigError:
        pass
    fmt = base.parameters.get('thinking_format') or automatic_format(base.model_id, base.protocol)
    if fmt == 'anthropic_budget':
        budget = max(1024, base.parameters.get('thinking_budget_min', 1024))
        return request_spec(base, thinking=Thinking('budget', budget=budget),
                            max_tokens=budget + text_tokens)
    options = (base.reasoning or {}).get('options', EFFORT_LEVELS)
    # Known logical levels have a defined ordering, regardless of profile order.
    levels = [level for level in EFFORT_LEVELS if level != 'none' and level in options]
    levels += [level for level in options if level not in EFFORT_LEVELS]
    for level in levels:
        try:
            return request_spec(base, thinking=Thinking('effort', effort=level),
                                max_tokens=text_tokens)
        except ModelConfigError:
            continue
    # Binary-switch dialects with thinking_supports_off=False reject both 'off' and 'effort'.
    try:
        return request_spec(base, thinking=Thinking('on'), max_tokens=text_tokens)
    except ModelConfigError:
        pass
    raise ModelConfigError('No supported low-thinking auxiliary request fits the model envelope')


class IndependentRequester:
    """Owns fresh adapters per call; retry/fallback and response parsing belong to callers."""
    def __init__(self, spec):
        self.spec = deepcopy(spec)

    async def generate(self, request, *, thinking=_DEFAULT_THINKING, max_tokens=None, parameters=None,
                       timeout=None, deadline=None, first_timeout=None, stall_timeout=None):
        from nova.model.adapters import context_meter, make_adapter
        from nova.model.stream_progress import bounded_text_call

        loop = asyncio.get_running_loop()
        for name, value in (('timeout', timeout), ('deadline', deadline),
                            ('first_timeout', first_timeout), ('stall_timeout', stall_timeout)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not math.isfinite(value) or value <= 0):
                raise ModelConfigError(f'{name} must be a positive finite number')
        if stall_timeout is not None and first_timeout is None:
            raise ModelConfigError('stall_timeout requires first_timeout')
        if timeout is not None:
            deadline = min(deadline, loop.time() + timeout) if deadline is not None else loop.time() + timeout
        if deadline is not None and deadline <= loop.time():
            raise TimeoutError('independent_request_deadline')
        spec = request_spec(self.spec, thinking=thinking, max_tokens=max_tokens, parameters=parameters)
        request = deepcopy(request)
        if (context_meter(spec).count(request.messages, request.tools)
                + spec.output_reserve + spec.context_safety > spec.context_window):
            raise ValueError('text_window_exceeded')
        model = make_adapter(spec)
        try:
            async with asyncio.timeout_at(deadline):
                if first_timeout is not None:
                    reply = await bounded_text_call(lambda: model.generate(request),
                                                   first_timeout=first_timeout,
                                                   stall_timeout=5 if stall_timeout is None else stall_timeout)
                else:
                    reply = await model.generate(request)
        except BaseException as error:
            try:
                await model.aclose()
            except BaseException:
                # Preserve the original failure/cancellation; never expose secret-bearing close errors.
                error.add_note('Independent adapter cleanup also failed')
            raise
        await model.aclose()
        return reply
