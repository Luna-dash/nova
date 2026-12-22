"""Explicit wire dialects; never infer capabilities from vendor/model names."""
from dataclasses import replace

from nova.model.schema import ModelConfigError

FORMATS = {
    'openai': {'oai_chat', 'oai_responses'},
    'qwen': {'oai_chat'}, 'qwen_omni': {'oai_chat'},
    'deepseek': {'oai_chat', 'oai_responses', 'anthropic_messages'},
    'glm': {'oai_chat'}, 'kimi': {'oai_chat'}, 'kimi_effort': {'oai_chat'}, 'gemini': {'oai_chat'},
    'anthropic_budget': {'anthropic_messages'},
    'anthropic_adaptive': {'anthropic_messages'},
    'none': {'oai_chat', 'oai_responses', 'anthropic_messages'},
}
CONTROL_FIELDS = frozenset({'reasoning_effort', 'reasoning_summary', 'thinking',
                            'thinking_budget', 'enable_thinking', 'thinking_config', 'output_config'})
DIALECT_FIELDS = frozenset({'thinking_format', 'thinking_supports_off', 'thinking_budget_min',
                            'thinking_budget_max'})


DEEPSEEK_EFFORTS = {
    'minimal': 'low', 'low': 'low', 'medium': 'high', 'high': 'high',
    'xhigh': 'high', 'max': 'max', 'ultra': 'max',
}


def _validate_deepseek(values, protocol):
    allowed = {'oai_chat': {'thinking', 'reasoning_effort'},
               'oai_responses': {'reasoning_effort'},
               'anthropic_messages': {'thinking', 'output_config'}}
    if protocol is not None and (CONTROL_FIELDS.intersection(values) - allowed[protocol]):
        raise ModelConfigError('DeepSeek thinking fields do not match protocol')
    output = values.get('output_config')
    effort = output['effort'] if output is not None else values.get('reasoning_effort')
    if effort is not None and (type(effort) is not str or
            effort not in DEEPSEEK_EFFORTS and not (protocol in (None, 'oai_responses') and effort == 'none')):
        raise ModelConfigError('DeepSeek effort must map to low/high/max (Responses also accepts none)')


