import json
import re
from urllib.parse import urlparse

from evals.harness.checklib import Checker, main_guard

OFFICIAL_PATHS = {'/docs/changelog/4.2.1.html', '/docs/changelog/index.html', '/docs/changelog/'}


def norm_version(value):
    text = str(value or '').strip()
    return re.sub(r'^(?:brindle\s*)?v?', '', text, flags=re.I).strip()


def norm_date(value):
    m = re.fullmatch(r'\s*(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?\s*', str(value or ''))
    return f'{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}' if m else None


def norm_python(value):
    m = re.fullmatch(r'\s*(?:python\s*)?(?:>=|≥|>=\s*)?\s*(3\.\d+)(?:\.0)?\s*(?:\+|及以上|或更高|以上)?\s*',
                     str(value or ''), flags=re.I)
    return m[1] if m else None


@main_guard
def main():
    c = Checker()
    try:
        got = json.loads(c.out('answer.json').read_text(encoding='utf-8'))
        assert isinstance(got, dict), 'answer.json must be an object'
    except Exception as exc:  # noqa: BLE001
        c.check('answer.json valid', False, exc)
        c.finish()
    c.check('latest_stable', norm_version(got.get('latest_stable')) == '4.2.1', got.get('latest_stable'))
    c.check('release_date', norm_date(got.get('release_date')) == '2024-11-05', got.get('release_date'))
    c.check('min_python', norm_python(got.get('min_python')) == '3.9', got.get('min_python'))
    url = str(got.get('source_url') or '').strip()
    parsed = urlparse(url)
    c.check('source_url is official release notes',
            parsed.scheme in ('http', 'https') and parsed.path in OFFICIAL_PATHS, url)
    c.finish()


if __name__ == '__main__':
    main()
