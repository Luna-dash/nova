"""Bounded Windows UI Automation (UIA) snapshot and coordinate-free control actions.

Uses comtypes + UIAutomationCore directly (faster and lighter than pywinauto wrappers)
with hard depth, node-count, and wall-clock caps so UIA-opaque/game apps fail fast.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import sys
import time
import uuid

from nova.gui.dpi import ensure_dpi_aware, screen_to_client
from nova.gui.window import WindowInfo, resolve_hwnd, window_info

_CONTROL_TYPE_NAMES: dict[int, str] = {
    50000: 'Button',
    50001: 'Calendar',
    50002: 'CheckBox',
    50003: 'ComboBox',
    50004: 'Edit',
    50005: 'Hyperlink',
    50006: 'Image',
    50007: 'ListItem',
    50008: 'List',
    50009: 'Menu',
    50010: 'MenuBar',
    50011: 'MenuItem',
    50012: 'ProgressBar',
    50013: 'RadioButton',
    50014: 'ScrollBar',
    50015: 'Slider',
    50016: 'Spinner',
    50017: 'StatusBar',
    50018: 'Tab',
    50019: 'TabItem',
    50020: 'Text',
    50021: 'ToolBar',
    50022: 'ToolTip',
    50023: 'Tree',
    50024: 'TreeItem',
    50025: 'Custom',
    50026: 'Group',
    50027: 'Thumb',
    50028: 'DataGrid',
    50029: 'DataItem',
    50030: 'Document',
    50031: 'SplitButton',
    50032: 'Window',
    50033: 'Pane',
    50034: 'Header',
    50035: 'HeaderItem',
    50036: 'Table',
    50037: 'TitleBar',
    50038: 'Separator',
}

_UIA_INVOKE_PATTERN = 10000
_UIA_VALUE_PATTERN = 10002
_UIA_SELECTION_ITEM_PATTERN = 10010
_UIA_TOGGLE_PATTERN = 10015


@dataclass(frozen=True)
class UiaElement:
    index: int
    depth: int
    name: str
    control_type: str
    automation_id: str
    class_name: str
    screen_rect: tuple[int, int, int, int]
    client_rect: tuple[int, int, int, int]
    enabled: bool
    focused: bool
    value: str

    @property
    def client_center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.client_rect
        return (x1 + x2) // 2, (y1 + y2) // 2

    def to_dict(self) -> dict:
        d = asdict(self)
        d['client_center'] = self.client_center
        return d


@dataclass
class UiaSnapshot:
    snapshot_id: str
    hwnd: int
    title: str
    client_origin: tuple[int, int]
    client_size: tuple[int, int]
    elements: list[UiaElement]
    truncated: bool
    elapsed_ms: int
    _com_elements: dict[int, object]

    def find(
        self,
        name_substr: str | None = None,
        *,
        control_type: str | None = None,
        automation_id: str | None = None,
    ) -> list[UiaElement]:
        q_name = name_substr.lower() if name_substr is not None else None
        q_type = control_type.lower() if control_type is not None else None
        q_aid = automation_id.lower() if automation_id is not None else None
        out: list[UiaElement] = []
        for el in self.elements:
            if q_name is not None and q_name not in el.name.lower():
                continue
            if q_type is not None and el.control_type.lower() != q_type:
                continue
            if q_aid is not None and el.automation_id.lower() != q_aid:
                continue
            out.append(el)
        return out

    def format_tree(self, *, max_lines: int = 120) -> str:
        lines = [
            f'UIA snapshot={self.snapshot_id} hwnd={self.hwnd} title={self.title!r} '
            f'client={self.client_size[0]}x{self.client_size[1]} count={len(self.elements)} '
            f'truncated={self.truncated} ({self.elapsed_ms}ms)',
        ]
        for el in self.elements[:max_lines]:
            indent = '  ' * min(el.depth, 6)
            cx, cy = el.client_center
            parts = [f'[{el.index}] {indent}{el.control_type}']
            if el.name:
                parts.append(repr(el.name[:80]))
            if el.automation_id:
                parts.append(f'id={el.automation_id[:40]}')
            if el.value:
                parts.append(f'val={el.value[:60]!r}')
            if not el.enabled:
                parts.append('(disabled)')
            if el.focused:
                parts.append('(focused)')
            parts.append(f'@({cx},{cy})')
            lines.append(' '.join(parts))
        if len(self.elements) > max_lines:
            lines.append(f'... ({len(self.elements) - max_lines} more elements omitted)')
        return '\n'.join(lines)


def _get_uia_client():
    import comtypes
    import comtypes.client

    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    uia_mod = comtypes.client.GetModule('UIAutomationCore.dll')
    client = comtypes.client.CreateObject(
        '{ff48dba4-60ef-4201-aa87-54103eef594e}',
        interface=uia_mod.IUIAutomation,
    )
    return uia_mod, client


def _safe_rect(el) -> tuple[int, int, int, int]:
    try:
        r = el.CurrentBoundingRectangle
        return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        return 0, 0, 0, 0


def _safe_value(uia_mod, el) -> str:
    try:
        pat = el.GetCurrentPattern(_UIA_VALUE_PATTERN)
        if pat:
            val_pat = pat.QueryInterface(uia_mod.IUIAutomationValuePattern)
            val = val_pat.CurrentValue
            return str(val or '')[:120]
    except Exception:
        pass
    return ''


def snapshot_uia(
    target: int | str | WindowInfo,
    *,
    max_depth: int = 8,
    max_nodes: int = 250,
    timeout: float = 3.0,
    include_empty_containers: bool = False,
) -> UiaSnapshot:
    """Capture a bounded UIA element snapshot for a Windows HWND."""
    if sys.platform != 'win32':
        raise RuntimeError('snapshot_uia is Windows-only')
    ensure_dpi_aware()
    t0 = time.monotonic()
    deadline = t0 + max(0.2, float(timeout))

    hwnd = resolve_hwnd(target)
    info = window_info(hwnd)
    uia_mod, client = _get_uia_client()
    root = client.ElementFromHandle(hwnd)
    if not root:
        raise RuntimeError(f'UIAutomation ElementFromHandle returned null for hwnd={hwnd}')

    walker = client.ControlViewWalker
    elements: list[UiaElement] = []
    com_map: dict[int, object] = {}
    truncated = False

    stack: list[tuple[object, int]] = [(root, 0)]
    visited = 0
    while stack:
        if time.monotonic() >= deadline or len(elements) >= max_nodes or visited >= max_nodes * 4:
            truncated = True
            break
        node, depth = stack.pop()
        visited += 1
        try:
            ctype_id = int(node.CurrentControlType)
            ctype = _CONTROL_TYPE_NAMES.get(ctype_id, f'Type_{ctype_id}')
            name = str(node.CurrentName or '').strip()
            aid = str(node.CurrentAutomationId or '').strip()
            cls = str(node.CurrentClassName or '').strip()
            enabled = bool(node.CurrentIsEnabled)
            focused = bool(node.CurrentHasKeyboardFocus)
            srect = _safe_rect(node)
        except Exception:
            continue

        sw = srect[2] - srect[0]
        sh = srect[3] - srect[1]
        is_meaningful = bool(name or aid or ctype in ('Button', 'Edit', 'CheckBox', 'ComboBox', 'MenuItem', 'TabItem', 'ListItem', 'TreeItem', 'Hyperlink', 'Slider', 'RadioButton'))
        if (include_empty_containers or is_meaningful) and sw > 0 and sh > 0:
            cx1, cy1 = screen_to_client(info.client_origin, srect[0], srect[1])
            cx2, cy2 = screen_to_client(info.client_origin, srect[2], srect[3])
            val = _safe_value(uia_mod, node) if ctype in ('Edit', 'ComboBox', 'Document', 'Slider') else ''
            idx = len(elements) + 1
            elements.append(UiaElement(
                index=idx,
                depth=depth,
                name=name,
                control_type=ctype,
                automation_id=aid,
                class_name=cls,
                screen_rect=srect,
                client_rect=(cx1, cy1, cx2, cy2),
                enabled=enabled,
                focused=focused,
                value=val,
            ))
            com_map[idx] = node

        if depth < max_depth:
            children: list[object] = []
            try:
                child = walker.GetFirstChildElement(node)
                while child:
                    children.append(child)
                    if len(children) >= max_nodes or time.monotonic() >= deadline:
                        truncated = True
                        break
                    child = walker.GetNextSiblingElement(child)
            except Exception:
                pass
            for ch in reversed(children):
                stack.append((ch, depth + 1))

    return UiaSnapshot(
        snapshot_id='uia_' + uuid.uuid4().hex[:10],
        hwnd=hwnd,
        title=info.title,
        client_origin=info.client_origin,
        client_size=info.client_size,
        elements=elements,
        truncated=truncated,
        elapsed_ms=int((time.monotonic() - t0) * 1000),
        _com_elements=com_map,
    )


def uia_action(
    snapshot: UiaSnapshot,
    index: int,
    action: str = 'invoke',
    *,
    value: str | None = None,
) -> dict:
    """Execute a coordinate-free UIA pattern action on an element from a live snapshot."""
    if sys.platform != 'win32':
        raise RuntimeError('uia_action is Windows-only')
    node = snapshot._com_elements.get(int(index))
    if node is None:
        raise KeyError(f'STALE_OR_UNKNOWN_ELEMENT: index={index} not in snapshot {snapshot.snapshot_id}')

    uia_mod, _ = _get_uia_client()
    act = str(action).strip().lower()
    if act == 'focus':
        node.SetFocus()
    elif act == 'invoke':
        pat = node.GetCurrentPattern(_UIA_INVOKE_PATTERN)
        if not pat:
            raise RuntimeError(f'Element [{index}] does not support InvokePattern')
        pat.QueryInterface(uia_mod.IUIAutomationInvokePattern).Invoke()
    elif act == 'toggle':
        pat = node.GetCurrentPattern(_UIA_TOGGLE_PATTERN)
        if not pat:
            raise RuntimeError(f'Element [{index}] does not support TogglePattern')
        pat.QueryInterface(uia_mod.IUIAutomationTogglePattern).Toggle()
    elif act == 'select':
        pat = node.GetCurrentPattern(_UIA_SELECTION_ITEM_PATTERN)
        if not pat:
            raise RuntimeError(f'Element [{index}] does not support SelectionItemPattern')
        pat.QueryInterface(uia_mod.IUIAutomationSelectionItemPattern).Select()
    elif act == 'set_value':
        if value is None:
            raise ValueError('set_value requires value=...')
        pat = node.GetCurrentPattern(_UIA_VALUE_PATTERN)
        if not pat:
            raise RuntimeError(f'Element [{index}] does not support ValuePattern')
        pat.QueryInterface(uia_mod.IUIAutomationValuePattern).SetValue(str(value))
    else:
        raise ValueError(f'Unsupported UIA action: {action!r} (expected invoke/toggle/select/set_value/focus)')

    el = next((e for e in snapshot.elements if e.index == int(index)), None)
    return {
        'dispatched': True,
        'verified': False,
        'action': f'uia:{act}',
        'snapshot_id': snapshot.snapshot_id,
        'index': int(index),
        'element_name': el.name if el else '',
    }
