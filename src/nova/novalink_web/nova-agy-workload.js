// NOVA AGY / Workbench remote workload UI for NovaLink Shell.
// Independent of NOVA Chat (@nova/workload):
// - Room management (create/select) with scoped per-node+workload persistence
// - Explicit ACP connection lifecycle (never auto-spawns, auto-authenticates, or auto-reconnects)
// - Real-time room state via `snapshot` stream (/stream/rooms/{room}/state)
// - Lossless event journal via `ordered_log` stream (/stream/rooms/{room}/events) + createOrderedLogConsumer
// - Interactive ACP tool permission approvals and NOVA assistant task approvals
// - Full resource cleanup on unmount / workload switch

function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function getLifecycleTracker() {
  if (typeof window === 'undefined') return null;
  if (!window.__nlAgyWorkloadLifecycle) {
    window.__nlAgyWorkloadLifecycle = {
      mounts: 0,
      unmounts: 0,
      activeStreams: 0,
      resyncs: 0,
    };
  }
  return window.__nlAgyWorkloadLifecycle;
}

function safeStorageGet(storage, key) {
  try {
    return storage?.getItem?.(key) || '';
  } catch {
    return '';
  }
}

function safeStorageSet(storage, key, val) {
  try {
    if (!storage) return;
    if (val) storage.setItem(key, val);
    else storage.removeItem?.(key);
  } catch {}
}

function createFallbackOrderedLogConsumer({ fetchSnapshot, onUpdate, onError, maxEntries = 500, maxPending = 256 }) {
  let entries = [];
  let entryMap = new Map();
  let cursor = 0;
  let epoch = '';
  let gen = 0;
  let recovering = false;
  let pending = [];
  let activeController = null;
  let disposed = false;

  function abortInflight() {
    if (activeController) {
      try { activeController.abort(); } catch {}
      activeController = null;
    }
  }

  function emitUpdate() {
    onUpdate?.([...entries], { epoch, cursor, recovering });
  }

  async function recover(reasonInfo = null) {
    if (disposed || typeof fetchSnapshot !== 'function') return;
    abortInflight();
    const myGen = ++gen;
    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    activeController = ctrl;
    recovering = true;
    pending = [];
    emitUpdate();
    try {
      const snap = await fetchSnapshot({ after: 0, epoch, signal: ctrl?.signal, reason: reasonInfo });
      if (disposed || myGen !== gen) return;
      const snapEpoch = String(snap?.epoch || reasonInfo?.stream_epoch || reasonInfo?.epoch || epoch || '');
      const merged = new Map();
      let maxSeq = Number(snap?.latest_seq || 0);
      if (!Number.isFinite(maxSeq) || maxSeq < 0) maxSeq = 0;
      for (const item of (Array.isArray(snap?.entries) ? snap.entries : [])) {
        const seq = Number(item?.seq);
        if (!Number.isFinite(seq) || seq <= 0) continue;
        if (snapEpoch && item.epoch && String(item.epoch) !== snapEpoch) continue;
        merged.set(seq, item);
        if (seq > maxSeq) maxSeq = seq;
      }
      for (const item of pending) {
        const seq = Number(item?.seq);
        if (!Number.isFinite(seq) || seq <= 0) continue;
        if (snapEpoch && item.epoch && String(item.epoch) !== snapEpoch) continue;
        merged.set(seq, item);
        if (seq > maxSeq) maxSeq = seq;
      }
      const sorted = Array.from(merged.values()).sort((a, b) => Number(a.seq) - Number(b.seq));
      entries = sorted.length > maxEntries ? sorted.slice(sorted.length - maxEntries) : sorted;
      entryMap = new Map(entries.map((item) => [Number(item.seq), item]));
      epoch = snapEpoch;
      cursor = maxSeq;
      pending = [];
      recovering = false;
      activeController = null;
      emitUpdate();
    } catch (err) {
      if (disposed || myGen !== gen) return;
      recovering = false;
      pending = [];
      activeController = null;
      onError?.(err);
      throw err;
    }
  }

  return {
    get cursor() { return cursor; },
    get epoch() { return epoch; },
    get entries() { return [...entries]; },
    get recovering() { return recovering; },
    recover,
    handleMessage(msg) {
      if (disposed || !msg || typeof msg !== 'object') return;
      if (msg.type === 'stream_gap' || msg.type === 'resync_required') {
        void recover(msg).catch(() => {});
        return;
      }
      const seq = Number(msg.seq);
      if (!Number.isFinite(seq) || seq <= 0) return;
      if (recovering) {
        pending.push(msg);
        if (pending.length > maxPending) {
          void recover({ type: 'stream_gap', reason: 'queue_overflow' }).catch(() => {});
        }
        return;
      }
      if (msg.epoch) {
        if (!epoch) epoch = String(msg.epoch);
        else if (String(msg.epoch) !== epoch) {
          void recover({ type: 'stream_gap', reason: 'epoch_changed', stream_epoch: String(msg.epoch) }).catch(() => {});
          return;
        }
      }
      if (seq <= cursor || entryMap.has(seq)) return;
      cursor = seq;
      entryMap.set(seq, msg);
      entries.push(msg);
      if (entries.length > maxEntries) {
        entries = entries.slice(entries.length - maxEntries);
        entryMap = new Map(entries.map((item) => [Number(item.seq), item]));
      }
      emitUpdate();
    },
    dispose() {
      disposed = true;
      abortInflight();
      gen += 1;
      pending = [];
    },
  };
}

const EVENT_FILTER_GROUPS = {
  all: null,
  agent_update: 'agent_update',
  user_message: 'user_message,handoff_attached',
  permission: 'permission_requested,permission_resolved',
  assistant: 'assistant_proposed,assistant_task',
  lifecycle: 'room_created,connected,disconnected,provider_session_replaced,turn_finished,turn_failed,error',
};

function statusLabel(status) {
  switch (status) {
    case 'ready': return '已连接 · 就绪';
    case 'running': return '运行中';
    case 'connecting': return '连接中';
    case 'failed': return '连接中断';
    default: return '未连接';
  }
}

