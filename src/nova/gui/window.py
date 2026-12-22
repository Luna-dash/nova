"""Windows enumeration, lookup, metadata, and safe activation without shrinking maximized windows."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
import os
import sys
import time

from nova.gui.dpi import dwm_extended_frame_bounds, ensure_dpi_aware, get_window_dpi

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SW_RESTORE = 9
_SW_SHOWMAXIMIZED = 3
_WPF_RESTORETOMAXIMIZED = 0x0002


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    pid: int
    process_name: str
    rect: tuple[int, int, int, int]
    frame_bounds: tuple[int, int, int, int]
    client_origin: tuple[int, int]
    client_size: tuple[int, int]
    dpi: int
    is_minimized: bool
    is_maximized: bool
    is_foreground: bool
    is_visible: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _process_name_for_pid(pid: int) -> str:
    if sys.platform != 'win32' or pid <= 0:
        return ''
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ''
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ''
    finally:
        kernel32.CloseHandle(handle)


def foreground_hwnd() -> int:
    if sys.platform != 'win32':
        return 0
    ensure_dpi_aware()
    import win32gui
    return int(win32gui.GetForegroundWindow() or 0)


def window_info(hwnd: int) -> WindowInfo:
    """Collect consistent physical geometry and state for a single Win32 window handle."""
    if sys.platform != 'win32':
        raise RuntimeError('window_info is Windows-only')
    ensure_dpi_aware()
    import win32gui
    import win32process

    h = int(hwnd)
    if not h or not win32gui.IsWindow(h):
        raise ValueError(f'Invalid or closed window handle: {hwnd}')
    title = win32gui.GetWindowText(h) or ''
    class_name = win32gui.GetClassName(h) or ''
    _, pid = win32process.GetWindowThreadProcessId(h)
    rect = tuple(int(v) for v in win32gui.GetWindowRect(h))
    frame = dwm_extended_frame_bounds(h)
    try:
        ox, oy = win32gui.ClientToScreen(h, (0, 0))
        _, _, cw, ch = win32gui.GetClientRect(h)
    except Exception:
        ox, oy, cw, ch = rect[0], rect[1], max(0, rect[2] - rect[0]), max(0, rect[3] - rect[1])
    placement = win32gui.GetWindowPlacement(h)
    show_cmd = placement[1]
    return WindowInfo(
        hwnd=h,
        title=title,
        class_name=class_name,
        pid=int(pid),
        process_name=_process_name_for_pid(int(pid)),
        rect=rect,  # type: ignore[arg-type]
        frame_bounds=frame,
        client_origin=(int(ox), int(oy)),
        client_size=(int(cw), int(ch)),
        dpi=get_window_dpi(h),
        is_minimized=bool(win32gui.IsIconic(h)),
        is_maximized=(show_cmd == _SW_SHOWMAXIMIZED),
        is_foreground=(h == foreground_hwnd()),
        is_visible=bool(win32gui.IsWindowVisible(h)),
    )


def list_windows(*, visible_only: bool = True, titled_only: bool = True) -> list[WindowInfo]:
    """Enumerate top-level Windows in Z-order."""
    if sys.platform != 'win32':
        raise RuntimeError('list_windows is Windows-only')
    ensure_dpi_aware()
    import win32gui

    handles: list[int] = []

    def _visit(hwnd, _):
        if visible_only and not win32gui.IsWindowVisible(hwnd):
            return True
        if titled_only and not (win32gui.GetWindowText(hwnd) or '').strip():
            return True
        handles.append(int(hwnd))
        return True

    win32gui.EnumWindows(_visit, None)
    out: list[WindowInfo] = []
    for h in handles:
        try:
            out.append(window_info(h))
        except Exception:
            continue
    return out


class AmbiguousWindowError(LookupError):
    """Raised when a title query matches multiple top-level windows and strict disambiguation is requested."""

    def __init__(self, query: str, candidates: list[WindowInfo]):
        self.query = query
        self.candidates = list(candidates)
        preview = ', '.join(f'hwnd={c.hwnd} ({c.title!r}, {c.process_name})' for c in self.candidates[:5])
        super().__init__(
            f'Ambiguous window title {query!r}: matched {len(self.candidates)} windows ({preview}); '
            'specify an explicit hwnd.'
        )


def find_windows(
    title_substr: str | None = None,
    *,
    class_name: str | None = None,
    process_name: str | None = None,
    pid: int | None = None,
    hwnd: int | None = None,
    exact: bool = False,
    visible_only: bool = True,
) -> list[WindowInfo]:
    """Return all top-level windows matching the provided filters in Z-order."""
    if hwnd is not None:
        try:
            return [window_info(int(hwnd))]
        except Exception:
            return []
    if not any(v is not None for v in (title_substr, class_name, process_name, pid)):
        raise ValueError('At least one filter (title_substr, class_name, process_name, pid, or hwnd) is required')

    q_title = title_substr.lower() if title_substr is not None else None
    q_class = class_name.lower() if class_name is not None else None
    q_proc = process_name.lower() if process_name is not None else None

    matched: list[WindowInfo] = []
    for info in list_windows(visible_only=visible_only, titled_only=(title_substr is not None)):
        if pid is not None and info.pid != int(pid):
            continue
        if q_title is not None:
            t_low = info.title.lower()
            if (t_low != q_title) if exact else (q_title not in t_low):
                continue
        if q_class is not None:
            c_low = info.class_name.lower()
            if (c_low != q_class) if exact else (q_class not in c_low):
                continue
        if q_proc is not None:
            p_low = info.process_name.lower()
            if (p_low != q_proc) if exact else (q_proc not in p_low):
                continue
        matched.append(info)
    return matched


def resolve_window(target: int | str | WindowInfo, *, unique: bool = False) -> WindowInfo:
    """Resolve an HWND int, WindowInfo, or title substring to a live WindowInfo.

    When unique=True, matching multiple windows raises AmbiguousWindowError instead of silently picking the first.
    """
    if isinstance(target, WindowInfo):
        return window_info(target.hwnd)
    if isinstance(target, int):
        if target <= 0:
            raise ValueError(f'Invalid hwnd: {target}')
        return window_info(target)
    if isinstance(target, str):
        matches = find_windows(target)
        if not matches:
            raise LookupError(f'Window not found matching title: {target!r}')
        if unique and len(matches) > 1:
            raise AmbiguousWindowError(target, matches)
        return matches[0]
    raise TypeError(f'Expected hwnd int, WindowInfo, or title str, got {type(target).__name__}')


def resolve_hwnd(target: int | str | WindowInfo, *, unique: bool = False) -> int:
    """Resolve an HWND int, WindowInfo, or title substring to a live HWND."""
    if isinstance(target, WindowInfo):
        return target.hwnd
    if isinstance(target, int):
        if target <= 0:
            raise ValueError(f'Invalid hwnd: {target}')
        return target
    if isinstance(target, str):
        return resolve_window(target, unique=unique).hwnd
    raise TypeError(f'Expected hwnd int, WindowInfo, or title str, got {type(target).__name__}')


def find_window(
    title_substr: str | None = None,
    *,
    class_name: str | None = None,
    process_name: str | None = None,
    pid: int | None = None,
    hwnd: int | None = None,
    exact: bool = False,
    visible_only: bool = True,
) -> WindowInfo | None:
    """Find the top-most window matching all provided filters."""
    matches = find_windows(
        title_substr,
        class_name=class_name,
        process_name=process_name,
        pid=pid,
        hwnd=hwnd,
        exact=exact,
        visible_only=visible_only,
    )
    return matches[0] if matches else None


def activate(target: int | str | WindowInfo, *, wait: float = 0.15) -> dict:
    """Bring a window to foreground while preserving maximized state (never sends stray Alt-up)."""
    if sys.platform != 'win32':
        raise RuntimeError('activate is Windows-only')
    ensure_dpi_aware()
    import win32api
    import win32gui
    import win32process

    hwnd = resolve_hwnd(target)
    fg_before = foreground_hwnd()
    if win32gui.IsIconic(hwnd):
        flags = win32gui.GetWindowPlacement(hwnd)[0]
        cmd = _SW_SHOWMAXIMIZED if (flags & _WPF_RESTORETOMAXIMIZED) else _SW_RESTORE
        win32gui.ShowWindow(hwnd, cmd)

    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        # Attach foreground thread temporarily instead of injecting synthetic Alt-up (which focuses menus).
        fg = foreground_hwnd()
        cur_tid = win32api.GetCurrentThreadId()
        fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
        tgt_tid = win32process.GetWindowThreadProcessId(hwnd)[0]
        attached_fg = False
        attached_tgt = False
        try:
            if fg_tid and fg_tid != cur_tid:
                win32process.AttachThreadInput(cur_tid, fg_tid, True)
                attached_fg = True
            if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
                win32process.AttachThreadInput(cur_tid, tgt_tid, True)
                attached_tgt = True
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        finally:
            if attached_tgt:
                try:
                    win32process.AttachThreadInput(cur_tid, tgt_tid, False)
                except Exception:
                    pass
            if attached_fg:
                try:
                    win32process.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass

    if wait > 0:
        time.sleep(wait)
    fg_after = foreground_hwnd()
    return {
        'dispatched': True,
        'verified': False,
        'action': 'activate',
        'hwnd': hwnd,
        'fg_before': fg_before,
        'fg_after': fg_after,
        'fg_changed': fg_after != fg_before,
        'is_foreground': fg_after == hwnd,
    }
