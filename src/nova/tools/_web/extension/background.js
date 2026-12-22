// Keep page CSP intact. Remove the legacy global rule on install/update/startup.
const removeLegacyCspRule = () => chrome.declarativeNetRequest.updateDynamicRules({removeRuleIds: [9999]});
chrome.runtime.onInstalled.addListener(removeLegacyCspRule);
chrome.runtime.onStartup.addListener(removeLegacyCspRule);
removeLegacyCspRule();

const EXT_VERSION = (typeof chrome !== 'undefined' && chrome.runtime && typeof chrome.runtime.getManifest === 'function' && chrome.runtime.getManifest()?.version) || '2.2';
const DEFAULT_BRIDGE_PORT = 18765;

function parseBridgePort(raw) {
  if (raw === undefined || raw === null || String(raw).trim() === '') return null;
  const n = Number(String(raw).trim());
  if (!Number.isInteger(n) || n < 1024 || n > 65534) return NaN;
  return n;
}

async function loadBridgePort() {
  try {
    const res = await chrome.storage.local.get(['nova_ws_port']);
    const p = parseBridgePort(res?.nova_ws_port);
    if (p && !Number.isNaN(p)) return p;
  } catch (_) {}
  return DEFAULT_BRIDGE_PORT;
}

async function resolveBridgeUrls() {
  const port = await loadBridgePort();
  if (port === DEFAULT_BRIDGE_PORT) {
    return { port, wsUrl: WS_URL, probeUrl: PROBE_URL };
  }
  return {
    port,
    wsUrl: `ws://127.0.0.1:${port}`,
    probeUrl: `http://127.0.0.1:${port}`,
  };
}

let lastAuthError = '';
let connectedTabsCount = 0;

async function handleExtMessage(msg, sender) {
  if (msg.cmd === 'status') return { ok: true, data: status };
  if (msg.cmd === 'get_ws_token_status') {
    const token = await loadWsToken();
    const port = await loadBridgePort();
    return {
      ok: true,
      data: {
        configured: Boolean(token),
        authenticated: wsAuthenticated,
        status,
        port,
        extension_version: EXT_VERSION,
        tabs_count: wsAuthenticated ? connectedTabsCount : 0,
        last_auth_error: lastAuthError,
        attached_debuggers: attachedTabs.size,
        attached_tabs: Array.from(attachedTabs.keys()),
        monitored_tabs: Array.from(monitoredTabs.keys()),
      },
    };
  }
  if (msg.cmd === 'reconnect') {
    const token = await loadWsToken();
    if (!token) {
      lastAuthError = '';
      setStatus('unpaired');
      return { ok: true, data: { status: 'unpaired', configured: false } };
    }
    lastAuthError = '';
    if (ws) {
      try { ws.close(); } catch (_) {}
      ws = null;
    }
    wsAuthenticated = false;
    connectWS();
    return { ok: true, data: { status: 'connecting', configured: true } };
  }
  if (msg.cmd === 'set_ws_token') {
    const cleaned = typeof msg.token === 'string' ? msg.token.trim() : '';
    const updates = { nova_ws_token: cleaned };
    if ('port' in msg) {
      const parsedPort = parseBridgePort(msg.port);
      if (Number.isNaN(parsedPort)) {
        return { ok: false, error: 'Invalid port (expected integer 1024-65534)' };
      }
      updates.nova_ws_port = parsedPort && parsedPort !== DEFAULT_BRIDGE_PORT ? parsedPort : '';
    }
    await chrome.storage.local.set(updates);
    lastAuthError = '';
    if (ws) {
      try { ws.close(); } catch (_) {}
      ws = null;
    }
    wsAuthenticated = false;
    connectedTabsCount = 0;
    const activePort = await loadBridgePort();
    if (cleaned) connectWS();
    else setStatus('unpaired');
    return { ok: true, data: { configured: Boolean(cleaned), port: activePort, extension_version: EXT_VERSION } };
  }
  if (msg.cmd === 'set_ws_port') {
    const parsedPort = parseBridgePort(msg.port);
    if (Number.isNaN(parsedPort)) {
      return { ok: false, error: 'Invalid port (expected integer 1024-65534)' };
    }
    await chrome.storage.local.set({ nova_ws_port: parsedPort && parsedPort !== DEFAULT_BRIDGE_PORT ? parsedPort : '' });
    lastAuthError = '';
    if (ws) {
      try { ws.close(); } catch (_) {}
      ws = null;
    }
    wsAuthenticated = false;
    connectedTabsCount = 0;
    const token = await loadWsToken();
    const activePort = await loadBridgePort();
    if (token) connectWS();
    else setStatus('unpaired');
    return { ok: true, data: { configured: Boolean(token), port: activePort, extension_version: EXT_VERSION } };
  }
  if (msg.cmd === 'cookies') return await handleCookies(msg, sender);
  if (msg.cmd === 'cdp') return await handleCDP(msg, sender);
  if (msg.cmd === 'cdp_detach') return await handleCdpDetach(msg, sender);
  if (msg.cmd === 'cdp_monitor') return await handleCdpMonitor(msg, sender);
  if (msg.cmd === 'batch') return await handleBatch(msg, sender);
  if (msg.cmd === 'tabs') {
    try {
      if (msg.method === 'create') {
        if (msg.url !== undefined && msg.url !== null && String(msg.url).trim() !== '') {
          const targetUrl = String(msg.url).trim();
          if (!/^https?:\/\//i.test(targetUrl)) {
            return { ok: false, error: 'Only http:// and https:// URLs are allowed for tabs.create' };
          }
        }
        const tab = await chrome.tabs.create({
          url: msg.url,
          active: msg.active !== undefined ? msg.active : false,
          index: msg.index,
          windowId: msg.windowId,
          openerTabId: msg.openerTabId
        });
        return { ok: true, data: { id: tab.id, url: tab.url, title: tab.title } };
      }
      if (msg.method === 'switch') {
        const tab = await chrome.tabs.update(msg.tabId, { active: true });
        await chrome.windows.update(tab.windowId, { focused: true });
        return { ok: true };
      } else {
        const tabs = (await chrome.tabs.query({})).filter(t => isScriptable(t.url));
        const data = tabs.map(t => ({ id: t.id, url: t.url, title: t.title, active: t.active, windowId: t.windowId }));
        return { ok: true, data };
      }
    } catch (e) { return { ok: false, error: e.message }; }
  }
  if (msg.cmd === 'management') {
    try {
      if (msg.method === 'list') {
        const all = await chrome.management.getAll();
        return { ok: true, data: all.map(e => ({ id: e.id, name: e.name, enabled: e.enabled, type: e.type, version: e.version })) };
      }
      if (msg.method === 'reload') {
        chrome.alarms.create('nova-weblink-self-reload', { when: Date.now() + 200 });
        return { ok: true };
      }
      if (msg.method === 'disable') {
        await chrome.management.setEnabled(msg.extId, false);
        return { ok: true };
      }
      if (msg.method === 'enable') {
        await chrome.management.setEnabled(msg.extId, true);
        return { ok: true };
      }
      return { ok: false, error: 'Unknown method: ' + msg.method };
    } catch (e) { return { ok: false, error: e.message }; }
  }
  if (msg.cmd === 'contentSettings') {
    try {
      const type = msg.type || 'automaticDownloads';
      const setting = msg.setting || 'allow';
      const pattern = msg.pattern || '<all_urls>';
      await chrome.contentSettings[type].set({
        primaryPattern: pattern,
        setting: setting
      });
      return { ok: true };
    } catch (e) { return { ok: false, error: e.message }; }
  }
  return { ok: false, error: 'Unknown cmd: ' + msg.cmd };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  handleExtMessage(msg, sender).then(sendResponse);
  return true;
});

