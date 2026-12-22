"""OpenAI Responses protocol adapter.

Only this module knows Responses wire shapes.  The controller continues to use
ModelRequest/ModelReply and the persistent internal history is never rewritten.
"""
import asyncio
from dataclasses import dataclass
import re

from nova.core.errors import ModelError
from nova.core.types import ModelReply, ToolCall
from nova.model.context_optimizer import PREPARED_TOOL_RESULT, prepare_projection
from nova.model.media import (
    attachment_refs, parts_for, split_content, split_tool_refs, without_attachments,
)
from nova.model.replay import replay_items, replay_metadata, replay_source
from nova.model.transport import (
    classify_sdk_exception,
    encode,
    endpoint_origin,
    extract_output_limit_cap,
    is_effort_rejection,
    is_output_limit_rejection,
    make_openai_client,
    parse_arguments,
    prompt_cache_key,
    resolve_result_view,
    result_view_mode,
    sanitize_surrogates,
    sanitize_tool_call_id,
    validate_transport_config,
)


@dataclass(frozen=True)
class OAIResponsesConfig:
    protocol = 'oai_responses'
    model: str
    base_url: str | None = None
    timeout: float = 15
    read_timeout: float = 600
    max_tokens: int | None = 4096
    tool_result_view: object = 'off'
    parameters: dict | None = None
    credential_file: str | None = None
    credential_channel: str | None = None

    def __post_init__(self):
        validate_transport_config(self.model, self.timeout, self.read_timeout, self.max_tokens)


