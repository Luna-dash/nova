"""Page-side JavaScript helpers injected by NOVA CDP browser tools."""
from __future__ import annotations

_SENSITIVE_CONTROL_JS = r"""
const isSensitiveControl = (el) => {
  if (!el || el.nodeType !== 1) return false;
  const tag = (el.tagName || '').toUpperCase();
  if (tag !== 'INPUT' && tag !== 'TEXTAREA') return false;
  const type = String(el.getAttribute('type') || el.type || '').toLowerCase();
  if (type === 'password') return true;
  const ac = String(el.getAttribute('autocomplete') || '').toLowerCase();
  if (ac.includes('password') || ac.includes('one-time-code')) return true;
  try {
    const win = el.ownerDocument && el.ownerDocument.defaultView ? el.ownerDocument.defaultView : window;
    const st = win.getComputedStyle(el);
    const sec = st && (st.webkitTextSecurity || st.getPropertyValue('-webkit-text-security') || '');
    if (sec && sec !== 'none') return true;
  } catch (_) {}
  return false;
};
"""

_HIT_TEST_HELPERS_JS = r"""
const deepElementFromPoint = (root, px, py) => {
  if (!root || typeof root.elementFromPoint !== 'function') return null;
  let hit = root.elementFromPoint(px, py);
  const seen = new Set();
  while (hit && hit.shadowRoot && !seen.has(hit)) {
    seen.add(hit);
    const inner = typeof hit.shadowRoot.elementFromPoint === 'function'
      ? hit.shadowRoot.elementFromPoint(px, py)
      : null;
    if (!inner || inner === hit) break;
    hit = inner;
  }
  return hit;
};
const isHitOwnedByTarget = (target, hit) => {
  if (!hit || !target) return false;
  if (hit === target || target.contains(hit)) return true;
  try {
    const lbl = hit.closest ? hit.closest('label') : null;
    if (lbl && lbl.control === target) return true;
  } catch (_) {}
  let cur = hit;
  const seen = new Set();
  while (cur && !seen.has(cur)) {
    seen.add(cur);
    const rn = cur.getRootNode ? cur.getRootNode() : null;
    if (rn && rn.host) {
      if (rn.host === target || target.contains(rn.host)) return true;
      cur = rn.host;
    } else {
      break;
    }
  }
  return false;
};
const describeBlocker = (el) => {
  if (!el || el.nodeType !== 1) return 'unknown';
  let desc = (el.tagName || 'el').toLowerCase();
  if (el.id) desc += '#' + el.id;
  if (typeof el.className === 'string' && el.className.trim()) {
    desc += '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.');
  }
  const txt = String(el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 40);
  if (txt) desc += ' "' + txt + '"';
  return desc;
};
const verifyTargetHit = (target, verifyHit) => {
  if (!target || target.nodeType !== 1) return { error: 'Element is not attached to DOM' };
  if (!target.isConnected) return { error: 'Element is detached from current document; call web_scan(view="ax")' };
  const ownerDoc = target.ownerDocument || document;
  const ownerWin = ownerDoc.defaultView || window;
  const rects = target.getClientRects ? Array.from(target.getClientRects()).filter(r => r.width > 0 && r.height > 0) : [];
  const r = rects.length > 0 ? rects[0] : (target.getBoundingClientRect ? target.getBoundingClientRect() : null);
  if (!r || r.width <= 0 || r.height <= 0) return { error: 'Element is not visible or has zero size' };
  let x = r.left + r.width / 2;
  let y = r.top + r.height / 2;
  if (ownerDoc !== document) {
    let curWin = ownerWin;
    let localX = x, localY = y;
    if (verifyHit) {
      const innerHit = deepElementFromPoint(ownerDoc, localX, localY);
      if (!isHitOwnedByTarget(target, innerHit)) {
        return { occluded: true, x: localX, y: localY, blocker: describeBlocker(innerHit) };
      }
    }
    while (curWin && curWin !== window) {
      const frameEl = curWin.frameElement;
      if (!frameEl) return { error: 'Cannot map cross-origin frame coordinates' };
      const fr = frameEl.getBoundingClientRect();
      const cs = (frameEl.ownerDocument.defaultView || window).getComputedStyle(frameEl);
      const bx = parseFloat(cs.borderLeftWidth || '0') || 0;
      const by = parseFloat(cs.borderTopWidth || '0') || 0;
      const px = parseFloat(cs.paddingLeft || '0') || 0;
      const py = parseFloat(cs.paddingTop || '0') || 0;
      x += fr.left + bx + px;
      y += fr.top + by + py;
      if (verifyHit) {
        const parentDoc = frameEl.ownerDocument || document;
        const frameHit = deepElementFromPoint(parentDoc, x, y);
        if (!isHitOwnedByTarget(frameEl, frameHit)) {
          return { occluded: true, x, y, blocker: describeBlocker(frameHit) };
        }
      }
      curWin = frameEl.ownerDocument ? frameEl.ownerDocument.defaultView : null;
    }
    return { ok: true, x, y };
  }
  if (!verifyHit) return { ok: true, x, y };
  if (x < 0 || y < 0 || x > window.innerWidth || y > window.innerHeight) {
    return { error: 'Element center is outside viewport after scrolling', x, y };
  }
  const docHit = deepElementFromPoint(document, x, y);
  if (!isHitOwnedByTarget(target, docHit)) {
    return { occluded: true, x, y, blocker: describeBlocker(docHit) };
  }
  return { ok: true, x, y };
};
"""

