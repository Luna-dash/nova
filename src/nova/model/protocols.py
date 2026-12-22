"""Static protocol factories; importing the catalog does not initialize an SDK."""
from dataclasses import dataclass
from types import MappingProxyType
from typing import Callable

from nova.model.schema import ModelConfigError


def _chat_config(**values):
    from nova.model.oai_chat import OAIChatConfig
    return OAIChatConfig(**values, include_usage=values['parameters'].get('stream_usage', True))


def _responses_config(**values):
    from nova.model.oai_responses import OAIResponsesConfig
    return OAIResponsesConfig(**values)


def _chat_adapter(config, *, client=None, tool_result_view=None):
    from nova.model.oai_chat import OAIChatModel
    return OAIChatModel(config, client=client, tool_result_view=tool_result_view)


def _responses_adapter(config, *, client=None, tool_result_view=None):
    from nova.model.oai_responses import OAIResponsesModel
    return OAIResponsesModel(config, client=client, tool_result_view=tool_result_view)


def _chat_meter(*, tool_result_view=None, config=None):
    from nova.model.chat_meter import SmartChatMeter
    from nova.model.replay import replay_source
    return SmartChatMeter(tool_result_view=tool_result_view,
                          parameters=getattr(config, 'parameters', None),
                          source=replay_source(config) if config is not None else None)


def _responses_meter(*, tool_result_view=None, config=None):
    from nova.model.oai_responses import OAIResponsesMeter
    from nova.model.replay import replay_source
    return OAIResponsesMeter(tool_result_view=tool_result_view,
                             parameters=getattr(config, 'parameters', None),
                             source=replay_source(config) if config is not None else None)


def _anthropic_config(**values):
    from nova.model.anthropic import AnthropicConfig
    return AnthropicConfig(**values)


def _anthropic_adapter(config, *, client=None, tool_result_view=None):
    from nova.model.anthropic import AnthropicModel
    return AnthropicModel(config, client=client, tool_result_view=tool_result_view)


def _anthropic_meter(*, tool_result_view=None, config=None):
    from nova.model.anthropic import AnthropicMeter
    from nova.model.replay import replay_source
    return AnthropicMeter(tool_result_view=tool_result_view,
                           parameters=getattr(config, 'parameters', None),
                           source=replay_source(config) if config is not None else None)


@dataclass(frozen=True)
class ProtocolFactories:
    config: Callable
    adapter: Callable
    meter: Callable
    stream_usage: bool = False


PROTOCOLS = MappingProxyType({
    'oai_chat': ProtocolFactories(_chat_config, _chat_adapter, _chat_meter, stream_usage=True),
    'anthropic_messages': ProtocolFactories(_anthropic_config, _anthropic_adapter, _anthropic_meter),
    'oai_responses': ProtocolFactories(_responses_config, _responses_adapter, _responses_meter),
})
PROTOCOL_IDS = frozenset(PROTOCOLS)


def protocol_for(name):
    try:
        return PROTOCOLS[name]
    except (KeyError, TypeError):
        raise ModelConfigError(f'Unsupported model protocol: {name}') from None
