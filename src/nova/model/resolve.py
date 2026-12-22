"""Resolve model settings without reading credentials or making network calls."""
from dataclasses import dataclass

from nova.model.profiles import (
    ModelConfigError,
    _identifier,
    _integer,
    _number,
    _protocol,
    _string,
    _url,
)

DEFAULT_READ_TIMEOUT = 600.0
DEFAULT_CONTEXT_SAFETY = 2048
_OVERRIDE_FIELDS = frozenset({'max_tokens', 'timeout', 'read_timeout', 'context_safety', 'stream_usage', 'reasoning_effort'})


@dataclass(frozen=True)
class ResolvedModel:
    purpose: str
    profile_id: str
    channel_id: str
    model_id: str
    base_url: str
    driver: str
    protocol: str
    vision: bool
    timeout: float
    read_timeout: float
    context_window: int
    output_reserve: int
    context_safety: int
    generation_limit: int | None
    max_tokens: int | None
    parameters: dict
    source: dict
    credential_file: str | None = None
    max_output_tokens: int | None = None
    reasoning: dict | None = None
    reasoning_effort: str | None = None
    pricing: dict | None = None
    context_trigger: int | None = None

    @property
    def sources(self):
        """Per-field provenance used by redacted diagnostics."""
        return self.source


def resolve_model(config, profile_id=None, *, purpose='main', overrides=None):
    """Resolve one profile; explicit overrides win over profile and channel values.

    ``purpose`` selects the built-in selection entry when ``profile_id`` is omitted.
    Tags are intentionally not consulted: they classify profiles, never select one.
    """
    _AGENTIC_PURPOSES = ('main', 'subagent', 'subagent_research', 'subagent_general')
    if purpose not in (*_AGENTIC_PURPOSES, 'compaction', 'independent', 'text', 'image'):
        raise ModelConfigError(f'Unsupported model purpose: {purpose}')
    if profile_id is None:
        profile_id = config.selection.get(purpose)
        if profile_id is None and purpose in ('subagent_research', 'subagent_general'):
            profile_id = config.selection.get('subagent') or config.selection.get('main')
        elif profile_id is None and purpose in ('compaction', 'text', 'image', 'subagent'):
            profile_id = config.selection.get('main')
        if profile_id is None:
            raise ModelConfigError(f'selection.{purpose} is required for this operation')
    _identifier(profile_id, f'{purpose}.profile_id')
    if profile_id not in config.models:
        raise ModelConfigError(f'Unknown model profile: {profile_id}')
    profile = config.models[profile_id]
    if profile.channel not in config.channels:
        raise ModelConfigError(f'models.{profile_id}.channel references unknown channel: {profile.channel}')
    channel = config.channels[profile.channel]
    supplied = dict(overrides or {})
    unknown = sorted(set(supplied) - _OVERRIDE_FIELDS)
    if unknown:
        raise ModelConfigError(f'Runtime-only overrides cannot change: {", ".join(unknown)}')
    def get(name, fallback):
        return supplied[name] if name in supplied else fallback

    model_id = _string(profile.model_id, 'model_id')
    base_url = _url(channel.base_url, 'base_url')
    driver = _string(channel.driver, 'driver')
    protocol = profile.protocol
    if protocol is None:
        raise ModelConfigError(f'No protocol is configured for profile {profile_id}')
    protocol = _protocol(protocol, 'protocol')

    compaction = config.compaction if purpose == 'compaction' else {}
    context_window = get('context_window', profile.context_window)
    _integer(context_window, 'context_window')
    max_output_tokens = profile.max_tokens
    requested = supplied.get('max_tokens', compaction.get('max_tokens'))
    min_auxiliary_tokens = 4096
    configured_budget = profile.parameters.get('thinking_budget')
    if (purpose not in _AGENTIC_PURPOSES and requested is None and protocol == 'anthropic_messages'
            and type(configured_budget) is int and configured_budget >= 1024):
        # Prevent non-main resolutions from clamping max_tokens below an Anthropic profile's thinking_budget.
        min_auxiliary_tokens = max(4096, configured_budget + 1024)
    default_tokens = (
        (max_output_tokens or 4096) if purpose in _AGENTIC_PURPOSES
        else min(min_auxiliary_tokens, max_output_tokens or min_auxiliary_tokens)
    )
    max_tokens = requested if requested is not None else default_tokens
    _integer(max_tokens, 'max_tokens')
    if max_output_tokens is not None and max_tokens > max_output_tokens:
        raise ModelConfigError('request max_tokens exceeds model max_tokens envelope')
    reserve = compaction.get('output_reserve', max_tokens)
    _integer(reserve, 'output_reserve')
    safety = supplied.get('context_safety', DEFAULT_CONTEXT_SAFETY)
    _integer(safety, 'context_safety', minimum=0)
    timeout_value = supplied.get('read_timeout')
    if timeout_value is None:
        timeout_value = profile.read_timeout or DEFAULT_READ_TIMEOUT
    timeout = _number(timeout_value, 'read_timeout', exclusive=True)
    if context_window > profile.context_window:
        raise ModelConfigError('request context_window exceeds model context_window envelope')
    connect_timeout = _number(get('timeout', profile.timeout or channel.connect_timeout),
                              'timeout', exclusive=True)
    parameters = dict(profile.parameters)
    effort = supplied.get('reasoning_effort')
    if effort is not None:
        _string(effort, 'reasoning_effort')
    if profile.reasoning is not None:
        effort = effort if effort is not None else profile.reasoning['default']
        if effort not in profile.reasoning['options']:
            raise ModelConfigError('reasoning_effort must be one of the model reasoning options')
    if 'stream_usage' in supplied:
        if not isinstance(supplied['stream_usage'], bool):
            raise ModelConfigError('stream_usage override must be a boolean')
        # Usage opt-out is a Chat transport switch, not a Responses parameter.
        if protocol == 'oai_chat':
            parameters['stream_usage'] = supplied['stream_usage']
    if protocol == 'oai_chat':
        if 'stream_usage' not in parameters:
            parameters['stream_usage'] = True
        output_field = parameters.setdefault('output_field', 'max_tokens')
        if output_field not in ('max_tokens', 'max_completion_tokens'):
            raise ModelConfigError('parameters.output_field is invalid for oai_chat')
    elif protocol == 'oai_responses':
        if 'stream_usage' in parameters:
            raise ModelConfigError('stream_usage is only valid for oai_chat')
    elif protocol == 'anthropic_messages':
        if purpose not in _AGENTIC_PURPOSES and 'prompt_cache' not in parameters:
            # One-shot auxiliary calls opt out of Anthropic cache writes by default
            # to avoid paying 1.25x cache-write surcharges on single-use prompts.
            parameters['prompt_cache'] = False
    generation_limit = max_output_tokens
    if reserve < (max_tokens or 0):
        raise ModelConfigError('output_reserve must be at least max_tokens')
    if context_window - reserve - safety <= 0:
        raise ModelConfigError('context_window must exceed output_reserve plus context_safety')
    sources = {
        'model_id': f'models.{profile_id}',
        'protocol': f'models.{profile_id}',
        'base_url': f'channels.{profile.channel}',
        'max_tokens': ('compaction' if purpose == 'compaction' else
                       f'models.{profile_id}' if max_output_tokens is not None else 'default'),
        'max_output_tokens': f'models.{profile_id}',
        'output_reserve': 'compaction' if purpose == 'compaction' else 'request.max_tokens',
    }
    if profile.context_trigger is not None:
        sources['context_trigger'] = f'models.{profile_id}'
    for key in supplied:
        sources[key] = 'override'
    result = ResolvedModel(
        purpose=purpose, profile_id=profile_id, channel_id=profile.channel,
        model_id=model_id, base_url=base_url,
        driver=driver, protocol=protocol, vision=profile.vision,
        timeout=connect_timeout, read_timeout=timeout,
        context_window=context_window, output_reserve=reserve,
        context_safety=safety, generation_limit=generation_limit,
        max_output_tokens=max_output_tokens, reasoning=profile.reasoning, reasoning_effort=effort,
        max_tokens=max_tokens, parameters=parameters,
        source={**config.sources, **sources, 'profile': profile_id, 'purpose': purpose},
        credential_file=channel.credential_file,
        pricing=dict(profile.pricing) if profile.pricing is not None else None,
        context_trigger=profile.context_trigger,
    )
    from nova.model.thinking import Thinking, apply_thinking
    explicit_effort = supplied.get('reasoning_effort')
    return apply_thinking(result, Thinking('effort', effort=explicit_effort)
                          if explicit_effort is not None else Thinking())
