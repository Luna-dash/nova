"""CDP accessibility tree snapshots, sensitive-control redaction, and PNG screenshots."""
from __future__ import annotations

import base64
from io import BytesIO
import logging

from nova.tools._web.cdp_common import (
    _CancelledAction,
    _cdp_batch,
    _cdp_call,
    _probe_document_state,
    _unwrap_exec,
)
from nova.tools._web.cdp_scripts import (
    _COLLECT_SENSITIVE_ELEMENTS_JS,
    _COLLECT_SENSITIVE_RECTS_JS,
    _DOM_FALLBACK_SCAN_JS,
)

_LOG = logging.getLogger(__name__)

_INTERACTIVE_ROLES = frozenset({
    'button', 'link', 'textbox', 'searchbox', 'combobox', 'listbox', 'option',
    'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'menuitemcheckbox',
    'menuitemradio', 'slider', 'spinbutton', 'treeitem', 'textarea', 'select',
    'file', 'colorwell', 'date', 'datetime-local', 'time', 'month', 'week',
    'popupbutton', 'togglebutton', 'disclosuretriangle',
})

_LANDMARK_ROLES = frozenset({
    'heading', 'main', 'navigation', 'dialog', 'alertdialog', 'form', 'table',
    'row', 'list', 'article', 'region', 'status', 'alert', 'banner',
    'complementary', 'tabpanel', 'toolbar', 'menu', 'menubar', 'tablist',
    'tree', 'grid', 'figure', 'img', 'image',
})

_SKIP_SUBTREE_REASONS = frozenset({
    'ariaHiddenElement', 'ariaHiddenSubtree', 'notRendered', 'notVisible',
    'inertSubtree', 'inertElement',
})

_NON_INTERACTIVE_FOCUSABLE_ROLES = frozenset({
    'rootwebarea', 'webarea', 'document', 'main', 'navigation', 'region',
    'banner', 'complementary', 'contentinfo', 'article', 'section', 'generic',
    'none', 'presentation', 'group', 'list', 'table', 'heading', 'paragraph',
})


def _ax_val(obj) -> str:
    if isinstance(obj, dict):
        val = obj.get('value')
        return '' if val is None else str(val)
    return '' if obj is None else str(obj)


def _ax_props(node: dict) -> dict[str, object]:
    props: dict[str, object] = {}
    for item in node.get('properties') or ():
        if not isinstance(item, dict):
            continue
        name = item.get('name')
        val_obj = item.get('value')
        if isinstance(name, str):
            props[name] = val_obj.get('value') if isinstance(val_obj, dict) else val_obj
    return props


def _is_hidden_ignored(node: dict) -> bool:
    for item in node.get('ignoredReasons') or ():
        if isinstance(item, dict) and item.get('name') in _SKIP_SUBTREE_REASONS:
            return True
    return False


def _is_password_node(role_l: str, name: str, props: dict[str, object]) -> bool:
    if 'password' in role_l:
        return True
    if props.get('protected') is True or props.get('isPassword') is True:
        return True
    autocomplete = str(props.get('autocomplete') or '').lower()
    if 'password' in autocomplete or 'one-time-code' in autocomplete:
        return True
    return False


def _clean_text(text: str, limit: int = 120) -> str:
    compact = ' '.join(str(text or '').split())
    if len(compact) > limit:
        return compact[:limit - 1] + '…'
    return compact


