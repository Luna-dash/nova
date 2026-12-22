import type { ToolPage } from './components/tools/SidebarTools';

export interface SidebarLayoutInput {
  dualRail: boolean;
  sidebarOpen: boolean;
  sidebarWidth: number;
  settingsOpen: boolean;
  toolPage: ToolPage | null;
}

export interface SidebarLayoutState {
  nonSessionView: boolean;
  sessionDrawerVisible: boolean;
  showSessionList: boolean;
  showSidebarTools: boolean;
  showCollapsedNewButton: boolean;
  showSidebarToggle: boolean;
  sidebarWidthPx: number;
}

/** Derive left navigation & session-management visibility so non-conversation views hide the session list. */
export function computeSidebarLayoutState({
  dualRail,
  sidebarOpen,
  sidebarWidth,
  settingsOpen,
  toolPage,
}: SidebarLayoutInput): SidebarLayoutState {
  const nonSessionView = settingsOpen || toolPage !== null;
  const sessionDrawerVisible = !nonSessionView && sidebarOpen;
  if (dualRail) {
    return {
      nonSessionView,
      sessionDrawerVisible,
      showSessionList: sessionDrawerVisible,
      showSidebarTools: false,
      showCollapsedNewButton: !sessionDrawerVisible,
      showSidebarToggle: !nonSessionView,
      sidebarWidthPx: sessionDrawerVisible ? sidebarWidth + 52 : 56,
    };
  }
  return {
    nonSessionView,
    sessionDrawerVisible: sidebarOpen,
    showSessionList: sidebarOpen && !nonSessionView,
    showSidebarTools: sidebarOpen,
    showCollapsedNewButton: !sidebarOpen,
    showSidebarToggle: true,
    sidebarWidthPx: sidebarOpen ? sidebarWidth : 56,
  };
}

export interface SessionNavigationTracker {
  /** Synchronous current session id (never lags behind React effects). */
  current(): string;
  /** Monotonic epoch bumped on every explicit navigation or adoption. */
  epoch(): number;
  /** Synchronously navigate to a session (or '' for new draft) and bump epoch. */
  navigate(nextSession: string): number;
  /** Adopt an async created/branched session only if no newer navigation occurred since startEpoch. */
  adoptAsync(createdSession: string, startEpoch: number): boolean;
  /** Clear current session only if it still matches sessionId. */
  clearIfCurrent(sessionId: string): boolean;
}

export function createSessionNavigationTracker(
  initialSession = '',
  onSelect?: (nextSession: string) => void,
): SessionNavigationTracker {
  let currentSession = initialSession;
  let navEpoch = 0;
  return {
    current: () => currentSession,
    epoch: () => navEpoch,
    navigate(nextSession: string) {
      currentSession = nextSession;
      navEpoch += 1;
      onSelect?.(nextSession);
      return navEpoch;
    },
    adoptAsync(createdSession: string, startEpoch: number) {
      if (navEpoch !== startEpoch) return false;
      currentSession = createdSession;
      navEpoch += 1;
      onSelect?.(createdSession);
      return true;
    },
    clearIfCurrent(sessionId: string) {
      if (!sessionId || currentSession !== sessionId) return false;
      currentSession = '';
      navEpoch += 1;
      onSelect?.('');
      return true;
    },
  };
}

export interface NewSessionAdoptedDeps {
  moveDraft: (sessionId: string) => void;
  navigation: SessionNavigationTracker;
  startEpoch: number;
  refreshSessions: () => Promise<unknown>;
  onCreateSettled?: () => void;
}

/**
 * Decouples draft ownership migration + guarded navigation from sidebar list refresh so a
 * list refresh failure never wedges __new__ or aborts the subsequent send.
 */
export function createNewSessionAdoptedHandler(deps: NewSessionAdoptedDeps): (sessionId: string) => void {
  return (sessionId: string) => {
    deps.moveDraft(sessionId);
    deps.onCreateSettled?.();
    deps.navigation.adoptAsync(sessionId, deps.startEpoch);
    void Promise.resolve()
      .then(() => deps.refreshSessions())
      .catch(() => {});
  };
}

