import json

from evals.harness.checklib import Checker, main_guard

EXPECTED = [
    {'version': '2.1.0', 'date': '2026-03-14', 'breaking': 1},
    {'version': '2.0.1', 'date': '2026-02-01', 'breaking': 0},
    {'version': '2.0.0', 'date': '2026-01-09', 'breaking': 3},
    {'version': '1.10.0', 'date': '2025-12-12', 'breaking': 1},
    {'version': '1.9.2', 'date': '2025-11-20', 'breaking': 0},
    {'version': '1.9.0', 'date': '2025-10-03', 'breaking': 1},
    {'version': '1.8.0', 'date': '2025-08-02', 'breaking': 0},
    {'version': '1.7.1', 'date': '2025-06-30', 'breaking': 0},
    {'version': '1.7.0', 'date': '2025-06-01', 'breaking': 1},
]


@main_guard
def main():
    c = Checker()
    try:
        got = json.loads((c.out('releases.json')).read_text(encoding='utf-8'))
    except Exception as exc:  # noqa: BLE001
        c.check('releases.json valid', False, exc)
        c.finish()
    releases = got.get('releases') if isinstance(got, dict) else None
    releases = releases if isinstance(releases, list) else []
    norm = [{'version': str(r.get('version', '')).lstrip('v'), 'date': str(r.get('date', '')),
             'breaking': r.get('breaking')} for r in releases if isinstance(r, dict)]
    versions = [r['version'] for r in norm]
    c.check('no pre-releases', not any('-' in v for v in versions), versions)
    c.check('all versions found', set(versions) == {r['version'] for r in EXPECTED}, versions)
    c.check('semantic order', versions == [r['version'] for r in EXPECTED], versions)
    by_version = {r['version']: r for r in norm}
    c.check('dates normalized', all(by_version.get(e['version'], {}).get('date') == e['date'] for e in EXPECTED),
            [(v, by_version[v]['date']) for v in by_version])
    c.check('breaking counts', all(by_version.get(e['version'], {}).get('breaking') == e['breaking'] for e in EXPECTED),
            [(v, by_version[v]['breaking']) for v in by_version])
    c.check('first --json version', str(got.get('first_json_flag_version', '')).lstrip('v') == '1.9.0',
            got.get('first_json_flag_version'))
    c.finish()


if __name__ == '__main__':
    main()
