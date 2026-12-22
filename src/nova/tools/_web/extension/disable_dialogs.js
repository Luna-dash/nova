// Preserve native browser alert/confirm/prompt by default.
// Only intercept a single dialog on the explicitly targeted tab when an active,
// unexpired, one-shot preset was arm-ed via {"action":"dialog","preset":true,...}.
try { delete Navigator.prototype.webdriver; delete navigator.webdriver; } catch (e) {}
(function() {
  const _origAlert = window.alert.bind(window);
  const _origConfirm = window.confirm.bind(window);
  const _origPrompt = window.prompt.bind(window);
  const _log = console.log.bind(console);
  const isConnected = () => {
    try {
      const ds = document.documentElement?.dataset;
      return ds?.novaWeblinkConnected === '1' || ds?.tmwdConnected === '1';
    } catch (_) { return false; }
  };
  function toast(type, msg) {
    _log('[NOVA-WebLink] ' + type + ' handled via explicit preset:', msg);
    try {
      const d = document.createElement('div');
      d.textContent = '[' + type + '] ' + msg;
      Object.assign(d.style, {
        position: 'fixed', top: '12px', right: '12px', zIndex: '2147483647',
        background: '#222', color: '#fff', padding: '10px 18px', borderRadius: '8px',
        fontSize: '14px', maxWidth: '420px', wordBreak: 'break-all',
        boxShadow: '0 4px 16px rgba(0,0,0,.3)', opacity: '1',
        transition: 'opacity .5s', pointerEvents: 'none'
      });
      (document.body || document.documentElement).appendChild(d);
      setTimeout(() => { d.style.opacity = '0'; }, 3000);
      setTimeout(() => { d.remove(); }, 3600);
    } catch (e) {}
  }
  function consumeReply() {
    try {
      const r = window.__novaDialogReply;
      if (!r || typeof r !== 'object') return null;
      delete window.__novaDialogReply;
      if (!isConnected()) return null;
      if (typeof r.expiresAt === 'number' && Date.now() > r.expiresAt) return null;
      if (typeof r.url === 'string' && r.url && r.url !== window.location.href) return null;
      return r;
    } catch (_) {}
    return null;
  }
  window.alert = function(msg) {
    const reply = consumeReply();
    if (!reply) return _origAlert(msg);
    toast('alert', msg);
  };
  window.confirm = function(msg) {
    const reply = consumeReply();
    if (!reply) return _origConfirm(msg);
    const accepted = 'accept' in reply ? Boolean(reply.accept) : false;
    toast('confirm', msg);
    return accepted;
  };
  window.prompt = function(msg, def) {
    const reply = consumeReply();
    if (!reply) return _origPrompt(msg, def);
    toast('prompt', msg);
    if (reply.accept === false) return null;
    if (reply.promptText !== undefined) return String(reply.promptText);
    return def !== undefined ? String(def) : '';
  };
})();
