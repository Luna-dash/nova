"""Semantic CDP browser actions (click, hover, fill/type, press, scroll, dialog, wait_for, monitor)."""
from __future__ import annotations

import json
import time

from nova.tools._web.cdp_common import (
    _CancelledAction,
    _PostDispatchActionError,
    _PreDispatchError,
    _cdp_batch,
    _cdp_call,
    _unwrap_exec,
    _wait_cancel,
)
from nova.tools._web.cdp_scripts import _INJECT_MONITOR_JS
from nova.tools._web.cdp_targeting import (
    _focus_target_non_activating,
    _parse_target_spec,
    _release_action_state,
    _require_finite_number,
    _resolve_active_focus_target,
    _resolve_target,
    _verify_target_focus,
)


def _require_bool(cmd: dict, key: str, *, default: bool) -> bool:
    if key not in cmd:
        return default
    val = cmd[key]
    if not isinstance(val, bool):
        raise _PreDispatchError(f'{key!r} must be a boolean (true or false), got {type(val).__name__}.')
    return val

_READ_ONLY_ACTIONS = frozenset({
    'wait_for', 'monitor_start', 'monitor_read', 'monitor_stop', 'dialog',
})

_MODIFIER_BITS = {
    'alt': 1,
    'control': 2,
    'ctrl': 2,
    'meta': 4,
    'cmd': 4,
    'command': 4,
    'win': 4,
    'shift': 8,
}

# Standard named keys -> (key, code, windowsVirtualKeyCode, text)
_KEY_DEFS = {
    'enter': ('Enter', 'Enter', 13, '\r'),
    'return': ('Enter', 'Enter', 13, '\r'),
    'tab': ('Tab', 'Tab', 9, ''),
    'escape': ('Escape', 'Escape', 27, ''),
    'esc': ('Escape', 'Escape', 27, ''),
    'backspace': ('Backspace', 'Backspace', 8, ''),
    'delete': ('Delete', 'Delete', 46, ''),
    'del': ('Delete', 'Delete', 46, ''),
    'space': (' ', 'Space', 32, ' '),
    ' ': (' ', 'Space', 32, ' '),
    'arrowup': ('ArrowUp', 'ArrowUp', 38, ''),
    'up': ('ArrowUp', 'ArrowUp', 38, ''),
    'arrowdown': ('ArrowDown', 'ArrowDown', 40, ''),
    'down': ('ArrowDown', 'ArrowDown', 40, ''),
    'arrowleft': ('ArrowLeft', 'ArrowLeft', 37, ''),
    'left': ('ArrowLeft', 'ArrowLeft', 37, ''),
    'arrowright': ('ArrowRight', 'ArrowRight', 39, ''),
    'right': ('ArrowRight', 'ArrowRight', 39, ''),
    'home': ('Home', 'Home', 36, ''),
    'end': ('End', 'End', 35, ''),
    'pageup': ('PageUp', 'PageUp', 33, ''),
    'pagedown': ('PageDown', 'PageDown', 34, ''),
    'insert': ('Insert', 'Insert', 45, ''),
    **{f'f{i}': (f'F{i}', f'F{i}', 111 + i, '') for i in range(1, 13)},
}


def _parse_key_spec(key_spec: str, extra_modifiers=None) -> tuple[str, str, int, str, int]:
    """Parse key combination like 'Ctrl+Shift+A' or 'Enter' into CDP Input.dispatchKeyEvent fields."""
    if not isinstance(key_spec, str) or not key_spec.strip():
        raise _PreDispatchError('press action requires a non-empty key')
    tokens = [t.strip() for t in key_spec.split('+') if t.strip()]
    if not tokens:
        raise _PreDispatchError('press action requires a non-empty key')
    modifiers = 0
    if extra_modifiers is not None:
        if not isinstance(extra_modifiers, (list, tuple)):
            raise _PreDispatchError(f"'modifiers' must be a list of modifier names, got {type(extra_modifiers).__name__}.")
        for m in extra_modifiers:
            if not isinstance(m, str) or not m.strip():
                raise _PreDispatchError('Each modifier must be a non-empty string.')
            bit = _MODIFIER_BITS.get(m.strip().lower())
            if bit is None:
                raise _PreDispatchError(f'Unknown modifier key: {m!r}')
            modifiers |= bit
    for tok in tokens[:-1]:
        bit = _MODIFIER_BITS.get(tok.lower())
        if bit is None:
            raise _PreDispatchError(f'Unknown modifier key: {tok!r}')
        modifiers |= bit
    main = tokens[-1]
    lower = main.lower()
    if lower in _KEY_DEFS:
        key, code, vk, text = _KEY_DEFS[lower]
        if modifiers & (2 | 4):  # Ctrl/Meta suppresses char text
            text = ''
        return key, code, vk, text, modifiers
    if len(main) == 1:
        ch = main
        upper = ch.upper()
        if 'A' <= upper <= 'Z':
            code = f'Key{upper}'
            vk = ord(upper)
            if ch.isupper() and not (modifiers & 8):
                modifiers |= 8
        elif '0' <= ch <= '9':
            code = f'Digit{ch}'
            vk = ord(ch)
        else:
            code = ''
            vk = ord(ch)
        text = '' if (modifiers & (2 | 4)) else ch
        return ch, code, vk, text, modifiers
    raise _PreDispatchError(f'Unsupported key: {main!r}')


