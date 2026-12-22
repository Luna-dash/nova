"""Multi-device Android ADB & UI hierarchy helper (zero source-dir temp files, validated exit codes)."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

_BOUNDS_RE = re.compile(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]')


def _adb_bin() -> str:
    found = shutil.which('adb')
    if not found:
        raise FileNotFoundError('adb executable not found in PATH')
    return found


def _adb_cmd(args: list[str], *, serial: str | None = None) -> list[str]:
    cmd = [_adb_bin()]
    if serial:
        cmd.extend(['-s', str(serial)])
    cmd.extend(args)
    return cmd


def _run_adb(args: list[str], *, serial: str | None = None, timeout: float = 15.0, binary: bool = False) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        _adb_cmd(args, serial=serial),
        capture_output=True,
        text=not binary,
        encoding=(None if binary else 'utf-8'),
        errors=(None if binary else 'replace'),
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr.decode('utf-8', errors='replace') if binary else proc.stderr).strip()
        raise RuntimeError(f'adb {" ".join(args)} failed (rc={proc.returncode}): {err[:240]}')
    return proc


def devices() -> list[dict]:
    """List connected ADB devices and their states."""
    out = _run_adb(['devices', '-l']).stdout
    items: list[dict] = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2:
            items.append({'serial': parts[0], 'state': parts[1], 'details': ' '.join(parts[2:])})
    return items


def parse_ui_xml(
    xml_text: str,
    *,
    keyword: str | None = None,
    clickable_only: bool = False,
    include_unlabeled: bool = False,
) -> list[dict]:
    """Parse Android UIAutomator XML into normalized element dicts (preserving bounds & cx==0)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f'Invalid Android UI XML: {exc}') from exc

    q = keyword.lower() if keyword else None
    nodes: list[dict] = []
    for elem in root.iter('node'):
        text = (elem.attrib.get('text') or '').strip()
        desc = (elem.attrib.get('content-desc') or '').strip()
        res_id = (elem.attrib.get('resource-id') or '').strip()
        cls = (elem.attrib.get('class') or '').strip()
        clickable = elem.attrib.get('clickable') == 'true'
        enabled = elem.attrib.get('enabled', 'true') == 'true'
        if clickable_only and not clickable:
            continue
        if not include_unlabeled and not (text or desc or clickable):
            continue
        if q is not None and q not in text.lower() and q not in desc.lower() and q not in res_id.lower():
            continue

        m = _BOUNDS_RE.match(elem.attrib.get('bounds') or '')
        bounds = [int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))] if m else None
        center = [(bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2] if bounds else None
        nodes.append({
            'text': text,
            'content_desc': desc,
            'label': text or desc,
            'resource_id': res_id,
            'class': cls,
            'clickable': clickable,
            'enabled': enabled,
            'bounds': bounds,
            'center': center,
        })
    return nodes


def _dump_xml_uiautomator2(serial: str | None) -> str:
    import uiautomator2 as u2
    dev = u2.connect(serial) if serial else u2.connect()
    return str(dev.dump_hierarchy())


def _dump_xml_native(serial: str | None) -> str:
    remote = '/sdcard/nova_ui_dump.xml'
    _run_adb(['shell', 'uiautomator', 'dump', remote], serial=serial, timeout=20.0)
    with tempfile.TemporaryDirectory(prefix='nova_adb_') as tmp:
        local = Path(tmp) / 'ui.xml'
        _run_adb(['pull', remote, str(local)], serial=serial, timeout=15.0)
        return local.read_text(encoding='utf-8', errors='replace')


def dump_ui(
    serial: str | None = None,
    *,
    keyword: str | None = None,
    clickable_only: bool = False,
    include_unlabeled: bool = False,
    prefer_u2: bool = True,
) -> list[dict]:
    """Dump and parse Android UI hierarchy (uiautomator2 primary, native adb fallback)."""
    xml_text = ''
    if prefer_u2:
        try:
            xml_text = _dump_xml_uiautomator2(serial)
        except Exception:
            xml_text = ''
    if not xml_text:
        xml_text = _dump_xml_native(serial)
    return parse_ui_xml(xml_text, keyword=keyword, clickable_only=clickable_only, include_unlabeled=include_unlabeled)


def screencap(serial: str | None = None, *, save_path: str | Path | None = None) -> bytes:
    """Capture Android screen as PNG bytes via `adb exec-out screencap -p`."""
    proc = _run_adb(['exec-out', 'screencap', '-p'], serial=serial, timeout=15.0, binary=True)
    data: bytes = proc.stdout
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise RuntimeError('adb screencap did not return a valid PNG stream')
    if save_path is not None:
        target = Path(save_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return data


def tap(x: int, y: int, *, serial: str | None = None) -> dict:
    _run_adb(['shell', 'input', 'tap', str(int(x)), str(int(y))], serial=serial)
    return {'dispatched': True, 'verified': False, 'action': 'adb:tap', 'xy': (int(x), int(y)), 'serial': serial}


def swipe(x1: int, y1: int, x2: int, y2: int, *, duration_ms: int = 300, serial: str | None = None) -> dict:
    _run_adb(['shell', 'input', 'swipe', str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration_ms))], serial=serial)
    return {'dispatched': True, 'verified': False, 'action': 'adb:swipe', 'from_xy': (int(x1), int(y1)), 'to_xy': (int(x2), int(y2)), 'serial': serial}


def keyevent(key: str | int, *, serial: str | None = None) -> dict:
    _run_adb(['shell', 'input', 'keyevent', str(key)], serial=serial)
    return {'dispatched': True, 'verified': False, 'action': 'adb:keyevent', 'key': str(key), 'serial': serial}


def input_text(text: str, *, serial: str | None = None) -> dict:
    # Escape spaces for `adb shell input text` and shell-quote to prevent remote /system/bin/sh injection.
    # For non-ASCII/CJK prefer uiautomator2 set_text.
    import shlex
    escaped = str(text).replace(' ', '%s')
    _run_adb(['shell', 'input', 'text', shlex.quote(escaped)], serial=serial)
    return {'dispatched': True, 'verified': False, 'action': 'adb:input_text', 'chars': len(text), 'serial': serial}


def current_app(serial: str | None = None) -> str:
    out = _run_adb(['shell', 'dumpsys', 'window', 'windows'], serial=serial).stdout
    for line in out.splitlines():
        if 'mCurrentFocus' in line or 'mFocusedApp' in line:
            return line.strip()
    return ''
