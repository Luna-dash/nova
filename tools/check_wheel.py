"""Check an installed wheel, not an editable checkout (no models or credentials).

Usage: python tools/check_wheel.py path/to/nova_agent.whl --work-dir NEW_DIRECTORY
The work directory retains its venv and evidence for inspection; caller owns cleanup.
"""
import argparse
from importlib import import_module
from importlib.resources import files
import json
import os
from pathlib import Path
import subprocess
import sys
import venv


def probe(work):
    import nova
    from nova.memory import Memory
    from nova.personas import BUILTIN_PERSONAS, PersonaLibrary
    from nova.store.sqlite import Store

    origin = Path(nova.__file__).resolve()
    if not origin.is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError(f'Imported NOVA outside the isolated environment: {origin}')
    for module in ('nova.app', 'nova.desktop', 'nova.core.task_memory', 'nova.tools.registry'):
        import_module(module)
    resources = files('nova')
    for name in (*BUILTIN_PERSONAS.values(), 'README.md', 'deva-LICENSE.txt'):
        if not resources.joinpath('persona_data', name).read_bytes():
            raise RuntimeError(f'Empty persona resource: {name}')
    for bundle_name in ('nova-workload.js', 'nova-agy-workload.js'):
        if not resources.joinpath('novalink_web', bundle_name).read_bytes():
            raise RuntimeError(f'Empty NovaLink web bundle resource: {bundle_name}')
    web = files('nova.tools._web')
    for name in ('background.js', 'content.js', 'disable_dialogs.js',
                 'manifest.json', 'popup.html', 'popup.js'):
        if not web.joinpath('extension', name).read_bytes():
            raise RuntimeError(f'Empty browser resource: {name}')
    manifest = json.loads(web.joinpath('extension', 'manifest.json').read_text(encoding='utf-8'))
    icons = set(manifest['icons'].values()) | set(manifest['action']['default_icon'].values())
    for size in (16, 32, 48, 128):
        icons.add(f'icons/icon-offline-{size}.png')
    for icon in icons:
        if not web.joinpath('extension', icon).read_bytes():
            raise RuntimeError(f'Empty browser icon: {icon}')
    if not web.joinpath('LICENSE-GA.txt').read_bytes():
        raise RuntimeError('Missing browser license')

    # Exercise real consumers of the package data, with all writes under work.
    memory = Memory(work / 'memory', index_path=work / 'memory_index.db')
    created = memory.apply_write({
        'action': 'create', 'id': 'smoke-test', 'kind': 'fact', 'scope': 'global',
        'title': 'Wheel smoke fact', 'summary': 'Verify atomic memory write/search',
        'tags': ['smoke'], 'basis': 'verified', 'body': 'Installed wheel memory test body.',
    })
    if not memory.search('smoke')['entries'] or not memory.get([created['id']])['entries'][0]['found']:
        raise RuntimeError('Memory search/get round-trip failed')
    personas = PersonaLibrary(work)
    for ident in BUILTIN_PERSONAS:
        if personas.get(ident).id != ident:
            raise RuntimeError(f'Persona initialization mismatch: {ident}')
    database = work / 'state.db'
    store = Store(database)  # Requires schema.sql and working migrations.
    try:
        session = store.create_session(str(work))
        store.enqueue(session, 'Installed-wheel smoke test')
        run = store.claim(session)
        store.finish(run, 'completed')
    finally:
        store.close()
    reopened = Store(database)
    try:
        if reopened.run(run)['status'] != 'completed':
            raise RuntimeError('Installed Store did not persist its state')
    finally:
        reopened.close()
    print(json.dumps({'status': 'passed', 'package_origin': str(origin),
                      'python': sys.version, 'database_reopened': True}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wheel', type=Path)
    parser.add_argument('--work-dir', type=Path, required=True)
    args = parser.parse_args()
    wheel = args.wheel.resolve(strict=True)
    if wheel.suffix != '.whl':
        parser.error('wheel must be a .whl file')
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)  # Never reuse a possibly contaminated venv.
    env = {k: v for k, v in os.environ.items() if k.upper() not in ('PYTHONPATH', 'PYTHONHOME')}
    env['PYTHONUTF8'] = '1'
    isolated = work / 'venv'
    venv.EnvBuilder(with_pip=True).create(isolated)
    bin_dir = isolated / ('Scripts' if os.name == 'nt' else 'bin')
    python = bin_dir / ('python.exe' if os.name == 'nt' else 'python')

    def run(command):
        print('Running:', [str(part) for part in command], flush=True)
        subprocess.run(command, cwd=work, env=env, stdin=subprocess.DEVNULL,
                       check=True, timeout=300)

    # Base install deliberately excludes optional integrations and dev dependencies.
    run([python, '-I', '-m', 'pip', 'install', str(wheel)])
    run([bin_dir / ('nova.exe' if os.name == 'nt' else 'nova'), '--help'])
    run([python, '-I', '-m', 'nova', '--help'])
    run([python, '-I', Path(__file__).resolve(), '--probe', work])


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--probe':
        probe(Path(sys.argv[2]).resolve())
    else:
        main()