function summarizeEventPayload(entry) {
  const p = entry?.payload && typeof entry.payload === 'object' ? entry.payload : {};
  const kind = String(entry?.kind || '');
  if (kind === 'user_message') return String(p.text || '');
  if (kind === 'handoff_attached') return `[交接摘要] ${String(p.text || '')}`;
  if (kind === 'agent_update') {
    if (typeof p.content?.text === 'string') return p.content.text;
    if (typeof p.text === 'string') return p.text;
    if (typeof p.message === 'string') return p.message;
    if (typeof p.title === 'string') return `${p.sessionUpdate || 'update'}: ${p.title}`;
    return JSON.stringify(p);
  }
  if (kind === 'permission_requested') return `请求审批：${p.title || p.id || ''}`;
  if (kind === 'permission_resolved') return `审批结果：${p.outcome || ''}${p.optionId ? ` (${p.optionId})` : ''}`;
  if (kind === 'assistant_proposed') return `提议助理任务：${p.prompt || ''}`;
  if (kind === 'assistant_task') return `助理任务 ${String(p.task || '').slice(0, 8)} → ${p.status || ''}`;
  if (kind === 'connected') return `会话已绑定：${p.provider_session || ''}`;
  if (kind === 'disconnected') return `已断开：${p.reason || 'user'}`;
  if (kind === 'turn_finished') return `本轮结束：${p.stopReason || 'end_turn'}`;
  if (kind === 'turn_failed') return `本轮失败：${p.error || 'error'}`;
  if (kind === 'error') return `错误：${p.message || ''}`;
  return JSON.stringify(p);
}