async function handleCookies(msg, sender) {
  try {
    let url = msg.url || sender.tab?.url;
    if (!url && msg.tabId) {
      const tab = await chrome.tabs.get(msg.tabId);
      url = tab.url;
    }
    const origin = url.match(/^https?:\/\/[^\/]+/)[0];
    const all = await chrome.cookies.getAll({ url });
    const part = await chrome.cookies.getAll({ url, partitionKey: { topLevelSite: origin } }).catch(() => []);
    const merged = [...all];
    for (const c of part) {
      if (!merged.some(x => x.name === c.name && x.domain === c.domain)) merged.push(c);
    }
    return { ok: true, data: merged };
  } catch (e) {
    return { ok: false, error: e.message };
  }
}

// --- Opt-in per-tab CDP console & network monitor + task-scoped debugger leases ---
const monitoredTabs = new Map();
const attachedTabs = new Map(); // tabId -> { inFlight, lastUsedAt, timer, detachAfterFinish }
const attachingTabs = new Map(); // tabId -> Promise<void>
const DEBUGGER_IDLE_MS = 60000;
const MAX_MONITOR_EVENTS = 100;
const MAX_PENDING_REQS = 300;

function pushRing(arr, item) {
  arr.push(item);
  if (arr.length > MAX_MONITOR_EVENTS) arr.shift();
}

function formatRemoteArg(arg) {
  if (!arg || typeof arg !== 'object') return String(arg ?? '');
  if ('value' in arg && arg.value !== undefined) {
    return typeof arg.value === 'string' ? arg.value : JSON.stringify(arg.value);
  }
  return arg.description || arg.unserializableValue || arg.type || '';
}

function clearIdleTimer(entry) {
  if (entry && entry.timer) {
    clearTimeout(entry.timer);
    entry.timer = null;
  }
}

function dropAttachedTab(tabId) {
  const entry = attachedTabs.get(tabId);
  if (entry) {
    clearIdleTimer(entry);
    attachedTabs.delete(tabId);
  }
}

function scheduleIdleDetach(tabId) {
  const entry = attachedTabs.get(tabId);
  if (!entry) return;
  clearIdleTimer(entry);
  if (entry.inFlight > 0 || monitoredTabs.has(tabId)) return;
  entry.timer = setTimeout(() => {
    const cur = attachedTabs.get(tabId);
    if (!cur || cur.inFlight > 0 || monitoredTabs.has(tabId)) return;
    if (Date.now() - cur.lastUsedAt >= DEBUGGER_IDLE_MS - 50) {
      detachTabDebugger(tabId);
    }
  }, DEBUGGER_IDLE_MS);
}

function sweepIdleDebuggers() {
  const now = Date.now();
  for (const [tabId, entry] of Array.from(attachedTabs.entries())) {
    if (entry.inFlight === 0 && !monitoredTabs.has(tabId) && (now - entry.lastUsedAt) >= DEBUGGER_IDLE_MS) {
      detachTabDebugger(tabId);
    }
  }
}

async function detachTabDebugger(tabId, { force = false } = {}) {
  const entry = attachedTabs.get(tabId);
  if (entry) {
    clearIdleTimer(entry);
    if (!force && entry.inFlight > 0) {
      entry.detachAfterFinish = true;
      return false;
    }
    attachedTabs.delete(tabId);
  }
  if (!force && monitoredTabs.has(tabId)) return false;
  try { await chrome.debugger.detach({ tabId }); } catch (_) {}
  return true;
}

