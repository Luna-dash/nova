"""Best-effort automatic thinking policy for public model IDs and renamed routes.

Explicit profile dialects remain authoritative. Public names are recognized only
at the start, optionally in their vendor's own namespace, never by substring.
Unknown routes use their configured API protocol, not a guessed hidden vendor.
"""
from dataclasses import replace
import re

from nova.model.schema import ModelConfigError
from nova.model.thinking_formats import CONTROL_FIELDS
from nova.model.thinking_names import public_model

EFFORT_LEVELS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
def automatic_format(model_id, protocol):
    name = public_model(model_id)
    if re.match(r'^deepseek-(?:v\d|r\d|chat(?:$|-)|reasoner(?:$|-))', name):
        return 'deepseek'
    if protocol == 'oai_chat':
        if re.match(r'^qwen3\.8-omni-flash(?:$|-)', name):
            return 'qwen_omni'
        if re.match(r'^qwen(?:\d|-(?:plus|max|flash|turbo)(?:$|-))|^qwq(?:$|-)', name):
            return 'qwen'
        if re.match(r'^glm-(?:4\.[5-9]|[5-9])', name):
            return 'glm'
        if re.match(r'^kimi-(?:k3(?:$|[.-]))', name):
            return 'kimi_effort'
        if re.match(r'^kimi-k2', name):
            return 'kimi'
        if re.match(r'^gemini-(?:2\.5|[3-9])', name):
            return 'gemini'
    if protocol == 'anthropic_messages':
        # Older Claude models use manual budgets; contemporary and unknown
        # Messages routes use the standard adaptive thinking control.
        version = re.search(r'(?:opus|sonnet)-(\d+)[.-](\d+)', name)
        if name.startswith('claude-') and (version is None or
                tuple(map(int, version.groups())) < (4, 6)):
            return 'anthropic_budget'
        return 'anthropic_adaptive'
    return 'openai'


def forced_thinking(model_id, fmt):
    name = public_model(model_id)
    if fmt == 'qwen':
        return ('-thinking' in name or name.startswith('qwq') or
                any(name == prefix or name.startswith(prefix + '-') for prefix in (
                    'qwen3.7-max-preview', 'qwen3.7-max-2026-05-17',
                    'qwen3.8-2.4t-a95b')))
    if fmt == 'glm':
        return bool(re.match(r'^glm-5\.3(?:$|-)', name))
    return fmt == 'kimi_effort' or (fmt == 'kimi' and
        name.startswith(('kimi-k2-thinking', 'kimi-k2.7-code')))


def auto_thinking(spec, thinking):
    """Prepare an isolated spec for the existing native dialect compiler."""
    fmt = automatic_format(spec.model_id, spec.protocol)
    name = public_model(spec.model_id)
    values = spec.parameters
    thinking_val = values.get('thinking')
    keep = thinking_val.get('keep') if isinstance(thinking_val, dict) else None
    for key in CONTROL_FIELDS:
        values.pop(key, None)
    if keep is not None and fmt == 'kimi':
        values['thinking'] = {'type': 'enabled', 'keep': keep}
    values['thinking_format'] = fmt
    effort = thinking.effort
    # Presets constrain user-selected effort, not the internal off capability.
    # Dialect/model rules (including thinking_supports_off) validate off below.
    if spec.reasoning is not None:
        if thinking.mode == 'effort' and effort not in spec.reasoning['options']:
            raise ModelConfigError('Unknown effort for profile')
        wire = spec.reasoning.get('values', {}).get(effort, effort)
    else:
        wire = effort
    if wire is not None and wire not in EFFORT_LEVELS and fmt != 'openai':
        raise ModelConfigError('Unknown automatic thinking effort')

    # Automatic policy has no default: absence of user intent leaves upstream
    # defaults alone. This temporary preset only feeds the pure native compiler.
    reasoning = {'options': [effort] if effort else list(EFFORT_LEVELS),
                 'default': effort or 'high', 'values': {}}
    if effort is not None:
        reasoning['values'][effort] = wire
    prepared = replace(spec, reasoning=reasoning)

    if fmt == 'gemini':
        if not name.startswith('gemini-2.5-flash'):
            values['thinking_supports_off'] = False
        if wire is not None and wire != 'none':
            mapped = {'xhigh': 'high', 'max': 'high'}.get(wire, wire)
            if mapped == 'minimal' and re.match(r'^gemini-3(?:\.0)?-pro', name):
                mapped = 'low'
            reasoning['values'][effort] = mapped
    elif fmt == 'openai':
        if wire == 'max':
            reasoning['values'][effort] = 'xhigh'
        if thinking.mode == 'on':
            default = spec.reasoning['default'] if spec.reasoning is not None else 'high'
            reasoning['options'] = [default]
            default_wire = (spec.reasoning.get('values', {}).get(default, default)
                            if spec.reasoning is not None else default)
            reasoning['values'][default] = 'xhigh' if default_wire == 'max' else default_wire
            thinking = replace(thinking, mode='effort', effort=default)
    elif forced_thinking(spec.model_id, fmt):
        values['thinking_supports_off'] = False

    if fmt in {'qwen_omni', 'kimi_effort'}:
        mapping = ({'minimal': 'low', 'high': 'xhigh', 'max': 'xhigh'} if fmt == 'qwen_omni'
                   else {'minimal': 'low', 'medium': 'high', 'xhigh': 'max'})
        if wire is not None:
            reasoning['values'][effort] = mapping.get(wire, wire)

    if fmt == 'anthropic_budget' and (thinking.mode in {'on', 'effort'} and wire != 'none'):
        # Manual Claude has no effort knob. Supply a bounded token budget,
        # retaining meaningful output room (up to 1024 tokens) instead of leaving 1 token.
        max_tokens = spec.max_tokens or 0
        if max_tokens <= 1024:
            raise ModelConfigError('Claude thinking requires max_tokens greater than 1024')
        output_reserve = min(1024, max(1, max_tokens - 1024))
        limit = max(1024, max_tokens - output_reserve)
        budget = {'minimal': 1024, 'low': 1024, 'medium': 2048,
                  'high': 4096, 'xhigh': 8192, 'max': 16384}.get(wire, 4096)
        thinking = replace(thinking, mode='budget', effort=None, budget=min(budget, limit))
    if fmt in {'qwen', 'glm', 'kimi'} and thinking.mode == 'effort' and wire != 'none':
        # Older GLM models expose only a switch; 5.2+ also expose effort.
        from nova.model.thinking_glm import generation
        if fmt != 'glm' or generation(spec.model_id) is None:
            thinking = replace(thinking, mode='on', effort=None)
    if fmt == 'anthropic_adaptive' and wire is not None:
        reasoning['values'][effort] = {'minimal': 'low'}.get(wire, wire)
    if spec.protocol == 'anthropic_messages' and thinking.mode == 'budget':
        values['thinking_format'] = 'anthropic_budget'
    return prepared, thinking
