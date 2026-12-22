"""Windows Per-Monitor V2 DPI awareness, session lock checks, and coordinate conversions.

Zero eager Win32/ML side effects on import; pure geometry helpers run on any platform.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys

_DPI_INITIALIZED = False
_DPI_MODE = 'uninitialized'
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_DESKTOP_SWITCHDESKTOP = 0x0100


def ensure_dpi_aware() -> str:
    """Idempotently enable Per-Monitor V2 DPI awareness on Windows (never prints)."""
    global _DPI_INITIALIZED, _DPI_MODE
    if _DPI_INITIALIZED:
        return _DPI_MODE
    if sys.platform != 'win32':
        _DPI_INITIALIZED = True
        _DPI_MODE = 'non_windows'
        return _DPI_MODE

    user32 = ctypes.windll.user32
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            _DPI_INITIALIZED = True
            _DPI_MODE = 'per_monitor_v2'
            return _DPI_MODE
    except (AttributeError, OSError):
        pass

    try:
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) in (0, -2147024891):  # S_OK or E_ACCESSDENIED (already set)
            _DPI_INITIALIZED = True
            _DPI_MODE = 'per_monitor_v1'
            return _DPI_MODE
    except (AttributeError, OSError):
        pass

    try:
        user32.SetProcessDPIAware()
        _DPI_MODE = 'system_aware'
    except (AttributeError, OSError):
        _DPI_MODE = 'unknown'
    _DPI_INITIALIZED = True
    return _DPI_MODE


def is_session_locked() -> bool | None:
    """Return True if the Windows interactive desktop is locked/UAC-switched, False if active, None on non-Windows."""
    if sys.platform != 'win32':
        return None
    user32 = ctypes.windll.user32
    user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL
    hdesk = user32.OpenInputDesktop(0, False, _DESKTOP_SWITCHDESKTOP)
    if not hdesk:
        return True
    try:
        return False
    finally:
        user32.CloseDesktop(hdesk)


def get_window_dpi(hwnd: int = 0) -> int:
    """Return DPI for a window (or system DPI when hwnd == 0), falling back to 96."""
    if sys.platform != 'win32':
        return 96
    ensure_dpi_aware()
    user32 = ctypes.windll.user32
    try:
        if hwnd:
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(user32.GetDpiForWindow(int(hwnd)))
            if dpi > 0:
                return dpi
        user32.GetDpiForSystem.restype = wintypes.UINT
        dpi = int(user32.GetDpiForSystem())
        return dpi if dpi > 0 else 96
    except (AttributeError, OSError):
        return 96


def get_dpi_scale(hwnd: int = 0) -> float:
    return get_window_dpi(hwnd) / 96.0


def dwm_extended_frame_bounds(hwnd: int) -> tuple[int, int, int, int]:
    """Return visible window bounds excluding Windows 10/11 invisible DWM drop shadows."""
    if sys.platform != 'win32':
        raise RuntimeError('dwm_extended_frame_bounds is Windows-only')
    ensure_dpi_aware()
    rect = wintypes.RECT()
    try:
        dwmapi = ctypes.windll.dwmapi
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(int(hwnd)),
            wintypes.DWORD(_DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and (rect.right > rect.left and rect.bottom > rect.top):
            return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except (AttributeError, OSError):
        pass
    import win32gui
    l, t, r, b = win32gui.GetWindowRect(int(hwnd))
    return int(l), int(t), int(r), int(b)


def client_to_screen(origin: tuple[int, int], x: float, y: float) -> tuple[int, int]:
    """Convert client-area pixel coordinates to physical screen coordinates."""
    return int(round(origin[0] + x)), int(round(origin[1] + y))


def screen_to_client(origin: tuple[int, int], x: float, y: float) -> tuple[int, int]:
    """Convert physical screen coordinates to client-area pixel coordinates."""
    return int(round(x - origin[0])), int(round(y - origin[1]))


def norm_to_client(size: tuple[int, int], nx: float, ny: float) -> tuple[int, int]:
    """Convert 0..1000 normalized window-local coordinates to clamped client pixel coordinates."""
    w, h = int(size[0]), int(size[1])
    if w <= 0 or h <= 0:
        raise ValueError(f'Invalid client size: {size}')
    cx = max(0.0, min(1000.0, float(nx)))
    cy = max(0.0, min(1000.0, float(ny)))
    px = min(w - 1, max(0, int(round(cx * (w - 1) / 1000.0))))
    py = min(h - 1, max(0, int(round(cy * (h - 1) / 1000.0))))
    return px, py


def client_to_norm(size: tuple[int, int], x: float, y: float) -> tuple[int, int]:
    """Convert client pixel coordinates to 0..1000 integer thousandths."""
    w, h = int(size[0]), int(size[1])
    if w <= 0 or h <= 0:
        raise ValueError(f'Invalid client size: {size}')
    nx = min(1000, max(0, int(round(float(x) * 1000.0 / max(1, w - 1)))))
    ny = min(1000, max(0, int(round(float(y) * 1000.0 / max(1, h - 1)))))
    return nx, ny
