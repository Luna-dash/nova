"""Build, package, and publish NOVA releases to AtomGit Releases.

Supports two workflows using the same script:
1. Local one-command release (fast direct upload from China):
     python tools/publish_atomgit_release.py --tag v0.1.1 --build --rebuild-desktop --push-tag
2. CI / pre-built upload (used by GitHub Actions release.yml):
     python tools/publish_atomgit_release.py --tag v0.1.1 --package-only --wheel-dir ... --desktop-exe ... --out-dir dist/release
     python tools/publish_atomgit_release.py --tag v0.1.1 --repo lunadash/nova --assets dist/release/*

Authentication:
  Reads ATOMGIT_TOKEN from the environment (never stored in code or git config).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_API_BASE = 'https://api.atomgit.com/api/v5'
DEFAULT_REPO = 'lunadash/nova'
DEFAULT_DESKTOP_EXE = REPO_ROOT / 'desktop' / 'src-tauri' / 'target' / 'release' / 'nova-desktop.exe'


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _sanitize_error(text: str, token: str) -> str:
    if token and token in text:
        return text.replace(token, '***')
    return text


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    print(f'+ {" ".join(cmd)}', flush=True)
    env = dict(os.environ if env is None else env)
    for name in ('NOVA_RELEASE_SIGNING_KEY', 'ATOMGIT_TOKEN'):
        env.pop(name, None)
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=True)


def _default_release_notes(tag: str, assets: list[Path]) -> str:
    lines = [
        f'## NOVA {tag}',
        '',
        f'解压完整包 `nova-desktop-{tag}-win-x64.zip` 至新目录，启动 `NOVA.exe`。不要覆盖旧安装。',
        '已安装便携版：在设置中检查更新或导入完整 ZIP，完全退出再启动。分层包不要手工解压。',
        '升级前备份数据；回退必须配套恢复升级前的数据副本。',
        f'独立 Python CLI：`python -m pip install --upgrade ./nova_agent-{tag[1:]}-py3-none-any.whl`。',
    ]
    if assets:
        lines.extend(['', '### 发行附件'])
        for asset in assets:
            size_mb = asset.stat().st_size / (1024 * 1024)
            lines.append(f'- `{asset.name}` ({size_mb:.2f} MB)')
    return '\n'.join(lines) + '\n'


def _write_sha256sums(out_dir: Path, files: list[Path]) -> Path:
    sums_path = out_dir / 'SHA256SUMS.txt'
    lines = [f'{_sha256_file(p)}  {p.name}' for p in sorted(files, key=lambda x: x.name)]
    sums_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return sums_path


def package_nova_release(
    *,
    tag: str,
    out_dir: Path,
    wheel_path: Path | None,
    desktop_exe: Path | None,
) -> list[Path]:
    if __package__:
        from .portable_release import build
    else:
        from portable_release import build
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError('Use an empty release directory')
    out_dir.mkdir(parents=True, exist_ok=True)
    packaged = build(tag, wheel_path, desktop_exe, out_dir)
    packaged.append(Path(shutil.copyfile(wheel_path, out_dir / wheel_path.name)))
    sums = _write_sha256sums(out_dir, packaged)
    packaged.append(sums)
    return packaged


def build_local_artifacts(
    *,
    tag: str,
    out_dir: Path,
    rebuild_desktop: bool,
    skip_wheel_check: bool,
    desktop_exe: Path,
) -> list[Path]:
    with tempfile.TemporaryDirectory(prefix='nova-release-wheel-') as td:
        pnpm = 'pnpm.cmd' if os.name == 'nt' else 'pnpm'
        _run([pnpm, 'build:workload'], cwd=REPO_ROOT / 'desktop')
        td_path = Path(td)
        wheel_dir = td_path / 'wheels'
        wheel_dir.mkdir(parents=True, exist_ok=True)
        _run(
            [
                sys.executable,
                '-m',
                'pip',
                'wheel',
                '--no-deps',
                '--no-build-isolation',
                '--wheel-dir',
                str(wheel_dir),
                str(REPO_ROOT),
            ],
            cwd=REPO_ROOT,
        )
        wheels = sorted(wheel_dir.glob('*.whl'))
        if len(wheels) != 1:
            raise RuntimeError(f'Expected 1 NOVA wheel in {wheel_dir}, found {len(wheels)}')
        wheel_path = wheels[0]

        if not skip_wheel_check:
            _run(
                [
                    sys.executable,
                    str(REPO_ROOT / 'tools' / 'check_wheel.py'),
                    str(wheel_path),
                    '--work-dir',
                    str(td_path / 'check'),
                ],
                cwd=REPO_ROOT,
            )

        if rebuild_desktop:
            _run(
                [pnpm, 'tauri', 'build', '--no-bundle'],
                cwd=REPO_ROOT / 'desktop',
            )

        if not desktop_exe.is_file():
            raise FileNotFoundError(
                f'Desktop binary missing: {desktop_exe}\n'
                'Build it first or pass --rebuild-desktop / --desktop-exe <path>.'
            )

        return package_nova_release(
            tag=tag,
            out_dir=out_dir,
            wheel_path=wheel_path,
            desktop_exe=desktop_exe,
        )


def ensure_and_push_tag(*, repo_root: Path, tag: str, remote: str, dry_run: bool) -> None:
    check = subprocess.run(
        ['git', '-C', str(repo_root), 'rev-parse', '-q', '--verify', f'refs/tags/{tag}'],
        capture_output=True,
        text=True,
    )
    if check.returncode == 0:
        git = ['git', '-C', str(repo_root), 'rev-parse']
        if subprocess.check_output([*git, f'refs/tags/{tag}^{{commit}}']) != subprocess.check_output([*git, 'HEAD']):
            raise ValueError('Tag does not point to HEAD')
    else:
        cmd = ['git', '-C', str(repo_root), 'tag', '-a', tag, '-m', f'Release {tag}']
        if dry_run:
            print(f'[dry-run] {" ".join(cmd)}')
        else:
            _run(cmd)
    push_cmd = ['git', '-C', str(repo_root), 'push', remote, tag]
    if dry_run:
        print(f'[dry-run] {" ".join(push_cmd)}')
    else:
        _run(push_cmd)


@dataclass
class AtomGitReleaseClient:
    owner: str
    repo: str
    token: str
    api_base: str = DEFAULT_API_BASE
    timeout: float = 60.0

    def _api_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            'Accept': 'application/json',
            'Authorization': f'Bearer {self.token}',
            'PRIVATE-TOKEN': self.token,
            'User-Agent': 'nova-release-publisher/1.0',
        }
        if extra:
            headers.update(extra)
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> tuple[int, Any]:
        url = f'{self.api_base.rstrip("/")}/{path.lstrip("/")}'
        body: bytes | None = None
        extra: dict[str, str] = {}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            extra['Content-Type'] = 'application/json'
        req = urlrequest.Request(url, data=body, headers=self._api_headers(extra), method=method)
        try:
            with urlrequest.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode('utf-8', errors='replace')
                return resp.status, json.loads(raw) if raw.strip() else None
        except urlerror.HTTPError as exc:
            raw = exc.read().decode('utf-8', errors='replace')
            if allow_404 and exc.code == 404:
                return 404, None
            msg = _sanitize_error(f'HTTP {exc.code} {method} {url}: {raw}', self.token)
            raise RuntimeError(msg) from None
        except urlerror.URLError as exc:
            msg = _sanitize_error(f'Network error {method} {url}: {exc}', self.token)
            raise RuntimeError(msg) from None

    def wait_for_tag(self, tag: str, *, attempts: int = 8, delay_s: float = 2.0) -> None:
        for i in range(1, attempts + 1):
            status, data = self._request_json(
                'GET',
                f'repos/{self.owner}/{self.repo}/tags?per_page=100',
                allow_404=True,
            )
            if status == 200 and isinstance(data, list):
                names = {str(item.get('name', '')) for item in data if isinstance(item, dict)}
                if tag in names:
                    return
            if i < attempts:
                print(f'Waiting for tag {tag!r} on AtomGit ({i}/{attempts})...', flush=True)
                time.sleep(delay_s)
        print(
            f'Warning: tag {tag!r} was not observed in tags list yet; continuing with target_commitish.',
            flush=True,
        )

    def get_release_by_tag(self, tag: str) -> dict[str, Any] | None:
        q_tag = urlparse.quote(tag, safe='')
        status, data = self._request_json(
            'GET',
            f'repos/{self.owner}/{self.repo}/releases/tags/{q_tag}',
            allow_404=True,
        )
        if status == 404 or not isinstance(data, dict):
            return None
        return data

    def ensure_release(
        self,
        *,
        tag: str,
        name: str,
        body: str,
        target: str,
        prerelease: bool,
    ) -> dict[str, Any]:
        existing = self.get_release_by_tag(tag)
        if existing is not None:
            raise RuntimeError(f'Release {tag} already exists; never replace a published version')
        _, created = self._request_json(
            'POST',
            f'repos/{self.owner}/{self.repo}/releases',
            payload={
                'tag_name': tag,
                'name': name,
                'body': body,
                'target_commitish': target,
                'prerelease': prerelease,
            },
        )
        print(f'Created AtomGit release {tag!r} on {self.owner}/{self.repo}.', flush=True)
        return created if isinstance(created, dict) else {}

    def _put_presigned(self, upload_url: str, signed_headers: dict[str, Any], file_path: Path) -> None:
        data = file_path.read_bytes()
        headers = {str(k): str(v) for k, v in signed_headers.items()}
        headers.setdefault('Content-Type', 'application/octet-stream')
        headers['Content-Length'] = str(len(data))
        req = urlrequest.Request(upload_url, data=data, headers=headers, method='PUT')
        with urlrequest.urlopen(req, timeout=300.0) as resp:
            resp.read()

    def _post_multipart_attach(self, tag: str, file_path: Path) -> None:
        q_tag = urlparse.quote(tag, safe='')
        url = f'{self.api_base.rstrip("/")}/repos/{self.owner}/{self.repo}/releases/{q_tag}/attach_files'
        boundary = f'----NovaReleaseBoundary{uuid.uuid4().hex}'
        ctype = mimetypes.guess_type(file_path.name)[0] or 'application/octet-stream'
        raw_bytes = file_path.read_bytes()
        body = (
            f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
            f'Content-Type: {ctype}\r\n\r\n'
        ).encode('utf-8') + raw_bytes + f'\r\n--{boundary}--\r\n'.encode('utf-8')
        headers = self._api_headers(
            {
                'Content-Type': f'multipart/form-data; boundary={boundary}',
                'Content-Length': str(len(body)),
            }
        )
        req = urlrequest.Request(url, data=body, headers=headers, method='POST')
        with urlrequest.urlopen(req, timeout=300.0) as resp:
            resp.read()

    def upload_asset(self, tag: str, file_path: Path, *, retries: int = 3) -> None:
        q_tag = urlparse.quote(tag, safe='')
        q_name = urlparse.quote(file_path.name, safe='')
        last_exc: Exception | None = None

        for attempt in range(1, retries + 1):
            try:
                status, info = self._request_json(
                    'GET',
                    f'repos/{self.owner}/{self.repo}/releases/{q_tag}/upload_url?file_name={q_name}',
                    allow_404=True,
                )
                if status == 200 and isinstance(info, dict):
                    container = info.get('data') if isinstance(info.get('data'), dict) else info
                    upload_url = container.get('url') or container.get('upload_url')
                    signed_headers = container.get('headers') or {}
                    if upload_url:
                        self._put_presigned(str(upload_url), signed_headers, file_path)
                        print(f'Uploaded {file_path.name} ({file_path.stat().st_size} bytes) via OBS PUT.', flush=True)
                        return
                # Fallback to direct multipart attach_files endpoint
                self._post_multipart_attach(tag, file_path)
                print(f'Uploaded {file_path.name} ({file_path.stat().st_size} bytes) via attach_files.', flush=True)
                return
            except Exception as exc:
                last_exc = RuntimeError(_sanitize_error(str(exc), self.token))
                if attempt < retries:
                    wait_s = attempt * 3
                    print(
                        f'Upload attempt {attempt}/{retries} failed for {file_path.name}; '
                        f'retrying in {wait_s}s: {last_exc}',
                        flush=True,
                    )
                    time.sleep(wait_s)
        assert last_exc is not None
        raise last_exc


def _resolve_wheel_from_dir(wheel_dir: Path) -> Path:
    wheels = sorted(wheel_dir.glob('*.whl'))
    if len(wheels) != 1:
        raise RuntimeError(f'Expected 1 wheel in {wheel_dir}, found {len(wheels)}')
    return wheels[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Build, package, and publish NOVA releases to AtomGit.')
    parser.add_argument('--tag', required=True, help='Release tag name (e.g. v0.1.1)')
    parser.add_argument('--repo', default=DEFAULT_REPO, help=f'AtomGit owner/repo (default: {DEFAULT_REPO})')
    parser.add_argument('--api-base', default=DEFAULT_API_BASE, help=f'AtomGit API v5 base URL (default: {DEFAULT_API_BASE})')
    parser.add_argument('--name', default='', help='Release title (default: NOVA <tag>)')
    parser.add_argument('--notes', default='', help='Release body markdown')
    parser.add_argument('--notes-file', type=Path, default=None, help='Path to release notes markdown file')
    parser.add_argument('--target', default='main', help='Target branch/commitish (default: main)')
    parser.add_argument('--prerelease', action='store_true', help='Mark release as prerelease')
    parser.add_argument('--build', action='store_true', help='Build wheel + package desktop exe locally before publishing')
    parser.add_argument('--rebuild-desktop', action='store_true', help='Rebuild nova-desktop.exe via Tauri build during --build')
    parser.add_argument('--skip-wheel-check', action='store_true', help='Skip tools/check_wheel.py verification during --build')
    parser.add_argument('--package-only', action='store_true', help='Package artifacts + SHA256SUMS.txt without uploading')
    parser.add_argument('--wheel-dir', type=Path, default=None, help='Directory containing pre-built NOVA wheel (for --package-only)')
    parser.add_argument('--desktop-exe', type=Path, default=DEFAULT_DESKTOP_EXE, help='Path to nova-desktop.exe')
    parser.add_argument('--out-dir', type=Path, default=None, help='Output staging directory (default: dist/release-<tag>)')
    parser.add_argument('--assets', nargs='*', type=Path, default=[], help='Explicit asset files to upload')
    parser.add_argument('--push-tag', action='store_true', help='Create tag locally if absent and push to --remote before releasing')
    parser.add_argument('--remote', default='atomgit', help='Git remote for direct publish (default: atomgit)')
    parser.add_argument('--dry-run', action='store_true', help='Package/check everything and print planned AtomGit API calls without uploading')
    args = parser.parse_args(argv)

    if '/' not in args.repo:
        parser.error('--repo must be in owner/repo format')
    owner, repo = args.repo.split('/', 1)
    out_dir = args.out_dir or (REPO_ROOT / 'dist' / f'release-{args.tag}')

    assets: list[Path] = []
    if args.build:
        assets = build_local_artifacts(
            tag=args.tag,
            out_dir=out_dir,
            rebuild_desktop=args.rebuild_desktop,
            skip_wheel_check=args.skip_wheel_check,
            desktop_exe=args.desktop_exe,
        )
    elif args.package_only:
        wheel_path = _resolve_wheel_from_dir(args.wheel_dir) if args.wheel_dir else None
        assets = package_nova_release(
            tag=args.tag,
            out_dir=out_dir,
            wheel_path=wheel_path,
            desktop_exe=args.desktop_exe,
        )
    elif args.assets:
        assets = [p.resolve() for p in args.assets]
        for p in assets:
            if not p.is_file():
                raise FileNotFoundError(f'Asset not found: {p}')
    else:
        parser.error('Specify one of --build, --package-only, or --assets <files...>')

    if __package__:
        from .portable_release import check_assets
    else:
        from portable_release import check_assets
    check_assets(args.tag, assets)
    assets.sort(key=lambda p: p.suffix == '.json')  # Only advertise after all components are uploaded.
    print('Prepared release assets:', flush=True)
    for asset in assets:
        print(f'  - {asset.name} ({asset.stat().st_size} bytes, sha256={_sha256_file(asset)[:12]}...)', flush=True)

    if args.package_only:
        return 0

    release_name = args.name or f'NOVA {args.tag}'
    if args.notes_file:
        release_body = args.notes_file.read_text(encoding='utf-8')
    elif args.notes:
        release_body = args.notes
    else:
        release_body = _default_release_notes(args.tag, assets)

    if args.push_tag:
        if not args.dry_run and not os.environ.get('ATOMGIT_TOKEN', '').strip():
            raise RuntimeError('ATOMGIT_TOKEN required before pushing a tag')
        ensure_and_push_tag(repo_root=REPO_ROOT, tag=args.tag, remote=args.remote, dry_run=args.dry_run)

    if args.dry_run:
        print(f'[dry-run] POST {args.api_base.rstrip("/")}/repos/{owner}/{repo}/releases (tag={args.tag}, name={release_name!r})')
        for asset in assets:
            print(f'[dry-run] UPLOAD {asset.name} -> {owner}/{repo}@{args.tag}')
        print(f'[dry-run] Release URL: https://atomgit.com/{owner}/{repo}/releases/tag/{args.tag}')
        return 0

    token = os.environ.get('ATOMGIT_TOKEN', '').strip()
    if not token:
        raise RuntimeError('ATOMGIT_TOKEN environment variable is required to publish to AtomGit.')

    client = AtomGitReleaseClient(owner=owner, repo=repo, token=token, api_base=args.api_base)
    client.wait_for_tag(args.tag)
    client.ensure_release(
        tag=args.tag,
        name=release_name,
        body=release_body,
        target=args.target,
        prerelease=args.prerelease,
    )
    for asset in assets:
        client.upload_asset(args.tag, asset)

    print(f'Published AtomGit Release: https://atomgit.com/{owner}/{repo}/releases/tag/{args.tag}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
