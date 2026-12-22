"""Side-effect-free model catalog configuration."""
from dataclasses import dataclass, field, replace
from pathlib import Path
import math
import re
from urllib.parse import urlsplit

from nova.model.thinking_formats import DIALECT_FIELDS, CONTROL_FIELDS, validate_dialect
from nova.model.protocols import PROTOCOL_IDS
from nova.model.schema import RUN_FIELDS, ModelConfigError, _fields, _table, read_layer

PARAMETER_FIELDS = frozenset({'output_field', 'reasoning_effort', 'stream_usage',
                              'stream', 'reasoning_replay', 'reasoning_summary', 'store',
                              'system_role', 'reasoning_field', 'thinking_budget', 'thinking',
                              'reasoning_placeholder', 'clear_thinking', 'prompt_cache',
                              'api_key_header'}) | DIALECT_FIELDS | CONTROL_FIELDS
PRICING_RATE_FIELDS = frozenset({'input_per_1m', 'output_per_1m', 'cached_input_per_1m', 'cache_write_per_1m'})
PRICING_FIELDS = PRICING_RATE_FIELDS | frozenset({'currency'})
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')


@dataclass(frozen=True)
class ChannelConfig:
    base_url: str
    driver: str = 'oai_models'
    connect_timeout: float = 15.0
    credential_file: str | None = None


@dataclass(frozen=True)
class ModelProfile:
    channel: str
    model_id: str
    context_window: int
    protocol: str
    vision: bool = False
    max_tokens: int | None = None
    reasoning: dict | None = None
    timeout: float | None = None
    read_timeout: float | None = None
    parameters: dict | None = None
    pricing: dict | None = None
    context_trigger: int | None = None


@dataclass(frozen=True)
class ModelConfig:
    channels: dict
    models: dict
    tags: dict
    selection: dict
    compaction: dict
    sources: dict
    run: dict
    fallback: dict = field(default_factory=dict)


def _string(value, path):
    if type(value) is not str or not value.strip():
        raise ModelConfigError(f'{path} must be a non-empty string')
    return value


def _identifier(value, path):
    value = _string(value, path)
    if not _IDENTIFIER.fullmatch(value):
        raise ModelConfigError(f'{path} must be a stable identifier')
    return value


def _integer(value, path, minimum=1):
    if type(value) is not int or value < minimum:
        raise ModelConfigError(f'{path} must be an integer >= {minimum}')
    return value


def _number(value, path, minimum=0.0, exclusive=False):
    valid = type(value) in (int, float) and math.isfinite(value)
    below = valid and (value <= minimum if exclusive else value < minimum)
    if not valid or below:
        requirement = f'> {minimum}' if exclusive else f'>= {minimum}'
        raise ModelConfigError(f'{path} must be a finite number {requirement}')
    return float(value)


def _url(value, path):
    value = _string(value, path)
    # Trailing '$' is an explicit verbatim-URL escape hatch for non-standard relays.
    check_value = value[:-1] if value.endswith('$') and len(value) > 1 else value
    try:
        parsed = urlsplit(check_value)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
                parsed.username is not None or parsed.password is not None or
                parsed.query or parsed.fragment or value.strip() != value):
            raise ValueError
    except ValueError:
        raise ModelConfigError(f'{path} must be an http(s) URL without credentials, query or fragment') from None
    return value


def _protocol(value, path):
    value = _string(value, path)
    if value not in PROTOCOL_IDS:
        raise ModelConfigError(f'{path} has unsupported protocol: {value}')
    return value