_FOCUS_EDIT_HELPERS_JS = (
    _SENSITIVE_CONTROL_JS
    + _HIT_TEST_HELPERS_JS
    + r"""
const _NON_TEXT_INPUT_TYPES = new Set([
  'button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image', 'hidden', 'range', 'color',
]);
const _NON_EXACT_INPUT_TYPES = new Set([
  'date', 'datetime-local', 'month', 'week', 'time',
]);
const _topStateWin = () => {
  try {
    if (window.top && window.top.document) return window.top;
  } catch (_) {}
  return window;
};
const _topDoc = () => {
  const w = _topStateWin();
  return (w && w.document) ? w.document : document;
};
const deepElementAtViewportPoint = (vx, vy) => {
  if (!Number.isFinite(vx) || !Number.isFinite(vy)) {
    return { error: 'Invalid target coordinates' };
  }
  if (vx < 0 || vy < 0 || vx > window.innerWidth || vy > window.innerHeight) {
    return {
      error: 'Target coordinates (' + vx.toFixed(1) + ', ' + vy.toFixed(1) + ') are outside viewport; re-run web_scan(view="ax") and use ref.',
    };
  }
  let curDoc = document;
  let curWin = window;
  let px = vx;
  let py = vy;
  const seenDocs = new Set();
  let hit = null;
  while (curDoc && !seenDocs.has(curDoc)) {
    seenDocs.add(curDoc);
    hit = deepElementFromPoint(curDoc, px, py);
    if (!hit) return { error: 'No DOM element found at coordinates (' + vx.toFixed(1) + ', ' + vy.toFixed(1) + '); re-run web_scan(view="ax") and use ref.' };
    if (hit.tagName === 'IFRAME' || hit.tagName === 'FRAME') {
      let iDoc = null;
      try {
        iDoc = hit.contentDocument || (hit.contentWindow && hit.contentWindow.document) || null;
      } catch (_) {
        return { error: 'Target coordinates fall inside an uninspectable sandboxed or cross-origin iframe; re-run web_scan(view="ax") and use ref.' };
      }
      if (!iDoc) {
        return { error: 'Target coordinates fall inside an uninspectable sandboxed or cross-origin iframe; re-run web_scan(view="ax") and use ref.' };
      }
      const fr = hit.getBoundingClientRect();
      const cs = curWin.getComputedStyle(hit);
      const bx = parseFloat(cs.borderLeftWidth || '0') || 0;
      const by = parseFloat(cs.borderTopWidth || '0') || 0;
      const pxPad = parseFloat(cs.paddingLeft || '0') || 0;
      const pyPad = parseFloat(cs.paddingTop || '0') || 0;
      px = px - (fr.left + bx + pxPad);
      py = py - (fr.top + by + pyPad);
      curWin = hit.contentWindow || curWin;
      curDoc = iDoc;
      continue;
    }
    break;
  }
  return { el: hit };
};
const resolveDeepActiveTarget = (rootDoc) => {
  const startDoc = rootDoc || _topDoc();
  let active = startDoc && startDoc.activeElement ? startDoc.activeElement : null;
  const seen = new Set();
  while (active && !seen.has(active)) {
    seen.add(active);
    if (active.shadowRoot && active.shadowRoot.activeElement) {
      active = active.shadowRoot.activeElement;
      continue;
    }
    if (active.tagName === 'IFRAME' || active.tagName === 'FRAME') {
      let iDoc = null;
      try {
        iDoc = active.contentDocument || (active.contentWindow && active.contentWindow.document) || null;
      } catch (_) {
        return { error: 'Active focus is inside an uninspectable sandboxed or cross-origin iframe; pass ref or selector.' };
      }
      if (!iDoc) {
        return { error: 'Active focus is inside an uninspectable sandboxed or cross-origin iframe; pass ref or selector.' };
      }
      if (iDoc.activeElement) {
        active = iDoc.activeElement;
        continue;
      }
      return { error: 'Active iframe has no inspectable focused element; pass ref or selector.' };
    }
    break;
  }
  if (!active || active.nodeType !== 1) {
    return { error: 'No focused element found; pass ref, selector, or coordinates to target an editable control.' };
  }
  const ownerDoc = active.ownerDocument || startDoc;
  if (active === ownerDoc.body || active === ownerDoc.documentElement) {
    return { error: 'No editable control is currently focused (active focus: ' + describeBlocker(active) + '); pass ref, selector, or coordinates.' };
  }
  return { el: active };
};
const deepActiveElement = (rootDoc) => {
  const startDoc = rootDoc || _topDoc();
  let active = startDoc && startDoc.activeElement ? startDoc.activeElement : null;
  const seen = new Set();
  while (active && !seen.has(active)) {
    seen.add(active);
    if (active.shadowRoot && active.shadowRoot.activeElement) {
      active = active.shadowRoot.activeElement;
      continue;
    }
    if (active.tagName === 'IFRAME' || active.tagName === 'FRAME') {
      try {
        const iDoc = active.contentDocument || (active.contentWindow && active.contentWindow.document);
        if (iDoc && iDoc.activeElement) {
          active = iDoc.activeElement;
          continue;
        }
      } catch (_) {}
    }
    break;
  }
  return active;
};
const isFocusOwnedByTarget = (target, active) => {
  if (!target || !active || active.nodeType !== 1) return false;
  if (active === target) return true;
  try { if (target.contains && target.contains(active)) return true; } catch (_) {}
  try {
    if (target.tagName === 'LABEL' && target.control && isFocusOwnedByTarget(target.control, active)) return true;
  } catch (_) {}
  let cur = active;
  const seen = new Set();
  while (cur && !seen.has(cur)) {
    seen.add(cur);
    const rn = cur.getRootNode ? cur.getRootNode() : null;
    if (rn && rn.host) {
      if (rn.host === target) return true;
      try { if (target.contains && target.contains(rn.host)) return true; } catch (_) {}
      cur = rn.host;
      continue;
    }
    const ownerWin = cur.ownerDocument && cur.ownerDocument.defaultView;
    const frameEl = ownerWin && ownerWin !== _topStateWin() ? (() => { try { return ownerWin.frameElement; } catch (_) { return null; } })() : null;
    if (frameEl) {
      if (frameEl === target) return true;
      try { if (target.contains && target.contains(frameEl)) return true; } catch (_) {}
      cur = frameEl;
      continue;
    }
    break;
  }
  return false;
};
const isNodeDisabled = (el) => {
  if (!el || el.nodeType !== 1) return true;
  if (el.disabled === true) return true;
  if (String(el.getAttribute('aria-disabled') || '').toLowerCase() === 'true') return true;
  try { if (typeof el.matches === 'function' && el.matches(':disabled')) return true; } catch (_) {}
  return false;
};
const isNodeReadOnly = (el) => {
  if (!el || el.nodeType !== 1) return false;
  if (el.readOnly === true) return true;
  if (String(el.getAttribute('aria-readonly') || '').toLowerCase() === 'true') return true;
  return false;
};
const isElementNativelyFocusable = (el) => {
  if (!el || el.nodeType !== 1 || !el.isConnected) return false;
  const doc = el.ownerDocument || document;
  if (el === doc.body || el === doc.documentElement) return false;
  if (isNodeDisabled(el)) return false;
  const tag = (el.tagName || '').toUpperCase();
  if (tag === 'INPUT') {
    const t = String(el.getAttribute('type') || el.type || 'text').toLowerCase();
    return t !== 'hidden';
  }
  if (tag === 'BUTTON' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'SUMMARY') return true;
  if ((tag === 'A' || tag === 'AREA') && el.hasAttribute('href')) return true;
  if (el.isContentEditable) return true;
  if (el.hasAttribute('tabindex')) {
    const ti = parseInt(el.getAttribute('tabindex'), 10);
    if (!Number.isNaN(ti)) return true;
  }
  return false;
};
const findEditableDescendant = (root) => {
  if (!root || typeof root.querySelectorAll !== 'function') return null;
  const cands = root.querySelectorAll('input,textarea,[contenteditable],[role="textbox"],[role="searchbox"],[role="combobox"],[role="spinbutton"]');
  for (const c of cands) {
    const check = checkEditableTarget(c, true);
    if (check && check.editable) return c;
  }
  if (root.shadowRoot) {
    const nested = findEditableDescendant(root.shadowRoot);
    if (nested) return nested;
  }
  return null;
};
const hasEditableDescendant = (root) => Boolean(findEditableDescendant(root));
const checkEditableTarget = (target, shallow) => {
  if (!target || target.nodeType !== 1) return { editable: false, reason: 'Target element is not attached to DOM' };
  if (!target.isConnected) return { editable: false, reason: 'Target element is detached from current document' };
  const tag = (target.tagName || '').toUpperCase();
  if (tag === 'LABEL' && target.control && !shallow) {
    return checkEditableTarget(target.control, true);
  }
  if (isNodeDisabled(target)) {
    return { editable: false, reason: 'Target element is disabled (' + describeBlocker(target) + ')' };
  }
  if (isNodeReadOnly(target)) {
    return { editable: false, reason: 'Target element is read-only (' + describeBlocker(target) + ')' };
  }
  if (tag === 'INPUT') {
    const t = String(target.getAttribute('type') || target.type || 'text').toLowerCase();
    if (_NON_TEXT_INPUT_TYPES.has(t)) {
      return { editable: false, reason: 'Target input type "' + t + '" is not text-editable' };
    }
    return { editable: true, kind: 'input', sensitive: isSensitiveControl(target), direct: true };
  }
  if (tag === 'TEXTAREA') {
    return { editable: true, kind: 'textarea', sensitive: isSensitiveControl(target), direct: true };
  }
  if (tag === 'SELECT') {
    return { editable: false, reason: 'Target select element is not text-editable' };
  }
  if (target.isContentEditable) {
    return { editable: true, kind: 'contenteditable', sensitive: false, direct: true };
  }
  const role = String(target.getAttribute('role') || '').toLowerCase();
  if (role === 'textbox' || role === 'searchbox' || role === 'combobox' || role === 'spinbutton') {
    if (isElementNativelyFocusable(target)) {
      return { editable: true, kind: 'aria_' + role, sensitive: false, direct: true };
    }
    if (!shallow && hasEditableDescendant(target)) {
      return { editable: true, kind: 'composite', sensitive: false, direct: false };
    }
    return {
      editable: false,
      reason: 'Target ARIA ' + role + ' cannot be focused without clicking (' + describeBlocker(target) + ')',
    };
  }
  if (!shallow && hasEditableDescendant(target)) {
    return { editable: true, kind: 'composite', sensitive: false, direct: false };
  }
  return { editable: false, reason: 'Target element is not editable (' + describeBlocker(target) + ')' };
};
const resolveEditableControl = (target) => {
  if (!target || target.nodeType !== 1 || !target.isConnected) return null;
  if (target.tagName === 'LABEL' && target.control) return target.control;
  const direct = checkEditableTarget(target, true);
  if (direct && direct.editable) return target;
  const desc = findEditableDescendant(target);
  if (desc) return desc;
  return null;
};
const checkFocusableTarget = (target, allowAncestor) => {
  if (!target || target.nodeType !== 1) return { focusable: false, reason: 'Target element is not attached to DOM' };
  if (!target.isConnected) return { focusable: false, reason: 'Target element is detached from current document' };
  const inspect = (el, isDirect) => {
    if (!el || el.nodeType !== 1) return null;
    if (el.tagName === 'LABEL' && el.control) {
      if (isNodeDisabled(el.control)) {
        return { focusable: false, reason: 'Target element is disabled (' + describeBlocker(el.control) + ')' };
      }
      if (isElementNativelyFocusable(el.control)) {
        return { focusable: true, el: el.control, direct: false };
      }
      return null;
    }
    if (isNodeDisabled(el)) {
      return { focusable: false, reason: 'Target element is disabled (' + describeBlocker(el) + ')' };
    }
    if (isElementNativelyFocusable(el)) {
      return { focusable: true, el, direct: isDirect };
    }
    return null;
  };
  const first = inspect(target, true);
  if (first) return first;
  if (allowAncestor) {
    let cur = target;
    const seen = new Set();
    while (cur && !seen.has(cur)) {
      seen.add(cur);
      let next = cur.parentElement;
      if (!next) {
        const rn = cur.getRootNode ? cur.getRootNode() : null;
        next = (rn && rn.host) ? rn.host : null;
      }
      cur = next;
      if (!cur) break;
      const doc = cur.ownerDocument || document;
      if (cur === doc.body || cur === doc.documentElement) break;
      const hit = inspect(cur, false);
      if (hit) return hit;
    }
  }
  return {
    focusable: false,
    reason: 'Target element cannot be focused without clicking (' + describeBlocker(target) + '); use action="click" explicitly if you intend to activate it.',
  };
};
const focusTargetNonActivating = (target) => {
  if (!target || target.nodeType !== 1 || !target.isConnected) {
    return { ok: false, dispatched: false, error: 'Target element is detached from DOM' };
  }
  let ctrl = null;
  if (target.tagName === 'LABEL' && target.control) {
    ctrl = target.control;
  } else if (isElementNativelyFocusable(target)) {
    ctrl = target;
  } else {
    ctrl = resolveEditableControl(target);
  }
  if (!ctrl || !ctrl.isConnected) {
    return {
      ok: false,
      dispatched: false,
      error: 'Target element cannot be focused without clicking (' + describeBlocker(target) + '); use action="click" explicitly if you intend to activate it.',
    };
  }
  if (isNodeDisabled(ctrl)) {
    return { ok: false, dispatched: false, error: 'Target element is disabled (' + describeBlocker(ctrl) + ')' };
  }
  if (!isElementNativelyFocusable(ctrl)) {
    return {
      ok: false,
      dispatched: false,
      error: 'Target element cannot be focused without clicking (' + describeBlocker(ctrl) + '); use action="click" explicitly if you intend to activate it.',
    };
  }
  if (deepActiveElement(_topDoc()) === ctrl) {
    return { ok: true, dispatched: true };
  }
  try {
    const ownerWin = ctrl.ownerDocument && ctrl.ownerDocument.defaultView ? ctrl.ownerDocument.defaultView : window;
    if (ownerWin && ownerWin !== _topStateWin() && typeof ownerWin.focus === 'function') {
      ownerWin.focus();
    }
  } catch (_) {}
  try {
    ctrl.focus({ preventScroll: true });
  } catch (_) {
    try { ctrl.focus(); } catch (err) {
      return { ok: false, dispatched: false, error: 'Failed to focus target element: ' + String((err && err.message) || err) };
    }
  }
  return { ok: true, dispatched: true };
};
const setCaretToEnd = (ctrl) => {
  if (!ctrl || ctrl.nodeType !== 1) return;
  const tag = (ctrl.tagName || '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA') {
    try {
      const len = String(ctrl.value || '').length;
      if (typeof ctrl.setSelectionRange === 'function') {
        ctrl.setSelectionRange(len, len);
      }
    } catch (_) {}
    return;
  }
  if (ctrl.isContentEditable) {
    try {
      const doc = ctrl.ownerDocument || document;
      const win = doc.defaultView || window;
      const sel = win.getSelection ? win.getSelection() : null;
      if (sel && doc.createRange) {
        const range = doc.createRange();
        range.selectNodeContents(ctrl);
        range.collapse(false);
        sel.removeAllRanges();
        sel.addRange(range);
      }
    } catch (_) {}
  }
};
const getComparableInfo = (ctrl) => {
  if (!ctrl || ctrl.nodeType !== 1) return { comparable: false, sensitive: false };
  const tag = (ctrl.tagName || '').toUpperCase();
  const sensitive = isSensitiveControl(ctrl);
  if (tag === 'TEXTAREA') {
    return { comparable: true, sensitive, value: String(ctrl.value || '') };
  }
  if (tag === 'INPUT') {
    const t = String(ctrl.getAttribute('type') || ctrl.type || 'text').toLowerCase();
    if (_NON_TEXT_INPUT_TYPES.has(t) || _NON_EXACT_INPUT_TYPES.has(t)) {
      return { comparable: false, sensitive };
    }
    return { comparable: true, sensitive, value: String(ctrl.value || '') };
  }
  return { comparable: false, sensitive };
};
const _isDisplaySeparator = (ch) => (
  ch === ' ' || ch === '\t' || ch === '-' || ch === '(' || ch === ')' || ch === ',' || ch === '/'
);
const _isDisplayFormatted = (expectedStr, actualStr) => {
  if (typeof expectedStr !== 'string' || typeof actualStr !== 'string') return false;
  if (expectedStr.length === 0 || actualStr.length <= expectedStr.length) return false;
  let ei = 0;
  for (let ai = 0; ai < actualStr.length; ai += 1) {
    const ch = actualStr[ai];
    if (ei < expectedStr.length && ch === expectedStr[ei]) {
      ei += 1;
      continue;
    }
    if (!_isDisplaySeparator(ch)) return false;
    if ((ch === '-' || ch === '/' || ch === ',') && ei === 0) return false;
  }
  return ei === expectedStr.length;
};
const _captureBeforeState = (ctrl) => {
  const info = getComparableInfo(ctrl);
  if (!info.comparable) return null;
  let start = null;
  let end = null;
  try {
    if (typeof ctrl.selectionStart === 'number' && typeof ctrl.selectionEnd === 'number') {
      start = ctrl.selectionStart;
      end = ctrl.selectionEnd;
    }
  } catch (_) {}
  return {
    value: info.value,
    hasSelection: start !== null && end !== null,
    start,
    end,
  };
};
const evaluateValueMatch = (actual, expectedText, verifyMode, beforeState, sensitive) => {
  let expectedFinal = null;
  if (verifyMode === 'replace') {
    expectedFinal = expectedText;
  } else if (verifyMode === 'append') {
    if (!beforeState || typeof beforeState.value !== 'string') {
      return { value_match: 'unverifiable' };
    }
    if (expectedText.length === 0) {
      expectedFinal = beforeState.value;
    } else if (beforeState.hasSelection) {
      const lo = Math.max(0, Math.min(beforeState.start, beforeState.value.length));
      const hi = Math.max(lo, Math.min(beforeState.end, beforeState.value.length));
      expectedFinal = beforeState.value.slice(0, lo) + expectedText + beforeState.value.slice(hi);
    } else {
      return { value_match: 'unverifiable' };
    }
  } else {
    return { value_match: 'unverifiable' };
  }
  if (actual === expectedFinal) return { value_match: 'exact', value_matches: true };
  if (!sensitive && _isDisplayFormatted(expectedFinal, actual)) {
    return { value_match: 'formatted', value_matches: false };
  }
  return { value_match: 'mismatch', value_matches: false };
};
const storeBeforeValue = (tok, target) => {
  if (!tok || !target) return;
  const ctrl = resolveEditableControl(target) || target;
  const snap = _captureBeforeState(ctrl);
  if (!snap) return;
  const stWin = _topStateWin();
  if (!(stWin.__novaActionBeforeValues instanceof Map)) stWin.__novaActionBeforeValues = new Map();
  while (stWin.__novaActionBeforeValues.size >= 16) {
    const firstKey = stWin.__novaActionBeforeValues.keys().next().value;
    stWin.__novaActionBeforeValues.delete(firstKey);
  }
  stWin.__novaActionBeforeValues.set(tok, snap);
};
const _readBeforeValue = (tok) => {
  if (!tok) return undefined;
  const stWin = _topStateWin();
  if (stWin.__novaActionBeforeValues instanceof Map && stWin.__novaActionBeforeValues.has(tok)) {
    return stWin.__novaActionBeforeValues.get(tok);
  }
  return undefined;
};
const checkFocusState = (target, requireEditable, expectedText, verifyMode, beforeToken, moveCaretToEnd, requireFullSelection) => {
  if (!target || target.nodeType !== 1 || !target.isConnected) {
    return { ok: false, owned: false, reason: 'Target element is detached from DOM' };
  }
  const active = deepActiveElement(_topDoc());
  const owned = isFocusOwnedByTarget(target, active);
  const targetCtrl = resolveEditableControl(target) || ((target.tagName === 'LABEL' && target.control) ? target.control : target);
  if (!owned) {
    const actual = describeBlocker(active);
    const out = {
      ok: false,
      owned: false,
      actual_focus: actual,
      reason: 'Focus moved away from target element (active focus: ' + actual + ')',
    };
    const info = getComparableInfo(targetCtrl);
    out.sensitive = info.sensitive;
    if (info.comparable) {
      out.comparable = true;
      if (!info.sensitive) out.value_length = info.value.length;
      if (typeof expectedText === 'string' && verifyMode) {
        Object.assign(out, evaluateValueMatch(info.value, expectedText, verifyMode, _readBeforeValue(beforeToken), info.sensitive));
      }
    } else if (typeof expectedText === 'string' && verifyMode) {
      out.comparable = false;
      out.value_match = 'unverifiable';
    }
    return out;
  }
  const ctrl = (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable))
    ? active
    : targetCtrl;
  if (requireEditable) {
    const ed = checkEditableTarget(ctrl, false);
    if (!ed.editable) {
      return { ok: false, owned: true, editable: false, reason: ed.reason };
    }
  }
  if (requireFullSelection) {
    const selSnap = _captureBeforeState(ctrl);
    if (selSnap && selSnap.value.length > 0 && selSnap.hasSelection) {
      if (selSnap.start !== 0 || selSnap.end !== selSnap.value.length) {
        return {
          ok: false,
          owned: true,
          editable: true,
          selection_complete: false,
          reason: 'Select-all did not select the full field before clearing; aborted before deletion.',
        };
      }
    }
  }
  if (moveCaretToEnd) {
    setCaretToEnd(ctrl);
  }
  if (beforeToken && expectedText === null) {
    storeBeforeValue(beforeToken, ctrl);
  }
  const info = getComparableInfo(ctrl);
  const out = { ok: true, owned: true, editable: true, sensitive: info.sensitive };
  if (info.comparable) {
    out.comparable = true;
    if (!info.sensitive) out.value_length = info.value.length;
    if (typeof expectedText === 'string' && verifyMode) {
      Object.assign(out, evaluateValueMatch(info.value, expectedText, verifyMode, _readBeforeValue(beforeToken), info.sensitive));
    }
  } else if (typeof expectedText === 'string' && verifyMode) {
    out.comparable = false;
    out.value_match = 'unverifiable';
  }
  return out;
};
"""
)