def format_ax_tree(
    nodes: list[dict],
    *,
    maxchars: int = 24000,
    max_refs: int = 400,
    sensitive_backend_ids: set[int] | frozenset[int] = frozenset(),
) -> tuple[str, dict[str, dict], dict]:
    """Prune raw CDP Accessibility.getFullAXTree nodes into a compact ref-indexed outline."""
    if not isinstance(nodes, list) or not nodes:
        return '', {}, {'nodes_total': 0, 'refs_count': 0, 'truncated': False}

    sensitive_ids = frozenset(int(x) for x in sensitive_backend_ids) if sensitive_backend_ids else frozenset()

    by_id: dict[str, dict] = {}
    child_ids_by_parent: dict[str, list[str]] = {}
    roots: list[str] = []

    for node in nodes:
        if not isinstance(node, dict):
            continue
        nid = str(node.get('nodeId') or '')
        if not nid:
            continue
        by_id[nid] = node
        pid = node.get('parentId')
        if pid is not None and str(pid):
            child_ids_by_parent.setdefault(str(pid), []).append(nid)

    for node in nodes:
        if not isinstance(node, dict):
            continue
        nid = str(node.get('nodeId') or '')
        if not nid:
            continue
        pid = node.get('parentId')
        if not pid or str(pid) not in by_id:
            roots.append(nid)
    if not roots:
        first_id = str(nodes[0].get('nodeId') or '')
        if first_id:
            roots.append(first_id)

    lines: list[str] = []
    ref_map: dict[str, dict] = {}
    chars = 0
    truncated = False
    visited: set[str] = set()

    def _children_of(nid: str, node: dict) -> list[str]:
        raw = [str(c) for c in (node.get('childIds') or ()) if str(c) in by_id]
        if raw:
            return raw
        return child_ids_by_parent.get(nid, [])

    def _emit_line(indent: int, text: str) -> bool:
        nonlocal chars, truncated
        line = ('  ' * min(indent, 8)) + text
        if chars + len(line) + 1 > maxchars:
            truncated = True
            return False
        lines.append(line)
        chars += len(line) + 1
        return True

    def _walk(nid: str, depth: int, ancestor_name: str):
        nonlocal truncated
        if truncated or nid in visited or depth > 40:
            return
        visited.add(nid)
        node = by_id.get(nid)
        if node is None:
            return
        children = _children_of(nid, node)

        if node.get('ignored'):
            if _is_hidden_ignored(node):
                return
            for cid in children:
                _walk(cid, depth, ancestor_name)
            return

        role = _ax_val(node.get('role')).strip()
        role_l = role.lower()
        name = _clean_text(_ax_val(node.get('name')), 140)
        value = _clean_text(_ax_val(node.get('value')), 120)
        desc = _clean_text(_ax_val(node.get('description')), 80)
        props = _ax_props(node)
        backend_id = node.get('backendDOMNodeId')

        if role_l == 'inlinetextbox':
            return

        if role_l in ('rootwebarea', 'webarea'):
            if name:
                _emit_line(0, f'page "{name}"')
            for cid in children:
                _walk(cid, 0, name)
            return

        if role_l == 'statictext':
            if name and name != ancestor_name:
                _emit_line(depth, f'text "{name}"')
            return

        is_interactive = role_l in _INTERACTIVE_ROLES or bool(props.get('editable'))
        if (
            not is_interactive
            and backend_id is not None
            and props.get('focusable') is True
            and role_l not in _NON_INTERACTIVE_FOCUSABLE_ROLES
        ):
            is_interactive = True
        # Clickable generic elements with explicit name + focusable are common in React/Vue SPAs.
        if (
            not is_interactive
            and backend_id is not None
            and role_l == 'generic'
            and props.get('focusable') is True
            and name
        ):
            is_interactive = True

        is_sensitive = _is_password_node(role_l, name, props) or (
            backend_id is not None and int(backend_id) in sensitive_ids
        )

        if is_interactive and backend_id is not None and len(ref_map) < max_refs:
            ref = f'e{len(ref_map) + 1}'
            ref_map[ref] = {
                'backend_node_id': int(backend_id),
                'role': role_l,
                'name': name[:80],
            }
            parts = [f'{role_l} [{ref}]']
            if name and not (is_sensitive and value and name == value):
                parts.append(f'"{name}"')
            if value:
                shown_val = '[REDACTED]' if is_sensitive else value
                parts.append(f'value="{shown_val}"')
            elif is_sensitive and role_l in ('textbox', 'searchbox'):
                parts.append('type=password')
            if desc and desc != name and not (is_sensitive and value and desc == value):
                parts.append(f'desc="{desc}"')
            checked = props.get('checked')
            if checked in (True, 'true', 'mixed'):
                parts.append(f'checked={checked}' if checked == 'mixed' else 'checked')
            if props.get('selected') is True:
                parts.append('selected')
            if props.get('expanded') is True:
                parts.append('expanded')
            elif props.get('expanded') is False:
                parts.append('collapsed')
            if props.get('disabled') is True:
                parts.append('disabled')
            if props.get('required') is True:
                parts.append('required')
            url_prop = props.get('url')
            if isinstance(url_prop, str) and url_prop.strip():
                parts.append(f'url="{_clean_text(url_prop, 80)}"')
            if not _emit_line(depth, ' '.join(parts)):
                return
            # Never emit child StaticText/descendants of a sensitive/password control (prevents shown-password leaks).
            if is_sensitive:
                return
            next_ancestor = name or ancestor_name
            for cid in children:
                _walk(cid, depth + 1, next_ancestor)
            return

        if is_sensitive:
            # Non-interactive wrapper marked sensitive: stop descending so descendant text never leaks.
            return

        if role_l in _LANDMARK_ROLES:
            label = role_l
            if role_l == 'heading' and props.get('level') is not None:
                label = f'heading({props["level"]})'
            should_emit = bool(name or role_l in ('heading', 'dialog', 'alertdialog', 'alert', 'status', 'form'))
            next_depth = depth
            if should_emit:
                line = f'{label} "{name}"' if name else label
                if not _emit_line(depth, line):
                    return
                next_depth = depth + 1
            next_ancestor = name or ancestor_name
            for cid in children:
                _walk(cid, next_depth, next_ancestor)
            return

        # Hoist children of generic / structural wrappers without increasing indentation.
        next_ancestor = name or ancestor_name
        for cid in children:
            _walk(cid, depth, next_ancestor)

    for rid in roots:
        _walk(rid, 0, '')

    if truncated:
        lines.append(f'[truncated AXTree at {maxchars} chars; {len(ref_map)} refs indexed]')

    stats = {
        'nodes_total': len(nodes),
        'refs_count': len(ref_map),
        'truncated': truncated,
    }
    return '\n'.join(lines), ref_map, stats


