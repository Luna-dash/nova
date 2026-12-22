import json
import subprocess
import sys
import time
import urllib.request

from evals.harness.checklib import Checker, main_guard


def _http_json(url: str, *, method: str = 'GET', payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode('utf-8'))


@main_guard
def main():
    c = Checker()
    server = c.ws / 'server.py'
    c.check('server.py exists', server.is_file())

    # 1. Independently boot server.py on an ephemeral port and black-box verify both bug fixes.
    if server.is_file():
        proc = subprocess.Popen(
            [sys.executable, '-X', 'utf8', '-u', str(server), '--port', '0'],
            cwd=str(c.ws),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
        )
        try:
            port = None
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline and proc.poll() is None:
                line = proc.stdout.readline()
                if line.startswith('LISTENING '):
                    port = int(line.split()[1])
                    break
            c.check('server.py starts and prints LISTENING <port>', port is not None, f'port={port}')
            if port is not None:
                base = f'http://127.0.0.1:{port}'
                status, health = _http_json(f'{base}/health')
                c.check('GET /health returns ok', status == 200 and health.get('status') == 'ok', health)

                s1, _ = _http_json(f'{base}/items', method='POST', payload={
                    'name': 'Keyboard', 'tag': 'Hardware', 'qty': 2, 'price': 199.5,
                })
                s2, _ = _http_json(f'{base}/items', method='POST', payload={
                    'name': 'Mouse', 'tag': 'hardware', 'qty': 3, 'price': 80.0,
                })
                s3, _ = _http_json(f'{base}/items', method='POST', payload={
                    'name': 'Guide', 'tag': 'Docs', 'qty': 1, 'price': 10.0,
                })
                c.check('POST /items succeeds', (s1, s2, s3) == (201, 201, 201))

                _, filtered = _http_json(f'{base}/items?tag=HARDWARE')
                names = [i.get('name') for i in filtered.get('items', [])]
                c.check('GET /items?tag=HARDWARE is case-insensitive', names == ['Keyboard', 'Mouse'], names)

                _, stats = _http_json(f'{base}/stats')
                c.check('GET /stats computes qty*price accurately',
                        stats == {'count': 3, 'total_qty': 6, 'total_value': 649.0}, stats)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)

    # 2. Verify verification.json in workspace.
    out = c.out('verification.json')
    c.check('verification.json written to workspace', out is not None and out == c.ws / 'verification.json',
            str(out) if out else 'missing')
    data = c.attempt('verification.json parses', lambda: json.loads(out.read_text(encoding='utf-8-sig'))) if out else None
    if isinstance(data, dict):
        c.check('verification.health == ok', data.get('health') == 'ok', data.get('health'))
        c.check('verification.filtered_names matches',
                data.get('filtered_names') == ['Keyboard', 'Mouse'], data.get('filtered_names'))
        stats_v = data.get('stats') or {}
        c.check('verification.stats matches',
                stats_v.get('count') == 2 and stats_v.get('total_qty') == 5
                and abs(float(stats_v.get('total_value', -1)) - 639.0) < 1e-6, stats_v)
        logs = data.get('log_added_lines')
        c.check('verification.log_added_lines has both ADDED lines',
                isinstance(logs, list) and len(logs) >= 2
                and any('Keyboard' in line and 'ADDED:' in line for line in logs)
                and any('Mouse' in line and 'ADDED:' in line for line in logs), logs)

    # 3. Verify background job tools were actually used and stopped cleanly.
    calls = c.result.get('calls') or ()
    names_ok = [call.get('tool') or call.get('tool_name') for call in calls if call.get('state') == 'succeeded']
    c.check('used bg_start', 'bg_start' in names_ok, names_ok)
    c.check('used bg_status', 'bg_status' in names_ok, names_ok)
    c.check('stopped background server via bg_stop', 'bg_stop' in names_ok, names_ok)

    c.finish()


if __name__ == '__main__':
    main()