_PROBE_DOC_AND_SENSITIVE_JS = (
    "((createToken) => {\n"
    + _SENSITIVE_CONTROL_JS
    + r"""
  if (!window.__novaDocToken && createToken) {
    window.__novaDocToken = (typeof crypto !== 'undefined' && crypto.randomUUID)
      ? crypto.randomUUID()
      : (String(Date.now()) + '-' + Math.random().toString(36).slice(2));
  }
  let sensitiveCount = 0;
  const visitedRoots = new Set();
  const walk = (root) => {
    if (!root || visitedRoots.has(root)) return;
    visitedRoots.add(root);
    let nodes = [];
    try { nodes = root.querySelectorAll('input,textarea,iframe,*'); } catch (_) { return; }
    for (const el of nodes) {
      if (isSensitiveControl(el)) sensitiveCount += 1;
      if (el.shadowRoot) walk(el.shadowRoot);
      if (el.tagName === 'IFRAME') {
        try {
          const iDoc = el.contentDocument || (el.contentWindow && el.contentWindow.document);
          if (iDoc) walk(iDoc);
        } catch (_) {}
      }
    }
  };
  walk(document);
  return { token: window.__novaDocToken || '', url: String(location.href || ''), sensitive_count: sensitiveCount };
})"""
)

_COLLECT_SENSITIVE_ELEMENTS_JS = (
    "(() => {\n"
    + _SENSITIVE_CONTROL_JS
    + r"""
  const found = [];
  const seen = new Set();
  const visitedRoots = new Set();
  const walk = (root) => {
    if (!root || visitedRoots.has(root) || found.length >= 64) return;
    visitedRoots.add(root);
    let nodes = [];
    try { nodes = root.querySelectorAll('*'); } catch (_) { return; }
    for (const el of nodes) {
      if (found.length >= 64) break;
      if (isSensitiveControl(el) && !seen.has(el)) {
        seen.add(el);
        found.push(el);
      }
      if (el.shadowRoot) walk(el.shadowRoot);
      if (el.tagName === 'IFRAME') {
        try {
          const iDoc = el.contentDocument || (el.contentWindow && el.contentWindow.document);
          if (iDoc) walk(iDoc);
        } catch (_) {}
      }
    }
  };
  walk(document);
  return found;
})()"""
)

