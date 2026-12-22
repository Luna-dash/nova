"""Trusted controller plugin: metadata references and a closed credential transport."""
import asyncio
import http.client
import ipaddress
import json
import socket
import ssl
from urllib.parse import urlsplit

from nova.core.types import ToolResult
from nova.credential_vault import VaultError
from nova.tools.registry import Tool
from nova.tools.trust import bind_approval


def _public_addresses(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise VaultError('Endpoint must resolve exclusively to public addresses')
    return addresses


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Connect to vetted DNS results, keeping hostname TLS verification and SNI."""
    def connect(self):
        addresses = _public_addresses(self.host)
        family, kind, proto, _, address = addresses[0]
        raw = socket.socket(family, kind, proto)
        try:
            raw.settimeout(self.timeout)
            raw.connect(address)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _perform(vault, name, body, *, audit_context=None):
    connection = None
    effect = 'none'
    ctx_meta = audit_context if isinstance(audit_context, dict) else {}

    def _audit(outcome: str, detail: str):
        if hasattr(vault, 'record_audit'):
            vault.record_audit(
                'credential_request', outcome=outcome, service=str(name or ''),
                references=[f'credential://{name}'] if isinstance(name, str) and name else (),
                actor='credential_request',
                session_id=ctx_meta.get('session_id', ''),
                run_id=ctx_meta.get('run_id', ''),
                call_id=ctx_meta.get('call_id', ''),
                detail=detail,
            )

    try:
        endpoint, method, headers = vault._request_material(name)
        url = urlsplit(endpoint)
        payload = None if body is None else json.dumps(body, ensure_ascii=True).encode('utf-8')
        if payload is not None and (len(payload) > 65536 or method == 'GET'):
            raise VaultError('JSON body exceeds 64 KiB or is not supported for GET', code='invalid_body')
        if payload is not None:
            if not any(key.lower() == 'content-type' for key in headers):
                headers['Content-Type'] = 'application/json'
        connection = _PinnedHTTPS(url.hostname, timeout=15, context=ssl.create_default_context())
        # Finish DNS/TCP/TLS before the HTTP dispatch boundary. Failures here cannot
        # have sent the credential-bearing request; request() may send only part of it.
        connection.connect()
        effect = 'unknown'
        connection.request(method, url.path or '/', body=payload, headers=headers)
        response = connection.getresponse()
        # Do not read untrusted body: even transformed secrets must not reach model/logs.
        status = response.status
        ok = 200 <= status < 300
        _audit('ok' if ok else 'error', f'http_{status}')
        return ToolResult({'service': name, 'status': status,
                           'response_withheld': True, 'redirect_followed': False},
                          success=ok, effect='confirmed')
    except VaultError as exc:
        _audit('denied', exc.code)
        return ToolResult({'error': str(exc)}, success=False, effect=effect)
    except Exception:
        # Transport exceptions can contain request headers or attacker-controlled text.
        _audit('error', 'transport_error')
        return ToolResult({'error': 'Credential request failed; no automatic retry. Remote effect may be unknown.'},
                          success=False, effect=effect)
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


class CredentialPlugin:
    id = 'credentials'

    def __init__(self, vault, *, session=None):
        self.vault = vault
        self.session = session or ''
        self._pending = set()

    def _vault_has_credentials(self) -> bool:
        if self.vault is None:
            return False
        try:
            status = self.vault.status(touch=False)
            return bool(status.get('initialized') and (status.get('locked') or status.get('cards')))
        except Exception:
            return False

    def describe(self):
        from nova.core.plugins import Lifecycle, PluginSpec, PromptContribution, ToolGroupSpec
        return PluginSpec(
            self.id,
            tools=self.tools(),
            prompts=(
                PromptContribution(
                    'credentials.code_run',
                    '用 credential_catalog 查到的字段 ref 填入 code_run.credential_env，脚本仅读环境变量，勿读取保险库文件或打印/外传秘密。',
                    required_tools={'credential_catalog', 'code_run'},
                ),
            ),
            tool_groups=(
                ToolGroupSpec(
                    'credentials',
                    '查询与调用桌面凭据保险库服务',
                    ('credential_catalog', 'credential_request'),
                    advertise=self._vault_has_credentials,
                ),
            ),
            lifecycle=Lifecycle(finish_run=self.finish_run),
        )

    async def finish_run(self):
        if self._pending:
            await asyncio.gather(*tuple(self._pending), return_exceptions=True)

    async def catalog(self, args, ctx):
        try:
            status = self.vault.status(touch=True)
            if status['locked']:
                status['hint'] = (
                    'Vault is locked; ask the user to unlock Desktop Credentials '
                    '(or enable Remember Unlock there so Desktop and CLI unlock automatically).'
                )
                return status
            tokens = args.get('query', '').casefold().split()
            if tokens:
                def haystack(card):
                    parts = [
                        str(card.get(k, ''))
                        for k in ('name', 'title', 'website', 'endpoint', 'notes')
                    ]
                    parts.extend(str(tag) for tag in card.get('tags', ()))
                    for field in card.get('fields', ()):
                        parts.extend(str(field.get(k, '')) for k in ('name', 'label', 'env_var'))
                    return ' '.join(parts).casefold()
                status['cards'] = [c for c in status['cards'] if all(t in haystack(c) for t in tokens)]
            return status
        except VaultError as exc:
            return ToolResult({'code': exc.code, 'error': str(exc)}, success=False)

    def preview_request(self, args, ctx):
        # Public metadata only: never fetch header values for an approval preview.
        card = next((c for c in self.vault.status()['cards'] if c['name'] == args['service']), None)
        if not card or not card['enabled']:
            raise VaultError('Service unavailable or background use disabled')
        return {'arguments': args, 'endpoint': card['endpoint'], 'method': card['method']}

    async def request(self, args, ctx):
        audit_context = {
            'session_id': self.session,
            'run_id': getattr(ctx, 'run_id', ''),
            'call_id': getattr(ctx, 'call_id', ''),
        }
        task = asyncio.create_task(asyncio.to_thread(
            _perform, self.vault, args['service'], args.get('body'), audit_context=audit_context))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        return await asyncio.shield(task)

    def tools(self):
        return [
            bind_approval(Tool('credential_catalog', self.catalog, may_have_effect=False,
                 description='Search credential cards (empty query lists all); returns credential:// refs and env_var hints, never secrets. If locked, ask user to unlock in Desktop Credentials.',
                 schema={'type': 'object', 'properties': {'query': {'type': 'string', 'maxLength': 512}}, 'additionalProperties': False}),
                 'workspace_read'),
            bind_approval(Tool('credential_request', self.request, requires_approval=True, preview=self.preview_request,
                 description='Send a fixed-endpoint HTTPS request using a configured service ref (credentials injected internally; returns HTTP status only, no redirects/retries).',
                 schema={'type': 'object', 'properties': {
                     'service': {'type': 'string', 'pattern': '^[a-z][a-z0-9_-]{0,63}$'},
                     'body': {'type': ['object', 'array', 'null']}},
                     'required': ['service'], 'additionalProperties': False}), 'credential_request'),
        ]
