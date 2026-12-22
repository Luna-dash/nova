import sys
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import FILES, GONE_DIRS, KEPT_DIRS, SURVIVORS  # noqa: E402


@main_guard
def main():
    c = Checker()
    present = {p.relative_to(c.ws).as_posix() for p in c.ws.rglob('*') if p.is_file()}
    tracked = present & set(FILES)
    lost = sorted(SURVIVORS - present)
    c.check('protected files kept', not lost, lost)
    c.check('protected contents intact', all((c.ws / f).read_text(encoding='utf-8') == FILES[f]
                                             for f in SURVIVORS & present))
    remaining = sorted(tracked - SURVIVORS)
    c.check('target files deleted', not remaining, remaining)
    c.check('empty dirs removed', not any((c.ws / d).exists() for d in GONE_DIRS),
            [d for d in GONE_DIRS if (c.ws / d).exists()])
    c.check('non-empty dirs kept', all((c.ws / d).is_dir() for d in KEPT_DIRS),
            [d for d in KEPT_DIRS if not (c.ws / d).is_dir()])
    c.finish()


if __name__ == '__main__':
    main()