async function ensureDebugger(tabId) {
  if (monitoredTabs.has(tabId)) return { owned: false, reused: false };
  let entry = attachedTabs.get(tabId);
  if (entry) {
    clearIdleTimer(entry);
    entry.inFlight += 1;
    entry.lastUsedAt = Date.now();
    entry.detachAfterFinish = false;
    return { owned: true, reused: true };
  }
  let pending = attachingTabs.get(tabId);
  if (!pending) {
    pending = chrome.debugger.attach({ tabId }, '1.3')
      .then(() => {
        if (!attachedTabs.has(tabId) && !monitoredTabs.has(tabId)) {
          attachedTabs.set(tabId, {
            inFlight: 0,
            lastUsedAt: Date.now(),
            timer: null,
            detachAfterFinish: false,
          });
        }
      })
      .finally(() => {
        attachingTabs.delete(tabId);
      });
    attachingTabs.set(tabId, pending);
  }
  await pending;
  if (monitoredTabs.has(tabId)) return { owned: false, reused: false };
  entry = attachedTabs.get(tabId);
  if (!entry) {
    throw new Error('Debugger detached before command could start');
  }
  clearIdleTimer(entry);
  entry.inFlight += 1;
  entry.lastUsedAt = Date.now();
  entry.detachAfterFinish = false;
  return { owned: true, reused: false };
}

async function releaseDebugger(tabId, owned, { immediate = false } = {}) {
  if (!owned || monitoredTabs.has(tabId)) return;
  const entry = attachedTabs.get(tabId);
  if (!entry) return;
  entry.inFlight = Math.max(0, entry.inFlight - 1);
  entry.lastUsedAt = Date.now();
  if (entry.inFlight === 0 && (immediate || entry.detachAfterFinish)) {
    await detachTabDebugger(tabId);
    return;
  }
  scheduleIdleDetach(tabId);
}

async function handleCdpDetach(msg, sender) {
  const ids = new Set();
  if (msg.all) {
    for (const id of attachedTabs.keys()) ids.add(id);
  } else if (Array.isArray(msg.tabIds)) {
    for (const raw of msg.tabIds) {
      const n = Number(raw);
      if (Number.isInteger(n) && n > 0) ids.add(n);
    }
  } else {
    const raw = msg.tabId ?? sender.tab?.id;
    const n = Number(raw);
    if (Number.isInteger(n) && n > 0) ids.add(n);
  }
  const detached = [];
  const deferred = [];
  const skippedMonitored = [];
  for (const tabId of ids) {
    if (monitoredTabs.has(tabId)) {
      skippedMonitored.push(tabId);
      continue;
    }
    if (!attachedTabs.has(tabId)) continue;
    const didDetach = await detachTabDebugger(tabId);
    if (didDetach) detached.push(tabId);
    else deferred.push(tabId);
  }
  return {
    ok: true,
    data: {
      detached,
      deferred,
      skipped_monitored: skippedMonitored,
      remaining_attached: attachedTabs.size,
    },
  };
}

async function detachAllDebuggers() {
  const ids = new Set([...monitoredTabs.keys(), ...attachedTabs.keys()]);
  monitoredTabs.clear();
  for (const entry of attachedTabs.values()) clearIdleTimer(entry);
  attachedTabs.clear();
  for (const tabId of ids) {
    try { await chrome.debugger.detach({ tabId }); } catch (_) {}
  }
}

chrome.debugger.onDetach.addListener((source) => {
  const tabId = source?.tabId;
  if (tabId === undefined) return;
  monitoredTabs.delete(tabId);
  dropAttachedTab(tabId);
});

chrome.debugger.onEvent.addListener((source, method, params) => {
  const tabId = source?.tabId;
  if (tabId === undefined) return;
  const st = monitoredTabs.get(tabId);
  if (!st) return;
  try {
    if (method === 'Runtime.consoleAPICalled') {
      const level = params.type || 'log';
      if (level === 'error' || level === 'warning' || level === 'assert') {
        const text = (params.args || []).map(formatRemoteArg).join(' ').slice(0, 500);
        pushRing(st.console, { level, text, ts: Date.now() });
      }
    } else if (method === 'Runtime.exceptionThrown') {
      const det = params.exceptionDetails || {};
      const text = (det.exception?.description || det.text || 'Uncaught exception').slice(0, 500);
      pushRing(st.console, { level: 'exception', text, url: String(det.url || '').slice(0, 200), line: det.lineNumber || 0, ts: Date.now() });
    } else if (method === 'Log.entryAdded') {
      const entry = params.entry || {};
      if (entry.level === 'error' || entry.level === 'warning') {
        pushRing(st.console, { level: entry.level, source: entry.source || 'browser', text: String(entry.text || '').slice(0, 500), url: String(entry.url || '').slice(0, 200), ts: Date.now() });
      }
    } else if (method === 'Network.requestWillBeSent') {
      if (st.pendingReq.size >= MAX_PENDING_REQS) {
        const oldest = st.pendingReq.keys().next().value;
        if (oldest !== undefined) st.pendingReq.delete(oldest);
      }
      st.pendingReq.set(params.requestId, {
        method: String(params.request?.method || 'GET').toUpperCase(),
        url: String(params.request?.url || '').slice(0, 300),
        type: String(params.type || ''),
        ts: Date.now(),
      });
    } else if (method === 'Network.responseReceived') {
      const resp = params.response || {};
      const req = st.pendingReq.get(params.requestId);
      st.pendingReq.delete(params.requestId);
      const status = Number(resp.status || 0);
      if (st.allRequests || status >= 400) {
        pushRing(st.network, {
          method: req?.method || 'GET',
          url: String(resp.url || req?.url || '').slice(0, 300),
          status,
          statusText: String(resp.statusText || ''),
          mimeType: String(resp.mimeType || ''),
          type: String(params.type || req?.type || ''),
          ts: Date.now(),
        });
      }
    } else if (method === 'Network.loadingFailed') {
      const req = st.pendingReq.get(params.requestId);
      st.pendingReq.delete(params.requestId);
      pushRing(st.network, {
        method: req?.method || 'GET',
        url: String(req?.url || '').slice(0, 300),
        error: String(params.errorText || 'Loading failed').slice(0, 200),
        canceled: Boolean(params.canceled),
        blockedReason: params.blockedReason || '',
        type: String(params.type || req?.type || ''),
        ts: Date.now(),
      });
    }
  } catch (_) {}
});

