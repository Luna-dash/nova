"""Small HTTP/JSON boundary shared by native model protocols, not the controller."""
import json
import re

from nova.core.errors import ModelError
from nova.core.types import ToolCall
from nova.model.context_optimizer import PREPARED_TOOL_RESULT, prepare_projection
from nova.model.media import attachment_refs, without_attachments
from nova.model.retry import retry_after
from nova.model.transport import (
    auth_header_for_key,
    classify_http_status,
    encode,
    endpoint_origin,
    make_httpx_client,
    parse_arguments,
    resolve_endpoint_url,
    resolve_result_view,
    result_view_mode,
    sanitize_surrogates,
)

MAX_RESPONSE_BYTES = 1_000_000
MAX_STREAM_BYTES = 16_000_000


def projected_history(messages, tool_result_view):
    return prepare_projection(messages, resolve_result_view(tool_result_view))


def tool_result(message, view, names):
    content = message['content']
    prepared = message.get(PREPARED_TOOL_RESULT)
    if prepared is not None:
        return prepared['call_id'], sanitize_surrogates(content), prepared.get('attachments', ())
    call_id = content['call_id']
    clean = without_attachments(content)
    text = (encode(clean) if view == 'off' else
            view.encode_tool_result(clean, tool_name=names.get(call_id)))
    return call_id, sanitize_surrogates(text), attachment_refs(content)


def append_message(messages, role, parts):
    if not parts:
        return
    if messages and messages[-1]['role'] == role:
        messages[-1]['content'].extend(parts)
    else:
        messages.append({'role': role, 'content': parts})


def native_call(call_id, name, arguments, ids):
    if (not isinstance(call_id, str) or not call_id or len(call_id) > 256
            or call_id in ids):
        raise ModelError('Missing or duplicate tool call id')
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name):
        raise ModelError('Invalid tool name')
    ids.add(call_id)
    raw = arguments if isinstance(arguments, str) else encode(arguments)
    if len(raw) > 100_000:
        raise ModelError('Tool arguments exceed limits')
    args, error = parse_arguments(raw)
    return ToolCall(call_id, name, args, raw, error)


class NativeMeter:
    exact = False
    monotonic_messages = True
    protocol = 'oai_chat'

    def __init__(self, *, tool_result_view=None, parameters=None, source=None):
        self.parameters = dict(parameters or {})
        self.source = source
        self.tool_result_view = resolve_result_view(tool_result_view)
        capabilities = getattr(self.tool_result_view, 'capabilities', None)
        self.monotonic_messages = getattr(capabilities, 'selection_monotonic', True)

    def count(self, messages, tools=(), *, prepared=False):
        from nova.context.metering import estimate_json_tokens
        payload = self.projection(messages, tools, 'off' if prepared else self.tool_result_view,
                                  source=self.source,
                                  replay=self.parameters.get('reasoning_replay', True))
        return estimate_json_tokens(payload, protocol=self.protocol)


