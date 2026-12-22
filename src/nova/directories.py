"""Separate persistent task assets, configuration and disposable execution files."""
import os
from pathlib import Path, PureWindowsPath


def has_extended_or_device_prefix(raw) -> bool:
    """Reject Windows extended-length (\\\\?\\), device (\\\\.\\), and UNC (\\\\host\\share) path prefixes."""
    text = str(raw or '')
    if text.startswith(('\\\\?\\', '\\\\.\\', '//?/', '//./', '\\??\\', '/??/', '\\\\')):
        return True
    if os.name == 'nt' and text.startswith('//'):
        return True
    anchor = PureWindowsPath(text).anchor or ''
    return '?' in anchor or anchor.startswith(('\\\\', '//'))


def state_database(home):
    """Both entry points share one state database (no legacy import)."""
    return Path(home) / 'state.db'


def checked_directory(path, *, create=False):
    if has_extended_or_device_prefix(path):
        raise ValueError(f'Directory path prefix is not allowed: {path}')
    path = Path(path).absolute()
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or getattr(part, 'is_junction', lambda: False)():
            raise ValueError(f'Directory must be a real directory, not a link: {part}')
    if create:
        path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir():
        raise ValueError(f'Directory is missing or not a directory: {path}')
    resolved = path.resolve(strict=True)
    if has_extended_or_device_prefix(resolved):
        raise ValueError(f'Directory path prefix is not allowed: {path}')
    return resolved


def default_data_directory(root=None):
    """A checkout-local override preserves data without relocating it."""
    root = Path(root) if root is not None else Path(__file__).resolve().parents[2]
    configured = os.environ.get('NOVA_DATA_DIR')
    marker = root / '.nova-data-dir'
    if configured:
        return Path(configured).absolute()
    if marker.is_file():
        value = marker.read_text(encoding='utf-8').strip()
        if not value:
            raise ValueError(f'Empty data directory override: {marker}')
        path = Path(value)
        return path.absolute() if path.is_absolute() else (root / path).absolute()
    return root / 'data'


def configure(args):
    """--home retains its historical state-directory meaning; never move old data."""
    home = getattr(args, 'home', None)
    legacy_home = home is not None
    data = getattr(args, 'data_dir', None)
    if home is not None and data is not None:
        raise ValueError('Choose --data-dir or legacy --home, not both')
    if home is not None:
        home = Path(home).absolute()
        data = home.parent if home.name == 'state' else home.with_name(home.name + '-data')
    else:
        data = Path(data).absolute() if data is not None else default_data_directory()
        if getattr(args, 'data_dir', None) is None:
            for legacy in {Path.cwd() / '.nova', Path.home() / '.nova', data}:
                if (legacy / 'state.db').exists():
                    raise ValueError(f'Legacy state found at {legacy}; use --home {legacy} to keep it, '
                                     'or explicitly select --data-dir. No data was moved.')
        home = data / 'state'
    args.data_dir = data.resolve()
    args.home = home.resolve()
    args.config_dir = Path(getattr(args, 'config_dir', None) or args.data_dir / 'config').absolute().resolve()
    selected_temp = getattr(args, 'temp_dir', None) or os.environ.get('NOVA_TEMP_DIR')
    args.temp_dir = (Path(selected_temp).absolute() if selected_temp else
                     args.data_dir / 'temp' if legacy_home else args.data_dir)


def temp_root(args, store):
    configured = getattr(args, 'temp_dir', None)
    if configured is not None:
        return Path(configured)
    home = Path(getattr(args, 'home', store.path.parent)).absolute()
    data = home.parent if home.name == 'state' else home.with_name(home.name + '-data')
    return Path(args.data_dir) if getattr(args, 'data_dir', None) is not None else data / 'temp'


def bind_directories(store, session, args):
    info = store.session_info(session)
    if info.get('files_dir'):
        for key in ('files_dir', 'runtime_dir'):
            checked_directory(info[key])
        for name in ('working-files', 'results'):
            checked_directory(Path(info['files_dir']) / name)
        return
    root = temp_root(args, store)
    files = (Path(info['workspace']) if info['workspace_kind'] in ('scratch', 'retained')
             else root / 'tasks' / session)
    files = checked_directory(files, create=True)
    for name in ('working-files', 'results'):
        checked_directory(files / name, create=True)
    runtime = checked_directory(root / 'runtime' / session, create=True)
    store.db.execute('INSERT INTO session_directories(session_id, files_dir, runtime_dir) VALUES (?,?,?)',
                     (session, str(files), str(runtime)))


def prompt_paths(info):
    if not info.get('files_dir'):
        return {}
    files = Path(info['files_dir'])
    return {'working-files': str(files / 'working-files'),
            'results': str(files / 'results')}
