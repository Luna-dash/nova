"""Unified Windows desktop GUI & Android ADB helper package for NOVA (Tier-1 toolkit).

Designed for clean import from `code_run` (`from nova import gui`) with zero eager ML
or Win32 side effects, honest action receipts ({dispatched, verified}), and DSH/UFO2 invariants.
"""
from nova.gui import adb
from nova.gui.capture import CaptureResult, grab_region, grab_window, image_diff_ratio
from nova.gui.dpi import (
    client_to_norm,
    client_to_screen,
    dwm_extended_frame_bounds,
    ensure_dpi_aware,
    get_dpi_scale,
    get_window_dpi,
    is_session_locked,
    norm_to_client,
    screen_to_client,
)
from nova.gui.input import (
    VK_MAP,
    click,
    click_bg,
    double_click,
    drag,
    move,
    parse_chord,
    paste,
    press,
    press_bg,
    right_click,
    scroll,
    type_text,
    type_text_bg,
)
from nova.gui.uia import UiaElement, UiaSnapshot, snapshot_uia, uia_action
from nova.gui.vision import annotate_som, find_template, ocr_image, ocr_window
from nova.gui.window import WindowInfo, activate, find_window, foreground_hwnd, list_windows, resolve_hwnd, window_info

__all__ = [
    'VK_MAP',
    'CaptureResult',
    'UiaElement',
    'UiaSnapshot',
    'WindowInfo',
    'activate',
    'adb',
    'annotate_som',
    'click',
    'click_bg',
    'client_to_norm',
    'client_to_screen',
    'double_click',
    'drag',
    'dwm_extended_frame_bounds',
    'ensure_dpi_aware',
    'find_template',
    'find_window',
    'foreground_hwnd',
    'get_dpi_scale',
    'get_window_dpi',
    'grab_region',
    'grab_window',
    'image_diff_ratio',
    'is_session_locked',
    'list_windows',
    'move',
    'norm_to_client',
    'ocr_image',
    'ocr_window',
    'parse_chord',
    'paste',
    'press',
    'press_bg',
    'resolve_hwnd',
    'right_click',
    'screen_to_client',
    'scroll',
    'snapshot_uia',
    'type_text',
    'type_text_bg',
    'uia_action',
    'window_info',
]
