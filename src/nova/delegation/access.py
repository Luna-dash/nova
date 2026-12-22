"""Workspace-only write grants for host-managed workers; never prompt authority."""
from pathlib import Path, PurePosixPath, PureWindowsPath
import threading
from types import SimpleNamespace

from nova.tools.workspace import Workspace, ReadError


def freeze_paths(workspace, paths, protected_paths):
    if not isinstance(paths, list) or not paths or len(paths) > 64:
        raise ValueError('file_write mode requires 1..64 write_paths')
    ctx = SimpleNamespace(workspace=Path(workspace), cancelled=threading.Event(),
                          protected_paths=protected_paths)
    ws = Workspace(ctx, protected_paths, threading.Event())
    grants = []
    for raw in paths:
        try:
            # Model grants are workspace-relative and never inherit external access.
            target = ws.target(raw, allow_missing=True, write=True)
            if not target.parent.is_dir() or (target.exists() and not target.is_file() and not target.is_dir()):
                raise ReadError('invalid_write_path')
            grants.append({'path': target.relative_to(ws.root).as_posix(),
                           'directory': target.is_dir()})
        except (ReadError, OSError, ValueError) as exc:
            raise ValueError('Invalid worker write path: ' + str(raw)) from exc
    return grants


def scope_check(grants, protected_paths):
    def check(args, ctx):
        ws = Workspace(ctx, protected_paths(), threading.Event())
        target = ws.target(args['path'], allow_missing=True, write=True)
        for grant in grants:
            root = ws.target(grant['path'], allow_missing=True, write=True)
            if target == root or (grant['directory'] and root.is_dir() and target.is_relative_to(root)):
                return
        raise ReadError('outside_worker_write_paths')

    return check


def valid_policy(policy, tools):
    """Validate frozen policy at both controller construction and Store admission."""
    reads = {'list_files', 'file_read', 'search_text', 'output_read', 'code_navigate',
             'web_search', 'web_fetch', 'web_map'}
    writes = {'file_write', 'file_patch'}
    if (not isinstance(tools, list) or not tools
            or any(not isinstance(t, str) for t in tools)
            or tools != sorted(set(tools))):
        return False
    base = {'version': 1, 'tools': tools, 'write': False,
            'delegate': False, 'ask_user': False, 'external_paths': False}
    if policy == base:
        return set(tools) <= reads
    if policy.get('version') == 5:
        base.update(version=5, write=True, mode='execute', host_execute=True, external_paths=True)
        return (policy == base and 'code_run' in tools
                and set(tools) <= reads | writes | {'code_run'} and writes <= set(tools))
    if policy.get('mode') == 'writable':
        base.update(version=4, write=True, mode='writable', external_paths=True)
        return policy == base and set(tools) <= reads | writes and bool(set(tools) & writes)
    if policy.get('version') == 3:
        base.update(version=3, mode='host_execute', host_execute=True, external_paths=True)
        return policy == base and 'code_run' in tools and set(tools) <= reads | {'code_run'}
    grants = policy.get('write_paths')
    if (not set(tools) <= reads | writes or not set(tools) & writes
            or not isinstance(grants, list) or not grants or len(grants) > 64):
        return False
    for grant in grants:
        if (not isinstance(grant, dict) or set(grant) != {'path', 'directory'}
                or not isinstance(grant['path'], str) or type(grant['directory']) is not bool):
            return False
        path = grant['path']
        if (not path or PurePosixPath(path).is_absolute() or PureWindowsPath(path).drive
                or '\\' in path or '..' in PurePosixPath(path).parts
                or PurePosixPath(path).as_posix() != path):
            return False
    base.update(version=2, write=True, mode='file_write', write_paths=grants)
    return policy == base