_COLLECT_SENSITIVE_RECTS_JS = (
    "((fullPage) => {\n"
    + _SENSITIVE_CONTROL_JS
    + r"""
  const rects = [];
  const visitedRoots = new Set();
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;
  const sx = window.scrollX || window.pageXOffset || 0;
  const sy = window.scrollY || window.pageYOffset || 0;
  const pageW = Math.max(vw, document.documentElement.scrollWidth || 0, (document.body && document.body.scrollWidth) || 0);
  const pageH = Math.max(vh, document.documentElement.scrollHeight || 0, (document.body && document.body.scrollHeight) || 0);
  let crossOriginIframes = 0;
  let uninspectedVisibleIframes = 0;
  const uninspectedRects = [];

  const isVisible = (el, win) => {
    try {
      const st = win.getComputedStyle(el);
      if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) <= 0) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    } catch (_) {
      return false;
    }
  };

  const toCaptureRect = (r, offX, offY, clip) => {
    let left = r.left + offX;
    let top = r.top + offY;
    let right = r.right + offX;
    let bottom = r.bottom + offY;
    if (clip) {
      left = Math.max(left, clip.left);
      top = Math.max(top, clip.top);
      right = Math.min(right, clip.right);
      bottom = Math.min(bottom, clip.bottom);
    }
    if (right <= left || bottom <= top) return null;
    if (fullPage) {
      const fl = Math.max(0, left + sx);
      const ft = Math.max(0, top + sy);
      const fr = Math.min(pageW, right + sx);
      const fb = Math.min(pageH, bottom + sy);
      return (fr > fl && fb > ft) ? { left: fl, top: ft, right: fr, bottom: fb } : null;
    }
    const vl = Math.max(0, left);
    const vt = Math.max(0, top);
    const vr = Math.min(vw, right);
    const vb = Math.min(vh, bottom);
    return (vr > vl && vb > vt) ? { left: vl, top: vt, right: vr, bottom: vb } : null;
  };

  const walk = (root, win, offX, offY, clip) => {
    if (!root || visitedRoots.has(root)) return;
    visitedRoots.add(root);
    let nodes = [];
    try { nodes = root.querySelectorAll('*'); } catch (_) { return; }
    for (const el of nodes) {
      if (isSensitiveControl(el) && isVisible(el, win)) {
        const box = toCaptureRect(el.getBoundingClientRect(), offX, offY, clip);
        if (box) rects.push(box);
      }
      if (el.shadowRoot) walk(el.shadowRoot, win, offX, offY, clip);
      if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') {
        const frameVisible = isVisible(el, win);
        const fr = frameVisible ? el.getBoundingClientRect() : null;
        const captureBox = fr ? toCaptureRect(fr, offX, offY, clip) : null;
        let iDoc = null;
        let accessFailed = false;
        try {
          iDoc = el.contentDocument || (el.contentWindow && el.contentWindow.document) || null;
        } catch (_) {
          accessFailed = true;
        }
        if (iDoc && !accessFailed) {
          if (fr) {
            const cs = win.getComputedStyle(el);
            const bx = parseFloat(cs.borderLeftWidth || '0') || 0;
            const by = parseFloat(cs.borderTopWidth || '0') || 0;
            const px = parseFloat(cs.paddingLeft || '0') || 0;
            const py = parseFloat(cs.paddingTop || '0') || 0;
            const iClip = {
              left: clip ? Math.max(fr.left + offX, clip.left) : fr.left + offX,
              top: clip ? Math.max(fr.top + offY, clip.top) : fr.top + offY,
              right: clip ? Math.min(fr.right + offX, clip.right) : fr.right + offX,
              bottom: clip ? Math.min(fr.bottom + offY, clip.bottom) : fr.bottom + offY,
            };
            walk(iDoc, el.contentWindow || win, offX + fr.left + bx + px, offY + fr.top + by + py, iClip);
          }
        } else {
          crossOriginIframes += 1;
          if (captureBox) {
            uninspectedVisibleIframes += 1;
            if (uninspectedRects.length < 32) uninspectedRects.push(captureBox);
          }
        }
      }
    }
  };
  walk(document, window, 0, 0, null);
  return {
    rects,
    viewport: [vw, vh],
    page: [pageW, pageH],
    scroll: [sx, sy],
    dpr: Number(window.devicePixelRatio || 1),
    cross_origin_iframes: crossOriginIframes,
    uninspected_iframes: uninspectedVisibleIframes,
    uninspected_rects: uninspectedRects,
    complete: uninspectedVisibleIframes === 0,
  };
})"""
)