def _key_events(key: str, code: str, vk: int, text: str, modifiers: int) -> list[dict]:
    base = {'key': key, 'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk, 'modifiers': modifiers}
    if code:
        base['code'] = code
    cmds = [{'cmd': 'cdp', 'method': 'Input.dispatchKeyEvent', 'params': {'type': 'rawKeyDown', **base}}]
    if text:
        cmds.append({'cmd': 'cdp', 'method': 'Input.dispatchKeyEvent', 'params': {'type': 'char', 'text': text, 'unmodifiedText': text, **base}})
    cmds.append({'cmd': 'cdp', 'method': 'Input.dispatchKeyEvent', 'params': {'type': 'keyUp', **base}})
    return cmds


def _is_unknown_monitor_cmd_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return 'unknown cmd' in msg and 'cdp_monitor' in msg


def _run_monitor_action(driver, action: str, cmd: dict, *, timeout: float = 15) -> dict:
    method = action.removeprefix('monitor_')
    ext_payload: dict = {'cmd': 'cdp_monitor', 'method': method}
    if method == 'start':
        ext_payload['allRequests'] = _require_bool(cmd, 'all_requests', default=False)
    elif method == 'read':
        if cmd.get('limit') is not None:
            ext_payload['limit'] = int(_require_finite_number(cmd['limit'], 'limit'))
        if 'clear' in cmd:
            ext_payload['clear'] = _require_bool(cmd, 'clear', default=False)
        if cmd.get('kind') in ('all', 'console', 'network'):
            ext_payload['kind'] = cmd['kind']
    try:
        res = _unwrap_exec(driver.execute_js(json.dumps(ext_payload, ensure_ascii=False), timeout=timeout))
        if isinstance(res, dict):
            res.setdefault('mode', 'cdp')
            return res
        return {'mode': 'cdp', 'data': res}
    except Exception as exc:
        if not _is_unknown_monitor_cmd_error(exc):
            raise
        # Legacy GA extension detected -> smooth downgrade to injected page hook.
        if method == 'start':
            all_reqs = 'true' if cmd.get('all_requests', False) else 'false'
            data = _unwrap_exec(driver.execute_js(f'({_INJECT_MONITOR_JS})({all_reqs})', timeout=timeout))
            result = dict(data) if isinstance(data, dict) else {'active': True, 'mode': 'injected_fallback'}
            result['note'] = (
                'Connected extension does not support native cdp_monitor; '
                'using injected page hook (load NOVA WebLink extension for full DevTools Network/CORS/404 capture).'
            )
            return result
        if method == 'read':
            limit = int(cmd.get('limit', 50))
            clear = 'true' if cmd.get('clear', False) else 'false'
            kind = json.dumps(str(cmd.get('kind') or 'all'))
            js = f'window.__novaMonitor ? window.__novaMonitor.read({limit}, {clear}, {kind}) : {{mode: "injected_fallback", active: false, console: [], network: []}}'
            data = _unwrap_exec(driver.execute_js(js, timeout=timeout))
            return dict(data) if isinstance(data, dict) else {'mode': 'injected_fallback', 'console': [], 'network': []}
        js = 'window.__novaMonitor ? window.__novaMonitor.stop() : {mode: "injected_fallback", stopped: true}'
        data = _unwrap_exec(driver.execute_js(js, timeout=timeout))
        return dict(data) if isinstance(data, dict) else {'mode': 'injected_fallback', 'stopped': True}


def _run_wait_for(driver, cmd: dict, *, cancel_event=None) -> dict:
    selector = cmd.get('selector')
    text = cmd.get('text')
    if not (isinstance(selector, str) and selector.strip()) and not (isinstance(text, str) and text.strip()):
        raise ValueError('wait_for requires selector and/or text')
    state = str(cmd.get('state') or 'visible').strip().lower()
    if state not in ('visible', 'hidden', 'attached'):
        raise ValueError(f'Unsupported wait_for state: {state!r} (expected visible|hidden|attached)')
    wait_timeout = float(cmd.get('timeout', 10.0))
    wait_timeout = max(0.5, min(60.0, wait_timeout))
    check_js = f"""(() => {{
      const sel = {json.dumps(selector.strip() if isinstance(selector, str) else '')};
      const txt = {json.dumps(text.strip() if isinstance(text, str) else '')};
      const state = {json.dumps(state)};
      const find = (root) => {{
        if (!sel) return null;
        let hit = null;
        try {{ hit = root.querySelector(sel); }} catch (_) {{ return {{ invalid: true }}; }}
        if (hit) return {{ el: hit }};
        for (const el of root.querySelectorAll('*')) {{
          if (el.shadowRoot) {{
            const nested = find(el.shadowRoot);
            if (nested && (nested.el || nested.invalid)) return nested;
          }}
        }}
        return null;
      }};
      let elOk = true;
      if (sel) {{
        const found = find(document);
        if (found && found.invalid) return {{ error: 'Invalid selector: ' + sel }};
        const el = found ? found.el : null;
        if (state === 'attached') elOk = !!el;
        else if (state === 'visible') {{
          if (!el) elOk = false;
          else {{
            const st = window.getComputedStyle(el);
            const r = el.getBoundingClientRect();
            elOk = st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity) > 0 && r.width > 0 && r.height > 0;
          }}
        }} else {{
          if (!el) elOk = true;
          else {{
            const st = window.getComputedStyle(el);
            const r = el.getBoundingClientRect();
            elOk = st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) <= 0 || r.width <= 0 || r.height <= 0;
          }}
        }}
      }}
      let txtOk = true;
      if (txt) {{
        const bodyText = (document.body && document.body.innerText) || '';
        const present = bodyText.includes(txt);
        txtOk = state === 'hidden' ? !present : present;
      }}
      return {{ matched: elOk && txtOk }};
    }})()"""
    started = time.monotonic()
    deadline = started + wait_timeout
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return {'matched': False, 'cancelled': True, 'elapsed_ms': int((time.monotonic() - started) * 1000)}
        res = _unwrap_exec(driver.execute_js(check_js, timeout=5))
        if isinstance(res, dict) and res.get('error'):
            raise ValueError(str(res['error']))
        if isinstance(res, dict) and res.get('matched'):
            return {'matched': True, 'state': state, 'elapsed_ms': int((time.monotonic() - started) * 1000)}
        if time.monotonic() >= deadline:
            raise TimeoutError(f'wait_for timed out after {wait_timeout:.1f}s waiting for state={state}')
        _wait_cancel(cancel_event, 0.25)


def _value_block_reason(state: dict | None, *, will_submit: bool) -> str | None:
    """Return block category if post-write state must abort; None to proceed."""
    if not isinstance(state, dict):
        return 'unverifiable' if will_submit else None
    vm = state.get('value_match')
    matches = state.get('value_matches')
    if vm == 'mismatch' or (vm is None and matches is False):
        return 'mismatch'
    if will_submit:
        if vm == 'exact' and matches is True:
            return None
        if vm == 'formatted':
            return 'formatted'
        return 'unverifiable'
    return None


def _value_mismatch_messages(
    requested_len: int,
    state: dict,
    *,
    stopped_before_submit: bool,
    reason_kind: str,
) -> tuple[str, str]:
    actual_len = (
        int(state['value_length'])
        if isinstance(state.get('value_length'), (int, float)) and not state.get('sensitive')
        else None
    )
    len_info = f' (requested {requested_len} chars, actual {actual_len} chars)' if actual_len is not None else ''
    if reason_kind == 'unverifiable':
        return (
            'Target value could not be reliably verified after editing; stopped before submit. '
            'Inspect the field and dispatch Enter or click Submit explicitly if correct; do not blindly replay.',
            'Input stages already ran, but this control cannot be verified for an exact value match; '
            'automatic submit was aborted. Inspect the field before submitting explicitly and do not replay the whole action.',
        )
    if reason_kind == 'formatted':
        return (
            f'Target value was reformatted by the page{len_info} and cannot be proven semantically identical; '
            'stopped before submit. Inspect the field before continuing; do not blindly replay.',
            'Input stages already ran, and the field applied display formatting that cannot be proven '
            'semantically identical; automatic submit was aborted. Inspect the field before continuing '
            'and do not replay the whole action.',
        )
    if stopped_before_submit:
        return (
            f'Target value did not match requested text{len_info}; stopped before submit. '
            'Inspect the field before continuing; do not blindly replay.',
            'Input stages already ran, but the verified field value did not match the request; '
            'automatic submit was aborted. Inspect the field before continuing and do not replay the whole action.',
        )
    return (
        f'Target value did not match requested text{len_info}. '
        'Inspect the field before continuing; do not blindly replay.',
        'Input stages already ran, but the verified field value did not match the request. '
        'Inspect the field before continuing and do not replay the whole action.',
    )


def _dispatch_click(driver, action: str, cmd: dict, ref_map: dict[str, dict], *, timeout: float) -> dict:
    x, y, bid = _resolve_target(driver, cmd, ref_map, verify_hit=True, timeout=timeout)
    button = 'right' if action == 'right_click' else 'left'
    batch = [
        {'cmd': 'cdp', 'method': 'Input.dispatchMouseEvent', 'params': {'type': 'mouseMoved', 'x': x, 'y': y, 'button': 'none'}},
        {'cmd': 'cdp', 'method': 'Input.dispatchMouseEvent', 'params': {'type': 'mousePressed', 'x': x, 'y': y, 'button': button, 'clickCount': 1}},
        {'cmd': 'cdp', 'method': 'Input.dispatchMouseEvent', 'params': {'type': 'mouseReleased', 'x': x, 'y': y, 'button': button, 'clickCount': 1}},
    ]
    if action == 'dblclick':
        batch.extend([
            {'cmd': 'cdp', 'method': 'Input.dispatchMouseEvent', 'params': {'type': 'mousePressed', 'x': x, 'y': y, 'button': button, 'clickCount': 2}},
            {'cmd': 'cdp', 'method': 'Input.dispatchMouseEvent', 'params': {'type': 'mouseReleased', 'x': x, 'y': y, 'button': button, 'clickCount': 2}},
        ])
    _cdp_batch(driver, batch, timeout=timeout)
    out = {'action': action, 'x': round(x, 1), 'y': round(y, 1)}
    if bid is not None:
        out['backend_node_id'] = bid
    return out


def _dispatch_hover(driver, cmd: dict, ref_map: dict[str, dict], *, timeout: float) -> dict:
    x, y, bid = _resolve_target(driver, cmd, ref_map, verify_hit=True, timeout=timeout)
    _cdp_call(driver, 'Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y, 'button': 'none'}, timeout=timeout)
    out = {'action': 'hover', 'x': round(x, 1), 'y': round(y, 1)}
    if bid is not None:
        out['backend_node_id'] = bid
    return out


def _dispatch_input(driver, action: str, cmd: dict, ref_map: dict[str, dict], *, timeout: float) -> dict:
    if 'text' not in cmd:
        raise _PreDispatchError(f'{action} action requires text.')
    if not isinstance(cmd['text'], str):
        raise _PreDispatchError(f'{action} action requires text to be a string, got {type(cmd["text"]).__name__}.')
    text = cmd['text']
    clear = _require_bool(cmd, 'clear', default=(action == 'fill'))
    submit = _require_bool(cmd, 'submit', default=False)
    target_spec = _parse_target_spec(cmd, allow_none=True)
    has_target = target_spec is not None
    if not clear and not text and submit:
        raise _PreDispatchError(
            f'{action} with submit=true requires clear=true or non-empty text; '
            'use action="press" with key="Enter" to submit without editing.'
        )

    # Unified target-bound input (ref / selector / coordinates / active_focus):
    # strict parameter contract -> resolve unique target -> non-activating focus
    # -> split clear (select-all + verify -> delete + verify) -> insert -> single unified submit gate.
    op_id = time.monotonic_ns()
    sel_token = f't-{op_id}'
    before_token = f'b-{op_id}' if not clear else None
    meta: dict = {}
    if has_target:
        x, y, bid = _resolve_target(
            driver,
            cmd,
            ref_map,
            verify_hit=True,
            require_editable=True,
            target_token=sel_token,
            before_token=before_token,
            resolve_coords=True,
            meta_out=meta,
            timeout=timeout,
        )
        target_mode = str(meta.get('target_mode') or target_spec[0])
        coords: tuple[float, float] | None = (round(x, 1), round(y, 1))
    else:
        pos = _resolve_active_focus_target(
            driver,
            target_token=sel_token,
            before_token=before_token,
            meta_out=meta,
            timeout=timeout,
        )
        bid = None
        target_mode = 'active_focus'
        coords = (round(pos[0], 1), round(pos[1], 1)) if pos is not None else None
    direct_focusable = bool(meta.get('direct_focusable', True))
    was_focused = bool(meta.get('was_focused', not has_target))
    used_token = sel_token if bid is None else None
    dispatched_stages: list[str] = []
    verify_mode = 'replace' if clear else 'append'

    def _base_details(stage_name: str, state: dict | None = None, *, note: str | None = None) -> dict:
        enter_dispatched = 'submit' in dispatched_stages
        details: dict = {
            'action': action,
            'target_mode': target_mode,
            'stage_failed': stage_name,
            'dispatched_stages': list(dispatched_stages),
            'cleared': 'clear' in dispatched_stages,
            'inserted': 'insert' in dispatched_stages,
            'submitted': enter_dispatched,
            'enter_dispatched': enter_dispatched,
            'chars': len(text),
            'requested_chars': len(text),
        }
        if coords is not None:
            details['x'] = coords[0]
            details['y'] = coords[1]
        if bid is not None:
            details['backend_node_id'] = bid
        if isinstance(state, dict):
            if state.get('actual_focus'):
                details['actual_focus'] = state['actual_focus']
            if state.get('value_match'):
                details['value_match'] = str(state['value_match'])
            if 'value_matches' in state:
                details['value_matches'] = bool(state['value_matches'])
            if (
                'value_length' in state
                and isinstance(state['value_length'], (int, float))
                and not state.get('sensitive')
            ):
                details['actual_chars'] = int(state['value_length'])
        if note:
            details['note'] = note
        return details

    def _guard_focus(
        stage_name: str,
        *,
        need_editable: bool,
        expected_text: str | None = None,
        check_mode: str | None = None,
        move_caret_to_end: bool = False,
        require_full_selection: bool = False,
    ) -> dict:
        state = _verify_target_focus(
            driver,
            backend_node_id=bid,
            target_token=used_token,
            require_editable=need_editable,
            expected_text=expected_text,
            verify_mode=check_mode,
            before_token=before_token,
            move_caret_to_end=move_caret_to_end,
            require_full_selection=require_full_selection,
            timeout=min(timeout, 10),
        )
        if not state.get('ok'):
            actual_stage = (
                'post_clear_selection'
                if state.get('selection_complete') is False
                else stage_name
            )
            reason = str(state.get('reason') or 'Target focus ownership verification failed')
            raise _PostDispatchActionError(reason, details=_base_details(actual_stage, state))
        return state

    def _raise_value_mismatch(
        stage_name: str,
        state: dict,
        *,
        expected_len: int,
        stopped_before_submit: bool,
        reason_kind: str = 'mismatch',
    ) -> None:
        msg, note = _value_mismatch_messages(
            expected_len, state, stopped_before_submit=stopped_before_submit, reason_kind=reason_kind,
        )
        raise _PostDispatchActionError(msg, details=_base_details(stage_name, state, note=note))

    post_state: dict | None = None
    try:
        if has_target:
            if not was_focused:
                _focus_target_non_activating(
                    driver,
                    backend_node_id=bid,
                    target_token=used_token,
                    direct_focusable=direct_focusable,
                    timeout=min(timeout, 10),
                )
            dispatched_stages.append('focus')
            post_state = _guard_focus(
                'focus_ownership',
                need_editable=True,
                move_caret_to_end=(not clear and not was_focused),
            )

        if clear:
            _cdp_batch(driver, _key_events('a', 'KeyA', 65, '', 2), timeout=timeout)
            dispatched_stages.append('clear')
            post_state = _guard_focus(
                'post_clear_focus_ownership',
                need_editable=True,
                require_full_selection=True,
            )
            _cdp_batch(driver, _key_events('Backspace', 'Backspace', 8, '', 0), timeout=timeout)
            if text:
                post_state = _guard_focus(
                    'post_clear_focus_ownership',
                    need_editable=True,
                    expected_text='',
                    check_mode='replace',
                )
                clear_block = _value_block_reason(post_state, will_submit=False)
                if clear_block:
                    _raise_value_mismatch(
                        f'post_clear_value_{clear_block}',
                        post_state,
                        expected_len=0,
                        stopped_before_submit=submit,
                        reason_kind=clear_block,
                    )

        final_expected: str | None = None
        final_mode: str | None = None
        final_stage_prefix: str | None = None
        if text:
            _cdp_batch(driver, [{'cmd': 'cdp', 'method': 'Input.insertText', 'params': {'text': text}}], timeout=timeout)
            dispatched_stages.append('insert')
            final_expected = text
            final_mode = verify_mode
            final_stage_prefix = 'post_insert'
        elif clear:
            final_expected = ''
            final_mode = 'replace'
            final_stage_prefix = 'post_clear'

        if final_expected is not None and final_mode is not None and final_stage_prefix is not None:
            if submit:
                # Single unified auto-submit gate: requires strict bool submit=true,
                # an executed edit (clear or non-empty insert), retained focus & editability
                # (not disabled/read-only), and explicit consistent exact value match.
                post_state = _guard_focus(
                    f'{final_stage_prefix}_focus_ownership',
                    need_editable=True,
                    expected_text=final_expected,
                    check_mode=final_mode,
                )
                block = _value_block_reason(post_state, will_submit=True)
                if block:
                    _raise_value_mismatch(
                        f'{final_stage_prefix}_value_{block}',
                        post_state,
                        expected_len=len(final_expected),
                        stopped_before_submit=True,
                        reason_kind=block,
                    )
                _cdp_batch(driver, _key_events('Enter', 'Enter', 13, '\r', 0), timeout=timeout)
                dispatched_stages.append('submit')
            else:
                post_state = _verify_target_focus(
                    driver,
                    backend_node_id=bid,
                    target_token=used_token,
                    require_editable=False,
                    expected_text=final_expected,
                    verify_mode=final_mode,
                    before_token=before_token,
                    timeout=min(timeout, 10),
                )
                block = _value_block_reason(post_state, will_submit=False)
                if block:
                    stage = (
                        f'{final_stage_prefix}_verification'
                        if isinstance(post_state, dict) and post_state.get('owned') is False
                        else f'{final_stage_prefix}_value_{block}'
                    )
                    _raise_value_mismatch(
                        stage,
                        post_state,
                        expected_len=len(final_expected),
                        stopped_before_submit=False,
                        reason_kind=block,
                    )
    finally:
        _release_action_state(driver, used_token, before_token)

    enter_dispatched = 'submit' in dispatched_stages
    out: dict = {
        'action': action,
        'target_mode': target_mode,
        'chars': len(text),
        'requested_chars': len(text),
        'cleared': 'clear' in dispatched_stages,
        'submitted': enter_dispatched,
        'enter_dispatched': enter_dispatched,
        'dispatched_stages': dispatched_stages,
    }
    if coords is not None:
        out['x'] = coords[0]
        out['y'] = coords[1]
    if bid is not None:
        out['backend_node_id'] = bid
    if isinstance(post_state, dict):
        if post_state.get('value_match'):
            out['value_match'] = str(post_state['value_match'])
        if 'value_matches' in post_state:
            out['value_matches'] = bool(post_state['value_matches'])
        if (
            'value_length' in post_state
            and isinstance(post_state['value_length'], (int, float))
            and not post_state.get('sensitive')
        ):
            out['actual_chars'] = int(post_state['value_length'])
        if post_state.get('value_match') == 'formatted':
            out['note'] = (
                'Field kept all requested characters with added display formatting; '
                'inspect before submitting.'
            )
    return out


def _dispatch_press(driver, cmd: dict, ref_map: dict[str, dict], *, timeout: float) -> dict:
    key_spec = cmd.get('key')
    key, code, vk, text, modifiers = _parse_key_spec(key_spec, cmd.get('modifiers'))
    target_spec = _parse_target_spec(cmd, allow_none=True)
    if target_spec is None:
        _cdp_batch(driver, _key_events(key, code, vk, text, modifiers), timeout=timeout)
        return {
            'action': 'press',
            'key': key_spec,
            'target_mode': 'active_focus',
            'dispatched_stages': ['press'],
        }

    sel_token = f'p-{time.monotonic_ns()}'
    meta: dict = {}
    x, y, bid = _resolve_target(
        driver,
        cmd,
        ref_map,
        verify_hit=True,
        require_editable=False,
        require_focusable=True,
        target_token=sel_token,
        resolve_coords=True,
        meta_out=meta,
        timeout=timeout,
    )
    target_mode = str(meta.get('target_mode') or target_spec[0])
    direct_focusable = bool(meta.get('direct_focusable', True))
    used_token = sel_token if bid is None else None
    try:
        _focus_target_non_activating(
            driver,
            backend_node_id=bid,
            target_token=used_token,
            direct_focusable=direct_focusable,
            timeout=min(timeout, 10),
        )
        state = _verify_target_focus(
            driver,
            backend_node_id=bid,
            target_token=used_token,
            require_editable=False,
            timeout=min(timeout, 10),
        )
        if not state.get('ok'):
            details = {
                'action': 'press',
                'key': key_spec,
                'target_mode': target_mode,
                'x': round(x, 1),
                'y': round(y, 1),
                'stage_failed': 'focus_ownership',
                'dispatched_stages': ['focus'],
            }
            if bid is not None:
                details['backend_node_id'] = bid
            if state.get('actual_focus'):
                details['actual_focus'] = state['actual_focus']
            raise _PostDispatchActionError(
                str(state.get('reason') or 'Focus moved away from target before key press'),
                details=details,
            )
        _cdp_batch(driver, _key_events(key, code, vk, text, modifiers), timeout=timeout)
    finally:
        _release_action_state(driver, used_token)
    out = {
        'action': 'press',
        'key': key_spec,
        'target_mode': target_mode,
        'x': round(x, 1),
        'y': round(y, 1),
        'dispatched_stages': ['focus', 'press'],
    }
    if bid is not None:
        out['backend_node_id'] = bid
    return out


def _dispatch_scroll(driver, cmd: dict, ref_map: dict[str, dict], *, timeout: float) -> dict:
    if 'ref' in cmd or 'selector' in cmd:
        x, y, bid = _resolve_target(driver, cmd, ref_map, verify_hit=False, timeout=timeout)
        out = {'action': 'scroll', 'scrolled_into_view': True, 'x': round(x, 1), 'y': round(y, 1)}
        if bid is not None:
            out['backend_node_id'] = bid
        return out
    raw_dir = cmd.get('direction')
    if raw_dir is not None and not isinstance(raw_dir, str):
        raise _PreDispatchError(f"'direction' must be a string, got {type(raw_dir).__name__}.")
    direction = (raw_dir or '').strip().lower()
    amount = _require_finite_number(cmd['amount'], 'amount') if 'amount' in cmd else 600.0
    delta_x = _require_finite_number(cmd['delta_x'], 'delta_x') if 'delta_x' in cmd else (
        -amount if direction == 'left' else amount if direction == 'right' else 0.0
    )
    delta_y = _require_finite_number(cmd['delta_y'], 'delta_y') if 'delta_y' in cmd else (
        -amount if direction == 'up' else (0.0 if direction in ('left', 'right') else amount)
    )
    if 'x' in cmd or 'y' in cmd:
        if not ('x' in cmd and 'y' in cmd):
            raise _PreDispatchError('Scroll coordinates require both finite x and y values.')
        x = _require_finite_number(cmd['x'], 'x')
        y = _require_finite_number(cmd['y'], 'y')
    else:
        x, y = 400.0, 300.0
    _cdp_call(driver, 'Input.dispatchMouseEvent', {
        'type': 'mouseWheel', 'x': x, 'y': y, 'deltaX': delta_x, 'deltaY': delta_y,
    }, timeout=timeout)
    return {'action': 'scroll', 'delta_x': delta_x, 'delta_y': delta_y}


def _dispatch_dialog(driver, cmd: dict, *, timeout: float) -> dict:
    accept = _require_bool(cmd, 'accept', default=True)
    preset_flag = _require_bool(cmd, 'preset', default=False)
    prompt_text = cmd.get('prompt_text')
    if prompt_text is not None and not isinstance(prompt_text, str):
        raise _PreDispatchError(f"'prompt_text' must be a string, got {type(prompt_text).__name__}.")
    if preset_flag:
        ttl_s = _require_finite_number(cmd['ttl_seconds'], 'ttl_seconds') if 'ttl_seconds' in cmd else 30.0
        ttl_ms = int(max(1.0, min(120.0, ttl_s)) * 1000)
        preset = {'accept': accept}
        if prompt_text is not None:
            preset['promptText'] = prompt_text
        js = (
            f"(() => {{ const p = {json.dumps(preset, ensure_ascii=False)}; "
            f"p.expiresAt = Date.now() + {ttl_ms}; "
            "p.url = String(window.location.href || ''); "
            "window.__novaDialogReply = p; return true; })()"
        )
        driver.execute_js(js, timeout=timeout)
        return {'action': 'dialog', 'preset': True, 'accept': accept, 'ttl_seconds': ttl_ms / 1000.0}
    params = {'accept': accept}
    if prompt_text is not None:
        params['promptText'] = prompt_text
    _cdp_call(driver, 'Page.handleJavaScriptDialog', params, timeout=timeout)
    return {'action': 'dialog', 'handled': True, 'accept': accept}


def _dispatch_action(
    driver,
    cmd: dict,
    ref_map: dict[str, dict],
    *,
    timeout: float = 15,
    cancel_event=None,
    monitor_handler=None,
) -> dict:
    action = str(cmd['action']).strip().lower()
    if action in ('click', 'dblclick', 'right_click'):
        return _dispatch_click(driver, action, cmd, ref_map, timeout=timeout)
    if action == 'hover':
        return _dispatch_hover(driver, cmd, ref_map, timeout=timeout)
    if action in ('type', 'fill'):
        return _dispatch_input(driver, action, cmd, ref_map, timeout=timeout)
    if action == 'press':
        return _dispatch_press(driver, cmd, ref_map, timeout=timeout)
    if action == 'scroll':
        return _dispatch_scroll(driver, cmd, ref_map, timeout=timeout)
    if action == 'wait_for':
        return _run_wait_for(driver, cmd, cancel_event=cancel_event)
    if action == 'dialog':
        return _dispatch_dialog(driver, cmd, timeout=timeout)
    if action in ('monitor_start', 'monitor_read', 'monitor_stop'):
        if action == 'monitor_start':
            _require_bool(cmd, 'all_requests', default=False)
        elif action == 'monitor_read':
            if 'limit' in cmd and cmd['limit'] is not None:
                _require_finite_number(cmd['limit'], 'limit')
            if 'clear' in cmd:
                _require_bool(cmd, 'clear', default=False)
        if callable(monitor_handler):
            return monitor_handler(driver, action, cmd, timeout=timeout)
        return _run_monitor_action(driver, action, cmd, timeout=timeout)
    raise _PreDispatchError(
        f'Unknown browser action {action!r}. Supported: click, dblclick, right_click, hover, '
        'type, fill, press, scroll, wait_for, dialog, monitor_start, monitor_read, monitor_stop.'
    )


def execute_action_rich(cmd: dict, driver, *, ref_map: dict[str, dict] | None = None,
                        no_monitor: bool | None = None, timeout: float | None = None,
                        cancel_event=None, monitor_handler=None) -> dict:
    """Execute a semantic CDP action with the same DOM-diff / new-tab feedback contract as execute_js_rich."""
    from nova.tools._web import page

    action = str(cmd.get('action') or '').strip().lower()
    if no_monitor is None:
        no_monitor = action in _READ_ONLY_ACTIONS
    else:
        no_monitor = bool(no_monitor) or action in _READ_ONLY_ACTIONS
    effective_timeout = float(timeout) if timeout is not None else 15.0
    ref_map = ref_map or {}

    last_html = None
    before_sids = None
    if not no_monitor:
        try:
            last_html = page.get_html(driver, cutlist=False, extra_js=page.temp_monitor_js, maxchars=9999999)
        except Exception:
            pass
        try:
            before_sids = set(driver.get_session_dict().keys())
        except Exception:
            before_sids = set()

    result = None
    error_msg = None
    dispatched = True
    try:
        result = _dispatch_action(
            driver,
            cmd,
            ref_map,
            timeout=effective_timeout,
            cancel_event=cancel_event,
            monitor_handler=monitor_handler,
        )
        if not no_monitor:
            _wait_cancel(cancel_event, 0.6)
    except _CancelledAction:
        return {'status': 'cancelled', 'action': action, 'tab_id': driver.default_session_id, 'dispatched': False}
    except _PreDispatchError as exc:
        return {
            'status': 'failed',
            'action': action,
            'js_return': None,
            'tab_id': driver.default_session_id,
            'error': str(exc),
            'dispatched': False,
        }
    except _PostDispatchActionError as exc:
        result = exc.details
        error_msg = str(exc)
        dispatched = True
    except Exception as exc:
        error_msg = str(exc)
        if action in ('wait_for', 'monitor_read'):
            dispatched = False

    if isinstance(result, dict) and result.get('cancelled'):
        return {'status': 'cancelled', 'action': action, 'tab_id': driver.default_session_id, 'dispatched': False}

    rr: dict = {
        'status': 'failed' if error_msg else 'success',
        'action': action,
        'js_return': result,
        'tab_id': driver.default_session_id,
        'dispatched': dispatched,
    }
    if error_msg:
        rr['error'] = error_msg
    if no_monitor:
        return rr

    new_tabs = []
    if before_sids is not None:
        try:
            after = driver.get_session_dict()
            new_sids = {k: v for k, v in after.items() if k not in before_sids}
            if new_sids:
                new_tabs = [{'id': k, 'url': v} for k, v in new_sids.items()]
                rr['newTabs'] = new_tabs
        except Exception:
            pass

    try:
        rr['transients'] = page.get_temp_texts(driver)
    except Exception:
        rr['transients'] = []

    if not new_tabs:
        try:
            current_html = page.get_html(driver, cutlist=False, maxchars=9999999)
            if last_html is None:
                raise RuntimeError('no baseline')
            diff_data = page.find_changed_elements(last_html, current_html)
            change_count = diff_data.get('changed', 0)
            top_change = diff_data.get('top_change', '')
            diff_summary = f'DOM变化量: {change_count}'
            if top_change:
                diff_summary += f'\n最显著变化:\n{top_change}'
            if change_count == 0 and not rr.get('transients'):
                diff_summary += ' (页面无变化)'
                rr['suggestion'] = '页面无明显变化'
        except Exception:
            diff_summary = '页面变化监控不可用'
        rr['diff'] = diff_summary
    return rr
