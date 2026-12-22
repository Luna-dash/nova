"""Anthropic Messages projection, signed replay and bounded stream collection."""
from copy import deepcopy
from dataclasses import dataclass

from nova.core.types import ModelReply
from nova.core.media import index_text
from nova.model.context_optimizer import PREPARED_TOOL_RESULT
from nova.model.media import split_content
from nova.model.native import (
    NativeHTTPModel, NativeMeter, append_message, native_call, projected_history, tool_result,
)
from nova.core.errors import ModelError
from nova.model.replay import replay_items, replay_metadata, replay_source
from nova.model.transport import (
    classify_inband_error,
    extract_output_limit_cap,
    is_effort_rejection,
    is_output_limit_rejection,
    sanitize_surrogates,
    sanitize_tool_call_id,
    validate_transport_config,
)


@dataclass(frozen=True)
class AnthropicConfig:
    protocol = 'anthropic_messages'
    model: str
    base_url: str = 'https://api.anthropic.com/v1'
    timeout: float = 15
    read_timeout: float = 600
    max_tokens: int | None = 4096
    tool_result_view: object = 'off'
    parameters: dict | None = None
    credential_file: str | None = None
    credential_channel: str | None = None

    def __post_init__(self):
        validate_transport_config(
            self.model, self.timeout, self.read_timeout, self.max_tokens, require_max_tokens=True)


def content_parts(text, refs):
    parts = [{'type': 'text', 'text': sanitize_surrogates(text)}] if text else []
    for ref in refs:
        if ref.get('projection') == 'image' and ref.get('data'):
            parts.append({'type': 'image', 'source': {'type': 'base64',
                'media_type': ref['media_type'], 'data': ref['data']}})
            if ref.get('artifact_id'):
                parts.append({'type': 'text', 'text': sanitize_surrogates(index_text(ref))})
        elif ref.get('projection') in ('document', 'document_map') and isinstance(ref.get('text'), str):
            parts.append({'type': 'text', 'text': sanitize_surrogates(ref['text'])})
        else:
            parts.append({'type': 'text', 'text': sanitize_surrogates(index_text(ref))})
    return parts


def anthropic_projection(messages, tools=(), tool_result_view=None, *, source=None, replay=True):
    messages, view = projected_history(messages, tool_result_view)
    system, result, names = [], [], {}
    id_map, used_ids = {}, set()
    for message in messages:
        role, content = message['role'], message['content']
        if role == 'system':
            if isinstance(content, dict) and isinstance(content.get('blocks'), list):
                for part in content['blocks']:
                    if isinstance(part, str) and part:
                        system.append({'type': 'text', 'text': sanitize_surrogates(part)})
            else:
                text, _ = split_content(content)
                if text:
                    system.append({'type': 'text', 'text': sanitize_surrogates(text)})
        elif role == 'user':
            text, refs = split_content(content)
            append_message(result, 'user', content_parts(text, refs))
        elif role == 'assistant':
            calls = content.get('calls', ())
            names.update((c['id'], c['name']) for c in calls)
            blocks = replay_items(content, 'anthropic_messages', source) if replay else []
            if blocks:
                for block in blocks:
                    if isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('id'):
                        block['id'] = sanitize_tool_call_id(
                            block['id'], protocol='anthropic_messages', mapping=id_map, used=used_ids)
            else:
                blocks = content_parts(content.get('text', ''), ())
                blocks.extend({
                    'type': 'tool_use',
                    'id': sanitize_tool_call_id(
                        c['id'], protocol='anthropic_messages', mapping=id_map, used=used_ids),
                    'name': c['name'],
                    'input': c['args'],
                } for c in calls)
            append_message(result, 'assistant', blocks)
        elif role == 'tool':
            raw_call_id, text, refs = tool_result(message, view, names)
            wire_call_id = sanitize_tool_call_id(
                raw_call_id, protocol='anthropic_messages', mapping=id_map, used=used_ids)
            prepared = message.get(PREPARED_TOOL_RESULT)
            is_failed = (
                (isinstance(prepared, dict) and bool(prepared.get('is_failed')))
                or (isinstance(content, dict) and (
                    content.get('state') == 'failed' or bool(content.get('is_error'))))
            )
            image_refs = [r for r in refs if isinstance(r, dict)
                          and r.get('projection') == 'image' and r.get('data')]
            if is_failed and image_refs:
                # Anthropic/Bedrock reject non-text blocks inside error tool_results;
                # keep text inside tool_result and place images right after in the user turn.
                non_image_refs = [r for r in refs if r not in image_refs]
                blocks = [{'type': 'tool_result', 'tool_use_id': wire_call_id,
                           'content': content_parts(text, non_image_refs)}]
                blocks.extend(content_parts('', image_refs))
                append_message(result, 'user', blocks)
            else:
                append_message(result, 'user', [{'type': 'tool_result', 'tool_use_id': wire_call_id,
                                                 'content': content_parts(text, refs)}])
        else:
            raise ModelError('Unsupported history role')
    payload = {'messages': result}
    if system:
        payload['system'] = system
    if tools:
        payload['tools'] = [{'name': t['name'], 'description': t.get('description', ''),
                             'input_schema': t['parameters']} for t in tools]
    return payload


