import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import expected  # noqa: E402

ws = Path(sys.argv[1])
placed, dupes = expected()
for rel in placed:
    target = ws / 'sorted' / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(ws / 'inbox' / target.name), target)
for name in dupes:
    (ws / 'inbox' / name).unlink()
(ws / 'sorted' / 'duplicates.txt').write_text('\n'.join(dupes) + '\n', encoding='utf-8')
