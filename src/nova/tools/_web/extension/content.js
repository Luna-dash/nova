;(function () {
  // Sync invisible connection flag only; status indicator lives natively on the toolbar icon badge.
  const syncFlag = (s) => {
    const val = (s === 'connected') ? '1' : '0';
    try {
      document.documentElement.dataset.novaWeblinkConnected = val;
      document.documentElement.dataset.tmwdConnected = val;
    } catch (_) {}
  };
  chrome.runtime.onMessage.addListener((m) => {
    if (m && (m.type === 'nova_weblink_status' || m.type === 'tmwd_status')) {
      syncFlag(m.data);
    }
  });
  chrome.runtime.sendMessage({ cmd: 'status' }, (r) => {
    syncFlag(r?.ok ? r.data : 'disconnected');
  });
})();