export interface SessionLabelCandidate {
  id: string;
  title?: string | null;
  workspace?: string;
}

export interface UncertainDeliveryEntry {
  key: string;
  id: string;
  session: string;
  workspace: string;
  text: string;
  message: string;
  updatedAt: number;
}

export interface AttributedSendError {
  /** Target session ID that failed, or '' when failing before session creation. */
  session: string;
  workspace: string;
  message: string;
  /** Monotonic ordering timestamp for selecting the latest cross-session send error. */
  updatedAt?: number;
}

export type SendErrorMap = Readonly<Record<string, AttributedSendError>>;

export interface DeliveryNoticeView {
  kind: 'uncertain' | 'send_error';
  dismissKey: string;
  /** Target session ID ('' means the new-session screen). */
  targetSession: string;
  /** True when the notice belongs to the currently active screen. */
  isCurrentView: boolean;
  sessionLabel: string;
  message: string;
  returnLabel: string | null;
  otherCount: number;
}

function workspaceBasename(workspace?: string): string {
  if (!workspace) return '';
  return workspace.split(/[\\/]/).filter(Boolean).pop() || '';
}

export function resolveDeliverySessionLabel(
  sessionId: string,
  workspace: string,
  sessions: readonly SessionLabelCandidate[],
): string {
  if (!sessionId) return '新建会话';
  const found = sessions.find(s => s.id === sessionId);
  if (found) {
    return found.title?.trim() || workspaceBasename(found.workspace) || '工作会话';
  }
  return workspaceBasename(workspace) || `新会话 ${sessionId.slice(0, 6)}`;
}

export function uncertainDismissKey(entry: Pick<UncertainDeliveryEntry, 'id' | 'updatedAt'>): string {
  return `${entry.id}:${entry.updatedAt}`;
}

/**
 * Derive the highest-priority uncertain-delivery banner for the active view.
 * - On the owning session (or owning __new__ view), ALWAYS displays regardless of cross-session dismissals.
 * - On any other session or a fresh new-session page, attributes the owning session and offers a return button.
 */
export function selectUncertainDeliveryNotice(input: {
  selected: string;
  uncertain: readonly UncertainDeliveryEntry[];
  dismissedKeys?: ReadonlySet<string>;
  sessions: readonly SessionLabelCandidate[];
}): DeliveryNoticeView | null {
  const { selected, uncertain, dismissedKeys, sessions } = input;
  if (!uncertain.length) return null;
  const currentTarget = selected || '';
  const exact = uncertain.find(entry => entry.session === currentTarget);
  if (exact) {
    const label = resolveDeliverySessionLabel(exact.session, exact.workspace, sessions);
    const otherCount = uncertain.length - 1;
    const suffix = otherCount > 0 ? `（另有 ${otherCount} 个会话待确认）` : '';
    const base = exact.session
      ? '当前会话有消息暂时无法确认是否送达，草稿已保留；恢复连接后在此重试会先核对回执，不会重复发送。'
      : '当前新建会话有消息暂时无法确认是否送达，草稿已保留；恢复连接后在此重试会先核对回执，不会重复发送。';
    return {
      kind: 'uncertain',
      dismissKey: uncertainDismissKey(exact),
      targetSession: exact.session,
      isCurrentView: true,
      sessionLabel: label,
      message: `${base}${suffix}`,
      returnLabel: null,
      otherCount,
    };
  }
  const visible = uncertain.filter(entry => !dismissedKeys?.has(uncertainDismissKey(entry)));
  if (!visible.length) return null;
  const primary = visible[0];
  const label = resolveDeliverySessionLabel(primary.session, primary.workspace, sessions);
  const otherCount = visible.length - 1;
  const suffix = otherCount > 0 ? `（另有 ${otherCount} 个会话待确认）` : '';
  const targetPrefix = primary.session ? `会话「${label}」` : '「新建会话」';
  const returnHint = primary.session ? '请返回该会话重试以核对原回执，避免重复发送。' : '请返回新建会话重试以核对原回执，避免重复发送。';
  return {
    kind: 'uncertain',
    dismissKey: uncertainDismissKey(primary),
    targetSession: primary.session,
    isCurrentView: false,
    sessionLabel: label,
    message: `${targetPrefix}的消息暂时无法确认是否送达，草稿已保留；${returnHint}${suffix}`,
    returnLabel: primary.session ? '返回该会话' : '返回新建会话',
    otherCount,
  };
}

