"""Unified context trigger resolution with legacy offset/profile compatibility."""
from dataclasses import asdict

from nova.context.contracts import (
    CONTEXT_PROFILES,
    DEFAULT_CONTEXT_TRIGGER,
    ContextBudget,
    derive_context_prepare,
    derive_context_target,
    resolve_context_profile,
)


def validate_offset(value):
    if type(value) is not int:
        raise ValueError('context_offset must be an integer')
    return value


def validate_trigger(value):
    if type(value) is not int or value < 4000:
        raise ValueError('context_trigger must be an integer >= 4000')
    return value


def resolve_offset(args, persona, model=None):
    """Legacy signed offset resolution; kept for backwards compatibility."""
    value = getattr(args, 'context_offset', None)
    sources = getattr(args, 'config_sources', {})
    explicit = ('context_offset' in getattr(args, 'cli_options', ()) or
                sources.get('context_offset') == 'cli' or
                (value is not None and 'context_offset' not in sources))
    choices = [
        ('cli', value if explicit else None),
        ('persona', getattr(persona, 'context_offset', None)),
        ('config', value),
        ('default', 0),
    ]
    for source, value in choices:
        if value is not None:
            return validate_offset(value), source


def resolve_context_trigger(args, persona, model=None):
    """Resolve effective context_trigger and provenance: CLI > Persona > Model > Config > Legacy profile > 80k."""
    sources = getattr(args, 'config_sources', {}) or {}
    cli_options = getattr(args, 'cli_options', ()) or ()

    raw_trigger = getattr(args, 'context_trigger', None)
    cli_trigger_explicit = (
        'context_trigger' in cli_options
        or sources.get('context_trigger') == 'cli'
        or (raw_trigger is not None and 'context_trigger' not in sources)
    )
    if cli_trigger_explicit and raw_trigger is not None:
        return validate_trigger(raw_trigger), 'cli', 0, None

    persona_trigger = getattr(persona, 'context_trigger', None)
    if persona_trigger is not None:
        return validate_trigger(persona_trigger), 'persona', 0, None

    model_trigger = getattr(model, 'context_trigger', None)
    if model_trigger is not None:
        return validate_trigger(model_trigger), 'model', 0, None

    if raw_trigger is not None:
        return validate_trigger(raw_trigger), 'config', 0, None

    # Legacy fallback: context_profile + signed context_offset (shifts trigger only).
    raw_profile = getattr(args, 'context_profile', None)
    profile_name = resolve_context_profile(raw_profile) if raw_profile is not None else None
    offset, offset_source = resolve_offset(args, persona, model)
    if offset != 0:
        base_trigger = (
            CONTEXT_PROFILES[profile_name]['trigger']
            if profile_name is not None else DEFAULT_CONTEXT_TRIGGER
        )
        return base_trigger, offset_source, offset, profile_name
    if profile_name is not None:
        prof_src = 'cli' if ('context_profile' in cli_options or sources.get('context_profile') == 'cli') else 'legacy_profile'
        return CONTEXT_PROFILES[profile_name]['trigger'], prof_src, 0, profile_name
    return DEFAULT_CONTEXT_TRIGGER, 'default', 0, None


def adjusted_budget(*, offset=0, source='default', profile=None, **values):
    """Resolve unified context budget, shifting trigger only for legacy offset, then cap to model window."""
    validate_offset(offset)
    explicit_profile = resolve_context_profile(profile) if profile is not None else None
    explicit_values = {k: v for k, v in values.items() if v is not None}

    requested = asdict(ContextBudget())
    if explicit_profile is not None:
        requested.update(CONTEXT_PROFILES[explicit_profile])
    requested.update(explicit_values)

    if type(requested['trigger']) is not int:
        raise ValueError('Context budgets must be positive integers')
    if offset != 0:
        requested['trigger'] += offset
    if 'target' not in explicit_values and explicit_profile is None:
        requested['target'] = derive_context_target(requested['trigger'], requested['note'])
    if 'prepare' not in explicit_values and explicit_profile is None:
        requested['prepare'] = derive_context_prepare(requested['trigger'], requested['target'])

    for_model_kwargs = {
        'trigger': requested['trigger'],
        'note': requested['note'],
        'window': requested['window'],
        'output': requested['output'],
        'safety': requested['safety'],
    }
    if 'target' in explicit_values or explicit_profile is not None:
        for_model_kwargs['target'] = requested['target']
    if 'prepare' in explicit_values or explicit_profile is not None:
        for_model_kwargs['prepare'] = requested['prepare']

    try:
        effective = ContextBudget.for_model(**for_model_kwargs)
    except ValueError as exc:
        if offset != 0:
            raise ValueError(f'Invalid context_offset {offset}: {exc}') from exc
        raise ValueError(f'Invalid context budget: {exc}') from exc

    thresholds = ('prepare', 'trigger', 'target')
    diagnostic = {
        'profile': explicit_profile,
        'offset': offset,
        'source': source,
        'trigger_source': source,
        'requested': {key: requested[key] for key in thresholds},
        'effective': {key: getattr(effective, key) for key in thresholds},
        'window_limited': any(requested[key] != getattr(effective, key) for key in thresholds),
        'budget': asdict(effective),
    }
    return effective, diagnostic