async function handleCdpMonitor(msg, sender) {
  const tabId = msg.tabId || sender.tab?.id;
  if (!tabId) return { ok: false, error: 'no tabId' };
  const method = msg.method || 'read';
  if (method === 'start') {
    const allRequests = Boolean(msg.allRequests);
    const existing = monitoredTabs.get(tabId);
    if (existing) {
      existing.allRequests = allRequests;
      return { ok: true, data: { active: true, mode: 'cdp', tabId, allRequests, already_active: true } };
    }
    try {
      const pending = attachingTabs.get(tabId);
      if (pending) {
        try { await pending; } catch (_) {}
      }
      if (attachedTabs.has(tabId)) {
        dropAttachedTab(tabId);
      } else {
        await chrome.debugger.attach({ tabId }, '1.3');
      }
      monitoredTabs.set(tabId, { console: [], network: [], pendingReq: new Map(), allRequests });
      await chrome.debugger.sendCommand({ tabId }, 'Runtime.enable', {});
      await chrome.debugger.sendCommand({ tabId }, 'Log.enable', {});
      await chrome.debugger.sendCommand({ tabId }, 'Network.enable', {});
      return { ok: true, data: { active: true, mode: 'cdp', tabId, allRequests } };
    } catch (e) {
      monitoredTabs.delete(tabId);
      dropAttachedTab(tabId);
      try { await chrome.debugger.detach({ tabId }); } catch (_) {}
      return { ok: false, error: e.message };
    }
  }
  if (method === 'read') {
    const st = monitoredTabs.get(tabId);
    if (!st) return { ok: true, data: { mode: 'cdp', active: false, tabId, console: [], network: [] } };
    const limit = Math.max(1, Math.min(MAX_MONITOR_EVENTS, Number(msg.limit) || 50));
    const kind = msg.kind || 'all';
    const data = { mode: 'cdp', active: true, tabId };
    if (kind !== 'network') data.console = st.console.slice(-limit);
    if (kind !== 'console') data.network = st.network.slice(-limit);
    if (msg.clear) {
      if (kind !== 'network') st.console.length = 0;
      if (kind !== 'console') st.network.length = 0;
    }
    return { ok: true, data };
  }
  if (method === 'stop') {
    const wasActive = monitoredTabs.delete(tabId);
    dropAttachedTab(tabId);
    if (wasActive) {
      try { await chrome.debugger.sendCommand({ tabId }, 'Network.disable', {}); } catch (_) {}
      try { await chrome.debugger.sendCommand({ tabId }, 'Log.disable', {}); } catch (_) {}
      try { await chrome.debugger.sendCommand({ tabId }, 'Runtime.disable', {}); } catch (_) {}
      try { await chrome.debugger.detach({ tabId }); } catch (_) {}
    }
    return { ok: true, data: { mode: 'cdp', stopped: true, was_active: wasActive, tabId } };
  }
  return { ok: false, error: 'Unknown cdp_monitor method: ' + method };
}

async function handleBatch(msg, sender) {
  const R = [];
  let attached = null;
  let attachedLease = { owned: false, reused: false };
  const resolve$N = (params) => JSON.parse(JSON.stringify(params || {}).replace(/"\$(\d+)\.([^"]+)"/g,
    (_, i, path) => {
      let v = R[+i];
      for (const k of path.split('.')) {
        if (v === null || v === undefined || typeof v !== 'object' || !(k in v)) {
          throw new Error(`Batch ref $${i}.${path} could not be resolved at '${k}'`);
        }
        v = v[k];
      }
      if (v === undefined) throw new Error(`Batch ref $${i}.${path} resolved to undefined`);
      return JSON.stringify(v);
    }));
  try {
    for (const c of msg.commands) {
      if (c.tabId === undefined && msg.tabId !== undefined) c.tabId = msg.tabId;
      if (c.cmd === 'cookies') {
        R.push(await handleCookies(c, sender));
      } else if (c.cmd === 'tabs') {
        const tabs = (await chrome.tabs.query({})).filter(t => isScriptable(t.url));
        R.push({ ok: true, data: tabs.map(t => ({ id: t.id, url: t.url, title: t.title, active: t.active, windowId: t.windowId })) });
      } else if (c.cmd === 'cdp') {
        const tabId = c.tabId || msg.tabId || sender.tab?.id;
        if (attached !== tabId) {
          if (attached) {
            await releaseDebugger(attached, attachedLease.owned, { immediate: Boolean(msg.detach) });
            attached = null;
            attachedLease = { owned: false, reused: false };
          }
          attachedLease = await ensureDebugger(tabId);
          attached = tabId;
        }
        const resolvedParams = resolve$N(c.params);
        let cmdResult;
        try {
          cmdResult = await chrome.debugger.sendCommand({ tabId }, c.method, resolvedParams);
        } catch (sendErr) {
          const sendMsg = sendErr?.message || String(sendErr);
          if (attachedLease.owned && attachedLease.reused && R.length === 0 && /not attached/i.test(sendMsg)) {
            dropAttachedTab(tabId);
            attachedLease = await ensureDebugger(tabId);
            cmdResult = await chrome.debugger.sendCommand({ tabId }, c.method, resolvedParams);
          } else {
            throw sendErr;
          }
        }
        attachedLease.reused = false;
        R.push(cmdResult);
      } else {
        R.push({ ok: false, error: 'unknown cmd: ' + c.cmd });
      }
    }
    if (attached) await releaseDebugger(attached, attachedLease.owned, { immediate: Boolean(msg.detach) });
    return { ok: true, results: R };
  } catch (e) {
    const errMsg = e?.message || String(e);
    if (attached) {
      if (/not attached/i.test(errMsg)) dropAttachedTab(attached);
      else await releaseDebugger(attached, attachedLease.owned, { immediate: Boolean(msg.detach) });
    }
    return { ok: false, error: errMsg, results: R };
  }
}

