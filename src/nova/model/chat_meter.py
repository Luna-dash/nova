"""Chat wire-shaped request estimators; not a provider tokenizer."""
import json

from nova.context.metering import estimate_json_tokens
from nova.model.oai_chat import messages_for_chat, resolve_result_view, tools_for_chat


class CharacterMeter:
    """Legacy JSON characters / 3.2 heuristic; retained for explicit compatibility."""
    name = 'json-chars-div3.2-estimate'
    exact = False
    # Removing messages cannot increase this independent JSON projection's size.
    # Custom meters may opt out (or explicitly opt in) to prefix binary search.
    monotonic_messages = True

    def __init__(self, *, tool_result_view=None, parameters=None, source=None):
        self.parameters = dict(parameters or {})
        self.source = source
        self.tool_result_view = resolve_result_view(tool_result_view)
        capabilities = getattr(self.tool_result_view, 'capabilities', None)
        # Keep the instance attribute overridable for custom metering policies.
        self.monotonic_messages = getattr(capabilities, 'selection_monotonic', True)

    def count(self, messages, tools=(), *, prepared=False):
        view = 'off' if prepared else self.tool_result_view
        payload = {'messages': messages_for_chat(messages, view, parameters=self.parameters,
                                                 source=self.source)}
        if tools:
            payload['tools'] = tools_for_chat(tools)
        chars = len(json.dumps(payload, ensure_ascii=False, allow_nan=False))
        return (chars * 5 + 15) // 16  # ceil(chars / 3.2), using integer arithmetic


class SmartChatMeter(CharacterMeter):
    """CJK-aware Chat wire estimator (ASCII/4 + non-ASCII*1.0)."""
    name = 'chat-cjk-aware-estimate'

    def count(self, messages, tools=(), *, prepared=False):
        view = 'off' if prepared else self.tool_result_view
        payload = {'messages': messages_for_chat(messages, view, parameters=self.parameters,
                                                 source=self.source)}
        if tools:
            payload['tools'] = tools_for_chat(tools)
        return estimate_json_tokens(payload, protocol='oai_chat')