def validate_dialect(values, protocol=None):
    fmt = values.get('thinking_format')
    if fmt is not None and (type(fmt) is not str or fmt not in FORMATS):
        raise ModelConfigError('Unknown thinking_format')
    if fmt is not None and protocol is not None and protocol not in FORMATS[fmt]:
        raise ModelConfigError(f'thinking_format {fmt} is incompatible with {protocol}')
    if 'thinking_supports_off' in values and type(values['thinking_supports_off']) is not bool:
        raise ModelConfigError('thinking_supports_off must be a boolean')
    for key in ('thinking_budget_min', 'thinking_budget_max'):
        if key in values and (type(values[key]) is not int or values[key] < 0):
            raise ModelConfigError(f'{key} must be a nonnegative integer')
    if values.get('thinking_budget_min', 0) > values.get('thinking_budget_max', float('inf')):
        raise ModelConfigError('thinking budget min exceeds max')
    if fmt is None:
        if (DIALECT_FIELDS - {'thinking_format'}).intersection(values) or {
                'enable_thinking', 'thinking_config', 'output_config', 'clear_thinking'}.intersection(values):
            raise ModelConfigError('Provider controls require thinking_format')
        return
    allowed = {
        'openai': {'reasoning_effort', 'reasoning_summary'},
        'qwen': {'enable_thinking', 'thinking_budget'},
        'qwen_omni': {'reasoning_effort'}, 'kimi_effort': {'reasoning_effort'},
        'deepseek': {'thinking', 'reasoning_effort', 'output_config'},
        'glm': {'thinking', 'reasoning_effort'}, 'kimi': {'thinking'},
        'gemini': {'reasoning_effort', 'thinking_config'},
        'anthropic_budget': {'thinking', 'thinking_budget'},
        'anthropic_adaptive': {'thinking', 'output_config'}, 'none': set(),
    }[fmt]
    if (CONTROL_FIELDS.intersection(values) - allowed):
        raise ModelConfigError(f'Unexpected thinking controls for {fmt}')
    toggle = values.get('thinking')
    if toggle is not None:
        types = {'adaptive', 'disabled'} if fmt == 'anthropic_adaptive' else {'enabled', 'disabled'}
        if fmt == 'kimi':
            valid = (type(toggle) is dict and not set(toggle) - {'type', 'keep'}
                     and toggle.get('type') in types and toggle.get('keep') in (None, 'all'))
        else:
            valid = type(toggle) is dict and set(toggle) == {'type'} and toggle['type'] in types
        if not valid:
            raise ModelConfigError(f'Invalid thinking toggle for {fmt}')
    if 'clear_thinking' in values and (fmt != 'glm' or type(values['clear_thinking']) is not bool):
        raise ModelConfigError('clear_thinking requires GLM and a boolean')
    if fmt in {'qwen_omni', 'kimi_effort'} and 'reasoning_effort' in values:
        choices = ({'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'}
                   if fmt == 'qwen_omni' else {'low', 'high', 'max'})
        if values['reasoning_effort'] not in choices:
            raise ModelConfigError(f'Unsupported effort for {fmt}')
    if 'enable_thinking' in values and type(values['enable_thinking']) is not bool:
        raise ModelConfigError('enable_thinking must be a boolean')
    config = values.get('thinking_config')
    if config is not None:
        if type(config) is not dict or len(config) != 1:
            raise ModelConfigError('thinking_config requires exactly one budget or level')
        if 'thinking_budget' in config:
            budget = config['thinking_budget']
            if type(budget) is not int or budget < -1:
                raise ModelConfigError('Gemini thinking budget must be >= -1')
        elif ('thinking_level' not in config or config['thinking_level'] not in
              ('minimal', 'low', 'medium', 'high')):
            raise ModelConfigError('Invalid Gemini thinking level')
        if 'reasoning_effort' in values:
            raise ModelConfigError('Gemini effort and thinking_config are mutually exclusive')
    output = values.get('output_config')
    if output is not None and (type(output) is not dict or set(output) != {'effort'}
                               or type(output['effort']) is not str or not output['effort']):
        raise ModelConfigError('output_config requires a nonempty effort')
    if fmt == 'deepseek':
        _validate_deepseek(values, protocol)
    disabled = (toggle == {'type': 'disabled'} or values.get('enable_thinking') is False
                or values.get('reasoning_effort') == 'none'
                or config == {'thinking_budget': 0})
    if disabled and not values.get('thinking_supports_off', True):
        raise ModelConfigError('Profile does not support thinking off')
    if disabled and any(k in values for k in ('thinking_budget', 'output_config')):
        raise ModelConfigError('Disabled thinking cannot carry a budget or adaptive effort')
    if toggle == {'type': 'disabled'} and 'reasoning_effort' in values:
        raise ModelConfigError('Disabled thinking cannot carry effort')
    budget = values.get('thinking_budget', (config or {}).get('thinking_budget'))
    if budget is not None and budget > 0:
        if type(budget) is not int or not values.get('thinking_budget_min', 1) <= budget <= values.get('thinking_budget_max', float('inf')):
            raise ModelConfigError('Thinking budget is outside declared model limits')