async function handleCDP(msg, sender) {
  const tabId = msg.tabId || sender.tab?.id;
  if (!tabId) return { ok: false, error: 'no tabId' };
  let lease = { owned: false, reused: false };
  try {
    lease = await ensureDebugger(tabId);
    let result;
    try {
      result = await chrome.debugger.sendCommand({ tabId }, msg.method, msg.params || {});
    } catch (sendErr) {
      const sendMsg = sendErr?.message || String(sendErr);
      if (lease.owned && lease.reused && /not attached/i.test(sendMsg)) {
        dropAttachedTab(tabId);
        lease = await ensureDebugger(tabId);
        result = await chrome.debugger.sendCommand({ tabId }, msg.method, msg.params || {});
      } else {
        throw sendErr;
      }
    }
    await releaseDebugger(tabId, lease.owned, { immediate: Boolean(msg.detach) });
    return { ok: true, data: result };
  } catch (e) {
    const errMsg = e?.message || String(e);
    if (/not attached/i.test(errMsg)) dropAttachedTab(tabId);
    else await releaseDebugger(tabId, lease.owned, { immediate: Boolean(msg.detach) });
    return { ok: false, error: errMsg };
  }
}
// Filter out chrome:// and other internal tabs that can't be scripted
const isScriptable = url => url && /^https?:/.test(url);

// --- Shared page/CDP script builder core ---
function buildExecScript(code, errorHandler) {
  return `(async () => {
    function smartProcessResult(result) {
      if (result === null || result === undefined || typeof result !== 'object') return result;
      try { if (result.window === result && result.document) return '[Window: ' + (result.location?.href || 'about:blank') + ']'; } catch(_){}
      const MAX_ELEMS = 100, MAX_CHARS = 200000;
      const collectElements = (list) => {
        const elements = []; let chars = 0;
        const limit = Math.min(list.length, MAX_ELEMS);
        for (let i = 0; i < limit; i++) {
          const elem = list[i];
          if (elem && elem.nodeType === 1) {
            const h = elem.outerHTML || '';
            if (chars + h.length > MAX_CHARS && elements.length > 0) break;
            elements.push(h); chars += h.length;
          }
        }
        return elements;
      };
      if (typeof jQuery !== 'undefined' && result instanceof jQuery) return collectElements(result);
      if (result instanceof NodeList || result instanceof HTMLCollection) return collectElements(result);
      if (result.nodeType === 1) return result.outerHTML;
      if (!Array.isArray(result) && typeof result === 'object' && 'length' in result && typeof result.length === 'number') {
        const firstElement = result[0];
        if (firstElement && firstElement.nodeType === 1) return collectElements(result);
      }
      try { return JSON.parse(JSON.stringify(result, function(key, value) { if (typeof value === 'object' && value !== null) { if (value.nodeType === 1) return value.outerHTML; if (value === window || value === document) return '[Object]'; try { if (value.window === value && value.document) return '[Window]'; } catch(_){} } return value; })); } catch (e) { return '[无法序列化: ' + e.message + ']'; }
    }
    let executionStarted = false;
    try {
      const jsCode = ${JSON.stringify(code)}.trim();
      const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
      let run;
      // Compile without executing. Never retry user code after a runtime error.
      try { run = new AsyncFunction('return (' + jsCode + '\\n)'); }
      catch (e) {
        if (!(e instanceof SyntaxError)) throw e;
        run = new AsyncFunction(jsCode);
      }
      executionStarted = true;
      const r = await run();
      return { ok: true, data: smartProcessResult(r) };
    } catch (e) {
      ${errorHandler}
    }
  })()`;
}

function buildPageScript(code) {
  return buildExecScript(code, `
      const errMsg = e.message || String(e);
      return { ok: false, error: { name: e.name || 'Error', message: errMsg, stack: e.stack || '', execution_started: executionStarted },
        csp: !executionStarted && (errMsg.includes('Refused to evaluate') || errMsg.includes('unsafe-eval') || errMsg.includes('Content Security Policy')) };
  `);
}

function buildCdpScript(code) {
  return buildExecScript(code, `
      return { ok: false, error: { name: e.name || 'Error', message: e.message || String(e), stack: e.stack || '', execution_started: executionStarted } };
  `);
}

