"""Construct protocol adapters from resolved, non-secret model profiles."""
from nova.model.protocols import protocol_for
from nova.model.resolve import ResolvedModel
from nova.model.transport import endpoint_origin, resolve_result_view, result_view_mode


def context_meter(config, *, tool_result_view=None):
    """Use the same protocol selection for the adapter and its request meter."""
    return protocol_for(getattr(config, 'protocol', 'oai_chat')).meter(
        tool_result_view=tool_result_view,
        config=transport_config(config) if isinstance(config, ResolvedModel) else config)


def transport_config(spec: ResolvedModel, *, tool_result_view='off'):
    return protocol_for(spec.protocol).config(
        model=spec.model_id, base_url=spec.base_url,
        timeout=spec.timeout, read_timeout=spec.read_timeout,
        max_tokens=spec.max_tokens, tool_result_view=tool_result_view,
        parameters=dict(spec.parameters),
        credential_file=spec.credential_file, credential_channel=spec.channel_id)


def make_adapter(spec: ResolvedModel, *, client=None, tool_result_view=None):
    config = transport_config(spec, tool_result_view=tool_result_view or 'off')
    return protocol_for(spec.protocol).adapter(
        config, client=client, tool_result_view=tool_result_view)


def worker_spec(profile):
    """Workers accept only the resolved, non-secret model specification."""
    return ResolvedModel(**profile['resolved'])


def snapshot_for_spec(spec: ResolvedModel, *, tool_result_view='off'):
    snapshot = {'adapter': spec.protocol, 'version': '1', 'model': spec.model_id,
                'endpoint_origin': endpoint_origin(spec.base_url),
                'timeout': spec.timeout, 'read_timeout': spec.read_timeout, 'max_tokens': spec.max_tokens,
                'profile_id': spec.profile_id, 'channel_id': spec.channel_id,
                'tool_result_view': result_view_mode(resolve_result_view(tool_result_view))}
    if protocol_for(spec.protocol).stream_usage:
        snapshot['include_usage'] = spec.parameters.get('stream_usage', True)
    return snapshot