def _parameters(value, path):
    table = _fields(value, PARAMETER_FIELDS, (), path)
    result = dict(table)
    validate_dialect(result)
    if 'reasoning_placeholder' in result:
        _string(result['reasoning_placeholder'], f'{path}.reasoning_placeholder')
    if 'thinking_budget' in result and (type(result['thinking_budget']) is not int
                                       or result['thinking_budget'] < 1):
        raise ModelConfigError(f'{path}.thinking_budget must be an integer >= 1')
    if 'thinking' in result and result.get('thinking_format') not in {'kimi', 'kimi_effort'}:
        thinking = result['thinking']
        if not isinstance(thinking, dict) or set(thinking) != {'type'}:
            raise ModelConfigError(f'{path}.thinking must contain only type')
        _string(thinking['type'], f'{path}.thinking.type')
    if 'output_field' in result and result['output_field'] not in ('max_tokens', 'max_completion_tokens'):
        raise ModelConfigError(f'{path}.output_field must be max_tokens or max_completion_tokens')
    if 'reasoning_effort' in result:
        _string(result['reasoning_effort'], f'{path}.reasoning_effort')
    for key in ('stream_usage', 'stream', 'reasoning_replay', 'store', 'enable_thinking', 'prompt_cache'):
        if key in result and type(result[key]) is not bool:
            raise ModelConfigError(f'{path}.{key} must be a boolean')
    if result.get('system_role', 'system') not in ('system', 'developer'):
        raise ModelConfigError(f'{path}.system_role must be system or developer')
    if result.get('reasoning_field', 'reasoning_content') not in ('reasoning_content', 'reasoning'):
        raise ModelConfigError(f'{path}.reasoning_field must be reasoning_content or reasoning')
    if 'reasoning_summary' in result and result['reasoning_summary'] not in ('auto', 'concise', 'detailed'):
        raise ModelConfigError(f'{path}.reasoning_summary must be auto, concise or detailed')
    if 'api_key_header' in result and result['api_key_header'] not in ('x-api-key', 'bearer', 'auto'):
        raise ModelConfigError(f'{path}.api_key_header must be x-api-key, bearer or auto')
    return result


def _pricing(value, path):
    table = _fields(value, PRICING_FIELDS, (), path)
    if not (set(table) & PRICING_RATE_FIELDS):
        raise ModelConfigError(f'{path} must specify at least one token rate')
    result = {}
    for key in PRICING_RATE_FIELDS:
        if key in table:
            result[key] = _number(table[key], f'{path}.{key}', minimum=0.0)
    currency = table.get('currency', 'USD')
    currency = _string(currency, f'{path}.currency').strip().upper()
    if len(currency) > 8 or not currency.isascii():
        raise ModelConfigError(f'{path}.currency must be a short ASCII currency code')
    result['currency'] = currency
    return result


def model_pricing_map(config) -> dict[str, dict]:
    """Return configured per-profile token pricing tables, omitting unpriced profiles."""
    if config is None:
        return {}
    return {name: dict(profile.pricing) for name, profile in config.models.items() if profile.pricing}


