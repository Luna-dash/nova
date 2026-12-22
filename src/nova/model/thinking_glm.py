"""Verified GLM 5.2/5.3 reasoning contracts; no endpoint or hidden-route guessing."""
from nova.model.schema import ModelConfigError


def generation(model_id):
    # Reuse the anchored public-name/namespace rules used by auto detection.
    from nova.model.thinking_names import public_model
    name = public_model(model_id)
    for version in ('5.2', '5.3'):
        if name == 'glm-' + version or name.startswith('glm-' + version + '-'):
            return version
    return None


def effort_value(model_id, effort):
    from nova.model.thinking_names import public_model
    version = generation(model_id)
    if version is None and public_model(model_id).startswith('glm-'):
        raise ModelConfigError('This GLM generation has no verified effort support')
    if effort not in {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'}:
        raise ModelConfigError('Unsupported GLM effort')
    if version == '5.2':
        return {'none': 'none', 'minimal': 'none', 'low': 'high', 'medium': 'high',
                'high': 'high', 'xhigh': 'max', 'max': 'max'}[effort]
    # Explicit GLM dialect on renamed routes uses the current canonical enums.
    return {'none': 'none', 'minimal': 'low', 'low': 'low', 'medium': 'high',
            'high': 'high', 'xhigh': 'max', 'max': 'max'}[effort]


def validate_model(values, model_id):
    from nova.model.thinking_names import public_model
    version = generation(model_id)
    effort = values.get('reasoning_effort')
    if effort is not None:
        allowed = ({'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'}
                   if version == '5.2' else {'low', 'high', 'max'})
        if ((version is None and public_model(model_id).startswith('glm-')) or effort not in allowed):
            raise ModelConfigError('Unsupported reasoning_effort for this GLM generation')
    if version == '5.3' and (values.get('thinking') or {}).get('type') == 'disabled':
        raise ModelConfigError('GLM-5.3 does not support thinking off')


def compile_glm(spec, thinking, wire_effort, off):
    values = spec.parameters
    if thinking.mode == 'effort' and not off:
        wire_effort = effort_value(spec.model_id, wire_effort)
        off = wire_effort == 'none'
    if off and (generation(spec.model_id) == '5.3' or
                not values.get('thinking_supports_off', True)):
        raise ModelConfigError('This GLM model does not support thinking off')
    values['thinking'] = {'type': 'disabled' if off else 'enabled'}
    if not off and wire_effort is not None:
        values['reasoning_effort'] = wire_effort
