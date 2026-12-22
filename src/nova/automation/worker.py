"""Isolated observer worker. JSON in/out only; stdout from user code goes to stderr."""
import contextlib
import hashlib
import json
from pathlib import Path
import runpy
import sys


def main():
    request = json.load(sys.stdin)
    path = Path(request['path'])
    with contextlib.redirect_stdout(sys.stderr):
        if request['kind'] == 'file':
            if not path.exists():
                result = None
            else:
                if not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
                    raise ValueError('File observer supports regular files up to 10 MiB')
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                result = {'event_key': digest, 'prompt': request['prompt'], 'evidence': {'sha256': digest}}
        else:
            module = runpy.run_path(str(path))
            if request['action'] == 'check':
                result = module['check'](request['context'])
            else:
                callback = module.get('on_done')
                result = callback(request['context']) if callback else None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