export function setSessionSendError(
  errors: SendErrorMap,
  entry: Omit<AttributedSendError, 'updatedAt'> & { updatedAt?: number },
): SendErrorMap {
  const key = sessionActionKey(entry.session);
  if (!entry.message) return clearSessionSendError(errors, entry.session);
  const maxTs = Object.values(errors).reduce((max, item) => Math.max(max, item.updatedAt ?? 0), 0);
  const updatedAt = entry.updatedAt ?? Math.max(Date.now(), maxTs + 1);
  return {
    ...errors,
    [key]: {
      session: entry.session,
      workspace: entry.workspace,
      message: entry.message,
      updatedAt,
    },
  };
}

export function clearSessionSendError(
  errors: SendErrorMap,
  sessionId: string,
): SendErrorMap {
  const key = sessionActionKey(sessionId);
  if (!(key in errors)) return errors;
  const next = { ...errors };
  delete next[key];
  return next;
}

/**
 * Derive an attributed notice for confirmed (non-uncertain) send failures stored per session:
 * - The active session's own send error always takes priority and is never overwritten by another session's late failure.
 * - Other sessions' send errors remain preserved with session attribution and a return action.
 */
export function selectSendErrorNotice(input: {
  selected: string;
  sendError?: AttributedSendError | null;
  sendErrors?: SendErrorMap;
  sessions: readonly SessionLabelCandidate[];
}): DeliveryNoticeView | null {
  const { selected, sendError, sendErrors, sessions } = input;
  const entries: AttributedSendError[] = sendErrors
    ? Object.values(sendErrors).filter(entry => !!entry && !!entry.message)
    : (sendError && sendError.message ? [sendError] : []);
  if (!entries.length) return null;
  entries.sort((a, b) => (b.updatedAt ?? 0) - (a.updatedAt ?? 0) || a.session.localeCompare(b.session));

  const currentTarget = selected || '';
  const exact = entries.find(entry => entry.session === currentTarget);
  const primary = exact ?? entries[0];
  const isCurrentView = primary.session === currentTarget;
  const label = resolveDeliverySessionLabel(primary.session, primary.workspace, sessions);
  const targetPrefix = primary.session ? `会话「${label}」` : '「新建会话」';
  const otherCount = entries.length - 1;
  const suffix = otherCount > 0 ? `（另有 ${otherCount} 个会话发送失败）` : '';
  return {
    kind: 'send_error',
    dismissKey: `send_error:${primary.session}:${primary.message}`,
    targetSession: primary.session,
    isCurrentView,
    sessionLabel: label,
    message: isCurrentView
      ? `${primary.message}${suffix}`
      : `${targetPrefix}发送失败：${primary.message}${suffix}`,
    returnLabel: isCurrentView ? null : (primary.session ? '返回该会话' : '返回新建会话'),
    otherCount,
  };
}

export type SessionDeliveryStatusMap = Readonly<Record<string, string>>;

export function setSessionDeliveryStatus(
  statuses: SessionDeliveryStatusMap,
  sessionId: string,
  message: string,
): SessionDeliveryStatusMap {
  const key = sessionActionKey(sessionId);
  if (!message) return clearSessionDeliveryStatus(statuses, sessionId);
  if (statuses[key] === message) return statuses;
  return { ...statuses, [key]: message };
}

export function clearSessionDeliveryStatus(
  statuses: SessionDeliveryStatusMap,
  sessionId: string,
): SessionDeliveryStatusMap {
  const key = sessionActionKey(sessionId);
  if (!(key in statuses)) return statuses;
  const next = { ...statuses };
  delete next[key];
  return next;
}

export function transferSessionDeliveryStatus(
  statuses: SessionDeliveryStatusMap,
  fromSessionId: string,
  toSessionId: string,
): SessionDeliveryStatusMap {
  const fromKey = sessionActionKey(fromSessionId);
  const toKey = sessionActionKey(toSessionId);
  if (fromKey === toKey || !(fromKey in statuses)) return statuses;
  const next = { ...statuses };
  next[toKey] = next[fromKey];
  delete next[fromKey];
  return next;
}

