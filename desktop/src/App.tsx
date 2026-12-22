import { SessionListLoader } from './sessionWindow';
import { CommandMenu, useCommandMenu } from './components/sessions/CommandMenu';
import { dispatchCommand, parseInput, type CommandContext, type CommandHandlers } from './slashCommands';
import { FileHistory } from './components/sessions/FileHistory';
import { ArtifactWorkspace } from './components/timeline/Artifacts';
import { SessionHandoff } from './components/sessions/SessionHandoff';
import { ConversationSync } from './conversationSync';
import { createSessionLiveStore, SessionLiveProvider, useSessionLive } from './sessionLiveStore';
import { useComposerDrafts } from './composerDrafts';
import { clearPendingSubmission, listUncertainPendingSubmissions, SendDeliveryError, sendMessage, subscribePendingSubmissions, type UncertainPendingSubmission } from './sendMessage';
import { SidebarTools, type ToolPage as ToolPageKey } from './components/tools/SidebarTools';
import { ImagePicker, ImageDrafts, formatAttachmentError, readImages, referenceImages } from './components/sessions/ImageAttachments';
import { NeedsYouTray } from './components/sessions/NeedsYouTray';
/** Kiki presentation port: subtract unsupported features; adapt data, not layout. */
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { ArrowRight, Button, IconButton, LoaderCircle, MessageSquare, Notice, PanelLeftClose, PanelLeftOpen, PanelRightOpen, Plus, Select, Settings, ShieldAlert, Sparkles, Square, X, ICON_STROKE_WIDTH } from './components/ui';
import { bridgeClosed, markBridgeClosed, onBridgeClosed, startupFailureNotice, type DesktopFeatures, type HistoryPage, type ModelSelection, type Session, type Snapshot, type SyncPage } from './api';
import { getBridgeClient, isDesktopHost, isNovaBridgeError, setDesktopFatalCloseHandler, subscribeNativeFileDrop, useDomainStore } from './bridge';
import { getModelsStore, modelsStateToModelSettings } from './bridge/stores';
import { clearSessionActionError, clearSessionDeliveryStatus, clearSessionSendError, computeSidebarLayoutState, createNewSessionAdoptedHandler, createSessionActionLock, createSessionNavigationTracker, selectSendErrorNotice, selectSessionDeliveryStatus, selectUncertainDeliveryNotice, selectVisibleAppError, sessionActionKey, setSessionActionError, setSessionDeliveryStatus, setSessionSendError, transferSessionDeliveryStatus, type AttributedSendError, type DeliveryNoticeView, type SendErrorMap, type SessionActionLock, type SessionDeliveryStatusMap, type SessionErrorMap, type SessionNavigationTracker, type VisibleAppError } from './navigationModel';
import { PaneResizer, useDrawerFocus, usePaneLayout } from './components/layout/PaneLayout';
import { ReadingSpacing } from './components/settings/ReadingSpacing';
import { useAppearance, useTheme } from './theme';
import { useReadingPreferences } from './readingPreferences';
import { Timeline } from './components/timeline/Timeline';
import { ConversationShell } from './components/sessions/ConversationShell';
import { SessionConsole } from './components/sessions/SessionConsole';
import { sessionStatusSummary, type ConsoleTab } from './components/sessions/sessionConsoleModel';
import { ModelChip } from './components/sessions/ModelChip';
import { ComposerCardContext } from './components/sessions/ComposerControls';
import { WorkspacePicker } from './components/sessions/WorkspacePicker';
import { SessionList, sessionLabel as label } from './components/sessions/SessionList';
import { TrashDialog } from './components/sessions/TrashDialog';
import { Wordmark } from './components/layout/Wordmark';
import { WindowChrome } from './components/layout/WindowChrome';
import { IconDock } from './components/layout/IconDock';

const SettingsPage = lazy(() => import('./components/settings/SettingsPage').then(m => ({ default: m.SettingsPage })));
const ToolPage = lazy(() => import('./components/tools/ToolPage').then(m => ({ default: m.ToolPage })));

const HERO_STARTERS = [
 { label: '代码架构审阅', prompt: '帮我梳理当前工作区的核心模块结构、关键依赖关系和潜在风险点。' },
 { label: '排查与修复问题', prompt: '帮我定位最近改动中的异常行为，给出根因分析与最小修复方案。' },
 { label: '总结与生成文档', prompt: '请汇总当前项目的架构与进展，生成一份清晰易读的技术说明文档。' },
] as const;

function HeaderLiveStatusLabel({
 sessionId,
 busy,
 disconnected,
 hasBlocker,
 fallbackLabel,
 fallbackLive,
}: {
 sessionId: string;
 busy: boolean;
 disconnected: boolean;
 hasBlocker: boolean;
 fallbackLabel: string;
 fallbackLive?: Snapshot['live'];
}) {
 const live = useSessionLive(sessionId, fallbackLive);
 if (busy && !disconnected && !hasBlocker) {
  return <span>{live?.label || '执行中'}</span>;
 }
 return <span>{fallbackLabel}</span>;
}

