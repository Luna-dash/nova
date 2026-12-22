"""Foreground (SendInput) and best-effort background (PostMessage) Windows input helpers.

All action calls return honest receipts: {dispatched: True, verified: False, ...}.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import time

from nova.gui.capture import CaptureResult, grab_region, grab_window, image_diff_ratio
from nova.gui.dpi import client_to_screen, ensure_dpi_aware, is_session_locked, norm_to_client, screen_to_client
from nova.gui.window import WindowInfo, foreground_hwnd, resolve_hwnd, window_info

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004

_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x1000
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000

_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

VK_MAP: dict[str, int] = {
    'backspace': 0x08, 'bs': 0x08,
    'tab': 0x09,
    'enter': 0x0D, 'return': 0x0D,
    'shift': 0x10, 'lshift': 0xA0, 'left_shift': 0xA0, 'rshift': 0xA1, 'right_shift': 0xA1,
    'ctrl': 0x11, 'control': 0x11, 'lctrl': 0xA2, 'left_ctrl': 0xA2, 'rctrl': 0xA3, 'right_ctrl': 0xA3,
    'alt': 0x12, 'menu': 0x12, 'lalt': 0xA4, 'left_alt': 0xA4, 'ralt': 0xA5, 'right_alt': 0xA5,
    'pause': 0x13, 'caps_lock': 0x14, 'capslock': 0x14,
    'esc': 0x1B, 'escape': 0x1B,
    'space': 0x20, ' ': 0x20,
    'page_up': 0x21, 'pageup': 0x21, 'pgup': 0x21,
    'page_down': 0x22, 'pagedown': 0x22, 'pgdn': 0x22,
    'end': 0x23, 'home': 0x24,
    'left': 0x25, 'left_arrow': 0x25,
    'up': 0x26, 'up_arrow': 0x26,
    'right': 0x27, 'right_arrow': 0x27,
    'down': 0x28, 'down_arrow': 0x28,
    'print_screen': 0x2C, 'prtsc': 0x2C,
    'insert': 0x2D, 'ins': 0x2D,
    'delete': 0x2E, 'del': 0x2E,
    'win': 0x5B, 'lwin': 0x5B, 'rwin': 0x5C, 'apps': 0x5D,
    '+': 0xBB, '=': 0xBB, 'plus': 0xBB, 'equal': 0xBB,
    ',': 0xBC, '-': 0xBD, 'minus': 0xBD, '.': 0xBE, '/': 0xBF,
    '`': 0xC0, '[': 0xDB, '\\': 0xDC, ']': 0xDD, "'": 0xDE, ';': 0xBA,
    **{str(d): 0x30 + d for d in range(10)},
    **{chr(c): c - 32 for c in range(ord('a'), ord('z') + 1)},
    **{f'f{n}': 0x6F + n for n in range(1, 25)},
}

EXTENDED_VKS: frozenset[int] = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,  # pgup..down
    0x2C, 0x2D, 0x2E,  # prtsc, ins, del
    0x5B, 0x5C, 0x5D,  # lwin, rwin, apps
    0xA3, 0xA5,        # rctrl, ralt
})


def parse_chord(chord: str) -> list[int]:
    """Parse key chord like 'ctrl+shift+s', '+', or 'ctrl++' into Win32 virtual key codes."""
    raw = str(chord or '').strip().lower()
    if not raw:
        raise ValueError('Empty key chord')
    if raw == '+':
        return [VK_MAP['+']]
    tokens: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == '+':
            # Handle trailing '+' (e.g. 'ctrl++') or repeated '+'.
            if i == n - 1 or (i + 1 < n and raw[i + 1] == '+'):
                tokens.append('+')
                i += 2 if (i + 1 < n and raw[i + 1] == '+') else 1
                continue
            i += 1
            continue
        j = raw.find('+', i)
        if j == -1:
            tokens.append(raw[i:].strip())
            break
        tokens.append(raw[i:j].strip())
        i = j + 1
        if i == n:
            tokens.append('+')
            break
    vks: list[int] = []
    for tok in tokens:
        if not tok:
            continue
        if tok not in VK_MAP:
            raise ValueError(f'Unknown key name in chord {chord!r}: {tok!r}')
        vks.append(VK_MAP[tok])
    if not vks:
        raise ValueError(f'No keys parsed from chord {chord!r}')
    return vks


# ---- SendInput structures ----

class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', wintypes.LONG),
        ('dy', wintypes.LONG),
        ('mouseData', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ('uMsg', wintypes.DWORD),
        ('wParamL', wintypes.WORD),
        ('wParamH', wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [('mi', _MOUSEINPUT), ('ki', _KEYBDINPUT), ('hi', _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('union', _INPUT_UNION)]


def _send_inputs(items: list[_INPUT]) -> None:
    if sys.platform != 'win32':
        raise RuntimeError('SendInput is Windows-only')
    arr = (_INPUT * len(items))(*items)
    sent = ctypes.windll.user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))
    if sent != len(items):
        raise OSError(f'SendInput delivered {sent}/{len(items)} events')


def _screen_to_abs_virtual(sx: int, sy: int) -> tuple[int, int]:
    user32 = ctypes.windll.user32
    vx = user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
    vh = max(1, user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
    ax = int(round((sx - vx) * 65535.0 / max(1, vw - 1)))
    ay = int(round((sy - vy) * 65535.0 / max(1, vh - 1)))
    return ax, ay


def _mouse_event(flags: int, *, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
    return _INPUT(
        type=_INPUT_MOUSE,
        union=_INPUT_UNION(mi=_MOUSEINPUT(dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def _key_event(vk: int, *, up: bool = False) -> _INPUT:
    flags = _KEYEVENTF_KEYUP if up else 0
    if vk in EXTENDED_VKS:
        flags |= _KEYEVENTF_EXTENDEDKEY
    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0) & 0xFF
    return _INPUT(
        type=_INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)),
    )


def _resolve_point(
    x: float,
    y: float,
    *,
    hwnd: int | str | WindowInfo | None,
    coords: str,
    expected_size: tuple[int, int] | None = None,
    capture: CaptureResult | None = None,
) -> tuple[tuple[int, int], int | None]:
    """Resolve client/norm/screen coordinates into physical screen (sx, sy), enforcing WINDOW_CHANGED guard."""
    if coords == 'screen':
        return (int(round(x)), int(round(y))), (resolve_hwnd(hwnd) if hwnd is not None else None)
    if coords not in ('client', 'norm'):
        raise ValueError(f'Unknown coords mode: {coords!r}')

    target_hwnd = capture.hwnd if (hwnd is None and capture is not None) else resolve_hwnd(hwnd)  # type: ignore[arg-type]
    info = window_info(target_hwnd)
    ref_size = expected_size or (capture.client_size if capture is not None else None)
    if ref_size is not None and tuple(info.client_size) != tuple(ref_size):
        raise RuntimeError(f'WINDOW_CHANGED: expected client_size={ref_size}, current={info.client_size}')
    if coords == 'norm':
        cx, cy = norm_to_client(info.client_size, x, y)
    else:
        cx, cy = int(round(x)), int(round(y))
    return client_to_screen(info.client_origin, cx, cy), target_hwnd


def _clamped_patch_bbox(sx: int, sy: int, radius: int = 80) -> tuple[int, int, int, int]:
    user32 = ctypes.windll.user32
    vx = user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
    vh = max(1, user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
    left = max(vx, sx - radius)
    top = max(vy, sy - radius)
    right = min(vx + vw, sx + radius)
    bottom = min(vy + vh, sy + radius)
    if right <= left:
        right = left + 1
    if bottom <= top:
        bottom = top + 1
    return left, top, right, bottom


def move(x: float, y: float, *, hwnd: int | str | WindowInfo | None = None, coords: str = 'screen') -> dict:
    if sys.platform != 'win32':
        raise RuntimeError('move is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked')
    (sx, sy), _ = _resolve_point(x, y, hwnd=hwnd, coords=coords)
    ax, ay = _screen_to_abs_virtual(sx, sy)
    _send_inputs([_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, dx=ax, dy=ay)])
    return {'dispatched': True, 'verified': False, 'action': 'move', 'screen_xy': (sx, sy)}


def click(
    x: float,
    y: float,
    *,
    hwnd: int | str | WindowInfo | None = None,
    coords: str = 'client',
    button: str = 'left',
    clicks: int = 1,
    modifiers: tuple[str, ...] | list[str] | str = (),
    check: bool = True,
    wait: float = 0.25,
    expected_size: tuple[int, int] | None = None,
    capture: CaptureResult | None = None,
) -> dict:
    """Foreground SendInput click with optional modifiers, WINDOW_CHANGED guard, and visual diff check."""
    if sys.platform != 'win32':
        raise RuntimeError('click is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked')
    btn_map = {
        'left': (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
        'right': (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
        'middle': (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
    }
    if button not in btn_map:
        raise ValueError(f'Unknown mouse button: {button!r}')
    down_flag, up_flag = btn_map[button]
    if hwnd is None and capture is None and coords == 'client':
        coords = 'screen'
    (sx, sy), target_hwnd = _resolve_point(
        x, y, hwnd=hwnd, coords=coords, expected_size=expected_size, capture=capture,
    )
    raw_mods = (modifiers,) if isinstance(modifiers, str) else modifiers
    mod_vks: list[int] = []
    for m in raw_mods:
        for vk in parse_chord(m):
            if vk not in mod_vks:
                mod_vks.append(vk)
    fg_before = foreground_hwnd()
    before_patch = grab_region(_clamped_patch_bbox(sx, sy)) if check else None

    ax, ay = _screen_to_abs_virtual(sx, sy)
    pressed_mods: list[int] = []
    try:
        for vk in mod_vks:
            _send_inputs([_key_event(vk, up=False)])
            pressed_mods.append(vk)
        _send_inputs([_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, dx=ax, dy=ay)])
        for idx in range(max(1, int(clicks))):
            _send_inputs([_mouse_event(down_flag)])
            time.sleep(0.03)
            _send_inputs([_mouse_event(up_flag)])
            if idx + 1 < clicks:
                time.sleep(0.06)
    finally:
        for vk in reversed(pressed_mods):
            try:
                _send_inputs([_key_event(vk, up=True)])
            except Exception:
                pass

    if wait > 0:
        time.sleep(wait)
    fg_after = foreground_hwnd()
    diff_ratio = None
    if before_patch is not None:
        after_patch = grab_region(_clamped_patch_bbox(sx, sy))
        diff_ratio = round(image_diff_ratio(before_patch, after_patch), 5)
    return {
        'dispatched': True,
        'verified': False,
        'action': 'click',
        'button': button,
        'clicks': int(clicks),
        'hwnd': target_hwnd,
        'screen_xy': (sx, sy),
        'fg_before': fg_before,
        'fg_after': fg_after,
        'fg_changed': fg_after != fg_before,
        'diff_ratio': diff_ratio,
    }


def double_click(x: float, y: float, **kwargs) -> dict:
    return click(x, y, clicks=2, **kwargs)


def right_click(x: float, y: float, **kwargs) -> dict:
    return click(x, y, button='right', clicks=1, **kwargs)


def drag(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    hwnd: int | str | WindowInfo | None = None,
    coords: str = 'client',
    button: str = 'left',
    duration: float = 0.25,
    steps: int = 12,
    capture: CaptureResult | None = None,
) -> dict:
    if sys.platform != 'win32':
        raise RuntimeError('drag is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked')
    if hwnd is None and capture is None and coords == 'client':
        coords = 'screen'
    (sx1, sy1), target_hwnd = _resolve_point(x1, y1, hwnd=hwnd, coords=coords, capture=capture)
    (sx2, sy2), _ = _resolve_point(x2, y2, hwnd=hwnd, coords=coords, capture=capture)
    down_flag, up_flag = (
        (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP) if button == 'right'
        else (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP)
    )
    ax1, ay1 = _screen_to_abs_virtual(sx1, sy1)
    _send_inputs([_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, dx=ax1, dy=ay1)])
    _send_inputs([_mouse_event(down_flag)])
    try:
        n = max(2, int(steps))
        step_sleep = max(0.0, float(duration)) / n
        for step in range(1, n + 1):
            t = step / n
            ix = int(round(sx1 + (sx2 - sx1) * t))
            iy = int(round(sy1 + (sy2 - sy1) * t))
            ax, ay = _screen_to_abs_virtual(ix, iy)
            _send_inputs([_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, dx=ax, dy=ay)])
            if step_sleep > 0:
                time.sleep(step_sleep)
    finally:
        _send_inputs([_mouse_event(up_flag)])
    return {
        'dispatched': True,
        'verified': False,
        'action': 'drag',
        'hwnd': target_hwnd,
        'from_xy': (sx1, sy1),
        'to_xy': (sx2, sy2),
    }


def scroll(
    delta: int,
    *,
    x: float | None = None,
    y: float | None = None,
    hwnd: int | str | WindowInfo | None = None,
    coords: str = 'client',
    horizontal: bool = False,
    capture: CaptureResult | None = None,
) -> dict:
    """Scroll wheel by notches (positive = up/right, negative = down/left)."""
    if sys.platform != 'win32':
        raise RuntimeError('scroll is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked')
    if x is not None and y is not None:
        if hwnd is None and capture is None and coords == 'client':
            coords = 'screen'
        (sx, sy), _ = _resolve_point(x, y, hwnd=hwnd, coords=coords, capture=capture)
        ax, ay = _screen_to_abs_virtual(sx, sy)
        _send_inputs([_mouse_event(_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK, dx=ax, dy=ay)])
    flag = _MOUSEEVENTF_HWHEEL if horizontal else _MOUSEEVENTF_WHEEL
    _send_inputs([_mouse_event(flag, data=int(delta) * 120)])
    return {'dispatched': True, 'verified': False, 'action': 'scroll', 'delta': int(delta), 'horizontal': horizontal}


def press(chord: str, *, hold: float = 0.03) -> dict:
    """Press and release a key or modifier chord safely via SendInput (always releases held keys)."""
    if sys.platform != 'win32':
        raise RuntimeError('press is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked')
    vks = parse_chord(chord)
    pressed: list[int] = []
    try:
        for vk in vks:
            _send_inputs([_key_event(vk, up=False)])
            pressed.append(vk)
        if hold > 0:
            time.sleep(hold)
    finally:
        for vk in reversed(pressed):
            try:
                _send_inputs([_key_event(vk, up=True)])
            except Exception:
                pass
    return {'dispatched': True, 'verified': False, 'action': 'press', 'chord': chord, 'vks': vks}


def type_text(text: str, *, interval: float = 0.0) -> dict:
    """Type arbitrary Unicode text (including CJK & emoji) via SendInput KEYEVENTF_UNICODE."""
    if sys.platform != 'win32':
        raise RuntimeError('type_text is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked')
    utf16 = text.encode('utf-16-le')
    units = [int.from_bytes(utf16[i:i + 2], 'little') for i in range(0, len(utf16), 2)]
    for unit in units:
        _send_inputs([
            _INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE, time=0, dwExtraInfo=0))),
            _INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, time=0, dwExtraInfo=0))),
        ])
        if interval > 0:
            time.sleep(interval)
    return {'dispatched': True, 'verified': False, 'action': 'type_text', 'chars': len(text)}


def _open_clipboard(win32clipboard, *, retries: int = 6, delay: float = 0.03) -> None:
    last_exc: Exception | None = None
    for attempt in range(max(1, int(retries))):
        try:
            win32clipboard.OpenClipboard()
            return
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(delay * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _read_clipboard_text() -> tuple[bool, str]:
    import win32clipboard
    import win32con
    _open_clipboard(win32clipboard)
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            return True, str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
        return False, ''
    finally:
        win32clipboard.CloseClipboard()


def _write_clipboard_text(text: str) -> None:
    import win32clipboard
    import win32con
    _open_clipboard(win32clipboard)
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


def paste(text: str, *, restore_clipboard: bool = True, delay: float = 0.12) -> dict:
    """Paste text via Ctrl+V, restoring prior clipboard text unless another writer changed it."""
    if sys.platform != 'win32':
        raise RuntimeError('paste is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked')
    user32 = ctypes.windll.user32
    had_prev, prev_text = (False, '')
    if restore_clipboard:
        try:
            had_prev, prev_text = _read_clipboard_text()
        except Exception:
            had_prev = False
    _write_clipboard_text(text)
    seq_after_write = int(user32.GetClipboardSequenceNumber())
    restored = False
    try:
        press('ctrl+v')
        if delay > 0:
            time.sleep(delay)
    finally:
        if restore_clipboard and had_prev and int(user32.GetClipboardSequenceNumber()) == seq_after_write:
            try:
                _write_clipboard_text(prev_text)
                restored = True
            except Exception:
                pass
    return {
        'dispatched': True,
        'verified': False,
        'action': 'paste',
        'chars': len(text),
        'clipboard_restored': restored,
    }


# ---- Best-effort background (PostMessage) helpers ----

def _child_at(root_hwnd: int, cx: int, cy: int) -> tuple[int, int, int]:
    import win32gui
    sx, sy = win32gui.ClientToScreen(root_hwnd, (cx, cy))
    cur = root_hwnd
    for _ in range(16):
        lx, ly = win32gui.ScreenToClient(cur, (sx, sy))
        nxt = win32gui.ChildWindowFromPointEx(cur, (lx, ly), 0x0001 | 0x0002)
        if not nxt or nxt == cur:
            return cur, lx, ly
        cur = nxt
    lx, ly = win32gui.ScreenToClient(cur, (sx, sy))
    return cur, lx, ly


def _pack_lparam_xy(x: int, y: int) -> int:
    """Pack signed 16-bit (x, y) coordinates into a Win32 lParam without overflowing on negatives."""
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def click_bg(
    target: int | str | WindowInfo,
    x: float,
    y: float,
    *,
    coords: str = 'client',
    button: str = 'left',
    check: bool = False,
    wait: float = 0.25,
) -> dict:
    """Best-effort background click via PostMessage (does not steal focus; not supported by all modern apps)."""
    if sys.platform != 'win32':
        raise RuntimeError('click_bg is Windows-only')
    ensure_dpi_aware()
    import win32con
    import win32gui

    hwnd = resolve_hwnd(target)
    info = window_info(hwnd)
    if coords == 'screen':
        rcx, rcy = screen_to_client(info.client_origin, x, y)
    elif coords == 'norm':
        rcx, rcy = norm_to_client(info.client_size, x, y)
    elif coords == 'client':
        rcx, rcy = int(round(x)), int(round(y))
    else:
        raise ValueError(f'Unknown coords mode: {coords!r}')

    cap_before = grab_window(hwnd) if check else None
    child, lx, ly = _child_at(hwnd, rcx, rcy)
    lp = _pack_lparam_xy(lx, ly)
    if button == 'right':
        dn, up, mk = win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.MK_RBUTTON
    else:
        dn, up, mk = win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON
    win32gui.PostMessage(child, win32con.WM_MOUSEMOVE, 0, lp)
    win32gui.PostMessage(child, dn, mk, lp)
    time.sleep(0.03)
    win32gui.PostMessage(child, up, 0, lp)
    if wait > 0:
        time.sleep(wait)

    diff_ratio = None
    if cap_before is not None:
        cap_after = grab_window(hwnd)
        r = 60
        box1 = (max(0, rcx - r), max(0, rcy - r), min(cap_before.image.width, rcx + r), min(cap_before.image.height, rcy + r))
        box2 = (max(0, rcx - r), max(0, rcy - r), min(cap_after.image.width, rcx + r), min(cap_after.image.height, rcy + r))
        if box1[2] > box1[0] and box1[3] > box1[1] and box2[2] > box2[0] and box2[3] > box2[1]:
            diff_ratio = round(image_diff_ratio(cap_before.image.crop(box1), cap_after.image.crop(box2)), 5)
    return {
        'dispatched': True,
        'verified': False,
        'action': 'click_bg',
        'hwnd': hwnd,
        'child_hwnd': int(child),
        'client_xy': (rcx, rcy),
        'diff_ratio': diff_ratio,
    }


def press_bg(target: int | str | WindowInfo, key: str) -> dict:
    """Best-effort background single-key press via PostMessage (modifier chords usually require foreground press)."""
    if sys.platform != 'win32':
        raise RuntimeError('press_bg is Windows-only')
    ensure_dpi_aware()
    import win32con
    import win32gui

    hwnd = resolve_hwnd(target)
    vks = parse_chord(key)
    for vk in vks:
        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, 0)
    time.sleep(0.03)
    for vk in reversed(vks):
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, vk, 0)
    return {'dispatched': True, 'verified': False, 'action': 'press_bg', 'hwnd': hwnd, 'key': key, 'vks': vks}


def type_text_bg(target: int | str | WindowInfo, text: str) -> dict:
    """Best-effort background text input via WM_CHAR (UTF-16 code units)."""
    if sys.platform != 'win32':
        raise RuntimeError('type_text_bg is Windows-only')
    ensure_dpi_aware()
    import win32con
    import win32gui

    hwnd = resolve_hwnd(target)
    utf16 = text.encode('utf-16-le')
    for i in range(0, len(utf16), 2):
        unit = int.from_bytes(utf16[i:i + 2], 'little')
        win32gui.PostMessage(hwnd, win32con.WM_CHAR, unit, 0)
    return {'dispatched': True, 'verified': False, 'action': 'type_text_bg', 'hwnd': hwnd, 'chars': len(text)}