export function mount(container, ctx) {
  const tracker = getLifecycleTracker();
  if (tracker) tracker.mounts += 1;

  const storage = typeof localStorage !== 'undefined' ? localStorage : null;
  const nodeId = String(ctx.nodeId || 'local');
  const workloadId = String(ctx.workload?.id || 'agy');
  const roomStorageKey = `nl-agy-room:${nodeId}:${workloadId}`;

  let disposed = false;
  const pendingRooms = new Set();
  // Map values double as revision tokens: retyping the same string is a new draft.
  const drafts = new Map();
  let errorMsg = '';
  let rooms = [];
  let selectedRoomId = safeStorageGet(storage, roomStorageKey) || '';
  let roomState = null;
  let events = [];
  let eventFilter = 'all';
  let showCreateForm = false;

  // Form inputs (never persisted or auto-submitted for safety)
  let createTitle = 'AGY + NOVA';
  let createWorkspace = '';
  let createAssistant = false;
  let binaryPath = '';
  let authMethod = 'oauth-personal';
  let consentChecked = false;
  let handoffText = '';

  let stateStream = null;
  let eventStream = null;
  let eventConsumer = null;
  let openStreamCount = 0;
  let resyncCount = 0;
  let roomsReqGen = 0;
  let roomReqGen = 0;
  let selectRoomGen = 0;
  let eventStreamGen = 0;

  const doc = container?.ownerDocument || (typeof document !== 'undefined' ? document : null);
  const root = doc.createElement('section');
  root.className = 'nl-agy-app';
  root.setAttribute('data-workload', workloadId);
  root.setAttribute('data-node-id', nodeId);
  root.setAttribute('data-theme', ctx.shell?.getTheme?.() || 'light');
  root.setAttribute('data-open-streams', '0');
  root.setAttribute('data-event-cursor', '0');
  root.setAttribute('data-event-epoch', '');
  root.setAttribute('data-resync-count', '0');
  root.setAttribute('data-room-status', 'none');

  const style = doc.createElement('style');
  style.textContent = `
    .nl-agy-app {
      --agy-bg: #f8fafc;
      --agy-surface: #ffffff;
      --agy-well: #f1f5f9;
      --agy-border: rgba(15, 23, 42, 0.12);
      --agy-ink: #0f172a;
      --agy-soft: #475569;
      --agy-faint: #64748b;
      --agy-accent: #2563eb;
      --agy-accent-ink: #ffffff;
      --agy-ok: #059669;
      --agy-warn-bg: rgba(245, 158, 11, 0.12);
      --agy-warn-bd: rgba(245, 158, 11, 0.35);
      --agy-warn-ink: #92400e;
      --agy-danger: #dc2626;
      --agy-danger-bg: rgba(220, 38, 38, 0.10);
      display: grid;
      grid-template-columns: 300px minmax(0, 1fr);
      gap: 16px;
      min-height: calc(100vh - 110px);
      color: var(--agy-ink);
      font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    .nl-agy-app[data-theme="dark"] {
      --agy-bg: #0b1120;
      --agy-surface: #111827;
      --agy-well: #1e293b;
      --agy-border: rgba(148, 163, 184, 0.20);
      --agy-ink: #f1f5f9;
      --agy-soft: #cbd5e1;
      --agy-faint: #94a3b8;
      --agy-accent: #3b82f6;
      --agy-ok: #34d399;
      --agy-warn-bg: rgba(245, 158, 11, 0.16);
      --agy-warn-bd: rgba(245, 158, 11, 0.38);
      --agy-warn-ink: #fcd34d;
      --agy-danger: #f87171;
      --agy-danger-bg: rgba(248, 113, 113, 0.15);
    }
    @media (max-width: 860px) {
      .nl-agy-app { grid-template-columns: 1fr; }
    }
    .nl-agy-panel {
      background: var(--agy-surface);
      border: 1px solid var(--agy-border);
      border-radius: 14px;
      padding: 14px;
      display: flex;
      flex-direction: column;
      gap: 12px;
      min-width: 0;
    }
    .nl-agy-main {
      display: flex;
      flex-direction: column;
      gap: 14px;
      min-width: 0;
    }
    .nl-agy-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
    .nl-agy-btn {
      border: 1px solid var(--agy-border);
      background: var(--agy-surface);
      color: var(--agy-ink);
      border-radius: 9px;
      padding: 6px 12px;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
    }
    .nl-agy-btn:disabled { opacity: 0.45; cursor: not-allowed; }
    .nl-agy-btn.is-primary { background: var(--agy-accent); border-color: var(--agy-accent); color: var(--agy-accent-ink); }
    .nl-agy-btn.is-danger { background: var(--agy-danger-bg); border-color: var(--agy-danger); color: var(--agy-danger); }
    .nl-agy-btn.is-pill { border-radius: 999px; padding: 4px 10px; font-size: 12px; }
    .nl-agy-btn.is-active { background: var(--agy-accent); border-color: var(--agy-accent); color: var(--agy-accent-ink); }
    .nl-agy-input, .nl-agy-select, .nl-agy-textarea {
      width: 100%;
      box-sizing: border-box;
      border: 1px solid var(--agy-border);
      background: var(--agy-well);
      color: var(--agy-ink);
      border-radius: 9px;
      padding: 8px 10px;
      font-size: 13px;
      font-family: inherit;
    }
    .nl-agy-mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
    .nl-agy-label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--agy-soft); }
    .nl-agy-check { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; color: var(--agy-ink); cursor: pointer; }
    .nl-agy-notice {
      border-radius: 10px;
      padding: 10px 12px;
      font-size: 12.5px;
      line-height: 1.5;
      border: 1px solid var(--agy-border);
    }
    .nl-agy-notice.is-warn { background: var(--agy-warn-bg); border-color: var(--agy-warn-bd); color: var(--agy-warn-ink); }
    .nl-agy-notice.is-danger { background: var(--agy-danger-bg); border-color: var(--agy-danger); color: var(--agy-danger); }
    .nl-agy-notice.is-info { background: var(--agy-well); color: var(--agy-soft); }
    .nl-agy-badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 11.5px;
      font-weight: 600;
      border: 1px solid var(--agy-border);
      background: var(--agy-well);
      color: var(--agy-soft);
    }
    .nl-agy-badge[data-tone="ok"] { color: var(--agy-ok); border-color: var(--agy-ok); }
    .nl-agy-badge[data-tone="warn"] { color: var(--agy-warn-ink); border-color: var(--agy-warn-bd); background: var(--agy-warn-bg); }
    .nl-agy-badge[data-tone="danger"] { color: var(--agy-danger); border-color: var(--agy-danger); background: var(--agy-danger-bg); }
    .nl-agy-room-list { display: flex; flex-direction: column; gap: 8px; }
    .nl-agy-room-item {
      text-align: left;
      width: 100%;
      border: 1px solid var(--agy-border);
      background: var(--agy-well);
      color: var(--agy-ink);
      border-radius: 10px;
      padding: 10px;
      cursor: pointer;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .nl-agy-room-item.is-selected { border-color: var(--agy-accent); box-shadow: 0 0 0 1px var(--agy-accent); }
    .nl-agy-card-pre {
      margin: 0;
      white-space: pre-wrap;
      word-break: break-word;
      background: var(--agy-well);
      border: 1px solid var(--agy-border);
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 12px;
      color: var(--agy-soft);
    }
    .nl-agy-events {
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-height: 360px;
      overflow: auto;
      padding-right: 4px;
    }
    .nl-agy-event-row {
      border: 1px solid var(--agy-border);
      background: var(--agy-well);
      border-radius: 9px;
      padding: 8px 10px;
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .nl-agy-event-meta { font-size: 11.5px; color: var(--agy-faint); display: flex; justify-content: space-between; gap: 8px; }
    .nl-agy-event-text { font-size: 13px; white-space: pre-wrap; word-break: break-word; }
    .nl-agy-create-panel {
      flex-direction: column;
      gap: 8px;
      padding: 10px;
      border-radius: 10px;
      border: 1px solid var(--agy-border);
      background: var(--agy-well);
    }
    .nl-agy-create-panel:not([hidden]) { display: flex; }
    .nl-agy-workspace { flex-direction: column; gap: 14px; }
    .nl-agy-workspace:not([hidden]) { display: flex; }
    .nl-agy-empty { font-size: 13px; color: var(--agy-faint); padding: 12px 0; }
  `;

  root.innerHTML = `
    <aside class="nl-agy-panel" aria-label="AGY 房间列表">
      <div class="nl-agy-row">
        <div>
          <strong>AGY Workbench</strong>
          <div style="font-size:12px;color:var(--agy-faint);" data-role="room-count">0 个房间</div>
        </div>
        <button type="button" class="nl-agy-btn is-primary" data-action="toggle-create">+ 新建</button>
      </div>
      <div class="nl-agy-create-panel" data-role="create-panel" hidden>
        <label class="nl-agy-label"><span>房间名称</span>
          <input class="nl-agy-input" data-field="create-title" value="AGY + NOVA" />
        </label>
        <label class="nl-agy-label"><span>工作目录（宿主机绝对路径）</span>
          <input class="nl-agy-input nl-agy-mono" data-field="create-workspace" placeholder="D:\\path\\to\\workspace" />
        </label>
        <label class="nl-agy-check">
          <input type="checkbox" data-field="create-assistant" />
          <span>暴露 NOVA 助理工具（逐项批准）</span>
        </label>
        <div class="nl-agy-row">
          <button type="button" class="nl-agy-btn is-primary" data-action="create-room">创建（不连接）</button>
          <button type="button" class="nl-agy-btn" data-action="cancel-create">取消</button>
        </div>
      </div>
      <div class="nl-agy-room-list" data-role="room-list"></div>
    </aside>

    <div class="nl-agy-main" data-role="main-pane">
      <div class="nl-agy-notice is-warn" role="status">
        实验功能：AGY Workbench 不会自动启动、认证或重连。每次连接需显式授权；NOVA 助理任务需逐项批准。
      </div>
      <div class="nl-agy-notice is-danger" role="alert" data-role="error-banner" hidden></div>

      <div class="nl-agy-panel" data-role="empty-state">
        <div class="nl-agy-empty">请从左侧选择或创建一个 AGY Workbench 房间。</div>
      </div>

      <div class="nl-agy-workspace" data-role="room-workspace" hidden>
        <section class="nl-agy-panel" aria-label="AGY 连接与会话控制">
          <div class="nl-agy-row">
            <div>
              <strong data-role="room-title">房间</strong>
              <div class="nl-agy-mono" style="font-size:12px;color:var(--agy-faint);" data-role="room-workspace-path"></div>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <span class="nl-agy-badge" data-role="room-status-badge">未连接</span>
              <span class="nl-agy-badge" data-role="room-assistant-badge">助理：关闭</span>
            </div>
          </div>

          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;">
            <label class="nl-agy-label"><span>官方 AGY 可执行文件（绝对路径）</span>
              <input class="nl-agy-input nl-agy-mono" data-field="binary" placeholder="C:\\path\\to\\agy.exe" />
            </label>
            <label class="nl-agy-label"><span>认证方式</span>
              <select class="nl-agy-select" data-field="auth-method">
                <option value="oauth-personal">个人 OAuth (oauth-personal)</option>
                <option value="gemini-api-key">Gemini API Key</option>
                <option value="agent-platform">Agent Platform</option>
              </select>
            </label>
          </div>

          <label class="nl-agy-check">
            <input type="checkbox" data-field="consent" />
            <span>我理解风险，并明确授权本次启动与认证</span>
          </label>

          <div class="nl-agy-row" style="justify-content:flex-start;">
            <button type="button" class="nl-agy-btn is-primary" data-action="connect">连接 AGY</button>
            <button type="button" class="nl-agy-btn" data-action="stop-turn">停止本轮</button>
            <button type="button" class="nl-agy-btn is-danger" data-action="disconnect">断开并停止助理</button>
          </div>

          <details data-role="new-session-box" hidden style="border:1px solid var(--agy-border);border-radius:10px;padding:10px;background:var(--agy-well);">
            <summary style="cursor:pointer;font-size:13px;font-weight:500;">在此房间开启新的 AGY 会话</summary>
            <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px;">
              <div style="font-size:12px;color:var(--agy-soft);">请先断开再新开。旧房间事件与 NOVA 助理记录保留，交接摘要仅随下一条消息发送一次。</div>
              <label class="nl-agy-label"><span>交接摘要（可选，最多 20000 字符）</span>
                <textarea class="nl-agy-textarea" rows="3" maxlength="20000" data-field="handoff"></textarea>
              </label>
              <div>
                <button type="button" class="nl-agy-btn" data-action="new-session">创建新的 AGY 会话</button>
              </div>
            </div>
          </details>
        </section>

        <section class="nl-agy-panel" data-role="permissions-section" hidden aria-label="AGY 工具审批">
          <strong>AGY 工具审批</strong>
          <div data-role="permissions-list" style="display:flex;flex-direction:column;gap:10px;"></div>
        </section>

        <section class="nl-agy-panel" data-role="tasks-section" hidden aria-label="NOVA 助理任务">
          <div class="nl-agy-row">
            <strong>NOVA 助理任务</strong>
            <button type="button" class="nl-agy-btn is-pill" data-action="open-nova-chat">前往 NOVA Chat 查看独立会话</button>
          </div>
          <div data-role="tasks-list" style="display:flex;flex-direction:column;gap:10px;"></div>
        </section>

        <section class="nl-agy-panel" aria-label="发送消息给 AGY">
          <div class="nl-agy-notice is-info" data-role="handoff-banner" hidden>
            已保存交接摘要，将随下一条消息发送，不会重复附加。
          </div>
          <label class="nl-agy-label"><span>发送给 AGY（Ctrl/Cmd + Enter 发送）</span>
            <textarea class="nl-agy-textarea" rows="3" data-field="prompt" placeholder="输入指令发送给已连接的 AGY 会话..."></textarea>
          </label>
          <div class="nl-agy-row" style="justify-content:flex-end;">
            <button type="button" class="nl-agy-btn is-primary" data-action="send-prompt">发送</button>
          </div>
        </section>

        <section class="nl-agy-panel" aria-label="有序事件日志">
          <div class="nl-agy-row">
            <div>
              <strong>会话事件流（Ordered Log）</strong>
              <span class="nl-agy-mono" style="font-size:12px;color:var(--agy-faint);margin-left:8px;" data-role="event-cursor-label">seq #0</span>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;" data-role="event-filters">
              <button type="button" class="nl-agy-btn is-pill is-active" data-filter="all">全部</button>
              <button type="button" class="nl-agy-btn is-pill" data-filter="agent_update">AGY 输出</button>
              <button type="button" class="nl-agy-btn is-pill" data-filter="user_message">用户消息</button>
              <button type="button" class="nl-agy-btn is-pill" data-filter="permission">审批</button>
              <button type="button" class="nl-agy-btn is-pill" data-filter="assistant">助理任务</button>
              <button type="button" class="nl-agy-btn is-pill" data-filter="lifecycle">连接状态</button>
            </div>
          </div>
          <div class="nl-agy-events" data-role="event-list"></div>
        </section>
      </div>
    </div>
  `;

  container.replaceChildren(style, root);

  const q = (sel) => root.querySelector(sel);
  const roomCountEl = q('[data-role="room-count"]');
  const createPanelEl = q('[data-role="create-panel"]');
  const createTitleInput = q('[data-field="create-title"]');
  const createWorkspaceInput = q('[data-field="create-workspace"]');
  const createAssistantInput = q('[data-field="create-assistant"]');
  const roomListEl = q('[data-role="room-list"]');
  const errorBannerEl = q('[data-role="error-banner"]');
  const emptyStateEl = q('[data-role="empty-state"]');
  const roomWorkspaceEl = q('[data-role="room-workspace"]');
  const roomTitleEl = q('[data-role="room-title"]');
  const roomWorkspacePathEl = q('[data-role="room-workspace-path"]');
  const roomStatusBadgeEl = q('[data-role="room-status-badge"]');
  const roomAssistantBadgeEl = q('[data-role="room-assistant-badge"]');
  const binaryInput = q('[data-field="binary"]');
  const authSelect = q('[data-field="auth-method"]');
  const consentInput = q('[data-field="consent"]');
  const connectBtn = q('[data-action="connect"]');
  const stopBtn = q('[data-action="stop-turn"]');
  const disconnectBtn = q('[data-action="disconnect"]');
  const newSessionBox = q('[data-role="new-session-box"]');
  const handoffInput = q('[data-field="handoff"]');
  const newSessionBtn = q('[data-action="new-session"]');
  const permissionsSectionEl = q('[data-role="permissions-section"]');
  const permissionsListEl = q('[data-role="permissions-list"]');
  const tasksSectionEl = q('[data-role="tasks-section"]');
  const tasksListEl = q('[data-role="tasks-list"]');
  const handoffBannerEl = q('[data-role="handoff-banner"]');
  const promptInput = q('[data-field="prompt"]');
  const sendBtn = q('[data-action="send-prompt"]');
  const eventCursorLabelEl = q('[data-role="event-cursor-label"]');
  const eventFiltersEl = q('[data-role="event-filters"]');
  const eventListEl = q('[data-role="event-list"]');

  function syncStreamCount(delta) {
    openStreamCount = Math.max(0, openStreamCount + delta);
    root.setAttribute('data-open-streams', String(openStreamCount));
    if (tracker) tracker.activeStreams = Math.max(0, tracker.activeStreams + delta);
  }

  function closeStateStream() {
    if (stateStream) {
      try { stateStream.close(); } catch {}
      stateStream = null;
      syncStreamCount(-1);
    }
  }

  function closeEventStream() {
    if (eventStream) {
      try { eventStream.close(); } catch {}
      eventStream = null;
      syncStreamCount(-1);
    }
  }

  function closeEventConsumer() {
    if (eventConsumer) {
      try { eventConsumer.dispose(); } catch {}
      eventConsumer = null;
    }
  }

  function setError(msg) {
    errorMsg = msg ? String(msg) : '';
    errorBannerEl.textContent = errorMsg;
    errorBannerEl.hidden = !errorMsg;
  }

  function renderRooms() {
    roomCountEl.textContent = `${rooms.length} 个房间`;
    createPanelEl.hidden = !showCreateForm;
    if (!rooms.length) {
      roomListEl.innerHTML = '<div class="nl-agy-empty">暂无房间，点击右上角「+ 新建」创建。</div>';
      return;
    }
    roomListEl.innerHTML = rooms.map((r) => {
      const alerts = [];
      if (r.pending_permissions_count > 0) alerts.push(`审批 ${r.pending_permissions_count}`);
      if (r.pending_tasks_count > 0) alerts.push(`助理 ${r.pending_tasks_count}`);
      if (r.handoff_pending) alerts.push('交接');
      return `
        <button type="button" class="nl-agy-room-item ${r.id === selectedRoomId ? 'is-selected' : ''}" data-room-id="${esc(r.id)}">
          <div class="nl-agy-row">
            <strong style="font-size:13px;">${esc(r.title)}</strong>
            <span class="nl-agy-badge" data-tone="${r.status === 'ready' || r.status === 'running' ? 'ok' : (r.status === 'failed' ? 'danger' : 'neutral')}">${esc(r.status || 'disconnected')}</span>
          </div>
          <div class="nl-agy-mono" style="font-size:11.5px;color:var(--agy-faint);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(r.workspace)}</div>
          ${alerts.length ? `<div style="font-size:11.5px;color:var(--agy-warn-ink);">${esc(alerts.join(' · '))}</div>` : ''}
        </button>
      `;
    }).join('');
  }

  function renderRoomWorkspace() {
    const active = roomState && roomState.room?.id === selectedRoomId ? roomState : null;
    emptyStateEl.hidden = Boolean(active);
    roomWorkspaceEl.hidden = !active;
    if (!active) {
      root.setAttribute('data-room-status', 'none');
      return;
    }

    const st = active.status || 'disconnected';
    root.setAttribute('data-room-status', st);
    const connected = st === 'ready' || st === 'running';
    const pendingAction = pendingRooms.has(selectedRoomId);
    handoffInput.disabled = pendingAction;
    const canConnect = !pendingAction && st === 'disconnected' && consentChecked && Boolean(binaryPath.trim());

    roomTitleEl.textContent = active.room.title || active.room.id;
    roomWorkspacePathEl.textContent = active.room.workspace || '';
    roomStatusBadgeEl.textContent = statusLabel(st);
    roomStatusBadgeEl.setAttribute('data-tone', connected ? 'ok' : (st === 'failed' ? 'danger' : (st === 'connecting' ? 'warn' : 'neutral')));
    roomAssistantBadgeEl.textContent = `NOVA 助理：${active.room.assistant ? '启用' : '关闭'}`;

    connectBtn.textContent = active.room.provider_session ? '恢复当前 AGY 会话' : '连接 AGY';
    connectBtn.disabled = !canConnect;
    stopBtn.disabled = pendingAction || !connected;
    disconnectBtn.disabled = pendingAction || st === 'disconnected';

    const hasPrior = Boolean(active.room.provider_session);
    newSessionBox.hidden = !hasPrior;
    newSessionBtn.disabled = !canConnect || !hasPrior;

    handoffBannerEl.hidden = !active.handoff_pending;
    sendBtn.disabled = pendingAction || st !== 'ready' || !promptInput.value.trim();

    // Pending ACP permissions
    const perms = Array.isArray(active.permissions) ? active.permissions : [];
    permissionsSectionEl.hidden = perms.length === 0;
    permissionsListEl.innerHTML = perms.map((p) => `
      <div style="border:1px solid var(--agy-border);border-radius:10px;padding:10px;display:flex;flex-direction:column;gap:8px;" data-permission-id="${esc(p.id)}">
        <pre class="nl-agy-card-pre nl-agy-mono">${esc(p.title || 'AGY permission')}</pre>
        <div class="nl-agy-row" style="justify-content:flex-start;">
          ${(Array.isArray(p.options) ? p.options : []).map((opt) => `
            <button type="button" class="nl-agy-btn is-primary" data-perm-approve="${esc(p.id)}" data-perm-option="${esc(opt.optionId)}" ${pendingAction ? 'disabled' : ''}>${esc(opt.name || opt.optionId)}</button>
          `).join('')}
          <button type="button" class="nl-agy-btn is-danger" data-perm-reject="${esc(p.id)}" ${pendingAction ? 'disabled' : ''}>拒绝</button>
        </div>
      </div>
    `).join('');

    // NOVA assistant tasks
    const tasks = Array.isArray(active.tasks) ? active.tasks : [];
    tasksSectionEl.hidden = tasks.length === 0;
    tasksListEl.innerHTML = tasks.map((t) => {
      const sameProvider = t.provider_session === active.room.provider_session;
      const canApprove = !pendingAction && connected && sameProvider && t.status === 'pending';
      const canReject = !pendingAction && t.status === 'pending';
      const canCancel = !pendingAction && (t.status === 'running' || t.status === 'starting');
      return `
        <div style="border:1px solid var(--agy-border);border-radius:10px;padding:10px;display:flex;flex-direction:column;gap:8px;" data-task-id="${esc(t.id)}" data-task-status="${esc(t.status)}">
          <div class="nl-agy-row">
            <strong style="font-size:13px;">${esc(t.status)} · ${esc(String(t.id || '').slice(0, 8))}${sameProvider ? '' : ' · 历史会话'}</strong>
            ${t.session ? `<span class="nl-agy-mono" style="font-size:11.5px;color:var(--agy-faint);">NOVA 会话: ${esc(t.session)}</span>` : ''}
          </div>
          <pre class="nl-agy-card-pre">${esc(t.prompt || '')}</pre>
          <div class="nl-agy-row" style="justify-content:flex-start;">
            ${t.status === 'pending' ? `
              <button type="button" class="nl-agy-btn is-primary" data-task-action="approve" data-task-id="${esc(t.id)}" ${canApprove ? '' : 'disabled'}>批准启动 NOVA</button>
              <button type="button" class="nl-agy-btn is-danger" data-task-action="reject" data-task-id="${esc(t.id)}" ${canReject ? '' : 'disabled'}>拒绝</button>
            ` : ''}
            ${(t.status === 'running' || t.status === 'starting') ? `
              <button type="button" class="nl-agy-btn is-danger" data-task-action="cancel" data-task-id="${esc(t.id)}" ${canCancel ? '' : 'disabled'}>停止助理</button>
            ` : ''}
          </div>
        </div>
      `;
    }).join('');
  }

  function renderEvents() {
    if (!events.length) {
      eventListEl.innerHTML = '<div class="nl-agy-empty">暂无事件记录。</div>';
      return;
    }
    eventListEl.innerHTML = events.map((entry) => `
      <div class="nl-agy-event-row" data-seq="${esc(entry.seq)}" data-kind="${esc(entry.kind)}">
        <div class="nl-agy-event-meta">
          <span class="nl-agy-mono">#${esc(entry.seq)} · ${esc(entry.kind)}</span>
        </div>
        <div class="nl-agy-event-text">${esc(summarizeEventPayload(entry))}</div>
      </div>
    `).join('');
  }

  function updateRoomListFromSnapshot(snap) {
    if (!snap?.room?.id) return;
    const rid = snap.room.id;
    const tasks = Array.isArray(snap.tasks) ? snap.tasks : [];
    const perms = Array.isArray(snap.permissions) ? snap.permissions : [];
    const patch = {
      id: rid,
      title: snap.room.title,
      workspace: snap.room.workspace,
      provider_session: snap.room.provider_session,
      assistant: Boolean(snap.room.assistant),
      created: snap.room.created,
      status: snap.status || 'disconnected',
      handoff_pending: Boolean(snap.handoff_pending),
      pending_permissions_count: perms.length,
      pending_tasks_count: tasks.filter((t) => t.status === 'pending').length,
      running_tasks_count: tasks.filter((t) => t.status === 'running' || t.status === 'starting').length,
      latest_seq: snap.latest_seq ?? 0,
    };
    const exists = rooms.some((r) => r.id === rid);
    rooms = exists ? rooms.map((r) => (r.id === rid ? { ...r, ...patch } : r)) : [patch, ...rooms];
    renderRooms();
  }

  function openRoomStateStream(roomId) {
    closeStateStream();
    if (disposed || !roomId) return;
    const statePath = `/stream/rooms/${encodeURIComponent(roomId)}/state`;
    syncStreamCount(1);
    stateStream = ctx.transport.openStream(statePath, {
      mode: 'snapshot',
      share: true,
      isEnabled: () => !disposed && selectedRoomId === roomId,
      onMessage(raw) {
        if (disposed || selectedRoomId !== roomId || typeof raw !== 'string') return;
        let msg;
        try { msg = JSON.parse(raw); } catch { return; }
        if (msg?.type === 'room_state' && msg.room_id === roomId) {
          roomState = msg;
          updateRoomListFromSnapshot(msg);
          renderRoomWorkspace();
        }
      },
    });
    stateStream.open(statePath);
  }

  function openRoomEventStream(roomId) {
    closeEventStream();
    closeEventConsumer();
    if (disposed || !roomId) return;
    const myGen = ++eventStreamGen;
    const activeFilter = eventFilter;
    const kindParam = EVENT_FILTER_GROUPS[activeFilter] || '';
    events = [];
    root.setAttribute('data-event-cursor', '0');
    eventCursorLabelEl.textContent = 'seq #0';
    renderEvents();

    const makeConsumer = typeof ctx.transport?.createOrderedLogConsumer === 'function'
      ? (opts) => ctx.transport.createOrderedLogConsumer(opts)
      : createFallbackOrderedLogConsumer;

    eventConsumer = makeConsumer({
      maxEntries: 500,
      fetchSnapshot: async ({ signal }) => {
        const kindQs = kindParam ? `&kind=${encodeURIComponent(kindParam)}` : '';
        return ctx.transport.get(
          `/api/rooms/${encodeURIComponent(roomId)}/events?after=0${kindQs}`,
          signal ? { signal } : undefined,
        );
      },
      onUpdate: (nextEntries, meta) => {
        if (disposed || myGen !== eventStreamGen || selectedRoomId !== roomId || eventFilter !== activeFilter) return;
        events = nextEntries;
        const cur = Number(meta?.cursor ?? 0);
        const ep = String(meta?.epoch ?? '');
        root.setAttribute('data-event-cursor', String(cur));
        root.setAttribute('data-event-epoch', ep);
        eventCursorLabelEl.textContent = `seq #${cur}${meta?.recovering ? ' (同步中...)' : ''}`;
        renderEvents();
      },
      onError: (err) => {
        if (!disposed && myGen === eventStreamGen) {
          setError(`事件日志同步失败：${err?.message || err}`);
        }
      },
    });

    const qs = kindParam ? `?kind=${encodeURIComponent(kindParam)}` : '';
    const eventsPath = `/stream/rooms/${encodeURIComponent(roomId)}/events${qs}`;
    syncStreamCount(1);
    eventStream = ctx.transport.openStream(eventsPath, {
      mode: 'ordered_log',
      share: true,
      isEnabled: () => !disposed && selectedRoomId === roomId && eventFilter === activeFilter,
      getCursor: () => eventConsumer?.cursor ?? 0,
      getEpoch: () => eventConsumer?.epoch ?? '',
      onMessage(raw) {
        if (disposed || myGen !== eventStreamGen || selectedRoomId !== roomId || typeof raw !== 'string') return;
        let msg;
        try { msg = JSON.parse(raw); } catch { return; }
        if (msg?.type === 'resync_required' || msg?.type === 'stream_gap') {
          resyncCount += 1;
          root.setAttribute('data-resync-count', String(resyncCount));
          if (tracker) tracker.resyncs += 1;
        }
        eventConsumer?.handleMessage(msg);
      },
    });
    eventStream.open(eventsPath);
  }

  async function refreshRoomDetail(roomId = selectedRoomId) {
    if (disposed || !roomId) return null;
    const reqGen = ++roomReqGen;
    const data = await ctx.transport.get(`/api/rooms/${encodeURIComponent(roomId)}`);
    if (disposed || reqGen !== roomReqGen || roomId !== selectedRoomId) return null;
    roomState = data;
    updateRoomListFromSnapshot(data);
    renderRoomWorkspace();
    return data;
  }

  async function selectRoom(roomId) {
    const nextId = String(roomId || '');
    const mySelectGen = ++selectRoomGen;
    selectedRoomId = nextId;
    safeStorageSet(storage, roomStorageKey, nextId);
    consentChecked = false;
    consentInput.checked = false;
    handoffText = '';
    handoffInput.value = '';
    promptInput.value = drafts.get(nextId)?.text ?? '';
    setError('');
    closeStateStream();
    closeEventStream();
    closeEventConsumer();
    roomState = null;
    events = [];
    renderRooms();
    renderRoomWorkspace();
    renderEvents();
    if (!nextId) return;
    await refreshRoomDetail(nextId);
    if (disposed || mySelectGen !== selectRoomGen || selectedRoomId !== nextId) return;
    openRoomStateStream(nextId);
    openRoomEventStream(nextId);
  }

  async function refreshRooms({ autoSelect = true } = {}) {
    if (disposed) return [];
    const reqGen = ++roomsReqGen;
    const data = await ctx.transport.get('/api/rooms');
    if (disposed || reqGen !== roomsReqGen) return rooms;
    rooms = Array.isArray(data?.rooms) ? data.rooms : [];
    renderRooms();
    if (selectedRoomId && !rooms.some((r) => r.id === selectedRoomId)) {
      selectedRoomId = '';
      safeStorageSet(storage, roomStorageKey, '');
      roomState = null;
      closeStateStream();
      closeEventStream();
      closeEventConsumer();
      renderRoomWorkspace();
    }
    if (autoSelect && !selectedRoomId && rooms.length > 0) {
      await selectRoom(rooms[0].id);
    } else if (autoSelect && selectedRoomId && !roomState && !stateStream && rooms.some((r) => r.id === selectedRoomId)) {
      await selectRoom(selectedRoomId);
    }
    return rooms;
  }

  async function runAction(fn, create = false) {
    const room = selectedRoomId;
    const version = selectRoomGen;
    const current = () => !disposed && version === selectRoomGen && selectedRoomId === room;
    const key = create ? null : room;
    if (pendingRooms.has(key) || disposed) return;
    pendingRooms.add(key);
    setError('');
    renderRoomWorkspace();
    try {
      await fn(room, current);
      if (!create && current()) await refreshRoomDetail(room);
    } catch (err) {
      if (current()) setError(err?.message || String(err));
    } finally {
      pendingRooms.delete(key);
      if (!disposed) renderRoomWorkspace();
    }
  }

  // Event wiring
  createTitleInput.addEventListener('input', () => { createTitle = createTitleInput.value; });
  createWorkspaceInput.addEventListener('input', () => { createWorkspace = createWorkspaceInput.value; });
  createAssistantInput.addEventListener('change', () => { createAssistant = createAssistantInput.checked; });
  binaryInput.addEventListener('input', () => { binaryPath = binaryInput.value; renderRoomWorkspace(); });
  authSelect.addEventListener('change', () => { authMethod = authSelect.value; });
  consentInput.addEventListener('change', () => { consentChecked = consentInput.checked; renderRoomWorkspace(); });
  handoffInput.addEventListener('input', () => { handoffText = handoffInput.value; });
  promptInput.addEventListener('input', () => {
    drafts.set(selectedRoomId, { text: promptInput.value });
    renderRoomWorkspace();
  });
  promptInput.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !sendBtn.disabled) {
      e.preventDefault();
      sendBtn.click();
    }
  });

  root.addEventListener('click', (e) => {
    const target = e.target;
    if (!target || typeof target.closest !== 'function') return;

    const roomBtn = target.closest('[data-room-id]');
    if (roomBtn && roomListEl.contains(roomBtn)) {
      const rid = roomBtn.getAttribute('data-room-id');
      if (rid && rid !== selectedRoomId) void selectRoom(rid);
      return;
    }

    const filterBtn = target.closest('[data-filter]');
    if (filterBtn && eventFiltersEl.contains(filterBtn)) {
      const next = filterBtn.getAttribute('data-filter') || 'all';
      if (next !== eventFilter) {
        eventFilter = next;
        for (const btn of eventFiltersEl.querySelectorAll('[data-filter]')) {
          btn.classList.toggle('is-active', btn.getAttribute('data-filter') === eventFilter);
        }
        if (selectedRoomId) openRoomEventStream(selectedRoomId);
      }
      return;
    }

    const permApproveBtn = target.closest('[data-perm-approve]');
    if (permApproveBtn && selectedRoomId) {
      const pid = permApproveBtn.getAttribute('data-perm-approve');
      const opt = permApproveBtn.getAttribute('data-perm-option');
      void runAction(async (room) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/permissions/${encodeURIComponent(pid)}`, { option: opt });
      });
      return;
    }

    const permRejectBtn = target.closest('[data-perm-reject]');
    if (permRejectBtn && selectedRoomId) {
      const pid = permRejectBtn.getAttribute('data-perm-reject');
      void runAction(async (room) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/permissions/${encodeURIComponent(pid)}`, { option: null });
      });
      return;
    }

    const taskBtn = target.closest('[data-task-action]');
    if (taskBtn && selectedRoomId) {
      const tid = taskBtn.getAttribute('data-task-id');
      const actName = taskBtn.getAttribute('data-task-action');
      void runAction(async (room) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/tasks/${encodeURIComponent(tid)}`, { action: actName });
      });
      return;
    }

    const actionBtn = target.closest('[data-action]');
    if (!actionBtn) return;
    const actName = actionBtn.getAttribute('data-action');

    if (actName === 'toggle-create') {
      showCreateForm = !showCreateForm;
      renderRooms();
    } else if (actName === 'cancel-create') {
      showCreateForm = false;
      renderRooms();
    } else if (actName === 'create-room') {
      void runAction(async (_, current) => {
        const res = await ctx.transport.post('/api/rooms', {
          title: createTitle.trim() || 'AGY + NOVA',
          workspace: createWorkspace.trim(),
          assistant: createAssistant,
        });
        if (!current()) return;
        showCreateForm = false;
        createWorkspace = '';
        createWorkspaceInput.value = '';
        await refreshRooms({ autoSelect: false });
        if (current() && res?.room) await selectRoom(res.room);
      }, true);
    } else if (actName === 'connect' && selectedRoomId) {
      void runAction(async (room, current) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/connect`, {
          binary: binaryPath.trim(),
          auth_method: authMethod,
          consent: consentChecked,
        });
        if (!current()) return;
        consentChecked = false;
        consentInput.checked = false;
      });
    } else if (actName === 'new-session' && selectedRoomId) {
      void runAction(async (room, current) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/new-session`, {
          binary: binaryPath.trim(),
          auth_method: authMethod,
          handoff: handoffText,
          consent: consentChecked,
        });
        if (!current()) return;
        consentChecked = false;
        consentInput.checked = false;
        handoffText = '';
        handoffInput.value = '';
      });
    } else if (actName === 'disconnect' && selectedRoomId) {
      void runAction(async (room) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/disconnect`, {});
      });
    } else if (actName === 'stop-turn' && selectedRoomId) {
      void runAction(async (room) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/stop`, {});
      });
    } else if (actName === 'send-prompt' && selectedRoomId) {
      const draft = drafts.get(selectedRoomId);
      const textToSend = draft?.text.trim();
      if (!textToSend) return;
      void runAction(async (room) => {
        await ctx.transport.post(`/api/rooms/${encodeURIComponent(room)}/send`, { text: textToSend });
        if (drafts.get(room) !== draft) return;
        drafts.delete(room);
        if (!disposed && selectedRoomId === room) promptInput.value = '';
      });
    } else if (actName === 'open-nova-chat') {
      ctx.shell?.navigateWorkload?.('nova');
    }
  });

  // Subscribe to workload-scoped control events and authoritative resyncs
  const unsubEvent = ctx.onEvent?.((evt) => {
    if (disposed || !evt) return;
    if (evt.workload && evt.workload !== workloadId) return;
    if (evt.event === 'room.created' || evt.event === 'room.changed') {
      ctx.transport.invalidateCache('/api/rooms');
      void refreshRooms({ autoSelect: false }).catch(() => {});
      if (selectedRoomId && evt.data?.room_id === selectedRoomId) {
        ctx.transport.invalidateCache(`/api/rooms/${encodeURIComponent(selectedRoomId)}`);
        void refreshRoomDetail(selectedRoomId).catch(() => {});
      }
    } else if (evt.event === 'room.state' && evt.data?.room_id) {
      ctx.transport.invalidateCache('/api/rooms');
      void refreshRooms({ autoSelect: false }).catch(() => {});
      if (selectedRoomId && evt.data.room_id === selectedRoomId) {
        ctx.transport.invalidateCache(`/api/rooms/${encodeURIComponent(selectedRoomId)}`);
        void refreshRoomDetail(selectedRoomId).catch(() => {});
      }
    }
  });

  const unsubResync = ctx.onResync?.(async (info) => {
    if (disposed) return;
    resyncCount += 1;
    root.setAttribute('data-resync-count', String(resyncCount));
    if (tracker) tracker.resyncs += 1;
    ctx.transport.invalidateCache();
    await refreshRooms({ autoSelect: false });
    if (selectedRoomId) {
      await refreshRoomDetail(selectedRoomId);
      if (eventConsumer) {
        await eventConsumer.recover(info || { type: 'resync_required', reason: 'node_resync' });
      }
    }
  });

  const unsubTheme = ctx.shell?.onThemeChange?.((nextTheme) => {
    if (!disposed) root.setAttribute('data-theme', nextTheme || 'light');
  });

  // Initial load (strictly read-only: NEVER spawns or connects AGY)
  void refreshRooms({ autoSelect: true }).catch((err) => {
    if (!disposed) setError(err?.message || String(err));
  });

  return () => {
    disposed = true;
    roomsReqGen += 1;
    roomReqGen += 1;
    selectRoomGen += 1;
    eventStreamGen += 1;
    closeStateStream();
    closeEventStream();
    closeEventConsumer();
    unsubEvent?.();
    unsubResync?.();
    unsubTheme?.();
    if (tracker) tracker.unmounts += 1;
    container.replaceChildren?.();
  };
}
