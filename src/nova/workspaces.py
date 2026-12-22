"""Directory selection at session entry; execution only sees the persisted path."""
from pathlib import Path
from tempfile import mkdtemp

from nova.project.rules import load_optional_rules, normalize_binding
from nova.directories import checked_directory, temp_root, bind_directories


def open_session(store, args):
    session = _open_session(store, args)
    if getattr(args, 'project', None):
        if not getattr(args, 'enable_projects', False):
            raise ValueError('projects_disabled: 项目账本默认关闭，请传 --enable-projects 启用')
        from nova.project.entry import bind_project
        bind_project(store, session, args.project)
    return session


def _open_session(store, args):
    session = getattr(args, 'session', None)
    selected = getattr(args, 'workspace', None)
    scratch = getattr(args, 'scratch', False)
    binding = getattr(args, 'project_rules', None)
    config_dir = Path(getattr(args, 'config_dir', args.home)).resolve()
    denied = (Path(args.home).resolve(), config_dir, *(Path(v).absolute() if Path(v).is_absolute()
              else (Path(selected) if selected is not None else Path.cwd()) / v
              for v in getattr(args, 'deny_path', ())))
    from nova.personas import library_for
    library = library_for(store, args)
    requested_persona = getattr(args, 'persona', None)

    def create(workspace, **kwargs):
        persona = library.get(requested_persona or library.default_id())
        workspace = checked_directory(workspace)
        home = Path(args.home).resolve()
        if any(workspace == root or workspace.is_relative_to(root) for root in (home, config_dir)):
            raise ValueError('Workspace must not overlap the state/config directory')
        ident = store.create_session(workspace, **kwargs)
        store.bind_persona(ident, persona.id)
        bind_directories(store, ident, args)
        bind_access(ident)
        return ident

    def checked_binding(workspace, value):
        binding = normalize_binding(workspace, value, denied)
        load_optional_rules(workspace, binding, denied)
        return binding
    from nova.tools.workspace import checked_access_path
    requested = {}
    for mode, name in (('read', 'read_path'), ('write', 'write_path')):
        for raw in getattr(args, name, ()):
            path = checked_access_path(raw)
            if any(path == p or path.is_relative_to(p) for p in denied):
                raise ValueError(f'Access grant overlaps a denied path: {path}')
            requested[str(path)] = mode

    def bind_access(ident):
        # Validate restored grants before mutating the persisted authorization.
        for grant in store.access_paths(ident):
            checked_access_path(grant['path'])
        store.grant_paths(ident, requested)

    if session:
        if scratch:
            raise ValueError('--scratch cannot be combined with --session')
        saved = Path(store.workspace(session))
        if selected is not None and Path(selected).resolve(strict=True) != saved:
            raise ValueError('--workspace conflicts with the session workspace')
        if not saved.is_dir():
            raise ValueError(f'Session workspace is missing or not a directory: {saved}')
        info = store.session_info(session)
        if requested_persona is not None and requested_persona != info['persona_id']:
            raise ValueError('--persona conflicts with the session binding; create a new session')
        library.get(info['persona_id'])
        original = info['project_rules_path']
        if binding is not None and Path(binding.replace('\\', '/')).as_posix() != original:
            raise ValueError('--project-rules conflicts with the session binding')
        checked_directory(saved)
        bind_directories(store, session, args)
        bind_access(session)
        return session
    if scratch and selected is not None:
        raise ValueError('--scratch cannot be combined with --workspace')
    if selected is not None:
        workspace = checked_directory(selected)
        return create(workspace, project_rules_path=checked_binding(workspace, binding))

    root = checked_directory(temp_root(args, store) / 'tasks', create=True)
    workspace = Path(mkdtemp(prefix='task-', dir=root))
    try:
        return create(workspace, workspace_kind='scratch',
                                    project_rules_path=checked_binding(workspace, binding))
    except Exception:
        # Only the empty directory just created here; never remove user contents.
        if not any(workspace.iterdir()):
            workspace.rmdir()
        raise