export default function App() {
 const [disconnected, setDisconnected] = useState(bridgeClosed);
 const [startupNotice, setStartupNotice] = useState('');
 const [deliveryStatuses, setDeliveryStatuses] = useState<SessionDeliveryStatusMap>({});
 const [automationNotice, setAutomationNotice] = useState('');
 const [sessions, setSessions] = useState<Session[]>([]);
 const [sessionsHasMore, setSessionsHasMore] = useState(false);
 const [sessionsLoadingMore, setSessionsLoadingMore] = useState(false);
 const [sessionSearch, setSessionSearch] = useState('');
 const searchTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
 const [sessionLoader] = useState(() => new SessionListLoader());
 const [selected, setSelected] = useState('');
 const navRef = useRef<SessionNavigationTracker | null>(null);
 if (!navRef.current) navRef.current = createSessionNavigationTracker('', next => setSelected(next));
 const nav = navRef.current;
 const [creatingNewSession, setCreatingNewSession] = useState(false);
 const creatingNewRef = useRef(false);
 const [uncertainSubmissions, setUncertainSubmissions] = useState<UncertainPendingSubmission[]>(() => listUncertainPendingSubmissions());
 const [dismissedUncertainKeys, setDismissedUncertainKeys] = useState<Set<string>>(() => new Set());
 const [sendErrors, setSendErrors] = useState<SendErrorMap>({});
 const reportSessionSendError = (entry: Omit<AttributedSendError, 'updatedAt'>) => {
  setSendErrors(prev => setSessionSendError(prev, entry));
 };
 const clearSendErrorForSession = (sessionId: string) => {
  setSendErrors(prev => clearSessionSendError(prev, sessionId));
 };
 const updateSessionDeliveryStatus = (sessionId: string, message: string) => {
  setDeliveryStatuses(prev => setSessionDeliveryStatus(prev, sessionId, message));
 };
 const clearDeliveryStatusForSession = (sessionId: string) => {
  setDeliveryStatuses(prev => clearSessionDeliveryStatus(prev, sessionId));
 };
 useEffect(() => {
  const syncPending = () => setUncertainSubmissions(listUncertainPendingSubmissions());
  syncPending();
  return subscribePendingSubmissions(syncPending);
 }, []);
 const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
 const [liveStore] = useState(() => createSessionLiveStore());
 const liveStoreRef = useRef(liveStore);
 liveStoreRef.current = liveStore;
 const branchRef = useRef<(run: string) => void>(() => {});
 const stableBranch = useCallback((run: string) => { branchRef.current(run); }, []);
 const timelineSnapshot = useMemo(
  () => (snapshot ? (disconnected ? { ...snapshot, busy: false, live: null } : snapshot) : null),
  [snapshot, disconnected],
 );
 const composerDrafts = useComposerDrafts(selected);
 const { text: draft, images } = composerDrafts;
 async function addImages(files: File[], paths?: string[]) {
  if (!nav.current() && creatingNewRef.current) return;
  const target = composerDrafts.captureTarget();
  try {
   const added = paths ? await referenceImages(paths) : await readImages(files);
   composerDrafts.addImages(added, target);
  } catch (e) { reportSessionError(target.key, formatAttachmentError(e)); }
 }
 const addPaths = (paths: string[]) => { void addImages([], paths); };
 const nativeDrop = useRef(addPaths);
 nativeDrop.current = addPaths;
 useEffect(() => {
  return subscribeNativeFileDrop(paths => nativeDrop.current(paths));
 }, []);
 async function pasteImages(files: File[]) {
  if (!nav.current() && creatingNewRef.current) return;
  const targetKey = sessionActionKey(nav.current());
  try {
   let paths: string[] = [];
   try { paths = (await getBridgeClient().call('sessions.clipboard_files', {})).paths; }
   catch (clipErr) { if (!files.length) throw clipErr; }
   if (paths.length) await addImages([], paths);
   else if (files.length) await addImages(files);
  } catch (e) { reportSessionError(targetKey, formatAttachmentError(e)); }
 }
 const [sendMode, setSendMode] = useState<'queue' | 'steer'>('queue');
 const [workspace, setWorkspace] = useState('');
 const [appError, setAppError] = useState('');
 const [sessionErrors, setSessionErrors] = useState<SessionErrorMap>({});
 const reportSessionError = (sessionId: string, message: string) => {
  setSessionErrors(prev => setSessionActionError(prev, sessionId, message));
 };
 const clearSessionError = (sessionId: string) => {
  setSessionErrors(prev => clearSessionActionError(prev, sessionId));
 };
 const [pendingActionKeys, setPendingActionKeys] = useState<ReadonlySet<string>>(() => new Set());
 const actionLockRef = useRef<SessionActionLock | null>(null);
 if (!actionLockRef.current) actionLockRef.current = createSessionActionLock(next => setPendingActionKeys(next));
 const actionLock = actionLockRef.current;
 const [ready, setReady] = useState(false);
 const { layout, update: updateLayout, viewport, narrow } = usePaneLayout();
 const [sidebarDrawer, setSidebarDrawer] = useState(false);
 const [railDrawer, setRailDrawer] = useState(false);
 const sidebar = narrow ? sidebarDrawer : !layout.sidebarCollapsed;
 const setSidebar = (open: boolean) => {
  if (narrow) { setSidebarDrawer(open); if (open) setRailDrawer(false); }
  else updateLayout({ sidebarCollapsed: !open });
 };
 const [appearance] = useAppearance();
 const dualRail = appearance.layout === 'dual-rail';
 const navigationButton = useRef<HTMLButtonElement>(null);
 const railButton = useRef<HTMLButtonElement>(null);
 const railDocked = viewport >= Math.max(1024, (sidebar ? layout.sidebarWidth + (dualRail ? 52 : 0) : 56) + layout.railWidth + 440 + 40);
 const [settingsOpen, setSettingsOpen] = useState(false);
 const [trashOpen, setTrashOpen] = useState(false);
 const [toolPage, setToolPage] = useState<ToolPageKey | null>(null);
 const railVisible = !settingsOpen && !toolPage && !!selected && (railDocked ? !layout.railCollapsed : railDrawer);
 const railOverlay = railVisible && !railDocked;
 const [railTab, setRailTab] = useState<ConsoleTab>('overview');
 const setRail = (open: boolean) => {
  if (railDocked) updateLayout({ railCollapsed: !open });
  else { setRailDrawer(open); if (open) setSidebarDrawer(false); }
 };
 const openConsoleTab = (tab: ConsoleTab) => {
  setRailTab(tab);
  if (!railVisible) setRail(true);
 };
 const [theme, setTheme] = useTheme();
 useReadingPreferences();
  const settingsButton = useRef<HTMLButtonElement>(null);
 const settingsNavigationButton = useRef<HTMLButtonElement>(null);
 const navigationTrigger = (settingsOpen || toolPage) ? settingsNavigationButton : navigationButton;
 useDrawerFocus(narrow && sidebar, '[data-session-sidebar]', navigationTrigger);
 useDrawerFocus(!settingsOpen && !toolPage && railOverlay, '[data-session-rail]', railButton);
 const [demo, setDemo] = useState(false);
 const [features, setFeatures] = useState<DesktopFeatures>({});
 const modelsSnap = useDomainStore(getModelsStore());
 const catalog = useMemo(() => modelsStateToModelSettings(modelsSnap.view), [modelsSnap.view]);
 const [personas, setPersonas] = useState<{ id: string; name: string }[]>([]);
 const [newPersona, setNewPersona] = useState('');
 const [newSelection, setNewSelection] = useState<ModelSelection | null>(null);
 const selection = selected ? snapshot?.model_selection : newSelection;
 const model = selection?.profile ?? snapshot?.session.model_profile ?? catalog?.default_profile ?? '';
 const modelOption = catalog?.models.find(item => item.id === model);
 const effort = selection?.effort ?? modelOption?.default_effort ?? '';


 const input = useRef<HTMLTextAreaElement>(null);
 const composerCard = useRef<HTMLDivElement>(null);
 const sync = useRef<ConversationSync | null>(null);
 const [historyLoading, setHistoryLoading] = useState(false);
 useEffect(() => onBridgeClosed(reason => {
  setStartupNotice(startupFailureNotice(reason));
  sync.current?.stop(); setDisconnected(true); setReady(false); setDeliveryStatuses({}); setAutomationNotice(''); setSendErrors({}); setAppError(''); setSessionErrors({});
 }), []);
 const sessionPending = pendingActionKeys.has(sessionActionKey(selected));
 const busy = sessionPending || !!snapshot?.busy;
 useEffect(() => { setSendMode('queue'); }, [selected]);
 useEffect(() => { if (!busy) setSendMode('queue'); }, [busy]);
 const lastRun = snapshot?.runs.at(-1);
 const hero = !selected;

 useEffect(() => {
  setDesktopFatalCloseHandler(markBridgeClosed);
  return () => setDesktopFatalCloseHandler(null);
 }, []);
 function loadSessions(): Promise<void> {
  return sessionLoader.refresh(args => getBridgeClient().call('sessions.list', args), () => nav.current() || '', result => {
   setSessions(result.sessions as unknown as Session[]);
   setSessionsHasMore(Boolean(result.has_more && result.next_cursor));
   setDemo(result.demo);
   setFeatures((result.features as DesktopFeatures) ?? {});
   setAppError('');
  });
 }
 async function loadMoreSessions() {
  if (sessionsLoadingMore || !sessionLoader.requestMore()) return;
  setSessionsLoadingMore(true);
  try {
   await loadSessions();
  } catch {
   /* transient pagination error; user can retry */
  } finally {
   setSessionsLoadingMore(false);
  }
 }
 const handleSessionSearchChange = (nextQuery: string) => {
  if (sessionLoader.setQuery(nextQuery.trim())) setSessionsHasMore(false);
  setSessionSearch(nextQuery);
  if (searchTimerRef.current !== null) clearTimeout(searchTimerRef.current);
  searchTimerRef.current = setTimeout(() => {
   searchTimerRef.current = null;
   void loadSessions().catch(() => {});
  }, 180);
 };
 useEffect(() => () => { if (searchTimerRef.current !== null) clearTimeout(searchTimerRef.current); }, []);
 useEffect(() => { let alive = true; void (async () => {
  try {
   await loadSessions(); if (!alive) return;
   try {
    const caps = await getBridgeClient().call('sessions.sidebar', { section: 'capabilities' });
    const personaRows = caps.personas as { id: string; name: string }[] | undefined;
    if (alive && personaRows) setPersonas(personaRows.map(p => ({ id: p.id, name: p.name })));
   }
   catch { /* optional persona list */ }
   if (alive) setReady(true);
  }
  catch (e) { if (alive) setAppError(String(e)); }
 })(); return () => { alive = false; }; }, []);
 useEffect(() => {
  const unsub = getBridgeClient().subscribe({
   onEvent: evt => {
    if (evt.topic === 'runtime' || evt.topic === 'models' || evt.topic === 'sessions.list' || evt.topic === 'projects') {
     void loadSessions().catch(() => {});
     if (evt.topic === 'runtime' || evt.topic === 'models' || evt.topic === 'projects') {
      void sync.current?.refresh().catch(() => {});
     }
    }
    if (evt.topic === 'automation' && evt.event === 'notify') {
     const payload = (evt.payload ?? {}) as { title?: string; status?: string; summary?: string };
     const title = payload.title ? `自动任务「${payload.title}」` : '自动任务';
     const statusLabel = payload.status === 'completed' ? '已完成' : payload.status === 'needs_review' ? '待复核' : `状态：${payload.status ?? ''}`;
     const brief = payload.summary ? ` — ${payload.summary.slice(0, 100)}` : '';
     const message = `${title}${statusLabel}${brief}`;
     setAutomationNotice(message);
     setTimeout(() => setAutomationNotice(prev => (prev === message ? '' : prev)), 8000);
     if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
      try { new Notification(`${title}${statusLabel}`, { body: payload.summary?.slice(0, 160) || '' }); } catch { /* ignore */ }
     }
    }
   },
   onResync: () => {
    void loadSessions().catch(() => {});
    void sync.current?.refresh().catch(() => {});
   },
  });
  return unsub;
 }, []);
 useEffect(() => { if ((toolPage === 'cron' && !features.automation) || (toolPage === 'workbench' && !features.workbench)) setToolPage(null); }, [features, toolPage]);
 useEffect(() => { setSidebarDrawer(false); setRailDrawer(false); }, [narrow, railDocked, selected]);
 useEffect(() => {
  if (settingsOpen || toolPage || (narrow && sidebar)) {
   window.dispatchEvent(new Event('nova-dismiss-portals'));
  }
 }, [settingsOpen, toolPage, narrow, sidebar]);
 useEffect(() => {
  window.dispatchEvent(new Event('nova-dismiss-portals'));
 }, [selected]);
 const shortcuts = useRef({ newDraft: () => {}, search: () => {} });
 shortcuts.current = {
  newDraft: () => { window.dispatchEvent(new Event('nova-dismiss-portals')); newDraft(); },
  search: () => {
   window.dispatchEvent(new Event('nova-dismiss-portals'));
   const focus = () => { const field = document.querySelector<HTMLInputElement>('[data-session-search]'); field?.focus(); field?.select(); };
   if (settingsOpen || toolPage) { setSettingsOpen(false); setToolPage(null); }
   if (!sidebar) { setSidebar(true); requestAnimationFrame(() => requestAnimationFrame(focus)); } else focus();
  },
 };
 useEffect(() => {
  const handle = (event: KeyboardEvent) => {
   if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey || !(event.ctrlKey || event.metaKey)) return;
   if (document.querySelector('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"], dialog[open][aria-modal="true"]')) return;
   const key = event.key.toLowerCase();
   if (key === 'n') { event.preventDefault(); shortcuts.current.newDraft(); }
   else if (key === 'k') { event.preventDefault(); shortcuts.current.search(); }
  };
  document.addEventListener('keydown', handle);
  return () => document.removeEventListener('keydown', handle);
 }, []);
 useEffect(() => {
  if (!(narrow && sidebar) && !railOverlay) return;
  const close = (event: KeyboardEvent) => {
   if (event.key !== 'Escape' || event.defaultPrevented) return;
   if (document.querySelector('[role="dialog"][aria-modal="true"]:not([data-session-rail]):not([data-session-sidebar]), [role="alertdialog"][aria-modal="true"], dialog[open][aria-modal="true"]')) return;
   const ownerKey = railOverlay ? 'session-rail' : 'session-sidebar';
   if (document.querySelector(`[data-select-panel][data-portal-owner="${ownerKey}"], [data-select-panel][data-modal-escape="${ownerKey}"], [data-popover-open="true"][data-popover-owner="${ownerKey}"], [data-session-menu-panel][data-portal-owner="${ownerKey}"]`)) return;
   if (railOverlay) setRailDrawer(false); else setSidebarDrawer(false);
  };
  document.addEventListener('keydown', close);
  return () => document.removeEventListener('keydown', close);
 }, [narrow, sidebar, railOverlay]);
 const isSessionDeletedError = (err: unknown) => {
  if (isNovaBridgeError(err) && err.code === 'session/deleted') return true;
  const message = String(err);
  return message.includes('session_deleted:') || message.includes('会话已删除');
 };
 const clearDeletedSession = (targetId: string) => {
  if (!targetId) return;
  clearPendingSubmission(targetId);
  clearSessionError(targetId);
  clearSendErrorForSession(targetId);
  clearDeliveryStatusForSession(targetId);
  if (nav.current() === targetId) {
   sync.current?.stop();
   liveStoreRef.current.reset('');
   setSnapshot(null);
  }
  nav.clearIfCurrent(targetId);
  void loadSessions().catch(() => {});
 };
 useEffect(() => {
  if (disconnected) return;
  liveStoreRef.current.reset(selected);
  setSnapshot(null); setHistoryLoading(false);
  let alive = true;
  const client = getBridgeClient();
  const lane = selected ? new ConversationSync({
   snapshot: () => client.call('sessions.snapshot', { session: selected }) as unknown as Promise<Snapshot>,
   sync: cursor => client.call('sessions.sync', { session: selected, cursor, limit: 128 }) as unknown as Promise<SyncPage>,
   history: before => client.call('sessions.history', { session: selected, before }) as unknown as Promise<HistoryPage>,
  }, (data, meta) => {
    if (alive && !bridgeClosed() && nav.current() === selected) {
     // Only authoritative snapshot/sync refreshes update live streaming state;
     // older-history pagination carries stale snapshot.live and must not clobber live_only updates.
     if (meta.kind === 'refresh') {
      liveStoreRef.current.syncFromSnapshot(data);
     }
     setSnapshot(data);
    }
   },
   err => {
    if (!alive) return;
    if (selected && isSessionDeletedError(err)) {
     clearDeletedSession(selected);
     return;
    }
    reportSessionError(selected, String(err));
   }) : null;
  sync.current = lane;
  const refresh = async (immediateList = false) => {
   try {
    await lane?.refresh();
    if (!alive) return;
    if (immediateList) await loadSessions();
    else scheduleLoadSessions();
   }
   catch (e) {
    if (!alive) return;
    if (selected && isSessionDeletedError(e)) {
     clearDeletedSession(selected);
     return;
    }
    reportSessionError(selected, String(e));
   }
  };
  let listTimer: ReturnType<typeof setTimeout> | null = null;
  const scheduleLoadSessions = () => {
   if (listTimer !== null) return;
   listTimer = setTimeout(() => { listTimer = null; if (alive) void loadSessions().catch(() => {}); }, 400);
  };
  const unsub = client.subscribe({
   onEvent: evt => {
    if (!evt.topic.startsWith('session.')) return;
    const payload = (evt.payload && typeof evt.payload === 'object' ? evt.payload : {}) as {
     session?: string; cursor?: number; live_only?: boolean;
     live?: Snapshot['live']; subagent_live?: Record<string, Snapshot['live']>;
    };
    const eventSession = payload.session || evt.topic.slice('session.'.length);
    if (eventSession === selected) {
     if (payload.live_only && (payload.live !== undefined || payload.subagent_live !== undefined)) {
      liveStoreRef.current.patchLive(eventSession, {
       live: payload.live,
       subagent_live: payload.subagent_live,
      });
      return;
     }
     void refresh(false);
    } else if (!payload.live_only) {
     scheduleLoadSessions();
    }
   },
   onResync: () => { void refresh(true); },
  });
  void refresh(true);
  return () => { alive = false; lane?.stop(); if (sync.current === lane) sync.current = null; if (listTimer !== null) clearTimeout(listTimer); unsub(); };
 }, [selected, disconnected]);
 async function older() {
  const lane = sync.current;
  const target = selected;
  if (!lane || historyLoading) return;
  setHistoryLoading(true);
  const body = document.querySelector<HTMLElement>('.conversation-body');
  const height = body?.scrollHeight || 0, top = body?.scrollTop || 0;
  try {
   await lane.older();
   requestAnimationFrame(() => { if (sync.current === lane && body) body.scrollTop = top + body.scrollHeight - height; });
  } catch (e) {
   if (target && isSessionDeletedError(e)) clearDeletedSession(target);
   else if (sync.current === lane) reportSessionError(target, String(e));
  }
  finally { if (sync.current === lane) setHistoryLoading(false); }
 }
 useEffect(() => { if (input.current) { input.current.style.height = 'auto'; input.current.style.height = Math.min(input.current.scrollHeight, 190) + 'px'; } }, [draft, selected, settingsOpen, toolPage]);
 async function perform(
  fn: (action: { transferSession: (nextSessionId: string) => void }) => Promise<unknown>,
  options?: { session?: string; refreshCurrent?: boolean },
 ) {
  if (bridgeClosed()) return;
  const initialTarget = options?.session !== undefined ? options.session : nav.current();
  const lock = actionLock.begin(initialTarget);
  if (!lock) return;
  let target = initialTarget;
  clearSessionError(target);
  const transferSession = (nextSessionId: string) => {
   target = nextSessionId;
   lock.transfer(nextSessionId);
   clearSessionError(nextSessionId);
  };
  try {
   await fn({ transferSession });
   if (options?.refreshCurrent !== false && target && nav.current() === target) {
    await sync.current?.refresh();
   }
  }
  catch (e) {
   if (target && isSessionDeletedError(e)) clearDeletedSession(target);
   else reportSessionError(target, formatAttachmentError(e));
  } finally {
   lock.release();
  }
 }
 function newDraft() { if (bridgeClosed()) return; setSettingsOpen(false); setToolPage(null); if (narrow) setSidebar(false); nav.navigate(''); setSnapshot(null); setWorkspace(''); setNewPersona(''); requestAnimationFrame(() => input.current?.focus()); }
 const heroCreating = hero && creatingNewSession;
 const commandContext: CommandContext = { session: selected, busy, stopping: lastRun?.status === 'stopping', pending: sessionPending, disconnected, hasImages: !!images.length };
 const commandMenu = useCommandMenu(draft, selected, commandContext, text => { if (!heroCreating) composerDrafts.setText(text); input.current?.focus(); });
 function send() { if (bridgeClosed() || (!draft.trim() && !images.length) || actionLock.isPending(selected) || !ready || (selected && !snapshot)) return; const fromSession = selected; const text = draft; const submittedImages = images; const target = composerDrafts.captureTarget(); const revision = composerDrafts.revision; const mode = snapshot?.busy ? sendMode : 'send'; const parsed = parseInput(text); const startEpoch = nav.epoch(); void perform(async ({ transferSession }) => {
  if (parsed.kind === 'command') {
   const session = fromSession;
   const handlers: CommandHandlers = {
    new: () => newDraft(),
    sessions: () => shortcuts.current.search(),
    status: () => openConsoleTab('overview'),
    usage: () => { setSettingsOpen(false); setToolPage('usage'); setRailDrawer(false); setSidebarDrawer(false); },
    memories: () => { setSettingsOpen(false); setToolPage('memories'); setRailDrawer(false); setSidebarDrawer(false); },
    'memory-tidy': async () => { await getBridgeClient().call('memory.tidy', { session }, { idempotencyKey: crypto.randomUUID() }); setSettingsOpen(false); setToolPage(null); },
    compact: async () => { await getBridgeClient().call('sessions.compact', { session }); if (nav.current() === session) await sync.current?.refresh(); },
    trash: () => setTrashOpen(true),
    rename: async title => { await getBridgeClient().call('sessions.rename', { session, title }); await loadSessions(); },
    stop: () => getBridgeClient().call('sessions.stop', { session }),
   };
   await dispatchCommand(parsed, commandContext, handlers);
   composerDrafts.sent(text, [], target, revision);
   return;
  }
  let createPending = !fromSession;
  const finishCreating = () => {
   if (!createPending) return;
   createPending = false;
   if (creatingNewRef.current) {
    creatingNewRef.current = false;
    setCreatingNewSession(false);
   }
  };
  let targetSession = fromSession;
  const targetWorkspace = (fromSession ? (snapshot?.session.workspace ?? sessions.find(s => s.id === fromSession)?.workspace ?? '') : workspace).trim();
  clearSendErrorForSession(fromSession);
  if (!fromSession) {
   creatingNewRef.current = true;
   setCreatingNewSession(true);
  }
  try {
   const id = await sendMessage(
    { session: fromSession, workspace, selection: newSelection, persona: newPersona || undefined, text: parsed.text, images: submittedImages, mode },
    getBridgeClient(),
    createNewSessionAdoptedHandler({
     moveDraft: createdId => {
      const prevSession = targetSession;
      targetSession = createdId;
      transferSession(createdId);
      setDeliveryStatuses(prev => transferSessionDeliveryStatus(prev, prevSession, createdId));
      composerDrafts.move(createdId, target);
     },
     navigation: nav,
     startEpoch,
     refreshSessions: loadSessions,
     onCreateSettled: finishCreating,
    }),
    (sentText, imageKeys) => composerDrafts.sent(sentText === parsed.text ? text : sentText, imageKeys, target, sentText === parsed.text ? revision : undefined),
    message => updateSessionDeliveryStatus(targetSession, message),
   );
   // After creation the new-draft slot may already belong to another submission.
   clearSendErrorForSession(id);
   if (nav.current() === id) await sync.current?.refresh();
  } catch (e) {
   if (targetSession && isSessionDeletedError(e)) {
    clearDeletedSession(targetSession);
    return;
   }
   if (e instanceof SendDeliveryError && e.uncertain) {
    const uncertainSession = e.sessionId || targetSession;
    clearSendErrorForSession(uncertainSession);
    return;
   }
   reportSessionSendError({
    session: targetSession,
    workspace: targetWorkspace,
    message: formatAttachmentError(e),
   });
  } finally {
   clearDeliveryStatusForSession(targetSession);
   finishCreating();
  }
 }, { session: fromSession, refreshCurrent: parsed.kind === 'command' }); }
 function branch(run: string) {
  if (!selected || busy || disconnected) return;
  const parent = selected;
  const startEpoch = nav.epoch();
  void perform(async () => {
   const client = getBridgeClient();
   const result = await client.call('sessions.branch', { session: parent, run, request_key: crypto.randomUUID() });
   const draftPayload = result.draft as string | { text?: string; attachments?: { artifact_id: string; name?: string }[] };
   const target = { key: result.session };
   composerDrafts.setText(typeof draftPayload === 'string' ? draftPayload : draftPayload.text || '', target);
   const refs = typeof draftPayload === 'string' ? [] : draftPayload.attachments || [];
   const inheritedImages = await Promise.all(refs.map(async ref => {
    const preview = await client.call('sessions.attachment_preview', { session: result.session, attachment: ref.artifact_id });
    return {
     key: crypto.randomUUID(),
     artifact_id: ref.artifact_id,
     name: preview.name || ref.name || '附件',
     url: preview.url,
     kind: preview.kind as 'image' | 'document' | 'file' | undefined,
     media_type: preview.media_type,
     format: preview.format,
     byte_count: preview.byte_count,
     summary: preview.summary ?? undefined,
     preview: preview.preview ?? undefined,
    };
   }));
   composerDrafts.addImages(inheritedImages, target);
   if (nav.adoptAsync(result.session, startEpoch)) setSnapshot(null);
   void loadSessions().catch(() => {});
  }, { session: parent, refreshCurrent: false });
 }
 branchRef.current = branch;
 function chooseModel(profile: string, nextEffort?: string) {
  const value = { profile, effort: nextEffort ?? catalog?.models.find(item => item.id === profile)?.default_effort };
  if (!selected) { setNewSelection(value); return; }
  const id = selected;
  void perform(async () => {
   await getBridgeClient().call('sessions.select_model', { session: id, ...value });
   if (nav.current() === id) await sync.current?.refresh();
   await loadSessions();
  }, { session: id, refreshCurrent: false });
 }
 const hasUnresolvedReview = snapshot?.recovery?.unresolved_reviews !== undefined
  ? snapshot.recovery.unresolved_reviews.length > 0
  : !!snapshot?.runs.some(run => run.status === 'needs_review');
 const modelLocked = busy || hasUnresolvedReview || !!snapshot?.runs.some(run => ['running', 'waiting_user', 'waiting_approval', 'stopping'].includes(run.status));
 const current = snapshot?.session ?? sessions.find(s => s.id === selected);
 const statusSummary = sessionStatusSummary(snapshot, disconnected);
 const quietIcon = 'flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-ink-faint transition-colors hover:bg-hover hover:text-ink focus-visible:outline-2 focus-visible:outline-selected-ink';
 const composer = <div data-composer-root className={`relative mx-auto w-full max-w-[var(--kiki-chat-content-width,840px)] px-[clamp(10px,var(--nova-chat-gutter-x,20px),32px)] pt-2 ${hero ? 'pb-4' : 'pb-0'}`} aria-label="消息输入">
  {!disconnected && <NeedsYouTray key={`${selected}:${snapshot?.question?.id ?? ''}:${snapshot?.approval?.id ?? ''}`} session={selected} question={snapshot?.question ?? null} approval={snapshot?.approval ?? null} subagentPending={statusSummary.subagentPending} unknownCalls={statusSummary.unknownCalls} onOpenSubagents={() => openConsoleTab('subagents')} onOpenOverview={() => openConsoleTab('overview')} onResolved={() => { const target = selected; if (nav.current() === target) void sync.current?.refresh().catch(e => { if (target && isSessionDeletedError(e)) clearDeletedSession(target); else if (nav.current() === target) reportSessionError(target, String(e)); }); }}/>}
  <fieldset disabled={disconnected} className="min-w-0 border-0 p-0">
  <ComposerCardContext.Provider value={composerCard}>
  <div onDragOver={e => { if (e.dataTransfer.types.includes('Files')) e.preventDefault(); }} onDrop={e => { if (e.dataTransfer.files.length) { e.preventDefault(); if (!isDesktopHost()) reportSessionError(selected, '请使用桌面版拖入本地图片或文档，以保留源文件引用'); } }} ref={composerCard} data-composer-card className="composer-card relative rounded-[18px] bg-panel transition-[box-shadow] duration-[var(--kiki-motion-quick)]">
   <CommandMenu menu={commandMenu} context={commandContext}/>
   {!!images.length && <ImageDrafts images={images} remove={key => { if (!heroCreating) composerDrafts.removeImage(key); }}/>}
   <div className="relative px-3 pt-3 pb-2">
    <textarea ref={input} data-composer-input data-composer aria-label="消息" rows={2} readOnly={heroCreating} aria-busy={heroCreating || undefined}
     aria-controls={commandMenu.open ? 'slash-command-menu' : undefined} aria-expanded={commandMenu.open} aria-autocomplete="list" aria-haspopup="listbox"
     aria-activedescendant={commandMenu.open && commandMenu.items.length ? `slash-command-${commandMenu.selected}` : undefined}
     onFocus={commandMenu.onFocus} onBlur={commandMenu.onBlur}
     className="block w-full max-h-[190px] min-h-[62px] resize-none border-0 bg-transparent py-0.5 text-[14.5px] pointer-coarse:text-[16px] leading-relaxed text-ink placeholder:text-ink-faint focus:ring-0 focus:outline-none"
     onPaste={e => { if (heroCreating) { e.preventDefault(); return; } const files = Array.from(e.clipboardData.files); if (files.length || (isDesktopHost() && !e.clipboardData.getData('text/plain'))) { e.preventDefault(); void pasteImages(files); } }}
     value={draft} placeholder={heroCreating ? '正在创建会话…' : snapshot?.busy ? (sendMode === 'queue' ? '输入接下来要执行的任务…' : '输入对当前任务的纠正…') : '描述目标、要求和预期结果…'} onChange={e => { if (!heroCreating) composerDrafts.setText(e.target.value); }}
     onKeyDown={e => { if (commandMenu.onKeyDown(e)) return; if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} />
   </div>
   <div className="@container/toolbar flex items-center justify-between gap-2 px-2.5 pt-0.5 pb-2.5 pointer-coarse:px-2 pointer-coarse:pb-2">
    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-0.5 gap-y-1">
     <ImagePicker disabled={!ready || sessionPending} onPaths={addPaths}/>
     {demo ? <span className="px-2 text-[12px] text-ink-faint">离线演示</span> : <>
      <ModelChip catalog={catalog} model={model} effort={effort} disabled={!ready || modelLocked || !catalog}
       onChangeModel={value => chooseModel(value)} onChangeEffort={value => chooseModel(model, value)} />
     </>}
    </div>
    <div className="flex items-center gap-2">
     {!!snapshot?.queued_count && <span className="text-[12px] tabular-nums text-ink-faint" role="status">排队 {snapshot.queued_count}</span>}
     {!disconnected && snapshot?.busy && <><Select size="sm" aria-label="执行中发送方式" value={sendMode} onChange={e => setSendMode(e.target.value as 'queue' | 'steer')} className="h-7 max-w-28 pl-2 pr-6 text-[12px]"><option value="queue">补充排队</option><option value="steer">中断纠偏</option></Select><button type="button" className="motion-press flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-ink text-panel transition-colors hover:bg-ink/85 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink disabled:opacity-40" aria-label="停止" title="停止当前任务并暂停队列" disabled={sessionPending || lastRun?.status === 'stopping'} onClick={() => { const target = selected; if (!target) return; void perform(() => getBridgeClient().call('sessions.stop', { session: target }), { session: target }); }}><Square size={13} strokeWidth={ICON_STROKE_WIDTH} fill="currentColor" /></button></>}
     <button type="button" data-send disabled={(!draft.trim() && !images.length) || !ready || sessionPending || (!!selected && !snapshot)} onClick={send} aria-label={snapshot?.busy ? (sendMode === 'queue' ? '排队发送' : '立即纠偏') : '发送'} title={snapshot?.busy ? (sendMode === 'queue' ? '排队发送' : '立即纠偏') : '发送'} className="nova-send-btn motion-press flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink"><ArrowRight size={15} strokeWidth={1.9} /></button>
    </div>
   </div>
  </div>
 </ComposerCardContext.Provider>
 </fieldset>
 </div>;

 const desktopChrome = isDesktopHost();
 const returnToSession = (id: string) => {
  setSettingsOpen(false);
  setToolPage(null);
  nav.navigate(id);
  if (narrow) setSidebar(false);
  if (!id) requestAnimationFrame(() => input.current?.focus());
 };
 const handleSessionSelect = (id: string) => { setSettingsOpen(false); setToolPage(null); nav.navigate(id); if (narrow) setSidebar(false); };
 const handleSessionRename = async (id: string, title: string) => { await getBridgeClient().call('sessions.rename', { session: id, title }); await loadSessions(); };
 const handleSessionPin = async (id: string, pinned: boolean) => { await getBridgeClient().call('sessions.pin', { session: id, pinned }); await loadSessions(); };
 const handleSessionDelete = async (id: string, permanent = false) => {
  await getBridgeClient().call('sessions.delete', { session: id, permanent });
  composerDrafts.clear(id);
  clearPendingSubmission(id);
  clearSessionError(id);
  clearSendErrorForSession(id);
  clearDeliveryStatusForSession(id);
  sync.current && nav.current() === id && sync.current.stop();
  setSessions(rows => rows.filter(row => row.id !== id));
  if (nav.clearIfCurrent(id)) newDraft();
  void loadSessions().catch(() => {});
 };
 const visibleError = selectVisibleAppError({
  selected,
  sessionErrors,
  globalError: appError,
 });
 const dismissVisibleError = (entry: VisibleAppError) => {
  if (entry.scope === 'session') clearSessionError(entry.sessionKey);
  else setAppError('');
 };
 const uncertainNotice = selectUncertainDeliveryNotice({
  selected,
  uncertain: uncertainSubmissions,
  dismissedKeys: dismissedUncertainKeys,
  sessions,
 });
 const sendErrorNotice = selectSendErrorNotice({
  selected,
  sendErrors,
  sessions,
 });
 const activeDeliveryStatus = selectSessionDeliveryStatus({
  selected,
  deliveryStatuses,
 });
 const dismissDeliveryNotice = (notice: DeliveryNoticeView) => {
  if (notice.kind === 'uncertain') {
   setDismissedUncertainKeys(prev => {
    const next = new Set(prev);
    next.add(notice.dismissKey);
    return next;
   });
  } else {
   clearSendErrorForSession(notice.targetSession);
  }
 };
 const sidebarLayout = computeSidebarLayoutState({
  dualRail,
  sidebarOpen: sidebar,
  sidebarWidth: layout.sidebarWidth,
  settingsOpen,
  toolPage,
 });
 const returnToChat = () => {
  setSettingsOpen(false);
  setToolPage(null);
  if (!selected) requestAnimationFrame(() => input.current?.focus());
  if (narrow) setSidebarDrawer(false);
 };
 return <div className={`nova-app-root relative flex h-full overflow-hidden bg-canvas ${desktopChrome ? 'nova-desktop-chrome' : ''}`}>
  {desktopChrome && <WindowChrome/>}
  <aside id="session-navigation" className={`app-sidebar ${sidebar ? 'open' : ''}${dualRail ? ' is-dual-rail' : ''}`} inert={railOverlay || (narrow && !sidebar)} data-session-sidebar data-sidebar-collapsed={dualRail ? !sidebarLayout.sessionDrawerVisible : !sidebar} data-non-session={sidebarLayout.nonSessionView || undefined} style={{ '--kiki-sidebar-width': `${sidebarLayout.sidebarWidthPx}px` } as CSSProperties} aria-label="会话导航">
   {dualRail ? (
    <>
     <IconDock
      activeTool={settingsOpen ? null : toolPage}
      features={features}
      settingsOpen={settingsOpen}
      sidebarOpen={sidebar}
      nonSessionView={sidebarLayout.nonSessionView}
      heroActive={hero}
      onChatHome={returnToChat}
      onNewSession={newDraft}
      onOpenTool={page => { setSettingsOpen(false); setToolPage(page); setRailDrawer(false); if (narrow) setSidebarDrawer(false); }}
      onOpenSettings={() => { setToolPage(null); setSettingsOpen(true); setRailDrawer(false); if (narrow) setSidebar(false); }}
      onToggleSidebar={() => { setSidebar(!sidebar); if (narrow) navigationTrigger.current?.focus(); }}
      settingsButtonRef={settingsButton}
     />
     {sidebarLayout.sessionDrawerVisible && (
      <div className="nova-session-drawer flex min-h-0 min-w-0 flex-1 flex-col">
       <div data-sidebar-brand className="flex h-[68px] shrink-0 items-center justify-between gap-2 px-3.5 pt-3 [@media(max-height:540px)]:h-12 [@media(max-height:540px)]:pt-2">
        <Wordmark />
        {sessions.length > 0 && <span className="rounded-full bg-well px-2 py-0.5 text-[10.5px] font-medium tabular-nums text-ink-faint">{sessions.length}{sessionsHasMore ? '+' : ''}</span>}
       </div>
       <div className="flex shrink-0 flex-col gap-0.5 px-3 pb-2 [@media(max-height:540px)]:pb-1.5">
        <button type="button" data-new-session onClick={newDraft} title="新会话 (Ctrl+N)" aria-keyshortcuts="Control+N" aria-current={hero && !settingsOpen && !toolPage ? 'page' : undefined} className="nova-new-session-btn motion-press flex h-[34px] w-full items-center gap-2 rounded-[9px] px-2.5 text-[12.5px] font-medium">
         <span className="nova-new-session-icon"><Plus size={13} strokeWidth={2.1}/></span>
         <span className="flex-1 text-left">新建会话</span>
         <span className="font-mono text-[10px] opacity-60">Ctrl N</span>
        </button>
       </div>
       <div className="flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-y-contain">
        <SessionList sessions={sessions} selected={sidebarLayout.nonSessionView ? '' : selected} query={sessionSearch} onQueryChange={handleSessionSearchChange} hasMore={sessionsHasMore} loadingMore={sessionsLoadingMore} onLoadMore={loadMoreSessions} onSelect={handleSessionSelect} onRename={handleSessionRename} onDelete={handleSessionDelete} onPin={handleSessionPin} onOpenTrash={() => setTrashOpen(true)}/>
       </div>
      </div>
     )}
     {!narrow && sidebarLayout.sessionDrawerVisible && <PaneResizer side="sidebar" value={layout.sidebarWidth} onChange={(sidebarWidth, final) => updateLayout({ sidebarWidth }, final)} onReset={() => updateLayout({ sidebarWidth: 264 })}/>}
    </>
   ) : (
    <>
     <div data-sidebar-brand className="flex h-[68px] shrink-0 items-center justify-between gap-2 px-3.5 pt-3 [@media(max-height:540px)]:h-12 [@media(max-height:540px)]:pt-2">
      {sidebar && <Wordmark />}
     </div>
     <div className="flex shrink-0 flex-col gap-0.5 px-2.5 pb-2 [@media(max-height:540px)]:pb-1.5">
      <button type="button" data-new-session onClick={newDraft} title="新会话 (Ctrl+N)" aria-keyshortcuts="Control+N" aria-current={hero && !settingsOpen && !toolPage ? 'page' : undefined} className={`nova-new-session-btn motion-press flex h-[34px] w-full items-center rounded-[9px] text-[12.5px] font-medium ${sidebar ? 'gap-2 px-2.5' : 'justify-center px-0'}`}>
       <span className="nova-new-session-icon"><Plus size={13} strokeWidth={2.1}/></span>
       {sidebar && <><span className="flex-1 text-left">新建会话</span><span className="font-mono text-[10px] opacity-60">Ctrl N</span></>}
      </button>
      {sidebar && sidebarLayout.nonSessionView && (
       <button type="button" data-return-chat onClick={returnToChat} className="row-interactive mt-1 flex h-8 w-full items-center gap-2 px-2 text-left text-[13px] text-ink-soft hover:text-ink">
        <span className="text-ink-faint"><MessageSquare size={16} strokeWidth={ICON_STROKE_WIDTH}/></span>
        <span className="min-w-0 flex-1 truncate">对话会话</span>
       </button>
      )}
     </div>
     {sidebar ? <div className="flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-y-contain">
      <SidebarTools current={settingsOpen ? null : toolPage} features={features} forceExpanded={sidebarLayout.nonSessionView} onOpen={page => { setSettingsOpen(false); setToolPage(page); setRailDrawer(false); setSidebarDrawer(false); }}/>
      {sidebarLayout.showSessionList && (
       <>
        <div className="flex h-8 shrink-0 items-center gap-1 px-3"><div className="min-w-0 flex-1 truncate text-[12px] font-medium text-section-ink">会话</div></div>
        <SessionList sessions={sessions} selected={sidebarLayout.nonSessionView ? '' : selected} query={sessionSearch} onQueryChange={handleSessionSearchChange} hasMore={sessionsHasMore} loadingMore={sessionsLoadingMore} onLoadMore={loadMoreSessions} onSelect={handleSessionSelect} onRename={handleSessionRename} onDelete={handleSessionDelete} onPin={handleSessionPin} onOpenTrash={() => setTrashOpen(true)}/>
       </>
      )}
     </div> : <div className="flex-1"/>}
     <div className="relative flex h-20 shrink-0 flex-col items-start gap-1 px-2 pb-2" data-sidebar-footer>
      <button ref={settingsButton} type="button" data-nav-settings aria-label="设置" title="设置" aria-current={settingsOpen ? 'page' : undefined} onClick={() => { setToolPage(null); setSettingsOpen(true); setRailDrawer(false); if (narrow) setSidebar(false); }} className={`row-interactive flex h-9 w-full shrink-0 items-center gap-2 px-2 text-left text-[13px] ${settingsOpen ? 'font-medium text-ink' : 'text-ink-soft hover:text-ink'}`}><Settings size={16} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0"/>{sidebar && <span>设置</span>}</button>
      <button type="button" data-sidebar-toggle={sidebar ? 'collapse' : 'expand'} className={quietIcon} aria-label={sidebar ? '收起侧栏' : '展开侧栏'} title={sidebar ? '收起侧栏' : '展开侧栏'} aria-expanded={sidebar} aria-controls="session-navigation" onClick={() => { setSidebar(!sidebar); if (narrow) navigationTrigger.current?.focus(); }}>{sidebar ? <PanelLeftClose size={16} strokeWidth={ICON_STROKE_WIDTH}/> : <PanelLeftOpen size={16} strokeWidth={ICON_STROKE_WIDTH}/>}</button>
     </div>
     {!narrow && sidebar && <PaneResizer side="sidebar" value={layout.sidebarWidth} onChange={(sidebarWidth, final) => updateLayout({ sidebarWidth }, final)} onReset={() => updateLayout({ sidebarWidth: 264 })}/>}
    </>
   )}
  </aside>
  {narrow && sidebar && <button type="button" className="app-overlay-backdrop" aria-label="关闭会话导航遮罩" tabIndex={-1} onClick={() => { setSidebar(false); navigationTrigger.current?.focus(); }} />}
  <div className="app-stage" inert={narrow && sidebar}><div className="app-sheet">
   {toolPage && <Suspense fallback={<div role="status" className="tool-loading p-6"><span/>正在载入页面…</div>}><ToolPage page={toolPage} session={selected} features={features} catalog={catalog} onSelectSession={handleSessionSelect} onMemoryTidy={selected ? async () => { const target = selected; await perform(async () => { await getBridgeClient().call('memory.tidy', { session: target }, { idempotencyKey: crypto.randomUUID() }); setToolPage(null); }, { session: target }); } : undefined} onBack={() => { setToolPage(null); requestAnimationFrame(() => (narrow ? navigationButton.current : document.querySelector<HTMLButtonElement>(`[data-nav-tool="${toolPage}"]`))?.focus()); }} openNavigation={() => setSidebar(true)} narrow={narrow} navigationButton={settingsNavigationButton}/></Suspense>}
   {settingsOpen && <Suspense fallback={<div role="status" className="tool-loading p-6"><span/>正在载入设置…</div>}><SettingsPage theme={theme} onThemeChange={setTheme} onBack={() => { setSettingsOpen(false); setToolPage(null); requestAnimationFrame(() => (narrow ? navigationButton.current : settingsButton.current)?.focus()); }} openNavigation={() => setSidebar(true)} narrow={narrow} navigationButton={settingsNavigationButton} onOpenTrash={() => setTrashOpen(true)}/></Suspense>}
   <TrashDialog open={trashOpen} onClose={() => setTrashOpen(false)} onRestored={async () => { await loadSessions(); }}/>
   <SessionLiveProvider value={liveStore}><ArtifactWorkspace hidden={settingsOpen || !!toolPage} key={selected || 'new'}><ConversationShell hidden={settingsOpen || !!toolPage} key={selected || "new"} phase={hero ? 'hero' : 'active'} composer={composer} blocked={railOverlay}
    rail={railVisible ? <SessionConsole snapshot={snapshot} width={layout.railWidth} overlay={railOverlay} tab={railTab} onTabChange={setRailTab}
     catalog={catalog} model={model} effort={effort} modelLocked={!ready || modelLocked || !catalog} approvalLocked={sessionPending} pending={sessionPending} disconnected={disconnected}
     onChangeModel={value => chooseModel(value)} onChangeEffort={value => chooseModel(model, value)}
     onSelectApprovalMode={mode => {
      const target = selected;
      if (!target) return;
      void perform(() => getBridgeClient().call('sessions.select_approval_mode', { session: target, mode }), { session: target });
     }}
     onContinue={() => {
      const target = selected;
      if (!target) return;
      void perform(() => getBridgeClient().call('sessions.continue_run', { session: target }), { session: target });
     }}
     onResumeQueue={() => {
      const target = selected;
      if (!target) return;
      void perform(() => getBridgeClient().call('sessions.resume_queue', { session: target }), { session: target });
     }}
     refresh={async () => {
      const target = selected;
      if (nav.current() === target) await sync.current?.refresh();
     }}
     features={features}
     subagentProps={selected && snapshot?.subagents ? {
      state: snapshot.subagents, catalog, locked: modelLocked || !!snapshot.queued_count || !!snapshot.recovery?.unknown_calls.count, disconnected,
      onMode: async mode => { await getBridgeClient().call('sessions.select_subagent_mode', { session: selected, mode }); if (nav.current() === selected) await sync.current?.refresh(); },
      onSelect: async profile => { await getBridgeClient().call('sessions.select_subagent_model', { session: selected, profile }); if (nav.current() === selected) await sync.current?.refresh(); },
      onMessage: async (id, text, key) => { await getBridgeClient().call('sessions.subagent_message', { session: selected, delegation_id: id, text, message_id: key }); if (nav.current() === selected) await sync.current?.refresh(); },
      onAnswer: async (id, question, value, key) => { await getBridgeClient().call('sessions.subagent_answer', { session: selected, delegation_id: id, question_id: question, text: 'text' in value ? value.text : null, option_id: 'optionId' in value ? value.optionId : null, dedup_key: key }); if (nav.current() === selected) await sync.current?.refresh(); },
      onApprove: async (id, decision) => { await getBridgeClient().call('sessions.approve', { session: selected, id, decision }); if (nav.current() === selected) await sync.current?.refresh(); },
      onFollowUp: text => { composerDrafts.setText(draft.trim() ? `${draft}\n\n${text}` : text); input.current?.focus(); },
      onStop: async id => { await getBridgeClient().call('sessions.subagent_stop', { session: selected, delegation_id: id }); if (nav.current() === selected) await sync.current?.refresh(); },
     } : undefined}
     close={() => { setRail(false); railButton.current?.focus(); }}
     resizer={railDocked ? <PaneResizer side="rail" value={layout.railWidth} onChange={(railWidth, final) => updateLayout({ railWidth }, final)} onReset={() => updateLayout({ railWidth: 344 })}/> : undefined}/> : undefined}
    railOverlay={railOverlay} closeRail={() => setRail(false)}
    header={hero ? <div className="nova-header pointer-events-auto absolute top-0 right-0 left-0 z-10 flex h-[60px] items-center gap-2 px-5 sm:px-6">{narrow && !sidebar && <button ref={navigationButton} className={quietIcon} aria-label="展开侧栏" aria-expanded={sidebar} aria-controls="session-navigation" onClick={() => setSidebar(true)}><PanelLeftOpen size={16} strokeWidth={ICON_STROKE_WIDTH}/></button>}</div> :
     <header className="nova-header conversation-header-band flex h-[52px] shrink-0 items-center gap-2.5 px-5 sm:px-6">
      {narrow && !sidebar && <button ref={navigationButton} className={quietIcon} aria-label="展开侧栏" aria-expanded={sidebar} aria-controls="session-navigation" onClick={() => setSidebar(true)}><PanelLeftOpen size={16} strokeWidth={ICON_STROKE_WIDTH}/></button>}
      <div className="flex min-w-0 flex-1 flex-col">
       <div className="flex items-center gap-2">
        <span className="truncate text-[13px] font-medium text-ink">{current ? label(current) : '会话'}</span>
        {snapshot && <button type="button" data-header-status onClick={() => openConsoleTab(statusSummary.subagentPending || statusSummary.subagentActive ? 'subagents' : 'overview')}
         title="查看会话运行与控制详情"
         className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] transition-colors ${
          statusSummary.tone === 'danger' ? 'bg-danger-soft text-danger hover:bg-danger/15'
          : statusSummary.tone === 'attention' ? 'bg-attention-soft text-attention hover:bg-attention/20'
          : statusSummary.tone === 'accent' ? 'bg-accent-soft text-accent-ink hover:bg-accent/18'
          : 'bg-well text-ink-soft hover:bg-hover hover:text-ink'
         }`}>
         {snapshot.busy && <LoaderCircle size={11} strokeWidth={ICON_STROKE_WIDTH} className="animate-spin motion-reduce:animate-none"/>}
         <HeaderLiveStatusLabel
          sessionId={snapshot.session.id}
          busy={snapshot.busy}
          disconnected={disconnected}
          hasBlocker={Boolean(snapshot.question || snapshot.approval || statusSummary.subagentPending > 0)}
          fallbackLabel={statusSummary.label}
          fallbackLive={snapshot.live}
         />
        </button>}
       </div>
       <span className="truncate text-[11px] text-ink-faint" title={current?.workspace}>{current?.workspace}</span>
      </div>
      {snapshot?.approval_mode === 'auto' && <button type="button" data-auto-approval-chip onClick={() => openConsoleTab('config')} title="完全放权已开启，点击调整会话审批策略"
       className="inline-flex shrink-0 items-center gap-1 rounded-full border border-attention/75 bg-attention-soft px-2.5 py-1 text-[11px] font-medium text-attention transition-colors hover:bg-attention-soft">
       <ShieldAlert size={12} strokeWidth={ICON_STROKE_WIDTH}/>完全放权
      </button>}
      {snapshot?.approval_mode === 'trusted' && <button type="button" data-trusted-approval-chip onClick={() => openConsoleTab('config')} title="护栏放权模式：常规操作直接执行，高危红线弹窗确认；点击切换"
       className="inline-flex shrink-0 items-center gap-1 rounded-full border border-hairline bg-well px-2.5 py-1 text-[11px] font-medium text-ink-soft transition-colors hover:bg-hover hover:text-ink">
       护栏放权
      </button>}
      {snapshot && <FileHistory key={selected} session={selected} busy={snapshot.busy || disconnected} refresh={() => { const target = selected; void sync.current?.refresh().catch(e => { if (target && isSessionDeletedError(e)) clearDeletedSession(target); else if (nav.current() === target) reportSessionError(target, String(e)); }); }}/>}
      <ReadingSpacing/>
      {(!railVisible || railOverlay) && <button ref={railButton} type="button" className={quietIcon} aria-label={railVisible ? '收起右栏' : '展开右栏'} title={railVisible ? '收起右栏' : '展开右栏'} aria-expanded={railVisible} aria-controls="session-inspector" onClick={() => setRail(!railVisible)}><PanelRightOpen size={16} strokeWidth={ICON_STROKE_WIDTH}/></button>}
     </header>}
    hero={hero ? <div data-hero-chrome className="mx-auto w-full max-w-[var(--kiki-chat-content-width,760px)] px-6 pb-5 text-left">
     <div className="hero-wordmark mb-3"><Wordmark size="xl" echo={draft.length}/></div>
     <div className="hero-subtitle-row flex items-center gap-3"><h1 data-hero-subtitle className="text-[15px] leading-relaxed text-ink-soft">这次想完成什么？</h1></div>
     <div data-hero-target className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-2">
     <WorkspacePicker value={workspace} onChange={setWorkspace}/>
     {personas.length > 1 && <select aria-label="选择新会话角色" value={newPersona} onChange={e => setNewPersona(e.target.value)}
      className="h-8 rounded-full border border-hairline bg-panel px-3 text-[12px] text-ink-soft transition-colors hover:border-hairline-strong hover:text-ink focus-visible:outline-2 focus-visible:outline-selected-ink">
      <option value="">默认角色</option>
      {personas.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
     </select>}
     </div>
     <p className="mt-2 text-[12px] leading-5 text-ink-faint">先选工作区，再描述目标；图片与文档可直接拖入、粘贴或添加到消息中。</p>
    </div> : null}
    heroFooter={hero ? <div data-hero-starters className="mx-auto mt-3 flex w-full max-w-[var(--kiki-chat-content-width,760px)] flex-wrap items-center gap-2 px-6 [@media(max-height:540px)]:hidden">
     {HERO_STARTERS.map(item => (
      <button key={item.label} type="button" disabled={heroCreating} onClick={() => { if (heroCreating) return; composerDrafts.setText(item.prompt); requestAnimationFrame(() => input.current?.focus()); }}
       className="nova-starter-chip motion-press inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[12px] font-medium text-ink-soft hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink">
       <Sparkles size={12} strokeWidth={ICON_STROKE_WIDTH} className="text-accent"/>
       <span>{item.label}</span>
      </button>
     ))}
    </div> : null}>
    {!hero && <div className="mx-auto w-full max-w-[var(--kiki-chat-content-width,840px)] px-[var(--nova-chat-gutter-x,20px)] pt-[var(--nova-chat-gutter-y,14px)] pb-[var(--nova-chat-gutter-y,18px)]">
     {snapshot && timelineSnapshot && <>{snapshot.history.has_more && <div className="flex justify-center"><Button type="button" variant="ghost" size="sm" data-load-history disabled={disconnected || historyLoading} onClick={() => void older()} className="my-2">{historyLoading ? '正在加载…' : '加载更早消息'}</Button></div>}<Timeline onBranch={stableBranch} snapshot={timelineSnapshot}/><SessionHandoff snapshot={snapshot} disconnected={disconnected} pending={sessionPending} onContinue={() => { const target = selected; if (!target) return; void perform(() => getBridgeClient().call('sessions.continue_run', { session: target }), { session: target }); }} onResumeQueue={() => { const target = selected; if (!target) return; void perform(() => getBridgeClient().call('sessions.resume_queue', { session: target }), { session: target }); }} onReview={() => openConsoleTab('overview')} onArtifacts={() => openConsoleTab('artifacts')} onFollowUp={() => input.current?.focus()}/></>}

    </div>}
   </ConversationShell></ArtifactWorkspace></SessionLiveProvider>
   <div className={`pointer-events-none absolute right-5 top-16 left-5 flex flex-col gap-2 ${disconnected ? 'z-40' : 'z-30'}`}>
    {disconnected && <Notice tone="danger" data-bridge-closed className="pointer-events-auto shadow-[var(--shadow-popover)]">{startupNotice || '后台连接已断开。下方是断开前的记录，不代表任务仍在运行。请关闭并重新打开应用，核查会话和工具结果后再手动继续；不要重复发送。重开不会自动续跑或重放工具。'}</Notice>}
    {!disconnected && uncertainNotice && (
     <Notice
      tone="warning"
      data-delivery-uncertain
      data-delivery-session={uncertainNotice.targetSession || '__new__'}
      data-delivery-current={uncertainNotice.isCurrentView ? 'true' : 'false'}
      className="pointer-events-auto shadow-[var(--shadow-popover)]"
      action={
       <div className="flex items-center gap-1.5">
        {uncertainNotice.returnLabel && (
         <Button
          type="button"
          size="xs"
          variant="secondary"
          data-delivery-return
          onClick={() => returnToSession(uncertainNotice.targetSession)}
         >
          {uncertainNotice.returnLabel}
         </Button>
        )}
        {!uncertainNotice.isCurrentView && (
         <IconButton
          size="xs"
          variant="ghost"
          aria-label="关闭送达提醒"
          icon={<X size={12} strokeWidth={ICON_STROKE_WIDTH}/>}
          onClick={() => dismissDeliveryNotice(uncertainNotice)}
         />
        )}
       </div>
      }
     >
      <span className="break-words text-ink">{uncertainNotice.message}</span>
     </Notice>
    )}
    {!disconnected && sendErrorNotice && (
     <Notice
      tone="danger"
      data-delivery-error
      data-delivery-session={sendErrorNotice.targetSession || '__new__'}
      data-delivery-current={sendErrorNotice.isCurrentView ? 'true' : 'false'}
      className="pointer-events-auto shadow-[var(--shadow-popover)]"
      action={
       <div className="flex items-center gap-1.5">
        {sendErrorNotice.returnLabel && (
         <Button
          type="button"
          size="xs"
          variant="secondary"
          data-delivery-return
          onClick={() => returnToSession(sendErrorNotice.targetSession)}
         >
          {sendErrorNotice.returnLabel}
         </Button>
        )}
        <IconButton
         size="xs"
         variant="ghost"
         aria-label="关闭发送错误"
         icon={<X size={12} strokeWidth={ICON_STROKE_WIDTH}/>}
         onClick={() => dismissDeliveryNotice(sendErrorNotice)}
        />
       </div>
      }
     >
      <span className="break-words text-danger">{sendErrorNotice.message}</span>
     </Notice>
    )}
    {!disconnected && activeDeliveryStatus && <Notice tone="info" role="status" data-delivery-status data-delivery-session={selected || '__new__'} className="pointer-events-auto self-end shadow-[var(--shadow-popover)]">{activeDeliveryStatus}</Notice>}
    {!disconnected && automationNotice && <Notice tone="info" role="status" data-automation-notice className="pointer-events-auto self-end shadow-[var(--shadow-popover)]">{automationNotice}</Notice>}
    {visibleError && !disconnected && <Notice tone="danger" data-app-error data-error-scope={visibleError.scope} data-error-session={visibleError.sessionKey || undefined} className="pointer-events-auto shadow-[var(--shadow-popover)]" action={<IconButton size="xs" variant="ghost" aria-label="关闭错误" icon={<X size={12} strokeWidth={ICON_STROKE_WIDTH}/>} onClick={() => dismissVisibleError(visibleError)}/>}><span className="break-words text-danger">{visibleError.message}</span></Notice>}
   </div>
  </div></div>
 </div>;
}