export function selectSessionDeliveryStatus(input: {
  selected: string;
  deliveryStatuses: SessionDeliveryStatusMap;
}): string {
  return input.deliveryStatuses[sessionActionKey(input.selected)] ?? '';
}

export const NEW_SESSION_ACTION_KEY = '__new__';

export function sessionActionKey(sessionId: string): string {
  return sessionId || NEW_SESSION_ACTION_KEY;
}

export interface SessionActionLockHandle {
  /** Current owning session key (updated when transferred, e.g. '__new__' -> created session id). */
  currentKey(): string;
  /** Atomically transfer lock ownership to another session id. */
  transfer(nextSessionId: string): string;
  /** Idempotently release this action's lock on its current owning key. */
  release(): void;
}

export interface SessionActionLock {
  isPending(sessionId: string): boolean;
  pendingKeys(): ReadonlySet<string>;
  begin(sessionId: string): SessionActionLockHandle | null;
}

/**
 * Synchronous per-session action lock so repeated clicks on the same session are prevented
 * without freezing independent controls on other sessions.
 */
export function createSessionActionLock(
  onChange?: (pendingKeys: ReadonlySet<string>) => void,
): SessionActionLock {
  const counts = new Map<string, number>();
  const emit = () => onChange?.(new Set(counts.keys()));
  const inc = (key: string) => {
    counts.set(key, (counts.get(key) ?? 0) + 1);
  };
  const dec = (key: string) => {
    const next = (counts.get(key) ?? 0) - 1;
    if (next <= 0) counts.delete(key);
    else counts.set(key, next);
  };
  return {
    isPending: (sessionId: string) => (counts.get(sessionActionKey(sessionId)) ?? 0) > 0,
    pendingKeys: () => new Set(counts.keys()),
    begin(sessionId: string) {
      let key = sessionActionKey(sessionId);
      if ((counts.get(key) ?? 0) > 0) return null;
      inc(key);
      emit();
      let released = false;
      return {
        currentKey: () => key,
        transfer(nextSessionId: string) {
          if (released) return key;
          const nextKey = sessionActionKey(nextSessionId);
          if (nextKey === key) return key;
          dec(key);
          key = nextKey;
          inc(key);
          emit();
          return key;
        },
        release() {
          if (released) return;
          released = true;
          dec(key);
          emit();
        },
      };
    },
  };
}

export type SessionErrorMap = Readonly<Record<string, string>>;

export function setSessionActionError(
  errors: SessionErrorMap,
  sessionId: string,
  message: string,
): SessionErrorMap {
  const key = sessionActionKey(sessionId);
  if (!message) return clearSessionActionError(errors, sessionId);
  if (errors[key] === message) return errors;
  return { ...errors, [key]: message };
}

export function clearSessionActionError(
  errors: SessionErrorMap,
  sessionId: string,
): SessionErrorMap {
  const key = sessionActionKey(sessionId);
  if (!(key in errors)) return errors;
  const next = { ...errors };
  delete next[key];
  return next;
}

export interface VisibleAppError {
  scope: 'session' | 'global';
  sessionKey: string;
  message: string;
}

/**
 * Select the visible error banner for the active screen:
 * - Session-scoped errors only appear on their owning session, never bleeding into or overwriting others.
 * - Switching away and back preserves the owning session's failure feedback until dismissed or retried.
 * - Truly global app errors (e.g. boot session-list failure) still surface when the active session has no local error.
 */
export function selectVisibleAppError(input: {
  selected: string;
  sessionErrors: SessionErrorMap;
  globalError: string;
}): VisibleAppError | null {
  const key = sessionActionKey(input.selected);
  const sessionMsg = input.sessionErrors[key];
  if (sessionMsg) {
    return { scope: 'session', sessionKey: key, message: sessionMsg };
  }
  if (input.globalError) {
    return { scope: 'global', sessionKey: '', message: input.globalError };
  }
  return null;
}