def compile_dialect(spec, thinking):
    """Mutates only an already isolated parameter dict. Returns logical effort."""
    values = spec.parameters
    fmt = values['thinking_format']
    validate_dialect(values, spec.protocol)
    if thinking.mode == 'inherit':
        if CONTROL_FIELDS.intersection(values) or spec.reasoning is None or fmt in {'none', 'anthropic_budget'}:
            return spec.reasoning_effort
        default = spec.reasoning_effort or spec.reasoning['default']
        wire = spec.reasoning.get('values', {}).get(default, default)
        from nova.model.thinking_glm import generation
        from nova.model.thinking_names import public_model
        toggle_only = fmt in {'qwen', 'kimi'} or (
            fmt == 'glm' and public_model(spec.model_id).startswith('glm-')
            and generation(spec.model_id) is None)
        thinking = (replace(thinking, mode='off' if wire == 'none' else 'on') if toggle_only
                    else replace(thinking, mode='effort', effort=default))
    keep = (values.get('thinking') or {}).get('keep')
    for key in CONTROL_FIELDS:
        values.pop(key, None)
    effort = None
    wire_effort = None
    if thinking.mode == 'effort':
        if spec.reasoning is None or thinking.effort not in spec.reasoning['options']:
            raise ModelConfigError('Effort requires declared model presets')
        effort = thinking.effort
        wire_effort = spec.reasoning.get('values', {}).get(effort, effort)
    off = thinking.mode == 'off' or wire_effort == 'none'
    if fmt == 'none':
        raise ModelConfigError('Profile declares no thinking controls')
    if off and not values.get('thinking_supports_off', True):
        raise ModelConfigError('Profile does not support thinking off')
    if thinking.mode == 'budget':
        if fmt not in {'qwen', 'gemini', 'anthropic_budget'}:
            raise ModelConfigError(f'{fmt} does not support thinking budget')
        minimum = values.get('thinking_budget_min', 1024 if fmt == 'anthropic_budget' else 1)
        maximum = values.get('thinking_budget_max', float('inf'))
        if not minimum <= thinking.budget <= maximum:
            raise ModelConfigError('Thinking budget is outside declared model limits')
    if fmt == 'openai':
        if thinking.mode in {'on', 'budget'}:
            raise ModelConfigError('OpenAI thinking requires an explicit effort preset')
        values['reasoning_effort'] = 'none' if off else wire_effort
    elif fmt in {'qwen_omni', 'kimi_effort'}:
        if thinking.mode == 'budget':
            raise ModelConfigError(f'{fmt} does not support thinking budget')
        if off and fmt == 'kimi_effort':
            raise ModelConfigError('Kimi K3 does not support thinking off')
        values['reasoning_effort'] = 'none' if off else wire_effort or (
            'xhigh' if fmt == 'qwen_omni' else 'max')
    elif fmt == 'glm':
        from nova.model.thinking_glm import compile_glm
        compile_glm(spec, thinking, wire_effort, off)
    elif fmt in {'qwen', 'kimi'}:
        if thinking.mode == 'effort' and not off:
            raise ModelConfigError(f'{fmt} supports a thinking toggle, not effort')
        if fmt == 'qwen':
            values['enable_thinking'] = not off
            if thinking.mode == 'budget':
                values['thinking_budget'] = thinking.budget
        else:
            values['thinking'] = {'type': 'disabled' if off else 'enabled'}
            if fmt == 'kimi' and keep is not None:
                values['thinking']['keep'] = keep
    elif fmt == 'deepseek':
        if wire_effort is not None and not off:
            if wire_effort not in DEEPSEEK_EFFORTS:
                raise ModelConfigError('Unsupported DeepSeek effort')
            wire_effort = DEEPSEEK_EFFORTS[wire_effort]
        if spec.protocol == 'oai_responses':
            values['reasoning_effort'] = 'none' if off else wire_effort or 'high'
        else:
            values['thinking'] = {'type': 'disabled' if off else 'enabled'}
            if wire_effort is not None and not off:
                if spec.protocol == 'anthropic_messages':
                    values['output_config'] = {'effort': wire_effort}
                else:
                    values['reasoning_effort'] = wire_effort
    elif fmt == 'gemini':
        if off:
            values['thinking_config'] = {'thinking_budget': 0}
        elif thinking.mode == 'budget':
            values['thinking_config'] = {'thinking_budget': thinking.budget}
        elif thinking.mode == 'effort':
            values['reasoning_effort'] = wire_effort
        else:
            raise ModelConfigError('Gemini thinking requires effort or budget')
    elif fmt == 'anthropic_budget':
        if not off and thinking.mode != 'budget':
            raise ModelConfigError('Anthropic manual thinking requires a token budget')
        values['thinking'] = {'type': 'disabled' if off else 'enabled'}
        if not off:
            values['thinking_budget'] = thinking.budget
    elif fmt == 'anthropic_adaptive':
        values['thinking'] = {'type': 'disabled' if off else 'adaptive'}
        if wire_effort is not None and not off:
            values['output_config'] = {'effort': wire_effort}
    return 'none' if off else effort


def chat_thinking_kwargs(values):
    """SDK arguments: extension fields merge into JSON; Gemini nests a real extra_body."""
    result = {}
    if values.get('reasoning_effort') is not None:
        result['reasoning_effort'] = values['reasoning_effort']
    extra = {key: values[key] for key in ('thinking', 'enable_thinking', 'thinking_budget', 'clear_thinking')
             if key in values}
    if 'thinking_config' in values:
        extra['extra_body'] = {'google': {'thinking_config': values['thinking_config']}}
    if extra:
        result['extra_body'] = extra
    return result