class AnthropicMeter(NativeMeter):
    name = 'anthropic-cjk-aware-estimate'
    protocol = 'anthropic_messages'
    projection = staticmethod(anthropic_projection)


def _apply_prompt_cache(body):
    """Attach up to 4 Anthropic ephemeral cache breakpoints (static sys[0], session sys[-1], tools[-1], last user)."""
    ephemeral = {'type': 'ephemeral'}
    system = body.get('system')
    if isinstance(system, list) and system:
        first_sys = system[0]
        if isinstance(first_sys, dict) and first_sys.get('type') == 'text' and first_sys.get('text'):
            first_sys['cache_control'] = ephemeral
        if len(system) > 1:
            last_sys = system[-1]
            if isinstance(last_sys, dict) and last_sys.get('type') == 'text' and last_sys.get('text'):
                last_sys['cache_control'] = ephemeral
    tools = body.get('tools')
    if isinstance(tools, list) and tools:
        if isinstance(tools[-1], dict):
            tools[-1]['cache_control'] = ephemeral
    messages = body.get('messages')
    if isinstance(messages, list):
        for msg in reversed(messages):
            if msg.get('role') != 'user':
                continue
            content = msg.get('content')
            if isinstance(content, list) and content:
                for block in reversed(content):
                    if not isinstance(block, dict):
                        continue
                    btype = block.get('type')
                    if btype == 'text' and not block.get('text'):
                        continue
                    if btype in ('text', 'image', 'tool_result'):
                        block['cache_control'] = ephemeral
                        return


