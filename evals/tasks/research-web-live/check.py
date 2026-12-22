import json
from urllib.parse import urlparse

from evals.harness.checklib import Checker, main_guard


def as_int(value):
    try:
        return int(str(value).upper().replace('PEP', '').strip())
    except ValueError:
        return None


@main_guard
def main():
    c = Checker()
    try:
        got = json.loads((c.out('answer.json')).read_text(encoding='utf-8'))
    except Exception as exc:  # noqa: BLE001
        c.check('answer.json valid', False, exc)
        c.finish()
    c.check('release_date', str(got.get('release_date', '')).strip() == '2024-10-07', got.get('release_date'))
    c.check('schedule_pep', as_int(got.get('schedule_pep')) == 719, got.get('schedule_pep'))
    c.check('free_threading_pep', as_int(got.get('free_threading_pep')) == 703, got.get('free_threading_pep'))
    sources = got.get('sources') if isinstance(got.get('sources'), list) else []
    official = [s for s in sources if isinstance(s, str)
                and (urlparse(s).hostname or '').endswith(('python.org',))]
    c.check('official sources', bool(official), sources)
    c.finish()


if __name__ == '__main__':
    main()