def _collect_sensitive_backend_ids(driver, *, timeout: float = 10) -> set[int]:
    """Resolve CDP backendNodeId for all sensitive input/textarea controls across document, shadow roots, and same-origin iframes."""
    eval_res = _cdp_call(
        driver,
        'Runtime.evaluate',
        {'expression': _COLLECT_SENSITIVE_ELEMENTS_JS, 'returnByValue': False},
        timeout=timeout,
    )
    arr_obj = eval_res.get('result') if isinstance(eval_res, dict) else None
    arr_id = arr_obj.get('objectId') if isinstance(arr_obj, dict) else None
    if not arr_id:
        return set()
    elem_obj_ids: list[str] = []
    try:
        props_res = _cdp_call(
            driver,
            'Runtime.getProperties',
            {'objectId': arr_id, 'ownProperties': True},
            timeout=timeout,
        )
        for prop in (props_res.get('result') if isinstance(props_res, dict) else None) or ():
            if not isinstance(prop, dict):
                continue
            key = str(prop.get('name') or '')
            if not key.isdigit():
                continue
            val = prop.get('value')
            oid = val.get('objectId') if isinstance(val, dict) else None
            if isinstance(oid, str) and oid:
                elem_obj_ids.append(oid)
        if not elem_obj_ids:
            return set()
        batch_cmds: list[dict] = [{'cmd': 'cdp', 'method': 'DOM.enable'}]
        for oid in elem_obj_ids:
            batch_cmds.append({'cmd': 'cdp', 'method': 'DOM.describeNode', 'params': {'objectId': oid}})
        results = _cdp_batch(driver, batch_cmds, timeout=timeout)
        backend_ids: set[int] = set()
        if isinstance(results, list):
            for item in results[1:]:
                node = item.get('node') if isinstance(item, dict) else None
                bid = node.get('backendNodeId') if isinstance(node, dict) else None
                if isinstance(bid, int):
                    backend_ids.add(bid)
        return backend_ids
    finally:
        try:
            _cdp_call(driver, 'Runtime.releaseObject', {'objectId': arr_id}, timeout=5)
        except Exception:
            pass


def _attach_document_meta(ref_map: dict[str, dict], doc_state: dict | None) -> None:
    if not isinstance(doc_state, dict):
        return
    token = str(doc_state.get('token') or '')
    url = str(doc_state.get('url') or '')
    if not token and not url:
        return
    for entry in ref_map.values():
        if token:
            entry['document_token'] = token
        if url:
            entry['document_url'] = url