class AnthropicModel(NativeHTTPModel):
    key_header = 'x-api-key'

    async def generate(self, request):
        parameters = self.config.parameters or {}
        source = replay_source(self.config)
        body = anthropic_projection(request.messages, request.tools,
            'off' if request.prepared_context else self.tool_result_view,
            source=source, replay=parameters.get('reasoning_replay', True))
        if parameters.get('prompt_cache', True):
            _apply_prompt_cache(body)
        stream = parameters.get('stream', True)
        effective_max_tokens = self.config.max_tokens
        cached_cap = self._max_tokens_cap.get(self.config.model)
        if cached_cap is not None and effective_max_tokens is not None:
            effective_max_tokens = min(effective_max_tokens, cached_cap)
        body.update(model=self.config.model, max_tokens=effective_max_tokens, stream=stream)
        if 'thinking' in parameters:
            body['thinking'] = deepcopy(parameters['thinking'])
        effort_key = ''
        if 'output_config' in parameters:
            out_cfg = deepcopy(parameters['output_config'])
            effort_key = str(out_cfg.get('effort') or '') if isinstance(out_cfg, dict) else ''
            if not (effort_key and (self.config.model, effort_key) in self._unsupported_efforts):
                body['output_config'] = out_cfg
        budget = parameters.get('thinking_budget')
        if budget is not None:
            if type(budget) is not int or budget < 1024 or budget >= body['max_tokens']:
                raise ModelError('thinking_budget must be at least 1024 and below max_tokens')
            body['thinking'] = {'type': 'enabled', 'budget_tokens': budget}
        effort_sent = bool(effort_key and 'output_config' in body)

        healed: list[str] = []
        for _ in range(3):
            events = self._events('messages', body, stream=stream,
                                  headers={'anthropic-version': '2023-06-01'},
                                  effort_sent=effort_sent)
            try:
                if stream:
                    payload = await self._collect(events)
                else:
                    payload = await anext(events)
                if not isinstance(payload, dict):
                    raise ModelError('Invalid Anthropic response payload', category='protocol')
                reply = self._reply(payload, source, streaming=stream)
                if healed:
                    reply.metadata['self_healed'] = list(healed)
                return reply
            except ModelError as exc:
                diag = exc.diagnostics if isinstance(exc.diagnostics, dict) else {}
                status = diag.get('status_code')
                err_args = (diag.get('error_type'), diag.get('detail'))
                if (effort_sent and 'effort' not in healed
                        and is_effort_rejection(status, *err_args)):
                    self._unsupported_efforts.add((self.config.model, effort_key))
                    body.pop('output_config', None)
                    effort_sent = False
                    healed.append('effort')
                    continue
                if (body['max_tokens'] > 1024 and 'max_tokens' not in healed
                        and is_output_limit_rejection(status, *err_args)):
                    cap = extract_output_limit_cap(*err_args)
                    fallback_cap = min(8192, max(1024, body['max_tokens'] // 2))
                    target_cap = cap if cap is not None else fallback_cap
                    new_cap = max(1024, min(target_cap, body['max_tokens'] - 1))
                    active_budget = (body.get('thinking') or {}).get('budget_tokens') if isinstance(body.get('thinking'), dict) else None
                    if new_cap < body['max_tokens'] and not (isinstance(active_budget, int) and active_budget >= new_cap):
                        self._max_tokens_cap[self.config.model] = new_cap
                        body['max_tokens'] = new_cap
                        healed.append('max_tokens')
                        continue
                raise
            except StopAsyncIteration:
                raise ModelError(
                    'Anthropic stream ended without a response payload',
                    category='stream_incomplete',
                    retryable=True,
                    diagnostics={'finish_reason': None, 'response_tools_dispatched': 0,
                                 'suggestion': 'Retry the complete request after stream interruption.'},
                ) from None
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise ModelError(
                    f'Malformed Anthropic response payload ({type(exc).__name__})',
                    category='protocol',
                ) from None
            finally:
                await events.aclose()

    async def _collect(self, events):
        message = None
        blocks, opened, closed = {}, set(), set()
        delta_chunks = {}
        stopped = False
        content_size = 0
        async for event in events:
            if not isinstance(event, dict):
                raise ModelError('Invalid Anthropic stream event', category='protocol')
            kind = event.get('type')
            if kind == 'ping':
                continue
            if stopped:
                raise ModelError('Event after message_stop')
            if kind == 'error':
                raise classify_inband_error(event.get('error'), adapter_label='Anthropic')
            if kind == 'message_start':
                if message is not None:
                    raise ModelError('Duplicate message_start')
                raw_msg = event.get('message')
                if not isinstance(raw_msg, dict):
                    raise ModelError('Invalid message_start payload', category='protocol')
                message = deepcopy(raw_msg)
            elif message is None:
                raise ModelError('Missing message_start')
            elif kind == 'content_block_start':
                index = event.get('index')
                raw_block = event.get('content_block')
                if type(index) is not int or index < 0 or index in blocks or not isinstance(raw_block, dict):
                    raise ModelError('Invalid content block index')
                blocks[index] = deepcopy(raw_block)
                opened.add(index)
            elif kind == 'content_block_delta':
                index = event.get('index')
                if index not in opened:
                    raise ModelError('Delta outside content block')
                block, delta = blocks[index], event.get('delta')
                if not isinstance(delta, dict):
                    raise ModelError('Invalid content delta')
                fields = {'text_delta': ('text', 'text', 'text'),
                          'thinking_delta': ('thinking', 'thinking', 'thinking'),
                          'signature_delta': ('thinking', 'signature', 'signature'),
                          'input_json_delta': ('tool_use', '_json', 'partial_json')}
                delta_type = delta.get('type')
                if delta_type not in fields:
                    # Gracefully ignore non-essential extension deltas (e.g. citations_delta).
                    continue
                expected, field, value = fields[delta_type]
                piece = delta.get(value)
                if block.get('type') != expected or not isinstance(piece, str):
                    raise ModelError('Invalid content delta')
                content_size += len(piece)
                if content_size > 1_000_000:
                    raise ModelError('Completion exceeds limits')
                if piece:
                    key = (index, field)
                    bucket = delta_chunks.get(key)
                    if bucket is None:
                        initial = block.get(field)
                        bucket = [initial] if isinstance(initial, str) and initial else []
                        delta_chunks[key] = bucket
                    bucket.append(piece)
                if delta_type == 'text_delta':
                    from nova.model.stream_progress import text_progress
                    text_progress(piece)
                elif delta_type == 'thinking_delta':
                    from nova.model.stream_progress import thinking_progress
                    thinking_progress(piece)
            elif kind == 'content_block_stop':
                index = event.get('index')
                if index not in opened:
                    raise ModelError('Invalid content block stop')
                opened.remove(index)
                closed.add(index)
            elif kind == 'message_delta':
                delta_obj = event.get('delta')
                if isinstance(delta_obj, dict):
                    for key, val in delta_obj.items():
                        if val is not None:
                            message[key] = val
                delta_usage = event.get('usage')
                if isinstance(delta_usage, dict):
                    base_usage = message.get('usage')
                    if not isinstance(base_usage, dict):
                        base_usage = {}
                        message['usage'] = base_usage
                    for key, val in delta_usage.items():
                        if val is not None:
                            base_usage[key] = val
            elif kind == 'message_stop':
                if opened or sorted(blocks) != list(range(len(blocks))):
                    raise ModelError('Incomplete content blocks')
                stopped = True
            else:
                # Ignore unknown forward-compatible SSE event types rather than aborting the turn.
                continue
        if message is None or not stopped:
            raise ModelError("Anthropic stream ended without message_stop",
                             category="stream_incomplete", retryable=True,
                             diagnostics={"finish_reason": None, "response_tools_dispatched": 0,
                                          "suggestion": "Retry the complete request after stream interruption."})
        for (index, field), parts in delta_chunks.items():
            blocks[index][field] = ''.join(parts)
        message['content'] = [blocks[i] for i in sorted(blocks)]
        return message

    @staticmethod
    def _terminal_error(reason, *, usage=None):
        safe = reason if reason in ('max_tokens', 'refusal', 'pause_turn', 'model_context_window_exceeded', None) else 'unrecognized'
        category, message = 'protocol', 'Anthropic completion missing a safe terminal reason'
        suggestion = 'Check channel compatibility and stream completeness before explicitly continuing.'
        if reason == 'max_tokens':
            category, message = 'output_limit', 'Anthropic output reached max_tokens'
            suggestion = 'Check max_tokens and the provider output limit, or request a shorter response.'
        elif reason == 'refusal':
            category, message = 'refusal', 'Anthropic provider refused the response'
            suggestion = 'Review the request and provider refusal rules before continuing.'
        elif reason == 'pause_turn':
            category, message = 'provider_paused', 'Anthropic provider paused the turn'
            suggestion = 'Review existing tool results and explicitly continue; automatic continuation is disabled.'
        elif reason == 'model_context_window_exceeded':
            category, message = 'context_limit', 'Anthropic model context window exceeded'
            suggestion = 'Check the model context window and reduce input before continuing.'
        return ModelError(message, category=category, usage=usage or None, diagnostics={
            'finish_reason': safe, 'response_tools_dispatched': 0, 'suggestion': suggestion})

    @staticmethod
    def _extract_usage(payload):
        raw_usage = payload.get('usage') if isinstance(payload, dict) else None
        usage = {k: v for k, v in raw_usage.items() if v is not None} if isinstance(raw_usage, dict) else {}
        if 'input_tokens' in usage:
            usage['prompt_tokens'] = usage['input_tokens']
        if 'output_tokens' in usage:
            usage['completion_tokens'] = usage['output_tokens']
        return usage

    def _reply(self, payload, source, *, streaming=False):
        usage = self._extract_usage(payload)
        reason = payload.get('stop_reason')
        if reason not in ('end_turn', 'stop_sequence', 'tool_use'):
            raise self._terminal_error(reason, usage=usage)
        text, thinking, calls, ids, replay = [], [], [], set(), []
        raw_content = payload.get('content')
        if raw_content is None:
            raw_content = ()
        elif not isinstance(raw_content, list):
            raise ModelError('Invalid Anthropic content list', category='protocol')
        for raw in raw_content:
            if not isinstance(raw, dict):
                raise ModelError('Invalid Anthropic content block', category='protocol')
            block = deepcopy(raw)
            kind = block.get('type')
            if kind == 'text':
                piece = block.get('text')
                if not isinstance(piece, str):
                    raise ModelError('Invalid Anthropic text block', category='protocol')
                text.append(piece)
            elif kind == 'tool_use':
                streamed_json = block.pop('_json', None)
                if isinstance(streamed_json, str) and streamed_json.strip():
                    args = streamed_json
                else:
                    args = block.get('input', {})
                call = native_call(block.get('id'), block.get('name'), args, ids)
                calls.append(call)
                block['input'] = call.args
            elif kind == 'thinking':
                thought = block.get('thinking', '')
                if isinstance(thought, str):
                    thinking.append(thought)
                # Official Anthropic requires signed thinking blocks for replay; relays that
                # omit signatures still keep reasoning_content without breaking the turn.
                if not isinstance(block.get('signature'), str) or not block['signature']:
                    continue
            elif kind != 'redacted_thinking':
                # Preserve forward-compatible provider blocks (e.g. server_tool_use) in replay without failing.
                pass
            replay.append(block)
        if bool(calls) != (reason == 'tool_use'):
            raise ModelError('Terminal reason does not match tool calls')
        metadata = {'adapter': self.config.protocol, 'finish_reason': 'tool_calls' if calls else 'stop',
                    'provider_finish_reason': reason, **replay_metadata(source, replay)}
        if thinking:
            metadata.update(reasoning_content=''.join(thinking), reasoning_source=self.config.protocol)
        final_text = ''.join(text)
        if not final_text.strip() and not calls:
            raise ModelError(
                'Model returned an empty response',
                category='empty_response',
                retryable=True,
                usage=usage or None,
                diagnostics={
                    'finish_reason': reason,
                    'response_tools_dispatched': 0,
                    'streaming': bool(streaming),
                    'had_reasoning': bool(thinking),
                },
            )
        return ModelReply(final_text, tuple(calls), usage, metadata)
