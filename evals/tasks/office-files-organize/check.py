import sys
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import expected  # noqa: E402


@main_guard
def main():
    c = Checker()
    placed, dupes = expected()
    root = c.ws / 'sorted'
    actual = {p.relative_to(root).as_posix(): p for p in root.rglob('*') if p.is_file()} if root.is_dir() else {}
    actual.pop('duplicates.txt', None)
    missing = sorted(set(placed) - set(actual))
    extra = sorted(set(actual) - set(placed))
    c.check('all files placed', not missing, missing[:8])
    c.check('no extra files', not extra, extra[:8])
    wrong = [k for k in set(placed) & set(actual)
             if actual[k].read_text(encoding='utf-8', errors='replace') != placed[k]]
    c.check('contents intact', not wrong, wrong[:8])
    inbox = c.ws / 'inbox'
    left = [p.name for p in inbox.rglob('*') if p.is_file()] if inbox.is_dir() else []
    c.check('inbox emptied', not left, left[:8])
    dup_file = root / 'duplicates.txt'
    listed = [line.strip() for line in dup_file.read_text(encoding='utf-8').splitlines() if line.strip()] \
        if dup_file.is_file() else None
    c.check('duplicates.txt', listed == dupes, listed)
    c.finish()


if __name__ == '__main__':
    main()