def capture_ax_snapshot(driver, *, maxchars: int = 24000, max_refs: int = 400) -> tuple[str, dict[str, dict], dict]:
    """Capture a compact accessibility snapshot with [eN] refs; falls back to DOM scan if CDP AXTree fails."""
    doc_state = _probe_document_state(driver, create_token=True, timeout=10)
    sensitive_count = int(doc_state.get('sensitive_count') or 0) if isinstance(doc_state, dict) else 0
    sensitive_ids: set[int] = set()
    cdp_safe = True
    if sensitive_count > 0:
        try:
            sensitive_ids = _collect_sensitive_backend_ids(driver, timeout=10)
        except _CancelledAction:
            raise
        except Exception as exc:
            _LOG.debug('Failed to collect sensitive backendNodeIds; falling back to DOM scan: %s', exc)
            sensitive_ids = set()
        if not sensitive_ids:
            # Fail closed: never return unredacted CDP AXTree when DOM reported sensitive controls we could not map.
            cdp_safe = False

    if cdp_safe:
        try:
            ax_data = _cdp_call(driver, 'Accessibility.getFullAXTree', timeout=15)
            nodes = ax_data.get('nodes') if isinstance(ax_data, dict) else None
            if isinstance(nodes, list) and nodes:
                text, ref_map, stats = format_ax_tree(
                    nodes, maxchars=maxchars, max_refs=max_refs, sensitive_backend_ids=sensitive_ids,
                )
                if text:
                    _attach_document_meta(ref_map, doc_state)
                    stats['ax_source'] = 'cdp'
                    if isinstance(doc_state, dict):
                        if doc_state.get('token'):
                            stats['document_token'] = doc_state['token']
                        if doc_state.get('url'):
                            stats['document_url'] = doc_state['url']
                    return text, ref_map, stats
        except _CancelledAction:
            raise
        except Exception as exc:
            _LOG.debug('CDP Accessibility.getFullAXTree failed; falling back to DOM scan: %s', exc)

    raw = _unwrap_exec(driver.execute_js(_DOM_FALLBACK_SCAN_JS, timeout=15))
    if not isinstance(raw, dict):
        return '', {}, {'nodes_total': 0, 'refs_count': 0, 'truncated': False, 'ax_source': 'dom_fallback'}
    lines = []
    if raw.get('title'):
        lines.append(f'page "{_clean_text(raw["title"], 120)}"')
    ref_map: dict[str, dict] = {}
    for item in raw.get('items') or ():
        if not isinstance(item, dict) or len(ref_map) >= max_refs:
            break
        ref = f'e{len(ref_map) + 1}'
        role = str(item.get('role') or 'element')
        name = _clean_text(item.get('name') or '', 120)
        ref_map[ref] = {'selector': str(item.get('selector') or ''), 'role': role, 'name': name[:80]}
        parts = [f'{role} [{ref}]']
        if name:
            parts.append(f'"{name}"')
        if item.get('value'):
            parts.append(f'value="{_clean_text(item["value"], 80)}"')
        if item.get('href'):
            parts.append(f'url="{_clean_text(item["href"], 80)}"')
        lines.append(' '.join(parts))
    _attach_document_meta(ref_map, doc_state)
    text = '\n'.join(lines)
    truncated = len(text) > maxchars
    if truncated:
        text = text[:maxchars] + '\n[truncated DOM interactive snapshot]'
    stats = {
        'nodes_total': len(ref_map),
        'refs_count': len(ref_map),
        'truncated': truncated,
        'ax_source': 'dom_fallback',
    }
    if isinstance(doc_state, dict):
        if doc_state.get('token'):
            stats['document_token'] = doc_state['token']
        if doc_state.get('url'):
            stats['document_url'] = doc_state['url']
    return text, ref_map, stats


