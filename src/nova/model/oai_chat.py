"""OAI Chat transport adapter. Partial streams never cross the model boundary.

Uses completed-argument validation and an explicit execution boundary;
implemented for NOVA's Python contracts, without importing their runtimes.
"""
from dataclasses import dataclass
import asyncio
from nova.model.thinking_formats import chat_thinking_kwargs
import re
from types import SimpleNamespace

from nova.core.errors import ModelError
from nova.core.types import ModelReply, ToolCall
from nova.model.context_optimizer import PREPARED_TOOL_RESULT, prepare_projection
from nova.model.media import (
    attachment_refs, parts_for, split_content, split_tool_refs, without_attachments,
)
from nova.model.replay import replay_items, replay_metadata, replay_source
from nova.model.transport import (
    classify_inband_error,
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
class OAIChatConfig:
    protocol = 'oai_chat'
    model: str
    base_url: str | None = None
    timeout: float = 15
    read_timeout: float = 600
    max_tokens: int | None = 4096
    include_usage: bool = True
    tool_result_view: object = 'off'
    parameters: dict | None = None
    credential_file: str | None = None
    credential_channel: str | None = None

    def __post_init__(self):
        validate_transport_config(self.model, self.timeout, self.read_timeout, self.max_tokens)


def messages_for_chat(messages, tool_result_view=None, *, parameters=None, source=None):
    """Explicit projection; attachments only occupy documented image slots."""
    view = resolve_result_view(tool_result_view)
    messages, view = prepare_projection(messages, view)
    parameters = parameters or {}
    call_names = {}
    id_map, used_ids = {}, set()
    result = []
    pending_tool_images = []
    for message in messages:
        role, content = message['role'], message['content']
        if role != 'tool' and pending_tool_images:
            result.append({'role': 'user', 'content': parts_for(
                'chat', 'The tool returned these images.', pending_tool_images)})
            pending_tool_images.clear()
        if role == 'assistant':
            text_val = content.get('text')
            item = {'role': role, 'content': sanitize_surrogates(text_val) if text_val else None}
            calls = content.get('calls', [])
            for call in calls:
                call_names[call['id']] = call['name']
            if calls:
                item['tool_calls'] = [
                    {'id': sanitize_tool_call_id(c['id'], protocol='oai_chat', mapping=id_map, used=used_ids),
                     'type': 'function', 'function': {
                        'name': c['name'], 'arguments': sanitize_surrogates(
                            c.get('raw_arguments') if c.get('raw_arguments') is not None else encode(c['args']))}}
                    for c in calls]
            metadata = content.get('metadata', {})
            if parameters.get('reasoning_replay', True):
                if 'provider_replay' in metadata:
                    # A scoped reply must never fall back to its legacy duplicate.
                    items = replay_items(content, 'oai_chat', source)
                    reasoning = next((entry.get('reasoning_content') for entry in items
                                      if isinstance(entry, dict)
                                      and isinstance(entry.get('reasoning_content'), str)), None)
                else:
                    # Older imported history has no source information.
                    reasoning = metadata.get('reasoning_content')
                if not isinstance(reasoning, str):
                    reasoning = parameters.get('reasoning_placeholder')
                if isinstance(reasoning, str):
                    item[parameters.get('reasoning_field', 'reasoning_content')] = sanitize_surrogates(reasoning)
            result.append(item)
        elif role == 'tool':
            prepared = message.get(PREPARED_TOOL_RESULT)
            if prepared is not None:
                raw_call_id = prepared['call_id']
                projected = sanitize_surrogates(content)
                refs = prepared.get('attachments', ())
            else:
                raw_call_id = content['call_id']
                clean = without_attachments(content)
                projected = sanitize_surrogates(
                    encode(clean) if view == 'off' else
                    view.encode_tool_result(clean, tool_name=call_names.get(raw_call_id)))
                refs = attachment_refs(content)
            wire_call_id = sanitize_tool_call_id(raw_call_id, protocol='oai_chat', mapping=id_map, used=used_ids)
            image_refs, text_notes = split_tool_refs(refs)
            if text_notes:
                suffix = '\n'.join(text_notes)
                projected = f'{projected}\n{suffix}' if projected else suffix
            result.append({'role': role, 'tool_call_id': wire_call_id, 'content': projected})
            if image_refs:
                pending_tool_images.extend(image_refs)
        elif role in ('system', 'user'):
            text, refs = split_content(content)
            wire_role = parameters.get('system_role', 'system') if role == 'system' else role
            result.append({'role': wire_role, 'content': parts_for('chat', text, refs)
                           if role == 'user' and refs else text})
        else:
            raise ModelError('Unsupported history role')
    if pending_tool_images:
        result.append({'role': 'user', 'content': parts_for(
            'chat', 'The tool returned these images.', pending_tool_images)})
    return result

def tools_for_chat(tools):
    """Shared wire projection for request sending and context estimation."""
    return [{'type': 'function', 'function': {
        'name': t['name'], 'description': t.get('description', ''),
        'parameters': t['parameters']}} for t in tools]


def _stamp_claude_cache_markers(messages: list[dict]) -> None:
    """Stamp Anthropic ephemeral cache_control on last 2 user turns for Claude-over-OpenAI relays."""
    user_indices = [idx for idx, msg in enumerate(messages) if msg.get('role') == 'user']
    ephemeral = {'type': 'ephemeral'}
    for idx in user_indices[-2:]:
        msg = messages[idx]
        content = msg.get('content')
        if isinstance(content, str) and content:
            msg['content'] = [{'type': 'text', 'text': content, 'cache_control': ephemeral}]
        elif isinstance(content, list) and content:
            last = content[-1]
            if isinstance(last, dict):
                content[-1] = {**last, 'cache_control': ephemeral}


class OAIChatModel:
    def __init__(self, config: OAIChatConfig, *, client=None, tool_result_view=None):
        self.config = config
        self.tool_result_view = resolve_result_view(
            config.tool_result_view if tool_result_view is None else tool_result_view)
        self.context_optimizer = self.tool_result_view
        self._owns_client = client is None
        if client is None:
            client = make_openai_client(config)
        self.client = client
        self.replay_source = replay_source(config, client)
        self._unsupported_efforts: set[tuple[str, str]] = set()
        self._max_tokens_cap: dict[str, int] = {}

    def snapshot(self):
        # No userinfo, query, fragment or credential value is persisted.
        return {'adapter': 'oai_chat', 'version': '1', 'model': self.config.model,
                'endpoint_origin': endpoint_origin(getattr(self.client, 'base_url', None) or self.config.base_url),
                'timeout': self.config.timeout, 'read_timeout': self.config.read_timeout, 'max_tokens': self.config.max_tokens,
                'include_usage': self.config.include_usage,
                'tool_result_view': result_view_mode(self.tool_result_view),
                'context_plugins': list(getattr(self.tool_result_view, 'plugin_names', ()))}

    async def aclose(self):
        if self._owns_client:
            await self.client.close()

    def _send_prompt_cache_key(self, parameters) -> bool:
        setting = parameters.get('prompt_cache')
        if setting is not None:
            return bool(setting)
        from urllib.parse import urlsplit
        base = str(getattr(self.client, 'base_url', None) or self.config.base_url or '')
        return (urlsplit(base).hostname or '').lower() == 'api.openai.com'

    def _is_claude_model(self) -> bool:
        lower = self.config.model.lower()
        return 'claude' in lower or 'anthropic' in lower

    async def generate(self, request):
        import httpx
        from openai import APIStatusError
        parameters = self.config.parameters or {}
        wire_messages = messages_for_chat(
            request.messages,
            'off' if getattr(request, 'prepared_context', False) else self.tool_result_view,
            parameters=parameters, source=self.replay_source,
        )
        claude_relay_cache = self._is_claude_model() and parameters.get('prompt_cache') is True
        if claude_relay_cache:
            _stamp_claude_cache_markers(wire_messages)
        options = dict(model=self.config.model, messages=wire_messages,
                       stream=parameters.get('stream', True), n=1)
        if request.session_id and not claude_relay_cache and self._send_prompt_cache_key(parameters):
            options['prompt_cache_key'] = prompt_cache_key(request.session_id)
        output_field = parameters.get('output_field', 'max_tokens')
        effective_max_tokens = self.config.max_tokens
        if effective_max_tokens is not None:
            cached_cap = self._max_tokens_cap.get(self.config.model)
            if cached_cap is not None:
                effective_max_tokens = min(effective_max_tokens, cached_cap)
            options[output_field] = effective_max_tokens
        thinking_kwargs = chat_thinking_kwargs(parameters)
        effort_key = str(parameters.get('reasoning_effort') or '')
        if effort_key and (self.config.model, effort_key) in self._unsupported_efforts:
            thinking_kwargs.pop('reasoning_effort', None)
            extra = thinking_kwargs.get('extra_body')
            if isinstance(extra, dict):
                extra = {k: v for k, v in extra.items() if k != 'reasoning_effort'}
                if extra:
                    thinking_kwargs['extra_body'] = extra
                else:
                    thinking_kwargs.pop('extra_body', None)
        options.update(thinking_kwargs)
        effort_sent = bool(effort_key and (
            'reasoning_effort' in options
            or (isinstance(options.get('extra_body'), dict) and 'reasoning_effort' in options['extra_body'])
        ))
        if self.config.include_usage and options['stream']:
            options['stream_options'] = {'include_usage': True}
        if request.tools:
            options['tools'] = tools_for_chat(request.tools)
        options["timeout"] = httpx.Timeout(self.config.read_timeout, connect=self.config.timeout)

        healed: list[str] = []
        for _ in range(3):
            try:
                stream = await self.client.chat.completions.create(**options)
                if not options['stream']:
                    reply = await self._complete(stream)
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
                        options.pop('reasoning_effort', None)
                        extra = options.get('extra_body')
                        if isinstance(extra, dict):
                            extra = {k: v for k, v in extra.items() if k != 'reasoning_effort'}
                            if extra:
                                options['extra_body'] = extra
                            else:
                                options.pop('extra_body', None)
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
                            options[output_field] = new_cap
                            healed.append('max_tokens')
                            continue
                # Do not persist raw provider exception bodies (may echo secrets/prompts).
                raise classify_sdk_exception(exc, adapter_label='OAI Chat', effort_sent=effort_sent) from exc

    async def _complete(self, response):
        # Reuse exactly the streaming completion checks and argument validation.
        choices = []
        for choice in response.choices:
            message = choice.message
            delta = SimpleNamespace(
                content=message.content, refusal=getattr(message, 'refusal', None),
                function_call=getattr(message, 'function_call', None),
                reasoning_content=getattr(message, 'reasoning_content', None),
                reasoning=getattr(message, 'reasoning', None),
                tool_calls=[SimpleNamespace(index=i, id=call.id, type=call.type,
                                            function=call.function)
                            for i, call in enumerate(message.tool_calls or ())])
            choices.append(SimpleNamespace(index=choice.index, delta=delta,
                                           finish_reason=choice.finish_reason))
        async def chunks():
            yield SimpleNamespace(choices=choices, usage=response.usage)
        return await self._collect(chunks(), streaming=False)

    async def _collect(self, stream, *, streaming=True):
        text, reasoning, slots = [], [], {}
        finish, usage, size = None, {}, 0
        refused = False
        async for event in stream:
            if event.usage is not None:
                dumped = (event.usage if isinstance(event.usage, dict)
                          else event.usage.model_dump(exclude_none=True))
                for key, val in dumped.items():
                    if val is not None:
                        usage[key] = val
            if not event.choices:
                inband_err = getattr(event, 'error', None)
                if inband_err is None:
                    extra = getattr(event, 'model_extra', None)
                    if isinstance(extra, dict):
                        inband_err = extra.get('error')
                if inband_err is not None:
                    raise classify_inband_error(inband_err, adapter_label='OAI Chat')
                continue  # Optional usage-only final chunk.
            if len(event.choices) != 1 or event.choices[0].index != 0:
                raise ModelError('Expected one completion choice')
            choice = event.choices[0]
            delta = choice.delta
            primary_reasoning = (self.config.parameters or {}).get('reasoning_field', 'reasoning_content')
            content_value = getattr(delta, 'content', None)
            reasoning_value = getattr(delta, primary_reasoning, None)
            if reasoning_value is None and primary_reasoning == 'reasoning_content':
                reasoning_value = getattr(delta, 'reasoning', None)
            if finish is not None:
                has_payload = bool(
                    content_value or reasoning_value
                    or getattr(delta, 'tool_calls', None)
                    or getattr(delta, 'function_call', None) is not None
                    or getattr(delta, 'refusal', None)
                    or choice.finish_reason is not None
                )
                if not has_payload:
                    continue  # Harmless trailing usage/metadata chunk with empty delta.
                raise ModelError('Completion data received after terminal choice')
            if content_value is not None:
                if not isinstance(content_value, str):
                    raise ModelError('Invalid text delta')
                text.append(content_value)
                from nova.model.stream_progress import text_progress
                text_progress(content_value)
                size += len(content_value)
            if reasoning_value is not None:
                if not isinstance(reasoning_value, str):
                    raise ModelError('Invalid text delta')
                reasoning.append(reasoning_value)
                from nova.model.stream_progress import thinking_progress
                thinking_progress(reasoning_value)
                size += len(reasoning_value)
            if getattr(delta, 'function_call', None) is not None:
                raise ModelError('Legacy function_call is not supported')
            if getattr(delta, 'refusal', None):
                refused = True
            for part in delta.tool_calls or []:
                if type(part.index) is not int or not 0 <= part.index < 64:
                    raise ModelError('Invalid tool call index')
                part_index = part.index
                # Some OAI-compat relays increment tool_call index on every argument
                # chunk without repeating id/name; merge orphan arg chunks onto active slot.
                if (part_index not in slots and slots
                        and part.id is None
                        and (part.function is None or part.function.name is None)
                        and part.function is not None and part.function.arguments is not None):
                    part_index = max(slots)
                slot = slots.setdefault(part_index, {'id': '', 'name': '', 'arguments': ''})
                if part.type not in (None, 'function'):
                    raise ModelError('Unsupported tool call type')
                pieces = {'id': part.id}
                if part.function is not None:
                    pieces.update(name=part.function.name, arguments=part.function.arguments)
                repeated_name = (isinstance(pieces.get('name'), str) and slot['name']
                                 and pieces['name'] == slot['name'])
                for key, value in pieces.items():
                    if value is not None:
                        if not isinstance(value, str):
                            raise ModelError('Invalid tool call delta')
                        # Some Chat bridges repeat the full identity alongside args.
                        # Deduplicate repeated full identities without dropping
                        # legitimate single-char streaming fragments like 'a' + 'a'.
                        is_repeated_identity = (
                            key != 'arguments'
                            and value == slot[key]
                            and (len(value) > 1 or (key == 'id' and repeated_name))
                        )
                        if not is_repeated_identity:
                            slot[key] += value
                        size += len(value)
                if len(slot['arguments']) > 100_000 or len(slot['id']) > 256 or len(slot['name']) > 128:
                    raise ModelError('Tool call exceeds limits')
            if size > 1_000_000:
                raise ModelError('Completion exceeds limits')
            if choice.finish_reason is not None:
                finish = choice.finish_reason
        if finish not in ('stop', 'tool_calls'):
            # Provider-controlled values and partial content must not enter diagnostics.
            safe_finish = finish if finish in ('length', 'content_filter') else (
                None if finish is None else 'unrecognized')
            if safe_finish == 'length':
                category = 'output_limit'
                message = ('Completion reached the output limit; review max_tokens/model output '
                           'limits or request a shorter response. No tools from this response were dispatched.')
            elif safe_finish == 'content_filter':
                category = 'content_filter'
                message = ('Completion was filtered by the provider; review the request and provider '
                           'policy. No tools from this response were dispatched.')
            else:
                category = 'protocol'
                message = ('Completion missing terminal reason; check channel/stream integrity.'
                           if safe_finish is None else
                           'Completion has an unrecognized terminal reason; check channel compatibility.')
                message += ' No tools from this response were dispatched.'
            incomplete = streaming and safe_finish is None and not refused
            raise ModelError(message, category=(
                "stream_incomplete" if incomplete else category),
                retryable=incomplete, usage=usage or None, diagnostics={
                'finish_reason': safe_finish, 'response_tools_dispatched': 0})
        if refused:
            suggestion = 'Review the request and provider policy before explicitly trying again.'
            raise ModelError(
                'Provider refused completion. ' + suggestion
                + ' No tools from this response were dispatched.',
                category='refusal', usage=usage or None, diagnostics={
                    'finish_reason': finish, 'response_tools_dispatched': 0,
                    'suggestion': suggestion})
        if bool(slots) != (finish == 'tool_calls'):
            raise ModelError('Terminal reason does not match tool calls')
        if sorted(slots) != list(range(len(slots))):
            raise ModelError('Non-contiguous tool call indices')
        calls, ids = [], set()
        for index in sorted(slots):
            slot = slots[index]
            if not slot['id'] or slot['id'] in ids:
                raise ModelError('Missing or duplicate tool call id')
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', slot['name']):
                raise ModelError('Invalid tool name')
            ids.add(slot['id'])
            args, error = parse_arguments(slot['arguments'])
            calls.append(ToolCall(slot['id'], slot['name'], args, slot['arguments'], error))
        metadata = {'finish_reason': finish}
        if reasoning:
            value = ''.join(reasoning)
            metadata['reasoning_content'] = value
            metadata.update(replay_metadata(self.replay_source, [{'reasoning_content': value}]))
        final_text = ''.join(text)
        if not final_text.strip() and not calls:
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
        return ModelReply(text=final_text, calls=tuple(calls), usage=usage, metadata=metadata)