def parse_model_config(data, *, source='<memory>', channel_source='config', model_source='config'):
    root = _fields(data, ('channels', 'models', 'tags', 'selection', 'compaction', 'defaults', 'run', 'fallback'),
                   ('channels', 'models'), 'root')
    raw_channels = _table(root['channels'], 'channels')
    raw_models = _table(root['models'], 'models')
    defaults = dict(_fields(root.get('defaults', {}),
                            ('vision', 'context_window', 'max_tokens', 'timeout', 'read_timeout',
                             'parameters', 'pricing', 'context_trigger'),
                            (), 'defaults'))
    channels, models = {}, {}
    for name, value in raw_channels.items():
        _identifier(name, f'channels.{name}')
        path = f'channels.{name}'
        item = _fields(value, ('base_url', 'driver', 'connect_timeout'),
                       ('base_url',), path)
        channels[name] = ChannelConfig(
            base_url=_url(item['base_url'], f'{path}.base_url'),
            driver=_identifier(item.get('driver', 'oai_models'), f'{path}.driver'),
            connect_timeout=_number(item.get('connect_timeout', 15), f'{path}.connect_timeout', exclusive=True),
        )
    for name, value in raw_models.items():
        _identifier(name, f'models.{name}')
        path = f'models.{name}'
        raw = _table(value, path)
        inherited = {**defaults, **raw}
        if 'parameters' in defaults or 'parameters' in raw:
            inherited['parameters'] = {**_table(defaults.get('parameters', {}), 'defaults.parameters'),
                                       **_table(raw.get('parameters', {}), f'{path}.parameters')}
        if 'pricing' in defaults or 'pricing' in raw:
            inherited['pricing'] = {**_table(defaults.get('pricing', {}), 'defaults.pricing'),
                                    **_table(raw.get('pricing', {}), f'{path}.pricing')}
        item = _fields(inherited, ('channel', 'model_id', 'protocol', 'vision', 'context_window',
                               'max_tokens', 'timeout', 'read_timeout', 'parameters', 'reasoning',
                               'pricing', 'context_trigger'),
                       ('channel', 'model_id', 'context_window', 'protocol'), path)
        vision = item.get('vision', False)
        if type(vision) is not bool:
            raise ModelConfigError(f'{path}.vision must be a boolean')
        for size_field in ('context_window', 'max_tokens'):
            if size_field in item:
                _integer(item[size_field], f'{path}.{size_field}')
        if 'context_trigger' in item:
            _integer(item['context_trigger'], f'{path}.context_trigger', minimum=4000)
            if item['context_trigger'] > item['context_window']:
                raise ModelConfigError(f'{path}.context_trigger cannot exceed context_window')
        reasoning = None
        if 'reasoning' in item:
            reasoning = dict(_fields(item['reasoning'], ('options', 'default', 'values'),
                                     ('options', 'default'), f'{path}.reasoning'))
            options = reasoning['options']
            if (type(options) is not list or not options or
                    any(not isinstance(v, str) or not v.strip() for v in options) or
                    len(set(options)) != len(options) or reasoning['default'] not in options):
                raise ModelConfigError(f'{path}.reasoning requires unique options and a default in options')
            values = _table(reasoning.get('values', {}), f'{path}.reasoning.values')
            if any(k not in options or not isinstance(v, str) or not v.strip()
                   for k, v in values.items()):
                raise ModelConfigError(f'{path}.reasoning.values must map declared options to nonempty strings')
            reasoning['values'] = dict(values)
            if 'reasoning_effort' in item.get('parameters', {}):
                raise ModelConfigError(f'{path}: use reasoning presets instead of parameters.reasoning_effort')
        if item.get('max_tokens', 1) > item['context_window']:
            raise ModelConfigError(f'{path}.max_tokens cannot exceed context_window')
        models[name] = ModelProfile(
            channel=_identifier(item['channel'], f'{path}.channel'),
            model_id=_string(item['model_id'], f'{path}.model_id'),
            context_window=item['context_window'],
            protocol=_protocol(item['protocol'], f'{path}.protocol'),
            vision=vision,
            max_tokens=item.get('max_tokens'),
            reasoning=reasoning,
            timeout=_number(item['timeout'], f'{path}.timeout', exclusive=True) if 'timeout' in item else None,
            read_timeout=_number(item['read_timeout'], f'{path}.read_timeout', exclusive=True) if 'read_timeout' in item else None,
            parameters=_parameters(item.get('parameters', {}), f'{path}.parameters'),
            pricing=_pricing(item['pricing'], f'{path}.pricing') if 'pricing' in item else None,
            context_trigger=item.get('context_trigger'),
        )
    for name, model in models.items():
        if model.channel not in channels:
            raise ModelConfigError(f'models.{name}.channel references unknown channel: {model.channel}')
        protocol = model.protocol
        validate_dialect({**defaults.get('parameters', {}), **model.parameters}, protocol)
        if 'reasoning_placeholder' in model.parameters and protocol != 'oai_chat':
            raise ModelConfigError(f'models.{name}.parameters.reasoning_placeholder is only valid for oai_chat')
    tags = {}
    for tag, members in _table(root.get('tags', {}), 'tags').items():
        _identifier(tag, f'tags.{tag}')
        if type(members) is not list:
            raise ModelConfigError(f'tags.{tag} must be an array of model profile identifiers')
        seen = set()
        for member in members:
            _identifier(member, f'tags.{tag} member')
            if member not in models:
                raise ModelConfigError(f'tags.{tag} references unknown model profile: {member}')
            if member in seen:
                raise ModelConfigError(f'tags.{tag} contains duplicate model profile: {member}')
            seen.add(member)
        tags[tag] = tuple(members)
    raw_selection = dict(_fields(
        root.get('selection', {}),
        ('main', 'compaction', 'text', 'image', 'subagent', 'subagent_research', 'subagent_general', 'approval'),
        (),
        'selection',
    ))
    # Tolerate legacy selection.approval in existing models.toml files without activating it.
    raw_selection.pop('approval', None)
    selection = raw_selection
    for purpose, profile in selection.items():
        _identifier(profile, f'selection.{purpose}')
        if profile not in models:
            raise ModelConfigError(f'selection.{purpose} references unknown model profile: {profile}')
    fallback = dict(_fields(root.get('fallback', {}), ('main', 'compaction', 'cooldown'), (), 'fallback'))
    for purpose in ('main', 'compaction'):
        chain = fallback.get(purpose, [])
        if type(chain) is not list:
            raise ModelConfigError(f'fallback.{purpose} must be an array of model profile names')
        for name in chain:
            _identifier(name, f'fallback.{purpose}')
            if name not in models:
                raise ModelConfigError(f'fallback.{purpose} references unknown model profile: {name}')
        if len(set(chain)) != len(chain):
            raise ModelConfigError(f'fallback.{purpose} contains duplicate model profiles')
        fallback[purpose] = list(chain)
    fallback['cooldown'] = _number(fallback.get('cooldown', 300), 'fallback.cooldown')
    raw_compaction = root.get('compaction', {})
    compaction = dict(_fields(raw_compaction, ('output_reserve', 'max_tokens'), (), 'compaction'))
    if 'output_reserve' in compaction:
        _integer(compaction['output_reserve'], 'compaction.output_reserve', minimum=0)
    if 'max_tokens' in compaction:
        _integer(compaction['max_tokens'], 'compaction.max_tokens')
        if ('output_reserve' in compaction and
                compaction['output_reserve'] < compaction['max_tokens']):
            raise ModelConfigError('compaction.output_reserve must be at least max_tokens')
    return ModelConfig(channels, models, tags, selection, compaction,
                       {'file': str(source), 'channels': channel_source, 'models': model_source},
                       dict(_fields(root.get('run', {}), RUN_FIELDS, (), 'run')), fallback)


