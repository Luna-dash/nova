document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('saveToken').addEventListener('click', saveWsToken);
  document.getElementById('savePort').addEventListener('click', saveWsPort);
  document.getElementById('clearToken').addEventListener('click', clearWsToken);
  document.getElementById('reconnectBtn').addEventListener('click', triggerReconnect);
  document.getElementById('wsToken').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') saveWsToken();
  });
  refreshTokenStatus();
});

function setFeedback(text) {
  const el = document.getElementById('feedback');
  if (el) el.textContent = text || '';
}

async function refreshTokenStatus() {
  const pill = document.getElementById('statusPill');
  const pillLabel = document.getElementById('statusLabel');
  const headline = document.getElementById('statusHeadline');
  const detail = document.getElementById('statusDetail');
  const verEl = document.getElementById('extVer');
  const portInput = document.getElementById('wsPort');
  const portSummary = document.getElementById('portSummary');
  const endpointEl = document.getElementById('endpointLabel');
  const brandIcon = document.getElementById('brandIcon');
  const pairHint = document.getElementById('pairHint');
  const clearBtn = document.getElementById('clearToken');

  try {
    const resp = await chrome.runtime.sendMessage({ cmd: 'get_ws_token_status' });
    if (!resp?.ok) {
      pill.className = 'status-pill warning';
      pillLabel.textContent = '异常';
      headline.textContent = '无法读取桥接状态';
      detail.textContent = '请在 chrome://extensions 刷新 NOVA WebLink。';
      return;
    }
    const {
      configured = false,
      authenticated = false,
      status = 'disconnected',
      port = 18765,
      extension_version = '',
      tabs_count = 0,
      last_auth_error = '',
    } = resp.data || {};

    if (verEl && extension_version) verEl.textContent = `v${extension_version}`;
    if (portSummary) portSummary.textContent = String(port);
    if (endpointEl) endpointEl.textContent = `127.0.0.1:${port}`;
    if (portInput && document.activeElement !== portInput) portInput.value = String(port);
    if (clearBtn) clearBtn.style.display = configured ? 'inline' : 'none';

    if (authenticated && status === 'connected') {
      pill.className = 'status-pill connected';
      pillLabel.textContent = '已连接';
      headline.textContent = `已接入 ${tabs_count} 个标签页`;
      detail.textContent = '双向认证已建立，等待 NOVA 按需调用。';
      if (brandIcon) brandIcon.src = 'icons/icon-48.png';
      if (pairHint) pairHint.textContent = '已配对完成。如需更换令牌或端口，可直接覆盖保存。';
    } else if (!configured) {
      pill.className = 'status-pill warning';
      pillLabel.textContent = '未配对';
      headline.textContent = '尚未配置配对令牌';
      detail.textContent = `需粘贴 state/web-bridge-${port}.ws-secret 令牌`;
      if (brandIcon) brandIcon.src = 'icons/icon-offline-48.png';
      if (pairHint) pairHint.textContent = '在 NOVA 桌面「设置 → 运行时能力」点击「复制配对令牌」后粘贴到上方。';
    } else if (last_auth_error) {
      pill.className = 'status-pill warning';
      pillLabel.textContent = '令牌不匹配';
      headline.textContent = '双向认证被拒绝';
      detail.textContent = '请重新从 NOVA 桌面复制最新配对令牌并保存。';
      if (brandIcon) brandIcon.src = 'icons/icon-offline-48.png';
    } else if (status === 'connecting') {
      pill.className = 'status-pill';
      pillLabel.textContent = '连接中';
      headline.textContent = '正在连接本机 NOVA…';
      detail.textContent = `尝试握手 127.0.0.1:${port}`;
      if (brandIcon) brandIcon.src = 'icons/icon-offline-48.png';
    } else {
      pill.className = 'status-pill';
      pillLabel.textContent = '未连接';
      headline.textContent = '未检测到本机 NOVA 桥接';
      detail.textContent = '在 NOVA 开启浏览器能力并触发扫描后将自动连上。';
      if (brandIcon) brandIcon.src = 'icons/icon-offline-48.png';
    }
  } catch (e) {
    pill.className = 'status-pill warning';
    pillLabel.textContent = '错误';
    headline.textContent = '状态读取失败';
    detail.textContent = e.message || String(e);
  }
}

async function saveWsToken() {
  const input = document.getElementById('wsToken');
  const portInput = document.getElementById('wsPort');
  const token = (input.value || '').trim();
  const port = portInput ? (portInput.value || '').trim() : '';
  if (!token) {
    setFeedback('请先粘贴配对令牌');
    return;
  }
  try {
    const resp = await chrome.runtime.sendMessage({ cmd: 'set_ws_token', token, port });
    if (!resp?.ok) {
      setFeedback('保存失败：' + (resp?.error || '未知错误'));
      return;
    }
    input.value = '';
    setFeedback(`已保存令牌（端口 ${resp.data?.port || 18765}），正在连接…`);
    setTimeout(refreshTokenStatus, 450);
  } catch (e) {
    setFeedback('保存失败：' + e.message);
  }
}

async function saveWsPort() {
  const portInput = document.getElementById('wsPort');
  const port = portInput ? (portInput.value || '').trim() : '';
  try {
    const resp = await chrome.runtime.sendMessage({ cmd: 'set_ws_port', port });
    if (!resp?.ok) {
      setFeedback('端口无效：' + (resp?.error || '请输入 1024-65534'));
      return;
    }
    setFeedback(`已切换至端口 ${resp.data?.port || 18765}`);
    setTimeout(refreshTokenStatus, 450);
  } catch (e) {
    setFeedback('保存端口失败：' + e.message);
  }
}

async function clearWsToken() {
  try {
    await chrome.runtime.sendMessage({ cmd: 'set_ws_token', token: '' });
    setFeedback('已清除本机配对令牌');
    setTimeout(refreshTokenStatus, 250);
  } catch (e) {
    setFeedback('清除失败：' + e.message);
  }
}

async function triggerReconnect() {
  setFeedback('正在尝试重连…');
  try {
    await chrome.runtime.sendMessage({ cmd: 'reconnect' });
    setTimeout(() => {
      setFeedback('');
      refreshTokenStatus();
    }, 500);
  } catch (e) {
    setFeedback('重连失败：' + e.message);
  }
}
