"""Unified DOM target resolution (ref/selector/coordinates/active_focus) and non-activating focus guards."""
from __future__ import annotations

import json
import math

from nova.tools._web.cdp_common import (
    _CancelledAction,
    _PreDispatchError,
    _cdp_batch,
    _probe_document_state,
    _unwrap_exec,
)
from nova.tools._web.cdp_scripts import _FOCUS_EDIT_HELPERS_JS


def _require_finite_number(val, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise _PreDispatchError(f'{name!r} must be a finite number, got {type(val).__name__}.')
    num = float(val)
    if not math.isfinite(num):
        raise _PreDispatchError(f'{name!r} must be a finite number.')
    return num


def _parse_target_spec(cmd: dict, *, allow_none: bool = False) -> tuple[str, dict] | None:
    """Strictly parse and validate target keys (ref / selector / x+y), rejecting ambiguity or invalid types."""
    has_ref = 'ref' in cmd
    has_selector = 'selector' in cmd
    has_x = 'x' in cmd
    has_y = 'y' in cmd
    has_coords = has_x or has_y

    modes: list[str] = []
    if has_ref:
        modes.append('ref')
    if has_selector:
        modes.append('selector')
    if has_coords:
        modes.append('coordinates')

    if len(modes) > 1:
        raise _PreDispatchError(
            f'Conflicting target parameters ({", ".join(modes)}); specify at most one of ref, selector, or x/y coordinates.'
        )
    if not modes:
        if allow_none:
            return None
        raise _PreDispatchError('Action requires ref, selector, or x/y coordinates.')

    mode = modes[0]
    if mode == 'ref':
        raw_ref = cmd['ref']
        if not isinstance(raw_ref, str) or not raw_ref.strip().lstrip('@'):
            raise _PreDispatchError('Target ref must be a non-empty string.')
        return ('ref', {'raw_ref': raw_ref, 'ref': raw_ref.strip().lstrip('@')})
    if mode == 'selector':
        raw_sel = cmd['selector']
        if not isinstance(raw_sel, str) or not raw_sel.strip():
            raise _PreDispatchError('Target selector must be a non-empty string.')
        return ('selector', {'selector': raw_sel.strip()})
    if not (has_x and has_y):
        raise _PreDispatchError('Coordinate target requires both finite x and y values.')
    fx = _require_finite_number(cmd['x'], 'x')
    fy = _require_finite_number(cmd['y'], 'y')
    return ('coordinates', {'x': fx, 'y': fy})


def _quad_center(quad) -> tuple[float, float] | None:
    if not isinstance(quad, (list, tuple)) or len(quad) < 8:
        return None
    xs = [float(quad[i]) for i in (0, 2, 4, 6)]
    ys = [float(quad[i]) for i in (1, 3, 5, 7)]
    width = max(xs) - min(xs)
    height = max(ys) - min(ys)
    if width <= 0 or height <= 0:
        return None
    return (sum(xs) / 4.0, sum(ys) / 4.0)


def _resolve_selector_point(
    driver,
    selector: str,
    *,
    verify_hit: bool = True,
    require_editable: bool = False,
    require_focusable: bool = False,
    target_token: str | None = None,
    before_token: str | None = None,
    meta_out: dict | None = None,
    timeout: float = 15,
) -> tuple[float, float]:
    verify_flag = 'true' if verify_hit else 'false'
    editable_flag = 'true' if require_editable else 'false'
    focusable_flag = 'true' if require_focusable else 'false'
    token_lit = json.dumps(target_token or '')
    before_lit = json.dumps(before_token or '')
    js = (
        f"(() => {{\n{_FOCUS_EDIT_HELPERS_JS}\n"
        f"  const sel = {json.dumps(selector)};\n"
        f"  const tok = {token_lit};\n"
        f"  const beforeTok = {before_lit};\n"
        r"""  const find = (root) => {
    let hit = null;
    try { hit = root.querySelector(sel); } catch (_) { return { error: 'Invalid CSS selector: ' + sel }; }
    if (hit) return { el: hit };
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) {
        const nested = find(el.shadowRoot);
        if (nested && (nested.el || nested.error)) return nested;
      }
    }
    return null;
  };
  const res = find(document);
  if (res && res.error) return res;
  if (!res || !res.el) return { error: 'Element not found for selector: ' + sel };
  let el = res.el;
  if (el.scrollIntoView) el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  let directFocusable = isElementNativelyFocusable(el);
"""
        f"  if ({editable_flag}) {{\n"
        "    const ed = checkEditableTarget(el, false);\n"
        "    if (!ed.editable) return { error: ed.reason };\n"
        "    if (ed.direct === false) directFocusable = false;\n"
        "  }\n"
        f"  if ({focusable_flag}) {{\n"
        "    const foc = checkFocusableTarget(el, false);\n"
        "    if (!foc.focusable) return { error: foc.reason };\n"
        "    if (foc.el) el = foc.el;\n"
        "    directFocusable = Boolean(foc.direct);\n"
        "  }\n"
        f"  const hitRes = verifyTargetHit(el, {verify_flag});\n"
        "  if (hitRes && !hitRes.error && !hitRes.occluded) {\n"
        "    hitRes.direct_focusable = directFocusable;\n"
        "    hitRes.was_focused = isFocusOwnedByTarget(el, deepActiveElement(_topDoc()));\n"
        "    if (beforeTok) storeBeforeValue(beforeTok, el);\n"
        "    if (tok) {\n"
        "      if (!(window.__novaActionTargets instanceof Map)) window.__novaActionTargets = new Map();\n"
        "      while (window.__novaActionTargets.size >= 16) {\n"
        "        const firstKey = window.__novaActionTargets.keys().next().value;\n"
        "        window.__novaActionTargets.delete(firstKey);\n"
        "      }\n"
        "      window.__novaActionTargets.set(tok, el);\n"
        "    }\n"
        "  }\n"
        "  return hitRes;\n"
        "})()"
    )
    data = _unwrap_exec(driver.execute_js(js, timeout=timeout))
    if not isinstance(data, dict):
        raise _PreDispatchError(f'Could not resolve selector {selector!r}')
    if data.get('occluded'):
        blocker = data.get('blocker') or 'another element'
        raise _PreDispatchError(
            f'Target selector {selector!r} is occluded by {blocker} at ({float(data.get("x", 0)):.1f}, {float(data.get("y", 0)):.1f}); '
            're-run web_scan(view="ax") before retrying.'
        )
    if data.get('error'):
        raise _PreDispatchError(str(data['error']))
    if meta_out is not None:
        if 'direct_focusable' in data:
            meta_out['direct_focusable'] = bool(data['direct_focusable'])
        if 'was_focused' in data:
            meta_out['was_focused'] = bool(data['was_focused'])
    return float(data['x']), float(data['y'])


def _resolve_coordinate_point(
    driver,
    x: float,
    y: float,
    *,
    require_editable: bool = False,
    require_focusable: bool = False,
    target_token: str,
    before_token: str | None = None,
    meta_out: dict | None = None,
    timeout: float = 15,
) -> tuple[float, float]:
    """Resolve the concrete DOM control at viewport coordinates (x, y) and pin its identity before keyboard input."""
    editable_flag = 'true' if require_editable else 'false'
    focusable_flag = 'true' if require_focusable else 'false'
    token_lit = json.dumps(target_token)
    before_lit = json.dumps(before_token or '')
    js = (
        f"(() => {{\n{_FOCUS_EDIT_HELPERS_JS}\n"
        f"  const px = {json.dumps(float(x))};\n"
        f"  const py = {json.dumps(float(y))};\n"
        f"  const tok = {token_lit};\n"
        f"  const beforeTok = {before_lit};\n"
        r"""  const resolved = deepElementAtViewportPoint(px, py);
  if (resolved.error) return resolved;
  const hit = resolved.el;
  let target = hit;
  let directFocusable = isElementNativelyFocusable(target);
"""
        f"  if ({editable_flag}) {{\n"
        r"""    let ed = checkEditableTarget(target, false);
    if (!ed.editable) {
      let alt = null;
      try {
        const lbl = hit.closest ? hit.closest('label') : null;
        if (lbl && lbl.control) alt = lbl.control;
      } catch (_) {}
      if (!alt) {
        try {
          alt = hit.closest ? hit.closest('[role="textbox"],[role="searchbox"],[role="combobox"],[role="spinbutton"]') : null;
        } catch (_) {}
      }
      if (alt) {
        target = alt;
        ed = checkEditableTarget(target, false);
      }
    }
    if (!ed.editable) {
      return { error: ed.reason + '; re-run web_scan(view="ax") and use ref.' };
    }
    if (target.tagName === 'LABEL' && target.control) target = target.control;
    directFocusable = isElementNativelyFocusable(target) && ed.direct !== false;
  }
"""
        f"  if ({focusable_flag}) {{\n"
        r"""    const foc = checkFocusableTarget(target, true);
    if (!foc.focusable) {
      return { error: foc.reason };
    }
    target = foc.el || target;
    directFocusable = isElementNativelyFocusable(target);
  }
  if (!target || !target.isConnected) {
    return { error: 'No actionable target found at coordinates; re-run web_scan(view="ax") and use ref.' };
  }
  const wasFocused = isFocusOwnedByTarget(target, deepActiveElement(_topDoc()));
  if (beforeTok) storeBeforeValue(beforeTok, target);
  if (!(window.__novaActionTargets instanceof Map)) window.__novaActionTargets = new Map();
  while (window.__novaActionTargets.size >= 16) {
    const firstKey = window.__novaActionTargets.keys().next().value;
    window.__novaActionTargets.delete(firstKey);
  }
  window.__novaActionTargets.set(tok, target);
  return { ok: true, x: px, y: py, direct_focusable: directFocusable, was_focused: wasFocused };
})()"""
    )
    data = _unwrap_exec(driver.execute_js(js, timeout=timeout))
    if not isinstance(data, dict):
        raise _PreDispatchError(
            f'Could not resolve actionable element at ({x:.1f}, {y:.1f}); re-run web_scan(view="ax") and use ref.'
        )
    if data.get('error'):
        raise _PreDispatchError(str(data['error']))
    if meta_out is not None:
        if 'direct_focusable' in data:
            meta_out['direct_focusable'] = bool(data['direct_focusable'])
        if 'was_focused' in data:
            meta_out['was_focused'] = bool(data['was_focused'])
    return float(data.get('x', x)), float(data.get('y', y))


def _resolve_active_focus_target(
    driver,
    *,
    target_token: str,
    before_token: str | None = None,
    meta_out: dict | None = None,
    timeout: float = 15,
) -> tuple[float, float] | None:
    """Resolve and pin the currently focused editable DOM control before targetless fill/type."""
    token_lit = json.dumps(target_token)
    before_lit = json.dumps(before_token or '')
    js = (
        f"(() => {{\n{_FOCUS_EDIT_HELPERS_JS}\n"
        f"  const tok = {token_lit};\n"
        f"  const beforeTok = {before_lit};\n"
        r"""  const resolved = resolveDeepActiveTarget(_topDoc());
  if (resolved.error) return resolved;
  const active = resolved.el;
  const ed = checkEditableTarget(active, true);
  if (!ed.editable) {
    return { error: ed.reason + '; pass ref, selector, or coordinates to target an editable control.' };
  }
  if (!active || !active.isConnected) {
    return { error: 'Focused control is detached from DOM; pass ref, selector, or coordinates.' };
  }
  if (beforeTok) storeBeforeValue(beforeTok, active);
  if (!(window.__novaActionTargets instanceof Map)) window.__novaActionTargets = new Map();
  while (window.__novaActionTargets.size >= 16) {
    const firstKey = window.__novaActionTargets.keys().next().value;
    window.__novaActionTargets.delete(firstKey);
  }
  window.__novaActionTargets.set(tok, active);
  const pos = verifyTargetHit(active, false);
  const out = { ok: true, direct_focusable: isElementNativelyFocusable(active), was_focused: true };
  if (pos && pos.ok && typeof pos.x === 'number' && typeof pos.y === 'number') {
    out.x = pos.x;
    out.y = pos.y;
  }
  return out;
})()"""
    )
    data = _unwrap_exec(driver.execute_js(js, timeout=timeout))
    if not isinstance(data, dict):
        raise _PreDispatchError(
            'Could not resolve currently focused editable control; pass ref, selector, or coordinates.'
        )
    if data.get('error'):
        raise _PreDispatchError(str(data['error']))
    if meta_out is not None:
        meta_out['target_mode'] = 'active_focus'
        meta_out['direct_focusable'] = bool(data.get('direct_focusable', True))
        meta_out['was_focused'] = True
    if 'x' in data and 'y' in data:
        return float(data['x']), float(data['y'])
    return None


def _resolve_backend_node_point(
    driver,
    backend_node_id: int,
    *,
    verify_hit: bool = True,
    require_editable: bool = False,
    require_focusable: bool = False,
    before_token: str | None = None,
    meta_out: dict | None = None,
    timeout: float = 15,
) -> tuple[float, float]:
    verify_flag = 'true' if verify_hit else 'false'
    editable_flag = 'true' if require_editable else 'false'
    focusable_flag = 'true' if require_focusable else 'false'
    before_lit = json.dumps(before_token or '')
    fn_decl = (
        'function() {\n'
        + _FOCUS_EDIT_HELPERS_JS
        + f'  const beforeTok = {before_lit};\n'
        + '  const target = (this && this.nodeType === 1) ? this : (this && this.parentElement ? this.parentElement : null);\n'
        + '  if (!target) return { error: "Element is not attached to DOM" };\n'
        + '  if (target.scrollIntoView) target.scrollIntoView({block:"center", inline:"center", behavior:"instant"});\n'
        + '  let directFocusable = isElementNativelyFocusable(target);\n'
        + f'  if ({editable_flag}) {{\n'
        + '    const ed = checkEditableTarget(target, false);\n'
        + '    if (!ed.editable) return { error: ed.reason };\n'
        + '    if (ed.direct === false) directFocusable = false;\n'
        + '  }\n'
        + f'  if ({focusable_flag}) {{\n'
        + '    const foc = checkFocusableTarget(target, false);\n'
        + '    if (!foc.focusable) return { error: foc.reason };\n'
        + '    directFocusable = Boolean(foc.direct);\n'
        + '  }\n'
        + f'  const hitRes = verifyTargetHit(target, {verify_flag});\n'
        + '  if (hitRes && !hitRes.error && !hitRes.occluded) {\n'
        + '    hitRes.direct_focusable = directFocusable;\n'
        + '    hitRes.was_focused = isFocusOwnedByTarget(target, deepActiveElement(_topDoc()));\n'
        + '    if (beforeTok) storeBeforeValue(beforeTok, target);\n'
        + '  }\n'
        + '  return hitRes;\n'
        + '}'
    )
    quad_center: tuple[float, float] | None = None
    try:
        results = _cdp_batch(driver, [
            {'cmd': 'cdp', 'method': 'DOM.enable'},
            {'cmd': 'cdp', 'method': 'DOM.scrollIntoViewIfNeeded', 'params': {'backendNodeId': backend_node_id}},
            {'cmd': 'cdp', 'method': 'DOM.getContentQuads', 'params': {'backendNodeId': backend_node_id}},
            {'cmd': 'cdp', 'method': 'DOM.resolveNode', 'params': {'backendNodeId': backend_node_id}},
            {
                'cmd': 'cdp',
                'method': 'Runtime.callFunctionOn',
                'params': {
                    'objectId': '$3.object.objectId',
                    'functionDeclaration': fn_decl,
                    'returnByValue': True,
                },
            },
        ], timeout=timeout)
    except _CancelledAction:
        raise
    except Exception as exc:
        raise _PreDispatchError(
            f'Element backendNodeId={backend_node_id} could not be resolved ({exc}); call web_scan(view="ax") to refresh refs.'
        ) from exc

    if isinstance(results, list) and len(results) >= 3 and isinstance(results[2], dict):
        for quad in results[2].get('quads') or ():
            center = _quad_center(quad)
            if center is not None:
                quad_center = center
                break

    val = (
        results[4].get('result', {}).get('value')
        if isinstance(results, list) and len(results) >= 5 and isinstance(results[4], dict)
        else None
    )
    if not isinstance(val, dict):
        raise _PreDispatchError(
            'Element could not be resolved or verified (page may have changed; re-run web_scan with view="ax")'
        )
    if val.get('occluded'):
        blocker = val.get('blocker') or 'another element'
        raise _PreDispatchError(
            f'Target element is occluded by {blocker} at ({float(val.get("x", 0)):.1f}, {float(val.get("y", 0)):.1f}); '
            're-run web_scan(view="ax") before retrying.'
        )
    if val.get('error'):
        raise _PreDispatchError(str(val['error']))
    if meta_out is not None:
        if 'direct_focusable' in val:
            meta_out['direct_focusable'] = bool(val['direct_focusable'])
        if 'was_focused' in val:
            meta_out['was_focused'] = bool(val['was_focused'])
    if 'x' in val and 'y' in val:
        return float(val['x']), float(val['y'])
    if quad_center is not None:
        return quad_center
    raise _PreDispatchError('Element could not be resolved (page may have changed; re-run web_scan with view="ax")')


def _focus_target_non_activating(
    driver,
    *,
    backend_node_id: int | None = None,
    target_token: str | None = None,
    direct_focusable: bool = True,
    timeout: float = 10,
) -> None:
    """Focus the resolved target element without synthesizing mouse clicks (avoids activating buttons/checkboxes/links)."""
    if backend_node_id is not None and direct_focusable:
        try:
            _cdp_batch(driver, [
                {'cmd': 'cdp', 'method': 'DOM.enable'},
                {'cmd': 'cdp', 'method': 'DOM.focus', 'params': {'backendNodeId': backend_node_id}},
            ], timeout=timeout)
            return
        except _CancelledAction:
            raise
        except Exception as exc:
            msg = str(exc)
            if 'not focusable' in msg.lower() or 'could not find node' in msg.lower():
                raise _PreDispatchError(
                    f'Target element cannot be focused without clicking ({msg}); use action="click" explicitly if you intend to activate it.'
                ) from exc
            raise

    if backend_node_id is not None:
        fn_decl = (
            'function() {\n'
            + _FOCUS_EDIT_HELPERS_JS
            + '  const target = (this && this.nodeType === 1) ? this : (this && this.parentElement ? this.parentElement : null);\n'
            + '  return focusTargetNonActivating(target);\n'
            + '}'
        )
        results = _cdp_batch(driver, [
            {'cmd': 'cdp', 'method': 'DOM.enable'},
            {'cmd': 'cdp', 'method': 'DOM.resolveNode', 'params': {'backendNodeId': backend_node_id}},
            {
                'cmd': 'cdp',
                'method': 'Runtime.callFunctionOn',
                'params': {
                    'objectId': '$1.object.objectId',
                    'functionDeclaration': fn_decl,
                    'returnByValue': True,
                },
            },
        ], timeout=timeout)
        val = (
            results[2].get('result', {}).get('value')
            if isinstance(results, list) and len(results) >= 3 and isinstance(results[2], dict)
            else None
        )
        if isinstance(val, dict) and val.get('error'):
            raise _PreDispatchError(str(val['error']))
        return

    if target_token:
        js = (
            f"(() => {{\n{_FOCUS_EDIT_HELPERS_JS}\n"
            f"  const tok = {json.dumps(target_token)};\n"
            "  const target = (window.__novaActionTargets instanceof Map) ? window.__novaActionTargets.get(tok) : null;\n"
            "  return focusTargetNonActivating(target);\n"
            "})()"
        )
        val = _unwrap_exec(driver.execute_js(js, timeout=timeout))
        if isinstance(val, dict) and val.get('error'):
            raise _PreDispatchError(str(val['error']))
        return

    raise _PreDispatchError('Target identity unavailable for non-activating focus')


def _verify_target_focus(
    driver,
    *,
    backend_node_id: int | None = None,
    target_token: str | None = None,
    require_editable: bool = True,
    expected_text: str | None = None,
    verify_mode: str | None = None,
    before_token: str | None = None,
    move_caret_to_end: bool = False,
    require_full_selection: bool = False,
    timeout: float = 10,
) -> dict:
    """Verify deep activeElement still belongs to the resolved target DOM node."""
    editable_flag = 'true' if require_editable else 'false'
    expected_lit = json.dumps(expected_text) if expected_text is not None else 'null'
    mode_lit = json.dumps(verify_mode) if verify_mode else 'null'
    before_lit = json.dumps(before_token) if before_token else 'null'
    caret_flag = 'true' if move_caret_to_end else 'false'
    full_sel_flag = 'true' if require_full_selection else 'false'
    if backend_node_id is not None:
        fn_decl = (
            'function() {\n'
            + _FOCUS_EDIT_HELPERS_JS
            + '  const target = (this && this.nodeType === 1) ? this : (this && this.parentElement ? this.parentElement : null);\n'
            + f'  return checkFocusState(target, {editable_flag}, {expected_lit}, {mode_lit}, {before_lit}, {caret_flag}, {full_sel_flag});\n'
            + '}'
        )
        results = _cdp_batch(driver, [
            {'cmd': 'cdp', 'method': 'DOM.enable'},
            {'cmd': 'cdp', 'method': 'DOM.resolveNode', 'params': {'backendNodeId': backend_node_id}},
            {
                'cmd': 'cdp',
                'method': 'Runtime.callFunctionOn',
                'params': {
                    'objectId': '$1.object.objectId',
                    'functionDeclaration': fn_decl,
                    'returnByValue': True,
                },
            },
        ], timeout=timeout)
        val = (
            results[2].get('result', {}).get('value')
            if isinstance(results, list) and len(results) >= 3 and isinstance(results[2], dict)
            else None
        )
        if not isinstance(val, dict):
            return {'ok': False, 'owned': False, 'reason': 'Could not verify target focus ownership'}
        return val
    if target_token:
        js = (
            f"(() => {{\n{_FOCUS_EDIT_HELPERS_JS}\n"
            f"  const tok = {json.dumps(target_token)};\n"
            "  const target = (window.__novaActionTargets instanceof Map) ? window.__novaActionTargets.get(tok) : null;\n"
            f"  return checkFocusState(target, {editable_flag}, {expected_lit}, {mode_lit}, {before_lit}, {caret_flag}, {full_sel_flag});\n"
            "})()"
        )
        val = _unwrap_exec(driver.execute_js(js, timeout=timeout))
        if not isinstance(val, dict):
            return {'ok': False, 'owned': False, 'reason': 'Could not verify target focus ownership'}
        return val
    return {'ok': False, 'owned': False, 'reason': 'Target identity unavailable for focus verification'}


def _release_action_state(driver, target_token: str | None, before_token: str | None = None) -> None:
    if not target_token and not before_token:
        return
    parts: list[str] = []
    if target_token:
        parts.append(
            f"if (window.__novaActionTargets instanceof Map) window.__novaActionTargets.delete({json.dumps(target_token)});"
        )
    if before_token:
        parts.append(
            f"if (window.__novaActionBeforeValues instanceof Map) window.__novaActionBeforeValues.delete({json.dumps(before_token)});"
        )
    js = '(() => { ' + ' '.join(parts) + ' return true; })()'
    try:
        driver.execute_js(js, timeout=3)
    except Exception:
        pass


def _verify_ref_document(driver, raw_ref: str, entry: dict, *, timeout: float = 10) -> None:
    expected_token = entry.get('document_token')
    if not expected_token:
        return
    cur = _probe_document_state(driver, create_token=False, timeout=min(timeout, 10))
    if not isinstance(cur, dict):
        raise _PreDispatchError(
            f'Could not verify current document for ref {raw_ref!r}; call web_scan(view="ax") to refresh refs.'
        )
    if str(cur.get('token') or '') != str(expected_token):
        raise _PreDispatchError(
            f'Stale element ref {raw_ref!r}: document navigated or reloaded since last scan; '
            'call web_scan(view="ax") to refresh refs.'
        )


def _resolve_target(
    driver,
    cmd: dict,
    ref_map: dict[str, dict],
    *,
    verify_hit: bool = True,
    require_editable: bool = False,
    require_focusable: bool = False,
    target_token: str | None = None,
    before_token: str | None = None,
    resolve_coords: bool = False,
    meta_out: dict | None = None,
    timeout: float = 15,
) -> tuple[float, float, int | None]:
    parsed = _parse_target_spec(cmd, allow_none=False)
    assert parsed is not None
    mode, spec = parsed
    if mode == 'coordinates':
        if meta_out is not None:
            meta_out['target_mode'] = 'coordinates'
        fx, fy = spec['x'], spec['y']
        if resolve_coords:
            if not target_token:
                raise _PreDispatchError('Internal error: missing target token for coordinate resolution.')
            x, y = _resolve_coordinate_point(
                driver,
                fx,
                fy,
                require_editable=require_editable,
                require_focusable=require_focusable,
                target_token=target_token,
                before_token=before_token,
                meta_out=meta_out,
                timeout=timeout,
            )
            return x, y, None
        return fx, fy, None
    if mode == 'ref':
        raw_ref = spec['raw_ref']
        ref = spec['ref']
        if meta_out is not None:
            meta_out['target_mode'] = 'ref'
        entry = ref_map.get(ref)
        if not isinstance(entry, dict):
            raise _PreDispatchError(f'Unknown element ref {raw_ref!r} for current tab; call web_scan(view="ax") to refresh refs.')
        _verify_ref_document(driver, raw_ref, entry, timeout=timeout)
        if entry.get('backend_node_id') is not None:
            bid = int(entry['backend_node_id'])
            x, y = _resolve_backend_node_point(
                driver,
                bid,
                verify_hit=verify_hit,
                require_editable=require_editable,
                require_focusable=require_focusable,
                before_token=before_token,
                meta_out=meta_out,
                timeout=timeout,
            )
            return x, y, bid
        if entry.get('selector'):
            x, y = _resolve_selector_point(
                driver,
                str(entry['selector']),
                verify_hit=verify_hit,
                require_editable=require_editable,
                require_focusable=require_focusable,
                target_token=target_token,
                before_token=before_token,
                meta_out=meta_out,
                timeout=timeout,
            )
            return x, y, None
        raise _PreDispatchError(f'Ref {raw_ref!r} has no locator')
    selector = spec['selector']
    if meta_out is not None:
        meta_out['target_mode'] = 'selector'
    x, y = _resolve_selector_point(
        driver,
        selector,
        verify_hit=verify_hit,
        require_editable=require_editable,
        require_focusable=require_focusable,
        target_token=target_token,
        before_token=before_token,
        meta_out=meta_out,
        timeout=timeout,
    )
    return x, y, None