def load_model_config(path):
    path = Path(path).expanduser().resolve()
    if not path.is_dir():
        raise ModelConfigError('Model configuration must be a directory containing channels.toml, models.toml and settings.toml')
    return load_config_directory(path)


def load_config_directory(source, *, channel_source='config', model_source='config'):
    channel_path = source / 'channels.toml'
    channels = read_layer(channel_path, {'channels'})
    models = read_layer(source / 'models.toml', {'models', 'tags', 'defaults'})
    settings = read_layer(source / 'settings.toml', {'selection', 'compaction', 'fallback', 'retention', *RUN_FIELDS})
    settings = {**{key: value for key, value in settings.items() if key in ('selection', 'compaction', 'fallback')},
                'run': {key: value for key, value in settings.items() if key in RUN_FIELDS}}
    raw_channels = channels.get('channels', {})
    if type(raw_channels) is not dict:
        raise ModelConfigError('channels must be a table')
    sanitized = {}
    for name, value in raw_channels.items():
        item = dict(_fields(value, {'base_url', 'api_key', 'driver', 'connect_timeout'},
                            {'base_url', 'api_key'}, f'channels.{name}'))
        if type(item['api_key']) is not str:
            raise ModelConfigError(f'channels.{name}.api_key must be a string')
        raw_api_key = item['api_key'].strip()
        if raw_api_key.startswith('credential://'):
            from nova.credential_vault import parse_credential_ref
            if not parse_credential_ref(raw_api_key):
                raise ModelConfigError(
                    f'channels.{name}.api_key must be a valid credential://service/field reference')
        item.pop('api_key')
        sanitized[name] = item
    config = parse_model_config({**models, **settings, 'channels': sanitized}, source=source,
                                channel_source=channel_source, model_source=model_source)
    return replace(config, channels={
        name: replace(channel, credential_file=str(channel_path))
        for name, channel in config.channels.items()
    })