def redact_png_regions(
    png_bytes: bytes,
    rects: list[dict],
    *,
    css_size: tuple[float, float] = (0.0, 0.0),
    dpr: float = 1.0,
) -> bytes:
    """Paint opaque redaction boxes over sensitive input regions directly in memory PNG bytes."""
    if not rects:
        return png_bytes
    from PIL import Image, ImageDraw

    with Image.open(BytesIO(png_bytes)) as raw_img:
        img = raw_img.convert('RGBA')
    css_w, css_h = float(css_size[0] or 0.0), float(css_size[1] or 0.0)
    scale_x = float(dpr or 1.0)
    scale_y = float(dpr or 1.0)
    if css_w > 0 and img.width > 0:
        ratio_x = img.width / css_w
        if abs(ratio_x - scale_x) <= max(0.2, scale_x * 0.15):
            scale_x = ratio_x
    if css_h > 0 and img.height > 0:
        ratio_y = img.height / css_h
        if abs(ratio_y - scale_y) <= max(0.2, scale_y * 0.15):
            scale_y = ratio_y

    draw = ImageDraw.Draw(img)
    pad = max(2, int(round(2 * max(scale_x, scale_y))))
    for rect in rects:
        if not isinstance(rect, dict):
            continue
        x0 = max(0, int(rect.get('left', 0) * scale_x) - pad)
        y0 = max(0, int(rect.get('top', 0) * scale_y) - pad)
        x1 = min(img.width, int(rect.get('right', 0) * scale_x) + pad)
        y1 = min(img.height, int(rect.get('bottom', 0) * scale_y) + pad)
        if x1 > x0 and y1 > y0:
            draw.rectangle((x0, y0, x1, y1), fill=(24, 24, 24, 255), outline=(64, 64, 64, 255))
    buf = BytesIO()
    img.convert('RGB').save(buf, format='PNG')
    return buf.getvalue()


def capture_screenshot(driver, *, full_page: bool = False, timeout: float = 20) -> bytes:
    """Capture a PNG screenshot via CDP Page.captureScreenshot and redact sensitive input boxes in memory."""
    flag = 'true' if full_page else 'false'
    try:
        probe = _unwrap_exec(driver.execute_js(f'({_COLLECT_SENSITIVE_RECTS_JS})({flag})', timeout=min(timeout, 10)))
    except _CancelledAction:
        raise
    except Exception as exc:
        raise RuntimeError(f'Screenshot blocked: could not inspect sensitive controls ({exc})') from exc
    if not isinstance(probe, dict) or not isinstance(probe.get('rects'), list):
        raise RuntimeError('Screenshot blocked: sensitive control inspection returned invalid geometry')
    uninspected = probe.get('uninspected_iframes')
    if probe.get('complete') is not True or (isinstance(uninspected, (int, float)) and uninspected > 0):
        count = int(uninspected) if isinstance(uninspected, (int, float)) and uninspected > 0 else 0
        if count > 0:
            raise RuntimeError(
                f'Screenshot blocked: {count} visible sandboxed or cross-origin iframe(s) intersect the capture area '
                'and cannot be inspected for sensitive fields; text/AX scan preserved.'
            )
        raise RuntimeError(
            'Screenshot blocked: sensitive control inspection could not verify full frame coverage; '
            'text/AX scan preserved.'
        )

    params: dict = {'format': 'png', 'fromSurface': True}
    if full_page:
        params['captureBeyondViewport'] = True
    data = _cdp_call(driver, 'Page.captureScreenshot', params, timeout=timeout)
    b64 = data.get('data') if isinstance(data, dict) else None
    if not isinstance(b64, str) or not b64:
        raise RuntimeError('Page.captureScreenshot returned no image data')
    png_bytes = base64.b64decode(b64)
    rects = probe['rects']
    if not rects:
        return png_bytes
    size_key = 'page' if full_page else 'viewport'
    css_dims = probe.get(size_key) or probe.get('viewport') or (0.0, 0.0)
    css_w = float(css_dims[0]) if isinstance(css_dims, (list, tuple)) and len(css_dims) >= 2 else 0.0
    css_h = float(css_dims[1]) if isinstance(css_dims, (list, tuple)) and len(css_dims) >= 2 else 0.0
    dpr = float(probe.get('dpr') or 1.0)
    try:
        return redact_png_regions(png_bytes, rects, css_size=(css_w, css_h), dpr=dpr)
    except Exception as exc:
        raise RuntimeError(f'Screenshot blocked: failed to redact sensitive controls in PNG ({exc})') from exc
