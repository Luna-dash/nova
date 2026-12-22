"""Small trusted-code interfaces, separate from lifecycle and persistence."""
from dataclasses import dataclass
import inspect
from typing import Protocol


def count_prepared(meter, messages, tools):
    """Meter the exact final request without re-running a built-in projection.

    ``prepared`` was added to the meter contract after custom meters were already
    in use.  Keep the old two-argument meters working; meters exposing the new
    keyword (including both built-in meters) must explicitly bypass projection.
    """
    count = meter.count
    try:
        parameters = tuple(inspect.signature(count).parameters.values())
    except (TypeError, ValueError):
        # Some extension callables have no inspectable signature.  They get the
        # new contract rather than silently selecting a second projection.
        parameters = None
    supports_prepared = parameters is None or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        or (parameter.name == 'prepared'
            and parameter.kind is not inspect.Parameter.POSITIONAL_ONLY)
        for parameter in parameters)
    if supports_prepared:
        return count(messages, tools, prepared=True)
    return count(messages, tools)



def __getattr__(name):
    # Compatibility for plugins importing the historical concrete meter here.
    if name == 'CharacterMeter':
        from nova.model.chat_meter import CharacterMeter
        return CharacterMeter
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


DEFAULT_CONTEXT_TRIGGER = 80000
DEFAULT_CONTEXT_TARGET = 16000
DEFAULT_CONTEXT_PREPARE = 60000
DEFAULT_CONTEXT_NOTE = 2000
WINDOW_TRIGGER_RATIO = 0.85

# Legacy 3-tier profiles retained for backwards compatibility with older settings.toml / CLI flags.
CONTEXT_PROFILES: dict[str, dict[str, int]] = {
    'compact':  {'target': 14000, 'prepare': 36000, 'trigger': 48000, 'note': 1800},
    'balanced': {'target': 16000, 'prepare': 60000, 'trigger': 80000, 'note': 2000},
    'extended': {'target': 20000, 'prepare': 72000, 'trigger': 96000, 'note': 2000},
}
DEFAULT_CONTEXT_PROFILE = 'balanced'


def resolve_context_profile(name: str | None) -> str:
    if name is None:
        return DEFAULT_CONTEXT_PROFILE
    if type(name) is not str or name not in CONTEXT_PROFILES:
        raise ValueError(f'context_profile must be one of: {", ".join(CONTEXT_PROFILES)}')
    return name


def derive_context_target(trigger: int, note: int = DEFAULT_CONTEXT_NOTE) -> int:
    """Derive a bounded fresh-tail target from trigger (12k-24k, capped at 35% of trigger)."""
    ceiling = int(trigger * 0.35)
    desired = min(24000, max(12000, int(trigger * 0.20)))
    return min(desired, ceiling)