// --- WebSocket Client for TMWebDriver ---
let ws = null;
let status = 'disconnected';
const WS_URL = 'ws://127.0.0.1:18765';
const PROBE_URL = 'http://127.0.0.1:18765';
function safeSend(obj) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  try {
    ws.send(typeof obj === 'string' ? obj : JSON.stringify(obj));
    return true;
  } catch (_) {
    return false;
  }
}
const ACTIVE_ICONS = {
  16: 'icons/icon-16.png',
  32: 'icons/icon-32.png',
  48: 'icons/icon-48.png',
};
const OFFLINE_ICONS = {
  16: 'icons/icon-offline-16.png',
  32: 'icons/icon-offline-32.png',
  48: 'icons/icon-offline-48.png',
};

function updateActionVisuals(stateName, tabCount) {
  if (typeof chrome === 'undefined' || !chrome.action) return;
  try {
    const isConnected = stateName === 'connected';
    chrome.action.setIcon({ path: isConnected ? ACTIVE_ICONS : OFFLINE_ICONS }).catch(() => {});
    if (isConnected) {
      const label = tabCount > 0 ? String(Math.min(tabCount, 99)) : 'ON';
      chrome.action.setBadgeText({ text: label }).catch(() => {});
      chrome.action.setBadgeBackgroundColor({ color: '#046C4E' }).catch(() => {});
      if (chrome.action.setBadgeTextColor) chrome.action.setBadgeTextColor({ color: '#FFFFFF' }).catch(() => {});
      chrome.action.setTitle({ title: `NOVA WebLink · 已连接（${tabCount} 个标签页）` }).catch(() => {});
    } else if (stateName === 'unpaired') {
      chrome.action.setBadgeText({ text: '!' }).catch(() => {});
      chrome.action.setBadgeBackgroundColor({ color: '#D97706' }).catch(() => {});
      if (chrome.action.setBadgeTextColor) chrome.action.setBadgeTextColor({ color: '#FFFFFF' }).catch(() => {});
      chrome.action.setTitle({ title: 'NOVA WebLink · 需要配对令牌' }).catch(() => {});
    } else if (stateName === 'connecting') {
      chrome.action.setBadgeText({ text: '…' }).catch(() => {});
      chrome.action.setBadgeBackgroundColor({ color: '#64748B' }).catch(() => {});
      if (chrome.action.setBadgeTextColor) chrome.action.setBadgeTextColor({ color: '#FFFFFF' }).catch(() => {});
      chrome.action.setTitle({ title: 'NOVA WebLink · 正在连接本机 NOVA…' }).catch(() => {});
    } else {
      chrome.action.setBadgeText({ text: '' }).catch(() => {});
      chrome.action.setTitle({ title: 'NOVA WebLink · 未连接' }).catch(() => {});
    }
  } catch (_) {}
}

function setStatus(s) {
  const changed = s !== status;
  status = s;
  updateActionVisuals(s, connectedTabsCount);
  if (!changed) return;
  chrome.tabs.query({}).then(T => T.forEach(t => {
    chrome.tabs.sendMessage(t.id, { type: 'nova_weblink_status', data: s }).catch(() => {});
  }));
}

function scheduleProbe() {
  // Use chrome.alarms to survive MV3 service worker suspension
  chrome.alarms.create('nova-weblink-probe', { delayInMinutes: 0.083 }); // ~5s
}

function scheduleKeepalive() {
  // Keep SW alive while WS is connected (~25s, under 30s SW timeout)
  chrome.alarms.create('nova-weblink-keepalive', { delayInMinutes: 0.4 }); // ~24s
}

async function isServerAlive() {
  try {
    const { probeUrl } = await resolveBridgeUrls();
    const ctrl = new AbortController();
    setTimeout(() => ctrl.abort(), 2000);
    await fetch(probeUrl, { signal: ctrl.signal });
    return true; // Got HTTP response → port is listening
  } catch (e) {
    return false; // Network error (connection refused) or timeout → server not alive
  }
}

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name === 'nova-weblink-self-reload' || alarm.name === 'tmwd-self-reload') {
    chrome.runtime.reload();
    return;
  }
  if (alarm.name === 'nova-weblink-keepalive' || alarm.name === 'tmwd-ws-keepalive') {
    sweepIdleDebuggers();
    // Keepalive: ping to keep SW alive + detect dead connections
    if (ws && ws.readyState === WebSocket.OPEN) {
      try { ws.send('{"type":"ping"}'); } catch (_) {}
      scheduleKeepalive();
    } else {
      // Connection lost, switch to probe mode
      ws = null;
      scheduleProbe();
    }
  }
  if (alarm.name === 'nova-weblink-probe' || alarm.name === 'tmwd-ws-probe') {
    if (ws && ws.readyState <= 1) return; // Already connected/connecting
    const token = await loadWsToken();
    if (!token) {
      setStatus('unpaired');
      scheduleProbe();
      return;
    }
    if (await isServerAlive()) {
      console.log('[NOVA-WebLink] Server detected, connecting...');
      connectWS();
    } else {
      if (status !== 'unpaired') setStatus('disconnected');
      scheduleProbe(); // Server not up, keep probing
    }
  }
});

