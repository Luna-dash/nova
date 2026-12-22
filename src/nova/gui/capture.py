"""Unified in-memory window client-area capture (DWM-corrected WGC -> PrintWindow(3) -> mss)."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import io
from pathlib import Path
import sys
import threading
import uuid

from PIL import Image, ImageChops

from nova.gui.dpi import ensure_dpi_aware, is_session_locked
from nova.gui.window import WindowInfo, find_windows, resolve_hwnd, window_info

_PW_CLIENTONLY_RENDERFULL = 3  # PW_CLIENTONLY (1) | PW_RENDERFULLCONTENT (2)


@dataclass(frozen=True)
class CaptureResult:
    image: Image.Image
    hwnd: int
    client_origin: tuple[int, int]
    client_size: tuple[int, int]
    backend: str
    dpi: int
    capture_id: str
    window_bound: bool = True
    capture_scope: str = 'window_client'

    def to_png_bytes(self) -> bytes:
        buf = io.BytesIO()
        self.image.save(buf, format='PNG')
        return buf.getvalue()

    def save(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.image.save(target, format='PNG')
        return target


def _is_blank_image(image: Image.Image) -> bool:
    extrema = image.convert('RGB').getextrema()
    return all(lo == hi for lo, hi in extrema)


def _crop_wgc_to_client(
    raw_img: Image.Image,
    frame_bounds: tuple[int, int, int, int],
    client_origin: tuple[int, int],
    client_size: tuple[int, int],
) -> Image.Image:
    """Crop a WGC frame (aligned to DWM extended frame bounds) to the exact client area."""
    cw, ch = client_size
    if cw <= 0 or ch <= 0:
        return raw_img
    fx, fy = frame_bounds[0], frame_bounds[1]
    ox, oy = client_origin
    dx = max(0, ox - fx)
    dy = max(0, oy - fy)
    if dx == 0 and dy == 0 and raw_img.width == cw and raw_img.height == ch:
        return raw_img
    if dx + cw <= raw_img.width and dy + ch <= raw_img.height:
        return raw_img.crop((dx, dy, dx + cw, dy + ch))
    return raw_img


def _grab_wgc(info: WindowInfo, *, timeout: float = 3.0) -> Image.Image:
    from windows_capture import Frame, InternalCaptureControl, WindowsCapture

    done = threading.Event()
    holder: dict[str, object] = {}
    ctrl_holder: list[object] = []

    try:
        # Prefer strict HWND binding so duplicate window titles can never capture a sibling window.
        capture = WindowsCapture(
            cursor_capture=False,
            draw_border=False,
            window_hwnd=info.hwnd,
        )
    except TypeError:
        if not info.title:
            raise RuntimeError('wgc requires window_hwnd support or a unique non-empty window title') from None
        same_title = find_windows(info.title, exact=True, visible_only=True)
        if len(same_title) != 1 or same_title[0].hwnd != info.hwnd:
            raise RuntimeError(
                f'wgc cannot guarantee window identity for duplicate title {info.title!r} without window_hwnd support'
            ) from None
        capture = WindowsCapture(
            cursor_capture=False,
            draw_border=False,
            window_name=info.title,
        )

    @capture.event
    def on_frame_arrived(frame: Frame, control: InternalCaptureControl):
        ctrl_holder.append(control)
        try:
            if not done.is_set():
                buf = frame.frame_buffer
                h, w = buf.shape[:2]
                # BGRA -> RGB in memory without writing temp files to disk.
                holder['image'] = Image.frombytes('RGB', (w, h), buf[:, :, :3][:, :, ::-1].tobytes())
        finally:
            done.set()
            try:
                control.stop()
            except Exception:
                pass

    @capture.event
    def on_closed():
        done.set()

    ctrl = capture.start_free_threaded()
    try:
        if not done.wait(timeout):
            raise TimeoutError(f'WGC capture timed out after {timeout:.1f}s')
    finally:
        try:
            ctrl.stop()
        except Exception:
            pass

    img = holder.get('image')
    if not isinstance(img, Image.Image):
        raise RuntimeError('WGC produced no frame')
    return _crop_wgc_to_client(img, info.frame_bounds, info.client_origin, info.client_size)


def _grab_printwindow(info: WindowInfo) -> Image.Image:
    """Capture client area via PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT) with strict GDI cleanup."""
    import win32gui
    import win32ui

    cw, ch = info.client_size
    if cw <= 0 or ch <= 0:
        raise RuntimeError(f'Window client area is empty: {info.client_size}')

    hwnd = info.hwnd
    hwnd_dc = 0
    mfc_dc = None
    save_dc = None
    bitmap = None
    old_bmp = None
    try:
        hwnd_dc = win32gui.GetWindowDC(hwnd)
        if not hwnd_dc:
            raise RuntimeError('GetWindowDC failed')
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, cw, ch)
        old_bmp = save_dc.SelectObject(bitmap)
        ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), _PW_CLIENTONLY_RENDERFULL)
        if not ok:
            raise RuntimeError('PrintWindow returned 0')
        bmp_info = bitmap.GetInfo()
        raw = bitmap.GetBitmapBits(True)
        return Image.frombuffer(
            'RGB',
            (bmp_info['bmWidth'], bmp_info['bmHeight']),
            raw,
            'raw',
            'BGRX',
            0,
            1,
        ).copy()
    finally:
        if save_dc is not None and old_bmp is not None:
            try:
                save_dc.SelectObject(old_bmp)
            except Exception:
                pass
        if bitmap is not None:
            try:
                win32gui.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
        if save_dc is not None:
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
        if mfc_dc is not None:
            try:
                mfc_dc.DeleteDC()
            except Exception:
                pass
        if hwnd_dc:
            try:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass


def grab_region(bbox: tuple[int, int, int, int]) -> Image.Image:
    """Capture an arbitrary physical-pixel screen region across all monitors."""
    ensure_dpi_aware()
    left, top, right, bottom = (int(v) for v in bbox)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        raise ValueError(f'Invalid capture bbox: {bbox}')
    try:
        import mss
        with mss.mss() as sct:
            shot = sct.grab({'left': left, 'top': top, 'width': w, 'height': h})
            return Image.frombytes('RGB', shot.size, shot.rgb)
    except Exception:
        from PIL import ImageGrab
        return ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True).convert('RGB')


def _grab_mss_client(info: WindowInfo) -> Image.Image:
    ox, oy = info.client_origin
    cw, ch = info.client_size
    return grab_region((ox, oy, ox + cw, oy + ch))


def grab_window(
    target: int | str | WindowInfo,
    *,
    backend: str = 'auto',
    timeout: float = 3.0,
) -> CaptureResult:
    """Capture a window's client area in memory.

    backend: 'auto' (window-bound only: printwindow -> wgc), 'printwindow', 'wgc', or explicit 'mss'.
    'auto' never silently falls back to screen-region 'mss' capture because overlapping windows
    could be misattributed as target window content. Explicit backend='mss' sets window_bound=False.
    """
    if sys.platform != 'win32':
        raise RuntimeError('grab_window is Windows-only')
    ensure_dpi_aware()
    if is_session_locked() is True:
        raise RuntimeError('session_locked: Windows desktop is locked or on a secure screen')

    hwnd = resolve_hwnd(target)
    info = window_info(hwnd)
    if info.is_minimized or info.client_size[0] <= 0 or info.client_size[1] <= 0:
        raise RuntimeError(f'window_minimized_or_empty: hwnd={hwnd} size={info.client_size}')

    allowed = ('auto', 'printwindow', 'wgc', 'mss')
    if backend not in allowed:
        raise ValueError(f'Unknown capture backend: {backend!r} (expected one of {allowed})')

    order = ('printwindow', 'wgc') if backend == 'auto' else (backend,)
    errors: list[str] = []
    for name in order:
        try:
            if name == 'printwindow':
                img = _grab_printwindow(info)
            elif name == 'wgc':
                img = _grab_wgc(info, timeout=timeout)
            else:
                img = _grab_mss_client(info)
            if backend == 'auto' and name != 'mss' and _is_blank_image(img):
                errors.append(f'{name}: blank_frame')
                continue
            window_bound = name != 'mss'
            return CaptureResult(
                image=img,
                hwnd=hwnd,
                client_origin=info.client_origin,
                client_size=(img.width, img.height),
                backend=name,
                dpi=info.dpi,
                capture_id='cap_' + uuid.uuid4().hex[:12],
                window_bound=window_bound,
                capture_scope='window_client' if window_bound else 'screen_region',
            )
        except Exception as exc:
            errors.append(f'{name}: {exc}')
    suffix = (
        '; pass backend="mss" only if you explicitly want an unattributed screen-region capture'
        if backend == 'auto' else ''
    )
    raise RuntimeError('grab_window failed: ' + '; '.join(errors) + suffix)


def image_diff_ratio(im1: Image.Image, im2: Image.Image) -> float:
    """Return normalized mean pixel diff in [0.0, 1.0]; returns 1.0 if image sizes changed."""
    rgb1 = im1.convert('RGB')
    rgb2 = im2.convert('RGB')
    if rgb1.size != rgb2.size:
        return 1.0
    diff = ImageChops.difference(rgb1, rgb2)
    hist = diff.histogram()
    total_channels = rgb1.width * rgb1.height * 3
    if total_channels <= 0:
        return 0.0
    weighted = sum((i % 256) * count for i, count in enumerate(hist))
    return weighted / (255.0 * total_channels)
