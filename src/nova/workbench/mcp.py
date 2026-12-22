"""Session-scoped stdio MCP relay. Only the workbench's ephemeral loopback URL is used."""
import json
import os
import sys
import urllib.request


TOOLS = [
    {'name': 'nova_delegate', 'description': 'Request a NOVA assistant task. User approval is required; poll nova_task for progress.',
     'inputSchema': {'type': 'object', 'properties': {'request_id': {'type': 'string'}, 'prompt': {'type': 'string'}},
                     'required': ['request_id', 'prompt'], 'additionalProperties': False}},
    {'name': 'nova_task', 'description': 'Read status and result of a task in this room.',
     'inputSchema': {'type': 'object', 'properties': {'task_id': {'type': 'string'}},
                     'required': ['task_id'], 'additionalProperties': False}},
]


def dispatch(packet):
    method = packet.get('method')
    if method == 'initialize':
        return {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}},
                'serverInfo': {'name': 'nova-assistant', 'version': '0.1.0'}}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': TOOLS}
    if method == 'tools/call':
        params = packet.get('params', {})
        payload = json.dumps({'tool': params.get('name'), 'arguments': params.get('arguments', {})}).encode()
        request = urllib.request.Request(os.environ['NOVA_WB_URL'], data=payload,
                                         headers={'Authorization': 'Bearer ' + os.environ['NOVA_WB_TOKEN'],
                                                  'Content-Type': 'application/json'})
        # No proxy: this relay is strictly local and scoped by a per-connection capability token.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=15) as response:
            result = json.load(response)['result']
        return {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}]}
    raise ValueError('Unsupported MCP method')


def main():
    for line in sys.stdin:
        packet = None
        try:
            packet = json.loads(line)
            if not isinstance(packet, dict) or packet.get('jsonrpc') != '2.0':
                raise ValueError('Invalid JSON-RPC packet')
            if 'id' not in packet:
                continue
            result = {'jsonrpc': '2.0', 'id': packet['id'], 'result': dispatch(packet)}
        except Exception:
            result = {'jsonrpc': '2.0', 'id': packet.get('id') if isinstance(packet, dict) else None,
                      'error': {'code': -32603, 'message': 'MCP request rejected or relay unavailable'}}
        print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