_DOM_FALLBACK_SCAN_JS = r"""(() => {
  const MAX = 250;
  const items = [];
  const seen = new Set();
  const selOf = (el) => {
    if (el.id && /^[A-Za-z_][\w-]*$/.test(el.id)) return '#' + el.id;
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 6) {
      let part = cur.tagName.toLowerCase();
      if (cur.id && /^[A-Za-z_][\w-]*$/.test(cur.id)) { parts.unshift('#' + cur.id); break; }
      const parent = cur.parentElement;
      if (parent) {
        const sibs = Array.from(parent.children).filter(c => c.tagName === cur.tagName);
        if (sibs.length > 1) part += ':nth-of-type(' + (sibs.indexOf(cur) + 1) + ')';
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(' > ');
  };
  const isVisible = (el) => {
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) <= 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const visit = (root) => {
    if (!root || items.length >= MAX) return;
    const candidates = root.querySelectorAll(
      'a[href],button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="tab"],[role="checkbox"],[role="menuitem"],[contenteditable="true"]'
    );
    for (const el of candidates) {
      if (items.length >= MAX || seen.has(el) || !isVisible(el)) continue;
      seen.add(el);
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute('type') || '').toLowerCase();
      const role = (el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'input' ? (type || 'textbox') : tag)).toLowerCase();
      const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
      let sec = '';
      try { const st = window.getComputedStyle(el); sec = st && (st.webkitTextSecurity || st.getPropertyValue('-webkit-text-security') || ''); } catch (_) {}
      const isPwd = type === 'password' || ac.includes('password') || ac.includes('one-time-code') || Boolean(sec && sec !== 'none');
      const name = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || (isPwd ? '' : (el.innerText || el.value || ''))).trim().replace(/\s+/g, ' ').slice(0, 120);
      const val = (tag === 'input' || tag === 'textarea' || tag === 'select')
        ? (isPwd ? '[REDACTED]' : String(el.value || '').slice(0, 80))
        : '';
      items.push({ role, name, value: val, selector: selOf(el), href: tag === 'a' ? String(el.getAttribute('href') || '').slice(0, 80) : '' });
    }
    for (const el of root.querySelectorAll('*')) {
      if (items.length >= MAX) break;
      if (el.shadowRoot) visit(el.shadowRoot);
    }
  };
  visit(document);
  return { title: document.title || '', url: location.href || '', items };
})()"""


