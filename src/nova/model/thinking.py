"""Pure thinking intent compilation shared by foreground and auxiliary requests."""
from copy import deepcopy
from dataclasses import dataclass, replace

from nova.model.profiles import ModelConfigError
from nova.model.thinking_formats import CONTROL_FIELDS, compile_dialect, validate_dialect

THINKING_FIELDS = CONTROL_FIELDS


@dataclass(frozen=True)
class Thinking:
    """Exclusive intent; inherit preserves the supplied profile's native parameters."""
    mode: str = 'inherit'
    effort: str | None = None
    budget: int | None = None

    def __post_init__(self):
        if self.mode not in {'inherit', 'off', 'on', 'effort', 'budget'}:
            raise ModelConfigError('Unknown thinking mode')
        if self.mode == 'effort':
            if not isinstance(self.effort, str) or not self.effort or self.budget is not None:
                raise ModelConfigError('Thinking effort requires only a nonempty effort')
        elif self.mode == 'budget':
            if type(self.budget) is not int or self.budget < 1 or self.effort is not None:
                raise ModelConfigError('Thinking budget requires only an integer >= 1')
        elif self.effort is not None or self.budget is not None:
            raise ModelConfigError('Thinking inherit/off cannot also specify effort or budget')


def supported_efforts(spec):
    """Advertise only presets accepted by the same compiler used for requests."""
    from nova.model.thinking_auto import EFFORT_LEVELS
    candidates = spec.reasoning['options'] if spec.reasoning is not None else EFFORT_LEVELS
    result = []
    for effort in candidates:
        try:
            apply_thinking(spec, Thinking('effort', effort=effort))
        except ModelConfigError:
            continue
        result.append(effort)
    return result


_DEFAULT_THINKING = Thinking()


def apply_thinking(spec, thinking=_DEFAULT_THINKING):
    """Return an isolated spec, removing competing controls only on explicit intent."""
    if not isinstance(thinking, Thinking):
        raise ModelConfigError('thinking must be a Thinking intent')
    spec = deepcopy(spec)
    values = spec.parameters
    effort = spec.reasoning_effort
    automatic = 'thinking_format' not in values
    original_reasoning = spec.reasoning
    original_dialect = {key: values[key] for key in
                        ('thinking_supports_off', 'thinking_budget_min', 'thinking_budget_max')
                        if key in values}
    logical = thinking.effort if thinking.mode == 'effort' else None
    if (automatic and thinking.mode == 'inherit' and not CONTROL_FIELDS.intersection(values)
            and spec.reasoning is not None):
        thinking = Thinking('effort', effort=spec.reasoning_effort or spec.reasoning['default'])
        logical = thinking.effort
    if automatic and thinking.mode != 'inherit':
        from nova.model.thinking_auto import auto_thinking
        spec, thinking = auto_thinking(spec, thinking)
        values = spec.parameters
    if 'thinking_format' in values:
        effort = compile_dialect(spec, thinking)
    if spec.protocol == 'anthropic_messages':
        budget = values.get('thinking_budget')
        if budget is not None and (type(budget) is not int or budget < 1024
                                   or spec.max_tokens is None or budget >= spec.max_tokens):
            raise ModelConfigError('Anthropic thinking budget must be >= 1024 and below max_tokens')
    validation_values = values
    if automatic and 'thinking_format' not in values:
        from nova.model.thinking_auto import automatic_format, forced_thinking
        detected = automatic_format(spec.model_id, spec.protocol)
        if (detected in {'qwen', 'qwen_omni', 'glm', 'kimi', 'kimi_effort'} or
                {'enable_thinking', 'thinking_config', 'output_config'}.intersection(values)):
            validation_values = {**values, 'thinking_format': detected}
            if forced_thinking(spec.model_id, detected) and (
                    values.get('enable_thinking') is False or
                    (isinstance(values.get('thinking'), dict) and values['thinking'].get('type') == 'disabled') or
                    values.get('reasoning_effort') == 'none'):
                raise ModelConfigError('Model does not support thinking off')
    validate_dialect(validation_values, spec.protocol)
    if validation_values.get('thinking_format') == 'glm':
        from nova.model.thinking_glm import validate_model
        validate_model(values, spec.model_id)
    if automatic:
        # Detection is request-local, not an explicit profile override. Never
        # pin its temporary dialect or generated presets into a saved spec.
        for key in ('thinking_format', 'thinking_supports_off', 'thinking_budget_min',
                    'thinking_budget_max'):
            values.pop(key, None)
        values.update(original_dialect)
        if logical is not None:
            effort = logical
    return replace(spec, reasoning=original_reasoning, reasoning_effort=effort, parameters=values)
