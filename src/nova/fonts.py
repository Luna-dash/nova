"""Curated downloadable optimized fonts for NOVA Desktop."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import base64
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import urllib.error
import urllib.request

from nova.directories import checked_directory

USER_AGENT = 'NOVA-Desktop/0.1 (FontFetcher)'
MAX_FONT_FILE_BYTES = 8 * 1024 * 1024
MAX_FONT_PACKAGE_BYTES = 24 * 1024 * 1024
FONT_ID_RE = re.compile(r'^[a-z0-9-]+$')
SAFE_WOFF2_RE = re.compile(r'^[A-Za-z0-9._-]+\.woff2$')
FACE_RE = re.compile(r'@font-face\s*\{([^}]*)\}', re.DOTALL)
SRC_WOFF2_RE = re.compile(
    r"url\((['\"]?)([^)'\"]+?\.woff2)\1\)\s*format\((['\"]?)([^)'\"]+)\3\)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FontSpec:
    id: str
    name: str
    category: str  # 'sans' | 'cjk' | 'serif' | 'mono'
    family: str
    bundled: bool
    size_hint: str
    description: str
    package: str = ''
    css_files: tuple[str, ...] = ()
    weight_range: str = ''
    mirrors: tuple[str, ...] = (
        'https://cdn.jsdelivr.net/npm',
        'https://unpkg.com',
    )


FONT_CATALOG: tuple[FontSpec, ...] = (
    # ---- Interface & Conversation Sans (all Variable Fonts) ----
    FontSpec(
        id='plus-jakarta-sans',
        name='Plus Jakarta Sans Variable',
        category='sans',
        family='Plus Jakarta Sans Variable',
        bundled=True,
        size_hint='内置',
        description='圆润清晰的默认无衬线字体',
    ),
    FontSpec(
        id='instrument-sans',
        name='Instrument Sans Variable',
        category='sans',
        family='Instrument Sans Variable',
        bundled=True,
        size_hint='内置',
        description='紧凑利落的无衬线字体',
    ),
    FontSpec(
        id='geist',
        name='Geist Variable',
        category='sans',
        family='Geist Variable',
        bundled=False,
        size_hint='~70 KB',
        description='现代极简无衬线字体',
        package='@fontsource-variable/geist@5.3.0',
        css_files=('wght.css',),
    ),
    FontSpec(
        id='dm-sans',
        name='DM Sans Variable',
        category='sans',
        family='DM Sans Variable',
        bundled=False,
        size_hint='~42 KB',
        description='小字号依然清晰的柔和无衬线',
        package='@fontsource-variable/dm-sans@5.3.0',
        css_files=('standard.css',),
    ),
    FontSpec(
        id='inter',
        name='Inter Variable',
        category='sans',
        family='Inter Variable',
        bundled=False,
        size_hint='~105 KB',
        description='高辨识度经典界面字体',
        package='@fontsource-variable/inter@5.3.0',
        css_files=('standard.css',),
    ),
    # ---- CJK Optimized Reading (Variable Fonts + Handcrafted Kai) ----
    FontSpec(
        id='system-cjk',
        name='系统默认黑体',
        category='cjk',
        family='',
        bundled=True,
        size_hint='内置',
        description='调用系统自带中文字体，免下载',
    ),
    FontSpec(
        id='noto-sans-sc',
        name='思源黑体 Variable',
        category='cjk',
        family='Noto Sans SC Variable',
        bundled=False,
        size_hint='~4.3 MB',
        description='笔画匀称的可变黑体，粗细可调',
        package='@fontsource-variable/noto-sans-sc@5.3.1',
        css_files=('wght.css',),
    ),
    FontSpec(
        id='noto-serif-sc',
        name='思源宋体 Variable',
        category='cjk',
        family='Noto Serif SC Variable',
        bundled=False,
        size_hint='~5.8 MB',
        description='书卷风可变宋体，建议粗细 470+',
        package='@fontsource-variable/noto-serif-sc@5.3.1',
        css_files=('wght.css',),
    ),
    FontSpec(
        id='misans-vf',
        name='小米 MiSans Variable',
        category='cjk',
        family='MiSans',
        bundled=False,
        size_hint='~5.2 MB',
        description='现代几何黑体，小字清晰锐利',
        package='misans-vf@1.0.0',
        css_files=('lib/MiSans.min.css',),
        weight_range='100 900',
    ),
    FontSpec(
        id='chiron-goround-tc',
        name='昭源圆体 Variable',
        category='cjk',
        family='Chiron GoRound TC Variable',
        bundled=False,
        size_hint='~16.5 MB',
        description='温润柔和的中文圆体',
        package='@fontsource-variable/chiron-goround-tc@5.3.1',
        css_files=('wght.css',),
    ),
    FontSpec(
        id='lxgw-wenkai-screen',
        name='霞鹜文楷屏幕版',
        category='cjk',
        family='LXGW WenKai Screen R',
        bundled=False,
        size_hint='~4.3 MB',
        description='手书楷体风格，适合长文阅读',
        package='lxgw-wenkai-screen-webfont@1.7.0',
        css_files=('lxgwwenkaigbscreenr.css',),
    ),
    # ---- Editorial / Display Serif (all Variable Fonts) ----
    FontSpec(
        id='newsreader',
        name='Newsreader Variable',
        category='serif',
        family='Newsreader Variable',
        bundled=True,
        size_hint='内置',
        description='默认刊物风格衬线字体',
    ),
    FontSpec(
        id='literata',
        name='Literata Variable',
        category='serif',
        family='Literata Variable',
        bundled=False,
        size_hint='~125 KB',
        description='适合长文阅读的书籍衬线体',
        package='@fontsource-variable/literata@5.3.0',
        css_files=('opsz.css',),
    ),
    FontSpec(
        id='lora',
        name='Lora Variable',
        category='serif',
        family='Lora Variable',
        bundled=False,
        size_hint='~62 KB',
        description='柔和优雅的书写衬线字体',
        package='@fontsource-variable/lora@5.3.0',
        css_files=('wght.css',),
    ),
    # ---- Code Monospace (Variable Fonts + Classic) ----
    FontSpec(
        id='jetbrains-mono',
        name='JetBrains Mono',
        category='mono',
        family='JetBrains Mono',
        bundled=True,
        size_hint='内置',
        description='默认代码等宽字体',
    ),
    FontSpec(
        id='geist-mono',
        name='Geist Mono Variable',
        category='mono',
        family='Geist Mono Variable',
        bundled=False,
        size_hint='~70 KB',
        description='简洁锐利的代码等宽字体',
        package='@fontsource-variable/geist-mono@5.3.0',
        css_files=('wght.css',),
    ),
    FontSpec(
        id='fira-code',
        name='Fira Code Variable',
        category='mono',
        family='Fira Code Variable',
        bundled=False,
        size_hint='~110 KB',
        description='清晰耐看的开源代码字体',
        package='@fontsource-variable/fira-code@5.3.0',
        css_files=('wght.css',),
    ),
    FontSpec(
        id='ibm-plex-mono',
        name='IBM Plex Mono',
        category='mono',
        family='IBM Plex Mono',
        bundled=False,
        size_hint='~110 KB',
        description='稳重清晰的工程等宽字体',
        package='@fontsource/ibm-plex-mono@5.3.0',
        css_files=('400.css', '600.css'),
    ),
)

CATALOG_BY_ID: dict[str, FontSpec] = {spec.id: spec for spec in FONT_CATALOG}


def fonts_root(args) -> Path:
    data_dir = getattr(args, 'data_dir', None)
    if data_dir is not None:
        base = Path(data_dir)
    else:
        home = Path(getattr(args, 'home', '.')).absolute()
        base = home.parent if home.name == 'state' else home
    return checked_directory(base / 'fonts', create=True)


def _font_dir(root: Path, font_id: str) -> Path:
    if not FONT_ID_RE.match(font_id) or font_id not in CATALOG_BY_ID:
        raise ValueError(f'未知字体标识：{font_id}')
    return root / font_id


def _read_manifest(font_dir: Path) -> dict | None:
    manifest_path = font_dir / 'manifest.json'
    css_path = font_dir / 'font.css'
    if not manifest_path.is_file() or not css_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def list_catalog(root: Path) -> dict:
    root = checked_directory(root, create=True)
    items = []
    cache_bytes = 0
    for spec in FONT_CATALOG:
        manifest = None if spec.bundled else _read_manifest(root / spec.id)
        package_matches = bool(manifest and manifest.get('package') == spec.package)
        cached = bool(package_matches and (root / spec.id / 'font.css').is_file())
        bytes_on_disk = int(manifest.get('bytes', 0)) if cached and manifest else 0
        cache_bytes += bytes_on_disk
        items.append({
            'id': spec.id,
            'name': spec.name,
            'category': spec.category,
            'family': spec.family,
            'bundled': spec.bundled,
            'cached': cached,
            'status': 'bundled' if spec.bundled else ('cached' if cached else 'available'),
            'size_hint': spec.size_hint,
            'bytes': bytes_on_disk,
            'description': spec.description,
        })
    return {'fonts': items, 'cache_bytes': cache_bytes}


def _fetch_bytes(urls: list[str], *, timeout: float = 20.0, max_bytes: int = MAX_FONT_FILE_BYTES) -> bytes:
    last_err: Exception | None = None
    for url in urls:
        req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, 'status', 200) >= 400:
                    raise ValueError(f'HTTP {resp.status}')
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError('字体文件超出体积上限')
                    chunks.append(chunk)
                return b''.join(chunks)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            last_err = exc
    raise ValueError(f'下载失败：{last_err}')


def _resolve_remote_rel(css_rel: str, asset_ref: str) -> tuple[str, str]:
    """Return (remote_rel_path_within_package, safe_local_filename) for a WOFF2 URL."""
    ref = asset_ref.strip().lstrip('./')
    css_dir = css_rel.rsplit('/', 1)[0] if '/' in css_rel else ''
    remote_rel = f'{css_dir}/{ref}' if css_dir and not ref.startswith(f'{css_dir}/') else ref
    filename = ref.rsplit('/', 1)[-1]
    if not SAFE_WOFF2_RE.match(filename) or '..' in remote_rel.split('/'):
        raise ValueError(f'非法字体资源路径：{asset_ref}')
    return remote_rel, filename


def _rewrite_css_and_collect_files(
    css_entries: list[tuple[str, str]],
    *,
    weight_range: str = '',
) -> tuple[str, list[tuple[str, str]]]:
    """Keep only WOFF2 @font-face rules and rewrite relative paths to ./<filename>."""
    faces: list[str] = []
    assets: list[tuple[str, str]] = []  # (remote_rel, local_filename)
    seen_files: set[str] = set()

    for css_rel, css in css_entries:
        for match in FACE_RE.finditer(css):
            body = match.group(1)
            woff2_match = SRC_WOFF2_RE.search(body)
            if not woff2_match:
                continue
            raw_ref = woff2_match.group(2)
            fmt = woff2_match.group(4)
            try:
                remote_rel, filename = _resolve_remote_rel(css_rel, raw_ref)
            except ValueError:
                continue
            if filename not in seen_files:
                seen_files.add(filename)
                assets.append((remote_rel, filename))

            raw_decls = [d.strip() for d in body.replace('\r', '').split(';') if d.strip()]
            lines: list[str] = []
            has_weight = False
            has_display = False
            for decl in raw_decls:
                low = decl.lower()
                if low.startswith('src:'):
                    lines.append(f"  src: url('./{filename}') format('{fmt}');")
                elif low.startswith('font-display:'):
                    has_display = True
                    lines.append('  font-display: swap;')
                elif low.startswith('font-weight:'):
                    has_weight = True
                    lines.append(f'  {decl};')
                else:
                    lines.append(f'  {decl};')
            if not has_display:
                lines.append('  font-display: swap;')
            if not has_weight and weight_range:
                lines.append(f'  font-weight: {weight_range};')
            faces.append('@font-face {\n' + '\n'.join(lines) + '\n}')

    if not faces or not assets:
        raise ValueError('未在字体包中找到有效 WOFF2 规则')
    return '\n\n'.join(faces) + '\n', assets


def _is_valid_font_payload(data: bytes) -> bool:
    return len(data) >= 16 and data[:4] in (b'wOF2', b'wOFF')


def download_font(root: Path, font_id: str) -> dict:
    root = checked_directory(root, create=True)
    spec = CATALOG_BY_ID.get(font_id)
    if spec is None:
        raise ValueError(f'未知字体：{font_id}')
    if spec.bundled:
        return {
            'id': font_id,
            'family': spec.family,
            'bytes': 0,
            'files': 0,
            'catalog': list_catalog(root),
        }

    css_entries: list[tuple[str, str]] = []
    for css_rel in spec.css_files:
        urls = [f'{mirror}/{spec.package}/{css_rel}' for mirror in spec.mirrors]
        raw = _fetch_bytes(urls, timeout=15.0, max_bytes=2 * 1024 * 1024)
        css_entries.append((css_rel, raw.decode('utf-8')))

    normalized_css, assets = _rewrite_css_and_collect_files(
        css_entries,
        weight_range=spec.weight_range,
    )

    def fetch_one(item: tuple[str, str]) -> tuple[str, bytes]:
        remote_rel, filename = item
        urls = [f'{mirror}/{spec.package}/{remote_rel}' for mirror in spec.mirrors]
        payload = _fetch_bytes(urls, timeout=25.0, max_bytes=MAX_FONT_FILE_BYTES)
        if not _is_valid_font_payload(payload):
            raise ValueError(f'无效 WOFF2 文件头：{filename}')
        return filename, payload

    downloaded: list[tuple[str, bytes]] = []
    total_bytes = len(normalized_css.encode('utf-8'))
    with ThreadPoolExecutor(max_workers=8) as pool:
        for filename, payload in pool.map(fetch_one, assets):
            total_bytes += len(payload)
            if total_bytes > MAX_FONT_PACKAGE_BYTES:
                raise ValueError('字体包总体积超过安全上限')
            downloaded.append((filename, payload))

    target = _font_dir(root, font_id)
    staging = Path(tempfile.mkdtemp(prefix=f'.tmp-{font_id}-', dir=str(root)))
    try:
        (staging / 'font.css').write_text(normalized_css, encoding='utf-8')
        for filename, payload in downloaded:
            (staging / filename).write_bytes(payload)
        manifest = {
            'id': spec.id,
            'family': spec.family,
            'package': spec.package,
            'files': len(downloaded),
            'bytes': total_bytes,
        }
        (staging / 'manifest.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        if target.exists():
            shutil.rmtree(target)
        os.replace(staging, target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return {
        'id': spec.id,
        'family': spec.family,
        'bytes': total_bytes,
        'files': len(downloaded),
        'catalog': list_catalog(root),
    }


def remove_font(root: Path, font_id: str) -> dict:
    root = checked_directory(root, create=True)
    spec = CATALOG_BY_ID.get(font_id)
    if spec is None:
        raise ValueError(f'未知字体：{font_id}')
    if spec.bundled:
        raise ValueError('内置字体不可删除')
    target = _font_dir(root, font_id)
    if target.is_symlink():
        target.unlink()
    elif target.exists():
        shutil.rmtree(target)
    return {'id': font_id, 'removed': True, 'catalog': list_catalog(root)}


def get_font_css(root: Path, font_id: str, *, inline: bool = False) -> dict:
    root = checked_directory(root, create=True)
    spec = CATALOG_BY_ID.get(font_id)
    if spec is None:
        raise ValueError(f'未知字体：{font_id}')
    if spec.bundled:
        return {'id': font_id, 'family': spec.family, 'css': '', 'bundled': True}

    target = _font_dir(root, font_id)
    css_path = target / 'font.css'
    if not css_path.is_file():
        return {'id': font_id, 'family': spec.family, 'css': '', 'cached': False}

    css_text = css_path.read_text(encoding='utf-8')
    if inline:
        def replace_inline(match: re.Match[str]) -> str:
            filename = match.group(2)
            fmt = match.group(4)
            file_path = target / filename
            if SAFE_WOFF2_RE.match(filename) and file_path.is_file():
                b64 = base64.b64encode(file_path.read_bytes()).decode('ascii')
                return f"url('data:font/woff2;base64,{b64}') format('{fmt}')"
            return match.group(0)

        rendered = re.sub(
            r"url\((['\"]?)\./([A-Za-z0-9._-]+\.woff2)\1\)\s*format\((['\"]?)([^)'\"]+)\3\)",
            replace_inline,
            css_text,
        )
    else:
        prefix = f'http://nova-font.localhost/{font_id}/'
        rendered = re.sub(
            r"url\((['\"]?)\./([A-Za-z0-9._-]+\.woff2)\1\)",
            lambda m: f"url('{prefix}{m.group(2)}')",
            css_text,
        )

    return {'id': font_id, 'family': spec.family, 'css': rendered, 'cached': True}