def _get(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def messages_for_responses(messages, tool_result_view=None, *, source=None, replay=True):
    """Project history and tool-returned images without mutating either."""
    view = resolve_result_view(tool_result_view)
    messages, view = prepare_projection(messages, view)
    call_names = {}
    id_map, used_ids = {}, set()
    result = []
    pending_tool_images = []
    for message in messages:
        role, content = message['role'], message['content']
        if role != 'tool' and pending_tool_images:
            result.append({'role': 'user', 'content': parts_for(
                'responses', 'The tool returned these images.', pending_tool_images)})
            pending_tool_images.clear()
        if role == 'assistant':
            if replay:
                result.extend(item for item in replay_items(content, 'oai_responses', source)
                              if isinstance(item, dict) and item.get('type') == 'reasoning')
            text = sanitize_surrogates(content.get('text') or '')
            calls = content.get('calls', [])
            if text or not calls:
                result.append({'role': 'assistant', 'content': text})
            for call in calls:
                raw_call_id = call['id']
                call_names[raw_call_id] = call['name']
                wire_call_id = sanitize_tool_call_id(
                    raw_call_id, protocol='oai_responses', mapping=id_map, used=used_ids)
                raw = call.get('raw_arguments')
                if raw is None:
                    raw = encode(call.get('args', {}))
                result.append({'type': 'function_call', 'call_id': wire_call_id,
                               'name': call['name'], 'arguments': sanitize_surrogates(raw)})
        elif role == 'tool':
            prepared = message.get(PREPARED_TOOL_RESULT)
            if prepared is not None:
                raw_call_id = prepared['call_id']
                output = sanitize_surrogates(content)
                refs = prepared.get('attachments', ())
            else:
                raw_call_id = content['call_id']
                clean = without_attachments(content)
                output = sanitize_surrogates(
                    encode(clean) if view == 'off' else
                    view.encode_tool_result(clean, tool_name=call_names.get(raw_call_id)))
                refs = attachment_refs(content)
            wire_call_id = sanitize_tool_call_id(
                raw_call_id, protocol='oai_responses', mapping=id_map, used=used_ids)
            image_refs, text_notes = split_tool_refs(refs)
            if text_notes:
                suffix = '\n'.join(text_notes)
                output = f'{output}\n{suffix}' if output else suffix
            result.append({'type': 'function_call_output', 'call_id': wire_call_id, 'output': output})
            if image_refs:
                pending_tool_images.extend(image_refs)
        elif role in ('system', 'user'):
            text, refs = split_content(content)
            result.append({'role': role, 'content': parts_for('responses', text, refs)
                           if role == 'user' and refs else text})
        else:
            raise ModelError('Unsupported history role')
    if pending_tool_images:
        result.append({'role': 'user', 'content': parts_for(
            'responses', 'The tool returned these images.', pending_tool_images)})
    return result

def tools_for_responses(tools):
    """Responses puts function metadata at the top level, unlike Chat."""
    return [{'type': 'function', 'name': tool['name'],
             'description': tool.get('description', ''),
             'parameters': tool['parameters'], 'strict': False} for tool in tools]


def responses_projection(messages, tools=(), tool_result_view=None, *, source=None, replay=True):
    """The history/tool portion shared by sending and conservative metering."""
    projection = {'input': messages_for_responses(messages, tool_result_view, source=source, replay=replay)}
    if tools:
        projection['tools'] = tools_for_responses(tools)
    return projection


class OAIResponsesMeter:
    """Estimate Responses requests from their wire-shaped projection (CJK-aware, encrypted_content-exempt)."""
    name = 'responses-cjk-aware-estimate'
    exact = False
    monotonic_messages = True

    def __init__(self, *, tool_result_view=None, parameters=None, source=None):
        self.parameters = dict(parameters or {})
        self.source = source
        self.tool_result_view = resolve_result_view(tool_result_view)
        capabilities = getattr(self.tool_result_view, 'capabilities', None)
        # Keep the instance attribute overridable for custom metering policies.
        self.monotonic_messages = getattr(capabilities, 'selection_monotonic', True)

    def count(self, messages, tools=(), *, prepared=False):
        from nova.context.metering import estimate_json_tokens
        view = 'off' if prepared else self.tool_result_view
        projection = responses_projection(messages, tools, view, source=self.source,
                                           replay=self.parameters.get('reasoning_replay', True))
        return estimate_json_tokens(projection, protocol='oai_responses')


def _usage(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        usage = dict(value)
    else:
        dump = getattr(value, 'model_dump', None)
        usage = dump(exclude_none=True) if dump else {}
    # Preserve native fields and expose the same common aliases as Chat.
    if 'input_tokens' in usage:
        usage.setdefault('prompt_tokens', usage['input_tokens'])
    if 'output_tokens' in usage:
        usage.setdefault('completion_tokens', usage['output_tokens'])
    return usage


def _reasoning_text(output):
    parts = []
    for item in output:
        if _get(item, 'type') != 'reasoning':
            continue
        # Reasoning is diagnostic metadata only; never mix it into final text.
        for part in _get(item, 'summary', ()) or ():
            if _get(part, 'type') in ('summary_text', 'text'):
                text = _get(part, 'text')
                if text:
                    parts.append(text)
    return ''.join(parts)


class OAIResponsesModel:
    def __init__(self, config: OAIResponsesConfig, *, client=None, tool_result_view=None):
        self.config = config
        self.tool_result_view = resolve_result_view(
            config.tool_result_view if tool_result_view is None else tool_result_view)
        self.context_optimizer = self.tool_result_view
        self._owns_client = client is None
        if client is None:
            client = make_openai_client(config)
        self.client = client
        self._unsupported_efforts: set[tuple[str, str]] = set()
        self._max_tokens_cap: dict[str, int] = {}

    def snapshot(self):
        return {'adapter': 'oai_responses', 'version': '1', 'model': self.config.model,
                'endpoint_origin': endpoint_origin(
                    getattr(self.client, 'base_url', None) or self.config.base_url,
                    default_host='api.openai.com'),
                'timeout': self.config.timeout, 'read_timeout': self.config.read_timeout, 'max_tokens': self.config.max_tokens,
                'tool_result_view': result_view_mode(self.tool_result_view),
                'context_plugins': list(getattr(self.tool_result_view, 'plugin_names', ()))}

    async def aclose(self):
        if self._owns_client:
            await self.client.close()

    async def generate(self, request):
        import httpx
        from openai import APIStatusError
        parameters = self.config.parameters or {}
        replay = parameters.get('reasoning_replay', True)
        options = {'model': self.config.model, 'stream': parameters.get('stream', True),
                   **responses_projection(
                       request.messages, request.tools,
                       'off' if getattr(request, 'prepared_context', False) else self.tool_result_view,
                       source=replay_source(self.config, self.client), replay=replay)}
        if request.session_id and parameters.get('prompt_cache', True):
            # Stable across turns, retries and process restarts; never use request.id.
            # Hash the durable ID so no user text or local paths enter the wire key.
            options['prompt_cache_key'] = prompt_cache_key(request.session_id)
        if replay:
            options['include'] = ['reasoning.encrypted_content']
            options['store'] = parameters.get('store', False)
        elif 'store' in parameters:
            options['store'] = parameters['store']
        effective_max_tokens = self.config.max_tokens
        if effective_max_tokens is not None:
            cached_cap = self._max_tokens_cap.get(self.config.model)
            if cached_cap is not None:
                effective_max_tokens = min(effective_max_tokens, cached_cap)
            options['max_output_tokens'] = effective_max_tokens
        effort_key = str(parameters.get('reasoning_effort') or '')
        if effort_key and (self.config.model, effort_key) not in self._unsupported_efforts:
            options['reasoning'] = {'effort': parameters['reasoning_effort']}
        if parameters.get('reasoning_summary') is not None:
            options.setdefault('reasoning', {})['summary'] = parameters['reasoning_summary']
        effort_sent = bool(effort_key and isinstance(options.get('reasoning'), dict)
                           and 'effort' in options['reasoning'])
        if request.tools:
            options['tool_choice'] = 'auto'
        options["timeout"] = httpx.Timeout(self.config.read_timeout, connect=self.config.timeout)

        healed: list[str] = []
        for _ in range(3):
            try:
                stream = await self.client.responses.create(**options)
                if not options['stream']:
                    reply = self._reply(stream, _get(stream, 'status'), streaming=False)
                else:
                    async with stream:
                        reply = await self._collect(stream)
                if healed:
                    reply.metadata['self_healed'] = list(healed)
                return reply
            except asyncio.CancelledError:
                raise
            except ModelError:
                raise
            except Exception as exc:
                if isinstance(exc, APIStatusError):
                    err_args = (getattr(exc, 'code', None), getattr(exc, 'message', None), getattr(exc, 'body', None))
                    if (effort_sent and 'effort' not in healed
                            and is_effort_rejection(exc.status_code, *err_args)):
                        self._unsupported_efforts.add((self.config.model, effort_key))
                        reasoning_opt = options.get('reasoning')
                        if isinstance(reasoning_opt, dict):
                            reasoning_opt = {k: v for k, v in reasoning_opt.items() if k != 'effort'}
                            if reasoning_opt:
                                options['reasoning'] = reasoning_opt
                            else:
                                options.pop('reasoning', None)
                        effort_sent = False
                        healed.append('effort')
                        continue
                    if (effective_max_tokens is not None and effective_max_tokens > 1024
                            and 'max_tokens' not in healed
                            and is_output_limit_rejection(exc.status_code, *err_args)):
                        cap = extract_output_limit_cap(*err_args)
                        fallback_cap = min(8192, max(1024, effective_max_tokens // 2))
                        target_cap = cap if cap is not None else fallback_cap
                        new_cap = max(1024, min(target_cap, effective_max_tokens - 1))
                        if new_cap < effective_max_tokens:
                            self._max_tokens_cap[self.config.model] = new_cap
                            effective_max_tokens = new_cap
                            options['max_output_tokens'] = new_cap
                            healed.append('max_tokens')
                            continue
                raise classify_sdk_exception(exc, adapter_label='OAI Responses', effort_sent=effort_sent) from exc

    async def _collect(self, stream):
        import httpx
        from openai import APIConnectionError
        terminal = None
        terminal_kind = None
        text_deltas, done_texts, reasoning_deltas = [], [], []
        argument_chunks, argument_sizes = {}, {}
        size = 0
        try:
            async for event in stream:
                kind = _get(event, 'type')
                if terminal_kind is not None:
                    if kind in ('ping', 'keepalive'):
                        continue
                    raise self._terminal_error(_get(terminal, 'status'),
                                               _get(_get(terminal, 'incomplete_details'), 'reason'),
                                               mismatch=True)
                if kind in ('response.completed', 'response.incomplete', 'response.failed', 'response.cancelled'):
                    terminal_kind = kind.removeprefix('response.')
                    terminal = _get(event, 'response')
                elif kind == 'response.output_text.delta':
                    delta = _get(event, 'delta', '')
                    if delta is None:
                        delta = ''
                    if not isinstance(delta, str):
                        raise ModelError('Invalid response text delta', category='protocol')
                    size += len(delta.encode('utf-8'))
                    if size > 2_000_000:
                        raise ModelError('Response text exceeds byte limit')
                    text_deltas.append(delta)
                    from nova.model.stream_progress import text_progress
                    text_progress(delta)
                elif kind == 'response.output_text.done':
                    # Fallback for relays that emit only .done without incremental .delta frames.
                    done_piece = _get(event, 'text', '')
                    if isinstance(done_piece, str) and done_piece:
                        size += len(done_piece.encode('utf-8'))
                        if size > 2_000_000:
                            raise ModelError('Response text exceeds byte limit')
                        done_texts.append(done_piece)
                elif kind in ('response.reasoning_text.delta',
                              'response.reasoning_summary_text.delta'):
                    rdelta = _get(event, 'delta', '')
                    if rdelta is None:
                        rdelta = ''
                    if not isinstance(rdelta, str):
                        raise ModelError('Invalid response reasoning delta', category='protocol')
                    size += len(rdelta.encode('utf-8'))
                    if size > 2_000_000:
                        raise ModelError('Response text exceeds byte limit')
                    reasoning_deltas.append(rdelta)
                    from nova.model.stream_progress import thinking_progress
                    thinking_progress(rdelta)
                elif kind == 'response.function_call_arguments.delta':
                    item_id = _get(event, 'item_id')
                    adelta = _get(event, 'delta', '')
                    if adelta is None:
                        adelta = ''
                    if not isinstance(adelta, str):
                        raise ModelError('Invalid response argument delta', category='protocol')
                    if item_id:
                        piece_bytes = len(adelta.encode('utf-8'))
                        size += piece_bytes
                        arg_len = argument_sizes.get(item_id, 0) + len(adelta)
                        if size > 2_000_000 or arg_len > 100_000:
                            raise ModelError('Tool arguments exceed limits')
                        argument_sizes[item_id] = arg_len
                        argument_chunks.setdefault(item_id, []).append(adelta)
        except (APIConnectionError, httpx.NetworkError, httpx.RemoteProtocolError):
            # Absorb socket teardown errors occurring *after* response.completed arrived.
            if terminal is None or terminal_kind != 'completed':
                raise
        if terminal is None:
            raise ModelError("Responses stream ended without a terminal event",
                             category="stream_incomplete", retryable=True,
                             diagnostics={"finish_reason": None, "response_tools_dispatched": 0,
                                          "suggestion": "Retry the complete request after stream interruption."})
        effective_text_deltas = text_deltas if text_deltas else done_texts
        argument_deltas = {item_id: ''.join(parts) for item_id, parts in argument_chunks.items()}
        return self._reply(terminal, terminal_kind, effective_text_deltas, reasoning_deltas, argument_deltas,
                           streaming=True)

    @staticmethod
    @staticmethod
    def _terminal_error(status, reason, *, mismatch=False, usage=None):
        safe_status = status if status in ('completed', 'incomplete', 'failed', 'cancelled', None) else 'unrecognized'
        safe_reason = reason if reason in ('max_output_tokens', 'content_filter', 'refusal', None) else 'unrecognized'
        category, retryable = 'protocol', False
        message = 'Responses response missing a safe terminal status'
        suggestion = 'Check channel compatibility and stream completeness before explicitly continuing.'
        if mismatch:
            message = 'Responses terminal event/status mismatch'
        elif status == 'incomplete' and reason == 'max_output_tokens':
            category, message = 'output_limit', 'Responses output reached max_output_tokens'
            suggestion = 'Check max_tokens and the provider output limit, or request a shorter response.'
        elif status == 'incomplete' and reason == 'content_filter':
            category, message = 'content_filter', 'Responses response blocked by content filtering'
            suggestion = 'Review the request and provider content-filter rules before continuing.'
        elif status == 'completed' and reason == 'refusal':
            category, message = 'refusal', 'Responses provider refused the response'
            suggestion = 'Review the request and provider refusal rules before continuing.'
        elif status == 'failed':
            category, retryable, message = 'server', True, 'Responses request failed'
            suggestion = 'Check provider service status and existing tool results before explicitly continuing.'
        elif status == 'cancelled':
            category, message = 'cancelled', 'Responses request was cancelled by the provider'
            suggestion = 'Check provider cancellation and existing tool results before explicitly continuing.'
        return ModelError(message, category=category, retryable=retryable, usage=usage or None, diagnostics={
            'finish_reason': safe_reason, 'response_status': safe_status,
            'response_tools_dispatched': 0, 'suggestion': suggestion})

    def _reply(self, terminal, terminal_kind, text_deltas=(), reasoning_deltas=(), argument_deltas=None,
               *, streaming=False):
        argument_deltas = argument_deltas or {}
        usage = _usage(_get(terminal, 'usage'))
        status = _get(terminal, 'status')
        reason = _get(_get(terminal, 'incomplete_details'), 'reason')
        if (status != terminal_kind
                or (status == 'completed' and (
                    _get(terminal, 'incomplete_details') is not None
                    or _get(terminal, 'error') is not None))):
            raise self._terminal_error(status, reason, mismatch=True, usage=usage)
        if status != 'completed' or _get(terminal, 'error'):
            raise self._terminal_error('failed' if _get(terminal, 'error') else status, reason, usage=usage)
        output = list(_get(terminal, 'output', ()) or ())
        text_parts, calls, errors = [], [], []
        call_ids = set()
        for item in output:
            kind = _get(item, 'type')
            if kind == 'message':
                for part in _get(item, 'content', ()) or ():
                    part_type = _get(part, 'type')
                    if part_type == 'output_text':
                        text_parts.append(_get(part, 'text', ''))
                    elif part_type == 'refusal':
                        raise self._terminal_error('completed', 'refusal', usage=usage)
            elif kind == 'function_call':
                item_id = _get(item, 'id')
                call_id = _get(item, 'call_id') or item_id
                if not item_id and isinstance(call_id, str) and call_id.strip():
                    item_id = call_id
                name = _get(item, 'name')
                raw = _get(item, 'arguments')
                if raw is None or (raw == '' and (item_id in argument_deltas or call_id in argument_deltas)):
                    raw = argument_deltas.get(item_id) or argument_deltas.get(call_id) or ''
                if (not isinstance(item_id, str) or not item_id.strip()
                        or not isinstance(call_id, str) or not call_id.strip()
                        or call_id in call_ids or not isinstance(name, str)
                        or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name)
                        or not isinstance(raw, str)
                        or _get(item, 'status') not in (None, 'completed')):
                    errors.append('Invalid or incomplete Responses function call')
                    continue
                if len(raw) > 100_000:
                    errors.append('Tool arguments exceed limits')
                    continue
                call_ids.add(call_id)
                arguments, error = parse_arguments(raw)
                calls.append(ToolCall(call_id, name, arguments, raw, error))
        if errors:
            raise ModelError('; '.join(errors)[:2000])
        text = ''.join(text_parts) if text_parts else ''.join(text_deltas)
        reasoning = ''.join(reasoning_deltas) or _reasoning_text(output)
        finish = 'tool_calls' if calls else 'stop'
        if not text.strip() and not calls:
            raise ModelError(
                'Model returned an empty response',
                category='empty_response',
                retryable=True,
                usage=usage or None,
                diagnostics={
                    'finish_reason': finish,
                    'response_tools_dispatched': 0,
                    'streaming': bool(streaming),
                    'had_reasoning': bool(reasoning),
                },
            )
        native = []
        if (self.config.parameters or {}).get('reasoning_replay', True):
            for item in output:
                if _get(item, 'type') == 'reasoning':
                    value = item if isinstance(item, dict) else item.model_dump(exclude_none=True)
                    native.append({k: v for k, v in value.items()
                                   if k in ('type', 'id', 'summary', 'encrypted_content')})
        state = replay_metadata(replay_source(self.config, self.client), native)
        return ModelReply(text=text, calls=tuple(calls), usage=usage,
                          metadata={**state, 'finish_reason': finish, 'adapter': 'oai_responses',
                                    'provider_finish_reason': reason or status,
                                    **({'reasoning_content': reasoning,
                                       'reasoning_source': 'oai_responses'} if reasoning else {})})