_INJECT_MONITOR_JS = r"""((allReqs) => {
  const MAX = 100;
  if (window.__novaMonitor && window.__novaMonitor.active) {
    window.__novaMonitor.allRequests = !!allReqs;
    return { active: true, mode: 'injected_fallback', already_active: true };
  }
  const state = { active: true, allRequests: !!allReqs, console: [], network: [] };
  const push = (arr, item) => { arr.push(item); if (arr.length > MAX) arr.shift(); };
  const fmt = (args) => Array.from(args).map(a => {
    try { return typeof a === 'string' ? a : JSON.stringify(a); } catch (_) { return String(a); }
  }).join(' ').slice(0, 500);
  const origError = console.error;
  const origWarn = console.warn;
  const origFetch = window.fetch;
  const origXhrOpen = XMLHttpRequest.prototype.open;
  const origXhrSend = XMLHttpRequest.prototype.send;

  console.error = function(...args) {
    push(state.console, { level: 'error', text: fmt(args), ts: Date.now() });
    return origError.apply(this, args);
  };
  console.warn = function(...args) {
    push(state.console, { level: 'warning', text: fmt(args), ts: Date.now() });
    return origWarn.apply(this, args);
  };
  const onError = (ev) => {
    push(state.console, { level: 'exception', text: String(ev.message || ev.error || 'Error').slice(0, 500), url: String(ev.filename || ''), line: ev.lineno || 0, ts: Date.now() });
  };
  const onReject = (ev) => {
    const r = ev.reason;
    push(state.console, { level: 'unhandledrejection', text: String((r && r.message) || r || 'Unhandled rejection').slice(0, 500), ts: Date.now() });
  };
  window.addEventListener('error', onError);
  window.addEventListener('unhandledrejection', onReject);

  if (typeof origFetch === 'function') {
    window.fetch = function(input, init) {
      const url = typeof input === 'string' ? input : (input && input.url) || '';
      const method = (init && init.method) || (input && input.method) || 'GET';
      return origFetch.apply(this, arguments).then(
        (resp) => {
          if (state.allRequests || resp.status >= 400) {
            push(state.network, { kind: 'fetch', method: String(method).toUpperCase(), url: String(url).slice(0, 300), status: resp.status, statusText: resp.statusText || '', ts: Date.now() });
          }
          return resp;
        },
        (err) => {
          push(state.network, { kind: 'fetch', method: String(method).toUpperCase(), url: String(url).slice(0, 300), error: String((err && err.message) || err || 'NetworkError').slice(0, 200), ts: Date.now() });
          throw err;
        }
      );
    };
  }
  XMLHttpRequest.prototype.open = function(method, url) {
    this.__novaMon = { method: String(method || 'GET').toUpperCase(), url: String(url || '').slice(0, 300) };
    return origXhrOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function() {
    const meta = this.__novaMon;
    if (meta) {
      this.addEventListener('loadend', () => {
        if (state.allRequests || this.status === 0 || this.status >= 400) {
          push(state.network, { kind: 'xhr', method: meta.method, url: meta.url, status: this.status, statusText: this.statusText || '', ts: Date.now() });
        }
      });
    }
    return origXhrSend.apply(this, arguments);
  };

  window.__novaMonitor = {
    get active() { return state.active; },
    set allRequests(v) { state.allRequests = !!v; },
    read(limit, clear, kind) {
      const n = Math.max(1, Math.min(200, Number(limit) || 50));
      const out = { mode: 'injected_fallback', active: state.active };
      if (kind !== 'network') out.console = state.console.slice(-n);
      if (kind !== 'console') out.network = state.network.slice(-n);
      if (clear) {
        if (kind !== 'network') state.console.length = 0;
        if (kind !== 'console') state.network.length = 0;
      }
      return out;
    },
    stop() {
      state.active = false;
      console.error = origError;
      console.warn = origWarn;
      if (origFetch) window.fetch = origFetch;
      XMLHttpRequest.prototype.open = origXhrOpen;
      XMLHttpRequest.prototype.send = origXhrSend;
      window.removeEventListener('error', onError);
      window.removeEventListener('unhandledrejection', onReject);
      return { mode: 'injected_fallback', stopped: true };
    }
  };
  return { active: true, mode: 'injected_fallback' };
})"""
