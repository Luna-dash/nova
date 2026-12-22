"""Lazy, ordered model routing; recovery owns deadlines and retry budgets."""
import time

from nova.core.errors import ModelError
from nova.model.media import has_images as _has_image_projection

_REQUEST_LOCAL_CATEGORIES = frozenset({'capability', 'context_window', 'context_limit'})
_HARD_OUTAGE_CATEGORIES = frozenset({'authentication', 'permission', 'quota'})
_TRANSIENT_PROBE_MIN = 60.0


def can_fallback(error):
    return error.retryable or error.category in {
        'authentication', 'permission', 'quota', 'server', 'rate_limit',
        'context_window', 'context_limit', 'capability', 'empty_response',
    }


class FallbackModel:
    def __init__(self, models, *, cooldown=300, clock=time.monotonic):
        if not models:
            raise ValueError('A fallback chain needs at least one model')
        self.models = tuple(models)
        self.cooldown = cooldown
        self.clock = clock
        self.active = 0
        self._sticky_active = 0
        self.failed_at = None
        self.attempted = set()
        self._cooldown_until: dict[int, float] = {}
        self._streaks: dict[int, int] = {}
        self._round_blocked: set[int] = set()
        # Context planning retains the selected primary's envelope. Each actual
        # candidate is metered separately before sending its request.
        self.spec = self.models[0].spec
        self.config = self.models[0].config

    @property
    def active_model(self):
        return self.models[self.active]

    @property
    def active_spec(self):
        return self.models[self.active].spec

    @property
    def active_config(self):
        return self.models[self.active].config

    def _is_cooled(self, index: int, now: float) -> bool:
        if index == 0 and 0 not in self._cooldown_until and self.failed_at is not None:
            return now - self.failed_at >= self.cooldown
        deadline = self._cooldown_until.get(index)
        return deadline is None or now >= deadline

    def _cooldown_duration(self, error, streak: int) -> float:
        base = float(self.cooldown)
        if error.category in _HARD_OUTAGE_CATEGORIES:
            return base
        hint = getattr(error, 'retry_after', None)
        if hint is not None and hint > 0:
            return min(base, max(1.0, float(hint)))
        # When configured cooldown is long (e.g. 300s), probe primary sooner after a
        # single transient relay blip before committing to full-duration sticky downgrade.
        if base > _TRANSIENT_PROBE_MIN and streak == 1:
            return max(_TRANSIENT_PROBE_MIN, base / 5.0)
        return base

    def begin_recovery(self):
        now = self.clock()
        if self._sticky_active != 0 and self._is_cooled(0, now):
            self._sticky_active = 0
            self.failed_at = None
            self._cooldown_until.pop(0, None)
        self.active = self._sticky_active
        self.attempted = {self.active}
        self._round_blocked = set()

    def mark_success(self):
        self._streaks.pop(self.active, None)
        self._cooldown_until.pop(self.active, None)
        if self.active == 0:
            self.failed_at = None
            self._sticky_active = 0

    def advance(self, error, *, allow_wrap: bool = False):
        # Refusals, filtered content, local programming errors and cancellation
        # are not availability failures and must never trigger routing.
        if not can_fallback(error):
            return None
        now = self.clock()
        is_request_local = error.category in _REQUEST_LOCAL_CATEGORIES
        is_hard_outage = error.category in _HARD_OUTAGE_CATEGORIES
        if is_request_local or is_hard_outage:
            self._round_blocked.add(self.active)
        if not is_request_local:
            streak = self._streaks.get(self.active, 0) + 1
            self._streaks[self.active] = streak
            self._cooldown_until[self.active] = now + self._cooldown_duration(error, streak)
        count = len(self.models)

        def _pick(pool_check):
            first_match = None
            for offset in range(1, count):
                index = (self.active + offset) % count
                if not pool_check(index):
                    continue
                if self._is_cooled(index, now):
                    return index
                if first_match is None:
                    first_match = index
            return first_match

        chosen = _pick(lambda idx: idx not in self.attempted and idx not in self._round_blocked)
        if chosen is None and allow_wrap and count > 1:
            self.attempted = {self.active}
            chosen = _pick(lambda idx: idx not in self.attempted and idx not in self._round_blocked)
        if chosen is None:
            return None

        previous = self.models[self.active].spec.profile_id
        if not is_request_local:
            if self._sticky_active == 0 and chosen != 0:
                self.failed_at = now
            elif chosen == 0:
                self.failed_at = None
            self._sticky_active = chosen
        self.active = chosen
        self.attempted.add(chosen)
        return {'from_profile': previous, 'to_profile': self.models[chosen].spec.profile_id,
                'category': error.category}

    def snapshot(self):
        return {**self.models[self.active].snapshot(),
                'fallback': {'profiles': [m.spec.profile_id for m in self.models],
                             'active': self.models[self.active].spec.profile_id,
                             'cooldown': self.cooldown}}

    async def generate(self, request):
        from nova.model.adapters import context_meter
        from nova.model.context_optimizer import prepare_model_request
        model = self.models[self.active]
        optimizer = getattr(self, 'context_optimizer', None)
        request = prepare_model_request(request, optimizer=optimizer)
        if not getattr(model.spec, 'vision', True) and _has_image_projection(request.messages):
            raise ModelError('Candidate model does not support image input', category='capability')
        meter = context_meter(model.config, tool_result_view=optimizer)
        count = meter.count(request.messages, request.tools, prepared=request.prepared_context)
        capacity = model.spec.context_window - model.spec.output_reserve - model.spec.context_safety
        if count >= capacity:
            raise ModelError(
                'Request exceeds candidate model context window',
                category='context_window',
                diagnostics={
                    'profile_id': model.spec.profile_id,
                    'candidate_window': model.spec.context_window,
                    'candidate_output_reserve': model.spec.output_reserve,
                    'candidate_safety': model.spec.context_safety,
                    'candidate_capacity': capacity,
                },
            )
        return await model.generate(request)

    async def aclose(self):
        import asyncio
        results = await asyncio.gather(*(m.aclose() for m in self.models), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