class NativeHTTPModel:
    """Injected clients are borrowed; owned clients resolve credentials once."""
    def __init__(self, config, *, client=None, tool_result_view=None):
        import httpx
        self.config = config
        self.tool_result_view = resolve_result_view(
            config.tool_result_view if tool_result_view is None else tool_result_view)
        self.context_optimizer = self.tool_result_view
        self._owns_client = client is None
        self._headers = {}
        self._unsupported_efforts = set()
        self._max_tokens_cap = {}
        if client is None:
            from nova.model.credentials import read_credential
            key = read_credential(config)
            auth_mode = (config.parameters or {}).get('api_key_header', 'x-api-key')
            header_name, header_val = auth_header_for_key(
                key, mode=auth_mode, default_header=self.key_header)
            self._headers[header_name] = header_val
            client = make_httpx_client(follow_redirects=False)
        self.client = client
        self._timeout = httpx.Timeout(config.read_timeout, connect=config.timeout)

    def snapshot(self):
        return {'adapter': self.config.protocol, 'version': '1', 'model': self.config.model,
                'endpoint_origin': endpoint_origin(self.config.base_url),
                'timeout': self.config.timeout, 'read_timeout': self.config.read_timeout, 'max_tokens': self.config.max_tokens,
                'tool_result_view': result_view_mode(self.tool_result_view),
                'context_plugins': list(getattr(self.tool_result_view, 'plugin_names', ()))}

    async def aclose(self):
        if self._owns_client:
            await self.client.aclose()

    async def _events(self, path, body, *, stream, headers=None, effort_sent: bool = False):
        """Yield JSON payloads; context managers close HTTP streams on cancellation."""
        import httpx
        url = resolve_endpoint_url(self.config.base_url, path)
        request_headers = {**self._headers, **(headers or {})}
        try:
            async with self.client.stream('POST', url, json=body, headers=request_headers,
                                          timeout=self._timeout) as response:
                if not response.is_success:
                    status = response.status_code
                    detail_type, detail_msg = None, ''
                    try:
                        raw_err = b''
                        async for chunk in response.aiter_bytes():
                            raw_err += chunk
                            if len(raw_err) >= 16384:
                                break
                        decoded_err = raw_err.decode('utf-8', errors='replace')
                        err_obj = None
                        try:
                            err_obj = json.loads(decoded_err)
                        except ValueError:
                            err_obj = None
                        if isinstance(err_obj, dict):
                            err_inner = err_obj.get('error')
                            if isinstance(err_inner, dict):
                                detail_type = str(err_inner.get('type') or err_inner.get('code') or '')[:80] or None
                                detail_msg = str(err_inner.get('message') or '')[:240]
                            elif isinstance(err_inner, str) and err_inner.strip():
                                detail_type = str(err_obj.get('type') or err_obj.get('code') or '')[:80] or None
                                detail_msg = err_inner.strip()[:240]
                            else:
                                detail_type = str(err_obj.get('type') or err_obj.get('code') or '')[:80] or None
                                raw_msg = err_obj.get('message') or err_obj.get('detail') or ''
                                detail_msg = str(raw_msg).strip()[:240] if isinstance(raw_msg, str) else ''
                        elif decoded_err.strip():
                            # Bounded fallback when a gateway returns truncated JSON or plain-text error.
                            m_type = re.search(r'"(?:type|code)"\s*:\s*"([^"]{1,80})"', decoded_err)
                            m_msg = re.search(r'"(?:message|detail|error)"\s*:\s*"([^"]{1,240})"', decoded_err)
                            if m_type:
                                detail_type = m_type.group(1)
                            if m_msg:
                                detail_msg = m_msg.group(1)
                            else:
                                detail_msg = decoded_err.strip()[:240]
                    except Exception:
                        pass
                    category, retryable = classify_http_status(
                        status, detail_type, detail_msg, effort_sent=effort_sent)
                    diagnostics = {'status_code': status}
                    if detail_type:
                        diagnostics['error_type'] = detail_type
                    if detail_msg:
                        diagnostics['detail'] = detail_msg
                    raise ModelError(f'Model HTTP request failed ({status})', category=category,
                                     retryable=retryable, retry_after=retry_after(response.headers),
                                     diagnostics=diagnostics)
                total = 0
                if not stream:
                    chunks = []
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_RESPONSE_BYTES:
                            raise ModelError('Completion exceeds limits')
                        chunks.append(chunk)
                    yield json.loads(b''.join(chunks))
                    return
                data = []
                async for line in response.aiter_lines():
                    total += len(line.encode('utf8')) + 1
                    if total > MAX_STREAM_BYTES:
                        raise ModelError('Completion exceeds limits')
                    if not line:
                        if data:
                            raw_event = '\n'.join(data).strip()
                            data = []
                            if raw_event and raw_event != '[DONE]':
                                yield json.loads(raw_event)
                    elif line.startswith('data:'):
                        data.append(line[5:].lstrip(' '))
                if data:
                    raw_event = '\n'.join(data).strip()
                    if raw_event and raw_event != '[DONE]':
                        yield json.loads(raw_event)
        except ModelError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ModelError('Model request timed out', category='timeout', retryable=True) from None
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            raise ModelError('Model network request failed', category='connection', retryable=True) from None
        except httpx.HTTPError:
            raise ModelError('Model network request failed', category='transport', retryable=True) from None
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise ModelError('Invalid model response') from None