def derive_context_prepare(trigger: int, target: int = 0) -> int:
    """Derive internal cold-cache opportunistic microcompact floor from trigger."""
    return min(trigger - 1, (trigger * 3) // 4)


@dataclass(frozen=True)
class ContextBudget:
    prepare: int = DEFAULT_CONTEXT_PREPARE
    trigger: int = DEFAULT_CONTEXT_TRIGGER
    target: int = DEFAULT_CONTEXT_TARGET
    note: int = DEFAULT_CONTEXT_NOTE
    window: int = 128000
    output: int = 4096
    safety: int = 2048

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in vars(self).values()):
            raise ValueError('Context budgets must be positive integers')
        if not self.note < self.target < self.prepare < self.trigger:
            raise ValueError('Expected note < target < prepare < trigger')
        if self.window - self.output - self.safety <= self.target:
            raise ValueError('Model window leaves insufficient input capacity')

    @classmethod
    def for_model(cls, *, profile: str | None = None, **settings):
        """Resolve configured thresholds against this model's safe input capacity.

        Auto-derives bounded target/prepare from trigger when not explicitly provided,
        and caps effective trigger at 85% of available input capacity so a grace buffer
        remains before the hard context limit.
        """
        values = {name: field.default for name, field in cls.__dataclass_fields__.items()}
        if profile is not None:
            values.update(CONTEXT_PROFILES[resolve_context_profile(profile)])
        explicit_target = 'target' in settings
        explicit_prepare = 'prepare' in settings
        values.update(settings)
        if any(type(v) is not int or v <= 0 for v in values.values()):
            raise ValueError('Context budgets must be positive integers')
        if not explicit_target and profile is None:
            values['target'] = derive_context_target(values['trigger'], values['note'])
        if not explicit_prepare and profile is None:
            values['prepare'] = derive_context_prepare(values['trigger'], values['target'])
        if not values['note'] < values['target'] < values['prepare'] < values['trigger']:
            raise ValueError('Expected note < target < prepare < trigger')
        capacity = values['window'] - values['output'] - values['safety']
        safe_ceiling = int(capacity * WINDOW_TRIGGER_RATIO)
        ceiling = min(values['trigger'], safe_ceiling)
        if ceiling < values['trigger']:
            orig_trigger = values['trigger']
            values['trigger'] = ceiling
            if explicit_target:
                values['target'] = values['target'] * ceiling // orig_trigger
            else:
                values['target'] = derive_context_target(ceiling, values['note'])
            if explicit_prepare:
                values['prepare'] = values['prepare'] * ceiling // orig_trigger
            else:
                values['prepare'] = derive_context_prepare(ceiling, values['target'])
        return cls(**values)

    @property
    def note_limit(self):
        """Acceptance allowance; the generation target remains note (600 -> 1000)."""
        return (self.note * 5 + 2) // 3

    @property
    def limit(self):
        # A bounded grace region beyond the compaction trigger, never beyond capacity.
        return min(self.trigger + max(self.note_limit, self.trigger // 10),
                   self.window - self.output - self.safety)


class ContextPolicy(Protocol):
    def select(self, records: list[dict], budget: ContextBudget, meter) -> list[dict]: ...


class NoteBuilder(Protocol):
    async def build(self, job: dict) -> dict: ...


def complete_boundaries(records, *, replies_only=False):
    """Safe prefix ends; a completed reply includes all of its tool results."""
    pending = set()
    boundaries = []
    for i, row in enumerate(records):
        message = row['message']
        role = message['role']
        if role == 'assistant':
            if pending:
                raise ValueError('Incomplete source batch')
            calls = message['content'].get('calls', [])
            pending = {c['id'] for c in calls}
            if len(pending) != len(calls):
                raise ValueError('Duplicate source call ID')
        elif role == 'tool':
            call_id = message['content']['call_id']
            if call_id not in pending:
                raise ValueError('Unpaired source result')
            pending.remove(call_id)
        elif pending:
            raise ValueError('Incomplete source batch')
        historical_fact = row.get('id', '').startswith('facts:')
        if not pending and (not replies_only or role in ('assistant', 'tool') or historical_fact):
            boundaries.append(i + 1)
    return boundaries


class PrefixPolicy:
    """Choose originals to retire, independently of the note's source coverage."""
    def select(self, records, budget, meter):
        # A terminal fact is not a live protocol suffix: it may be fully retired.
        terminal_tail = bool(records and records[-1].get('id', '').startswith('facts:'))
        boundaries = complete_boundaries(records if terminal_tail else records[:-1])
        if not boundaries:
            return []
        before = meter.count([r['message'] for r in records])
        note_included = bool(getattr(meter, 'note_included', False))
        if note_included:
            fixed_cost = getattr(meter, 'fixed_cost', None)
            runway_cap = max(budget.target, int(budget.trigger * 0.35))
            desired = (
                min(runway_cap, fixed_cost + budget.target)
                if isinstance(fixed_cost, int) and fixed_cost >= 0
                else budget.target
            )
            tail_budget = max(0, min(budget.limit - 1, before - 1, desired))
        else:
            # Even an explicit compact below target must make room for its note.
            tail_budget = max(0, min(budget.target, before - 1) - budget.note_limit)
        if getattr(meter, 'monotonic_messages', False):
            # Find the first fitting complete batch. A non-fitting last boundary
            # still yields the same best-effort prefix as the linear fallback.
            low, high = 0, len(boundaries) - 1
            while low < high:
                middle = (low + high) // 2
                end = boundaries[middle]
                if meter.count([r['message'] for r in records[end:]]) <= tail_budget:
                    high = middle
                else:
                    low = middle + 1
            chosen_idx = low
        else:
            chosen_idx = len(boundaries) - 1
            for idx, end in enumerate(boundaries):
                if meter.count([r['message'] for r in records[end:]]) <= tail_budget:
                    chosen_idx = idx
                    break
        # Minimum floor: avoid retiring the very latest completed tool batch right before a
        # trailing user message on production budgets if keeping it fits within runway/limit.
        if (note_included and not terminal_tail and chosen_idx > 0
                and budget.target < int(budget.trigger * 0.35)):
            end = boundaries[chosen_idx]
            if end > 0 and records[end - 1]['message'].get('role') == 'tool':
                tail_has_tool = any(r['message'].get('role') == 'tool' for r in records[end:])
                if not tail_has_tool:
                    prev_end = boundaries[chosen_idx - 1]
                    prev_cost = meter.count([r['message'] for r in records[prev_end:]])
                    floor_cap = min(budget.limit - 1, before - 1, int(budget.trigger * 0.50))
                    if prev_cost <= floor_cap:
                        chosen_idx -= 1
        return records[:boundaries[chosen_idx]]