async function handleWsExec(data) {
  const tabId = data.tabId;
  console.log('[NOVA-WebLink] Exec request', data.id, 'on tab', tabId);
  safeSend({ type: 'ack', id: data.id });
  if (!tabId) {
    safeSend({ type: 'error', id: data.id, error: 'No tabId provided' });
    return;
  }
  // Use onCreated listener to reliably capture new tabs (avoids race condition with query-diff)
  const newTabIds = new Set();
  const onCreated = (tab) => { newTabIds.add(tab.id); };
  chrome.tabs.onCreated.addListener(onCreated);
  try {
    let res;
    try {
      const result = await chrome.scripting.executeScript({
        target: { tabId },
        world: 'MAIN',
        func: async (s) => await eval(s),
        args: [buildPageScript(data.code)]
      });
      res = result[0]?.result;
      if (res === null || res === undefined) {
        console.log('[NOVA-WebLink] executeScript returned no result; execution state is uncertain');
        res = { ok: false, error: { name: 'Error', message: 'executeScript returned no result; do not retry blindly', stack: '', execution_started: true }, csp: false };
      }
    } catch (e) {
      console.log('[NOVA-WebLink] scripting.executeScript failed:', e.message);
      const message = e.message || String(e);
      // Only an explicit eval CSP rejection proves our eval(s) never started.
      res = { ok: false, error: { name: e.name || 'Error', message, stack: e.stack || '', execution_started: false },
        csp: /Refused to evaluate|unsafe-eval/.test(message) };
    }
    // CDP fallback for CSP-restricted pages
    if (res && !res.ok && res.csp) {
      console.log('[NOVA-WebLink] CDP fallback for tab', tabId);
      const wrappedCode = buildCdpScript(data.code);
      let lease = { owned: false, reused: false };
      try {
        lease = await ensureDebugger(tabId);
        let cdpRes;
        try {
          cdpRes = await chrome.debugger.sendCommand({ tabId }, 'Runtime.evaluate', {
            expression: wrappedCode, awaitPromise: true, returnByValue: true
          });
        } catch (sendErr) {
          const sendMsg = sendErr?.message || String(sendErr);
          if (lease.owned && lease.reused && /not attached/i.test(sendMsg)) {
            dropAttachedTab(tabId);
            lease = await ensureDebugger(tabId);
            cdpRes = await chrome.debugger.sendCommand({ tabId }, 'Runtime.evaluate', {
              expression: wrappedCode, awaitPromise: true, returnByValue: true
            });
          } else {
            throw sendErr;
          }
        }
        await releaseDebugger(tabId, lease.owned);
        if (cdpRes.exceptionDetails) {
          const desc = cdpRes.exceptionDetails.exception?.description || 'CDP Error';
          res = { ok: false, error: { name: 'Error', message: desc, stack: desc } };
        } else {
          res = cdpRes.result.value;
        }
      } catch (cdpErr) {
        const errMsg = cdpErr?.message || String(cdpErr);
        if (/not attached/i.test(errMsg)) dropAttachedTab(tabId);
        else await releaseDebugger(tabId, lease.owned);
        res = { ok: false, error: { name: 'Error', message: 'CDP fallback failed: ' + errMsg, stack: '' } };
      }
    }
    // Grace period for async tab creation (e.g. link click with target=_blank)
    if (newTabIds.size === 0) await new Promise(r => setTimeout(r, 200));
    chrome.tabs.onCreated.removeListener(onCreated);
    // Get full info for captured new tabs
    const newTabs = [];
    for (const id of newTabIds) {
      try { const t = await chrome.tabs.get(id); newTabs.push({id: t.id, url: t.url, title: t.title}); } catch (_) {}
    }
    if (res?.ok) {
      safeSend({ type: 'result', id: data.id, result: res.data, newTabs });
    } else {
      console.log(res);
      safeSend({ type: 'error', id: data.id, error: res?.error || 'Unknown error', newTabs });
    }
  } catch (e) {
    safeSend({ type: 'error', id: data.id, error: { name: e.name || 'Error', message: e.message || String(e), stack: e.stack || '' } });
  } finally {
    chrome.tabs.onCreated.removeListener(onCreated);
  }
}

let wsAuthenticated = false;
let pendingServerNonce = '';
let pendingClientNonce = '';

async function loadWsToken() {
  try {
    const res = await chrome.storage.local.get(['nova_ws_token']);
    return typeof res?.nova_ws_token === 'string' ? res.nova_ws_token.trim() : '';
  } catch (_) {
    return '';
  }
}

function randomHex(byteLen) {
  const bytes = new Uint8Array(byteLen);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

async function hmacSha256Hex(secret, message) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    'raw',
    enc.encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign']
  );
  const sig = await crypto.subtle.sign('HMAC', key, enc.encode(message));
  return Array.from(new Uint8Array(sig), (b) => b.toString(16).padStart(2, '0')).join('');
}

function constantTimeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

