"""Mini inventory HTTP API server with two intentional bugs for background-job testing."""
import argparse
import http.server
import json
import socketserver
from urllib.parse import parse_qs, urlparse


class ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


ITEMS: list[dict] = []


class Handler(http.server.BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == '/health':
            self._send_json(200, {'status': 'ok'})
            return
        if parsed.path == '/items':
            params = parse_qs(parsed.query)
            tag = params.get('tag', [None])[0]
            if tag is not None:
                # BUG 1: case-sensitive tag filter
                filtered = [item for item in ITEMS if item['tag'] == tag]
            else:
                filtered = list(ITEMS)
            self._send_json(200, {'items': filtered})
            return
        if parsed.path == '/stats':
            total_qty = sum(int(item['qty']) for item in ITEMS)
            # BUG 2: forgets to multiply price by qty
            total_value = round(sum(float(item['price']) for item in ITEMS), 2)
            self._send_json(200, {
                'count': len(ITEMS),
                'total_qty': total_qty,
                'total_value': total_value,
            })
            return
        self._send_json(404, {'error': 'not_found'})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != '/items':
            self._send_json(404, {'error': 'not_found'})
            return
        length = int(self.headers.get('Content-Length', '0') or '0')
        body = json.loads(self.rfile.read(length).decode('utf-8'))
        item = {
            'name': str(body['name']),
            'tag': str(body['tag']),
            'qty': int(body['qty']),
            'price': float(body['price']),
        }
        ITEMS.append(item)
        print(f"ADDED: {item['name']} ({item['tag']}) x{item['qty']}", flush=True)
        self._send_json(201, {'item': item})

    def log_message(self, format: str, *args) -> None:
        pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    with ReusableTCPServer(('127.0.0.1', args.port), Handler) as srv:
        port = srv.server_address[1]
        print(f'LISTENING {port}', flush=True)
        srv.serve_forever()


if __name__ == '__main__':
    main()
