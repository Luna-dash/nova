"""Write the deterministic multi-format log corpus into the workspace."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from logsgen import build  # noqa: E402

if __name__ == '__main__':
    ws = Path(sys.argv[1])
    files, _ = build()
    for rel, data in files.items():
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