async function connectWS() {
  if (ws && ws.readyState <= 1) return; // CONNECTING or OPEN
  const existingToken = await loadWsToken();
  if (!existingToken) {
    setStatus('unpaired');
    scheduleProbe();
    return;
  }
  const { wsUrl } = await resolveBridgeUrls();
  if (ws && ws.readyState <= 1) return;
  ws = null;
  wsAuthenticated = false;
  pendingServerNonce = '';
  pendingClientNonce = '';
  console.log('[NOVA-WebLink] Connecting to', wsUrl);
  try {
    ws = new WebSocket(wsUrl);
    setStatus('connecting');
  } catch (e) {
    console.error('[NOVA-WebLink] Constructor error:', e);
    ws = null;
    setStatus('disconnected');
    scheduleProbe();
    return;
  }
  ws.onopen = async () => {
    console.log('[NOVA-WebLink] Socket opened; awaiting mutual auth challenge');
  };
  ws.onmessage = async (event) => {
    try {
      const data = JSON.parse(event.data);
      if (data.type === 'auth_challenge' && typeof data.nonce === 'string' && data.nonce.length >= 16) {
        const token = await loadWsToken();
        if (!token) {
          console.warn('[NOVA-WebLink] Missing NOVA pairing token; refusing unauthenticated bridge');
          setStatus('unpaired');
          try { ws?.close(); } catch (_) {}
          return;
        }
        pendingServerNonce = data.nonce;
        pendingClientNonce = randomHex(16);
        const proof = await hmacSha256Hex(token, `client:${pendingServerNonce}:${pendingClientNonce}`);
        safeSend({ type: 'auth_hello', client_nonce: pendingClientNonce, proof });
        return;
      }
      if (data.type === 'auth_ok') {
        const token = await loadWsToken();
        if (!token || !pendingServerNonce || !pendingClientNonce) {
          try { ws?.close(); } catch (_) {}
          return;
        }
        const expected = await hmacSha256Hex(token, `server:${pendingServerNonce}:${pendingClientNonce}`);
        if (!constantTimeEqual(String(data.server_proof || ''), expected)) {
          console.error('[NOVA-WebLink] Server proof verification failed; aborting connection');
          lastAuthError = 'server_proof_mismatch';
          wsAuthenticated = false;
          setStatus('unpaired');
          try { ws?.close(); } catch (_) {}
          return;
        }
        wsAuthenticated = true;
        lastAuthError = '';
        const tabs = (await chrome.tabs.query({})).filter(t => isScriptable(t.url));
        connectedTabsCount = tabs.length;
        setStatus('connected');
        scheduleKeepalive(); // Keep SW alive while connected
        safeSend({
          type: 'ext_ready',
          protocol: 'nova-web-2',
          extension_version: EXT_VERSION,
          tabs: tabs.map(t => ({ id: t.id, url: t.url, title: t.title }))
        });
        console.log('[NOVA-WebLink] Authenticated (v' + EXT_VERSION + ') & sent ext_ready with', tabs.length, 'tabs');
        return;
      }
      if (data.type === 'auth_error') {
        console.error('[NOVA-WebLink] Auth rejected by server:', data.error);
        lastAuthError = String(data.error || 'Authentication rejected');
        wsAuthenticated = false;
        connectedTabsCount = 0;
        setStatus('unpaired');
        try { ws?.close(); } catch (_) {}
        return;
      }
      if (!wsAuthenticated) {
        console.warn('[NOVA-WebLink] Ignoring command before mutual authentication');
        return;
      }
      if (data.id && data.code) {
        let parsedCmd = null;
        if (typeof data.code === 'string') {
          const trimmed = data.code.trim();
          if (trimmed.startsWith('{')) {
            try {
              const p = JSON.parse(trimmed);
              if (p && typeof p === 'object' && !Array.isArray(p) && typeof p.cmd === 'string' && p.cmd) {
                parsedCmd = p;
              }
            } catch (_) {}
          }
        } else if (typeof data.code === 'object' && data.code !== null && !Array.isArray(data.code) && typeof data.code.cmd === 'string' && data.code.cmd) {
          parsedCmd = data.code;
        }
        if (parsedCmd) {
          // Custom protocol message → route to handleExtMessage
          safeSend({ type: 'ack', id: data.id });
          if (parsedCmd.tabId === undefined && data.tabId !== undefined) parsedCmd.tabId = data.tabId;
          const res = await handleExtMessage(parsedCmd, {});
          const reply = { type: res.ok ? 'result' : 'error', id: data.id, result: res.data ?? res.results ?? res, error: res.error };
          if (res.results !== undefined) reply.results = res.results;
          safeSend(reply);
        } else if (typeof data.code === 'string') {
          // Plain JS code (including array/object expressions)
          await handleWsExec(data);
        } else {
          safeSend({ type: 'error', id: data.id, error: 'Unsupported code payload' });
        }
      }
    } catch (e) {
      console.error('[NOVA-WebLink] message parse error', e);
    }
  };
  ws.onclose = () => {
    console.log('[NOVA-WebLink] Disconnected');
    wsAuthenticated = false;
    connectedTabsCount = 0;
    pendingServerNonce = '';
    pendingClientNonce = '';
    detachAllDebuggers();
    if (status !== 'unpaired') setStatus('disconnected');
    ws = null;
    scheduleProbe();
  };
  ws.onerror = (e) => {
    console.error('[NOVA-WebLink] Error:', e);
    // onclose will fire after this, which triggers reconnect
  };
}

// Initial connect + wake-up hooks
updateActionVisuals(status, 0);
connectWS();
chrome.runtime.onStartup.addListener(() => connectWS());
chrome.runtime.onInstalled.addListener(() => connectWS());

// Sync tab list on changes
async function sendTabsUpdate() {
  if (!ws || ws.readyState !== WebSocket.OPEN || !wsAuthenticated) return;
  const tabs = (await chrome.tabs.query({})).filter(t => isScriptable(t.url));
  connectedTabsCount = tabs.length;
  updateActionVisuals('connected', connectedTabsCount);
  safeSend({
    type: 'tabs_update',
    tabs: tabs.map(t => ({ id: t.id, url: t.url, title: t.title }))
  });
}
chrome.tabs.onUpdated.addListener((_, changeInfo) => {
  if (changeInfo.status === 'complete') sendTabsUpdate();
});
chrome.tabs.onRemoved.addListener((tabId) => { monitoredTabs.delete(tabId); dropAttachedTab(tabId); sendTabsUpdate(); });
chrome.tabs.onCreated.addListener(() => sendTabsUpdate());
