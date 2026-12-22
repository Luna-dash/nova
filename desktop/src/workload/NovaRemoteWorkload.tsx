/**
 * Shared NOVA remote workload powered by NOVA Bridge v2 (NovaClient + DomainStore + FeaturePluginRegistry)
 * over NovaLinkBridgeTransport. Zero @tauri-apps/* dependencies.
 */
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import type { ApprovalMode, ArtifactPreview, Call, HistoryPage, Session, Snapshot, SubagentMode, SyncPage } from '../api';
import { applySync, mergeProjection } from '../conversationSync';
import { useComposerDrafts, type DraftTarget } from '../composerDrafts';
import { createNovaClient } from '../bridge/client';
import { DomainStore, useDomainStore } from '../bridge/domainStore';
import { PluginErrorBoundary } from '../bridge/featureRegistry';
import { NovaLinkBridgeTransport } from '../bridge/novalinkTransport';
import type { StreamSubscription, WorkloadContext } from '../bridge/novalinkTypes';
import type { BridgeOperations } from '../generated/bridgeContract';
import { getBuiltinFeatureRegistry } from '../plugins/catalog';
import { artifactReferences, type ArtifactRef } from '../components/timeline/artifactReferences';
import {
  makeIdempotencyKey,
  readStars,
  writeStars,
  type ProjectCatalogItem,
  type RemoteModelOption,
} from './remoteHelpers';
import {
  addInFlightTarget,
  answerDraftKey,
  answerDraftReducer,
  freezeRemoteSubmission,
  remoteDraftStorageKey,
  removeInFlightTarget,
  toRemoteUploadDraft,
  type RemoteUploadDraft,
} from './remoteSessionState';
import { RemoteArtifactModal } from './RemoteArtifactModal';
import { RemoteComposerBar } from './RemoteComposerBar';
import { RemoteSessionHeader } from './RemoteSessionHeader';
import { RemoteSessionSidebar } from './RemoteSessionSidebar';
import { RemoteTimelineView } from './RemoteTimelineView';

import { SessionWindow, readStarred, reconcileSelection, type SessionView } from '../sessionWindow';

type ModelsStateView = BridgeOperations['models.get_state']['output'];

export function NovaRemoteWorkload({ ctx }: { ctx: WorkloadContext }) {
  const [selectedId, setSelectedId] = useState<string>('');
  const [search, setSearch] = useState('');
  const [filterMode, setFilterMode] = useState<'all' | 'starred'>('all');
  const [starredIds, setStarredIds] = useState<Set<string>>(() => readStars(ctx.nodeId));
  const [query, setQuery] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), 180);
    return () => clearTimeout(timer);
  }, [search]);
  const stars = filterMode === 'starred' ? starredIds : null;
  const { bridgeTransport, client, modelsStore } = useMemo(() => {
    const bt = new NovaLinkBridgeTransport(ctx);
    const cli = createNovaClient(bt);
    const mStore = new DomainStore<ModelsStateView>({
      topics: ['models'],
      transport: bt,
      fetchView: () => cli.call('models.get_state', {}),
      getRevision: v => v.revision,
    });
    return { bridgeTransport: bt, client: cli, modelsStore: mStore };
  }, [ctx]);

  useEffect(() => {
    void bridgeTransport.readQuerySnapshot<ModelsStateView>('models.get_state').then(snap => {
      if (snap?.data) modelsStore.seedFromCache(snap.data);
    });
    return () => {
      modelsStore.dispose();
      void bridgeTransport.close();
    };
  }, [bridgeTransport, modelsStore]);

  // Dispose only the old filter's store, never the shared transport.
  const { sessionsStore, pages } = useMemo(() => {
    const pages = new SessionWindow(query);
    const sessionsStore = new DomainStore<SessionView>({
      topics: ['sessions.list'],
      transport: bridgeTransport,
      fetchView: (signal, background) => {
        const fetchPage = (args: BridgeOperations['sessions.list']['input']) =>
          client.call('sessions.list', args, { signal, background });
        return stars ? readStarred(fetchPage, stars, query) : pages.read(fetchPage, selectedRef.current);
      },
    });
    return { sessionsStore, pages };
  }, [bridgeTransport, client, query, stars]);
  useEffect(() => {
    if (!query && !stars) {
      void bridgeTransport.readQuerySnapshot<SessionView>('sessions.list').then(snap => {
        if (snap?.data) sessionsStore.seedFromCache(snap.data);
      });
    }
    return () => sessionsStore.dispose();
  }, [bridgeTransport, sessionsStore, query, stars]);
  const sessionsSnap = useDomainStore(sessionsStore);
  const pendingSearch = search.trim() !== query;
  const modelsSnap = useDomainStore(modelsStore);
  const sessions = (sessionsSnap.view?.sessions ?? []) as unknown as Session[];
  const modelsState = modelsSnap.view;

  const [theme, setTheme] = useState<'light' | 'dark'>(() => ctx.shell.getTheme?.() || 'light');
  const [loadedSnapshot, setSnapshot] = useState<Snapshot | null>(null);
  // Selection changes before effects run. Never render or act on the previous session in that gap.
  const snapshot = loadedSnapshot?.session.id === selectedId ? loadedSnapshot : null;
  const awaitingSession = Boolean(selectedId && !snapshot);
  const [livePreview, setLivePreview] = useState<string>('');
  const [liveThinking, setLiveThinking] = useState<string>('');
  const [projects, setProjects] = useState<ProjectCatalogItem[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState('');
  const composerDrafts = useComposerDrafts<RemoteUploadDraft>(selectedId, {
    storageKey: remoteDraftStorageKey(ctx.nodeId),
  });
  const prompt = composerDrafts.text;
  const stagedUploads = composerDrafts.images;
  const [answerDrafts, dispatchAnswerDraft] = useReducer(answerDraftReducer, {});
  const [uploadingTargets, setUploadingTargets] = useState<Set<DraftTarget>>(() => new Set());
  const [sendingTargets, setSendingTargets] = useState<Set<DraftTarget>>(() => new Set());
  const sendingTargetsRef = useRef(sendingTargets);
  sendingTargetsRef.current = sendingTargets;
  const [busyAction, setBusyAction] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [error, setError] = useState('');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  // Inline rename state (replaces window.prompt)
  const [renaming, setRenaming] = useState(false);
  const [renameDraft, setRenameDraft] = useState('');

  // Artifact preview modal state
  const [previewRef, setPreviewRef] = useState<ArtifactRef | null>(null);
  const [previewData, setPreviewData] = useState<ArtifactPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState('');

  const selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;
  const snapshotRef = useRef<Snapshot | null>(snapshot);
  snapshotRef.current = snapshot;
  const snapshotReqSeqRef = useRef(0);
  const previewSeqRef = useRef(0);
  const liveStreamRef = useRef<StreamSubscription | null>(null);
  const syncInFlightRef = useRef<Promise<void> | null>(null);
  const syncDirtyRef = useRef(false);
  const timelineRef = useRef<HTMLDivElement | null>(null);
  const stickBottomRef = useRef(true);

  const activeTarget = composerDrafts.captureTarget();
  const uploading = uploadingTargets.has(activeTarget);
  const sending = sendingTargets.has(activeTarget);
  const activeAnswerKey = selectedId && snapshot?.question?.id ? answerDraftKey(selectedId, snapshot.question.id) : '';
  const answerDraft = activeAnswerKey ? (answerDrafts[activeAnswerKey] ?? '') : '';

  const remotePlugins = useMemo(
    () => getBuiltinFeatureRegistry().navEntries({ surface: 'remote' }),
    [],
  );

  useEffect(() => {
    setStarredIds(readStars(ctx.nodeId));
  }, [ctx.nodeId]);

  useEffect(() => {
    setTheme(ctx.shell.getTheme?.() || 'light');
    return ctx.shell.onThemeChange?.(next => setTheme(next));
  }, [ctx.shell]);

  // Load opaque remote project catalog (never raw host filesystem paths).
  useEffect(() => {
    let alive = true;
    void ctx.transport
      .get<{ items?: ProjectCatalogItem[] }>('/projects', { background: true })
      .then(res => {
        if (alive && Array.isArray(res?.items)) setProjects(res.items);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [ctx.transport]);

  // A filtered list or an earlier selection's response cannot prove deletion.
  useEffect(() => {
    if (query || stars || pendingSearch || !sessionsSnap.view) return;
    const next = reconcileSelection(sessionsSnap.view, selectedId, sessionsSnap.fromCache);
    if (next === selectedId) return;
    if (selectedId) {
      setSnapshot(null);
      setLivePreview('');
      setLiveThinking('');
    }
    setSelectedId(next);
  }, [query, stars, pendingSearch, selectedId, sessionsSnap.view, sessionsSnap.fromCache]);

  const loadSnapshot = useCallback(
    async (sid: string) => {
      if (!sid) {
        setSnapshot(null);
        return;
      }
      const reqSeq = ++snapshotReqSeqRef.current;
      try {
        const snap = (await client.call('sessions.snapshot', { session: sid })) as unknown as Snapshot;
        if (selectedRef.current === sid && snapshotReqSeqRef.current === reqSeq) {
          snapshotRef.current = snap;
          setSnapshot(snap);
          setLivePreview(snap.live?.text || '');
          setLiveThinking(snap.live?.thinking || '');
          setError('');
        }
      } catch (err) {
        if (selectedRef.current === sid && snapshotReqSeqRef.current === reqSeq) {
          setError(err instanceof Error ? err.message : String(err));
        }
      }
    },
    [client],
  );

  // Single-flight deduplicated syncSelected so burst events / live frames never race or drop trailing updates.
  const syncSelected = useCallback(
    async (sid: string) => {
      if (!sid) return;
      syncDirtyRef.current = true;
      if (syncInFlightRef.current) {
        await syncInFlightRef.current;
        return;
      }
      const task = (async () => {
        while (syncDirtyRef.current) {
          syncDirtyRef.current = false;
          const activeSid = selectedRef.current;
          if (!activeSid) return;
          const current = snapshotRef.current;
          if (!current || current.session.id !== activeSid) {
            await loadSnapshot(activeSid);
            continue;
          }
          try {
            const page = (await client.call('sessions.sync', {
              session: activeSid,
              cursor: current.cursor,
            })) as unknown as SyncPage;
            if (selectedRef.current !== activeSid) return;
            if ('reset' in page && page.reset) {
              await loadSnapshot(activeSid);
              continue;
            }
            const merged = applySync(current, page);
            snapshotRef.current = merged;
            setSnapshot(merged);
            setLivePreview(merged.live?.text || '');
            setLiveThinking(merged.live?.thinking || '');
            if (page.has_more) syncDirtyRef.current = true;
          } catch {
            await loadSnapshot(activeSid);
          }
        }
      })().finally(() => {
        syncInFlightRef.current = null;
      });
      syncInFlightRef.current = task;
      await task;
    },
    [client, loadSnapshot],
  );

  // Load snapshot when active session changes.
  useEffect(() => {
    snapshotReqSeqRef.current += 1;
    previewSeqRef.current += 1;
    setRenaming(false);
    setPreviewRef(null);
    setPreviewData(null);
    setPreviewLoading(false);
    setPreviewError('');
    setLoadingOlder(false);
    stickBottomRef.current = true;
    setError('');
    setLivePreview('');
    setLiveThinking('');
    setSnapshot(prev => prev?.session.id === selectedId ? prev : null);
    if (selectedId) void loadSnapshot(selectedId);
  }, [selectedId, loadSnapshot]);

  // Auto-scroll timeline when new messages or streaming tokens arrive while pinned to bottom.
  useEffect(() => {
    const el = timelineRef.current;
    if (el && stickBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [snapshot?.messages.length, snapshot?.approval?.id, snapshot?.question?.id, livePreview]);

  // Push-driven session synchronization + reconnect resync (zero polling).
  useEffect(() => {
    return bridgeTransport.subscribe({
      onEvent(evt) {
        const sid = selectedRef.current;
        if (sid && evt.topic === `session.${sid}`) {
          void syncSelected(sid);
        }
      },
      async onResync() {
        await sessionsStore.refresh({ background: true }).catch(() => null);
        const sid = selectedRef.current;
        if (sid) {
          await loadSnapshot(sid);
        }
      },
    });
  }, [bridgeTransport, sessionsStore, syncSelected, loadSnapshot]);

  // Live snapshot stream while a session is selected for instant token streaming, approval & question alerts.
  useEffect(() => {
    liveStreamRef.current?.close();
    liveStreamRef.current = null;
    if (!selectedId) return;
    const streamSid = selectedId;
    const sub = ctx.transport.openStream(`/sessions/${encodeURIComponent(streamSid)}/live`, {
      mode: 'snapshot',
      channelKey: `live:${streamSid}`,
      onMessage(raw) {
        if (typeof raw !== 'string' || selectedRef.current !== streamSid) return;
        try {
          const pkt = JSON.parse(raw) as {
            live?: { text?: string; thinking?: string };
            runtime?: {
              status?: string;
              phase?: string;
              pending_approvals?: unknown[];
              question?: unknown;
            };
          };
          if (typeof pkt.live?.text === 'string') {
            setLivePreview(pkt.live.text);
          }
          if (typeof pkt.live?.thinking === 'string') {
            setLiveThinking(pkt.live.thinking);
          }
          const rt = pkt.runtime;
          const cur = snapshotRef.current;
          const hasPendingApproval = Array.isArray(rt?.pending_approvals) && rt.pending_approvals.length > 0;
          const hasPendingQuestion = Boolean(rt?.question);
          const needsSync =
            rt?.phase === 'approval' ||
            rt?.phase === 'question' ||
            hasPendingApproval !== Boolean(cur?.approval) ||
            hasPendingQuestion !== Boolean(cur?.question) ||
            (rt?.status === 'running' && !cur?.busy) ||
            (Boolean(rt?.status) && rt?.status !== 'running' && Boolean(cur?.busy));
          if (needsSync) {
            void syncSelected(streamSid);
          }
        } catch {
          // Ignore malformed frame.
        }
      },
    });
    liveStreamRef.current = sub;
    sub.open();
    return () => {
      sub.close();
      if (liveStreamRef.current === sub) liveStreamRef.current = null;
    };
  }, [ctx.transport, selectedId, syncSelected]);

  const toggleStar = (sid: string) => {
    setStarredIds(prev => {
      const next = new Set(prev);
      if (next.has(sid)) next.delete(sid);
      else next.add(sid);
      writeStars(ctx.nodeId, next);
      return next;
    });
  };

  const handleCreateSession = async () => {
    setBusyAction(true);
    setError('');
    try {
      if (selectedProjectId) {
        const created = await ctx.transport.post<{ id: string }>('/sessions', {
          request_id: makeIdempotencyKey(),
          project_id: selectedProjectId,
        });
        await sessionsStore.refresh();
        if (created?.id) setSelectedId(created.id);
      } else {
        const snap = (await client.call(
          'sessions.create',
          { workspace: '' },
          { idempotencyKey: makeIdempotencyKey() },
        )) as unknown as Snapshot;
        await sessionsStore.refresh();
        setSelectedId(snap.session.id);
        setSnapshot(snap);
      }
      setMobileMenuOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(false);
    }
  };

  const startRename = () => {
    if (!selectedId || !snapshot) return;
    setRenameDraft(snapshot.session.title || '');
    setRenaming(true);
  };

  const submitRename = async () => {
    const sid = selectedId;
    if (!sid) return;
    setBusyAction(true);
    setError('');
    try {
      const updated = (await client.call('sessions.rename', {
        session: sid,
        title: renameDraft.trim(),
      })) as unknown as Snapshot;
      if (selectedRef.current === sid) {
        snapshotRef.current = updated;
        setSnapshot(updated);
        setRenaming(false);
      }
      await sessionsStore.refresh();
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusyAction(false);
    }
  };

  const handleDeleteSession = async () => {
    const sid = selectedId;
    if (!sid || !snapshot || snapshot.busy) return;
    const ok = await ctx.shell.confirm({
      title: '删除会话',
      message: `确认删除会话「${snapshot.session.title || snapshot.session.task_preview || '未命名'}」（${sid}）？此操作不可撤销。`,
      confirmLabel: '删除',
      danger: true,
    });
    if (!ok || selectedRef.current !== sid || snapshotRef.current?.session.id !== sid || snapshotRef.current.busy) return;
    setBusyAction(true);
    setError('');
    try {
      await client.call('sessions.delete', { session: sid });
      composerDrafts.clear(sid);
      dispatchAnswerDraft({ type: 'clear_session', sessionId: sid });
      if (selectedRef.current === sid) {
        setSelectedId('');
        snapshotRef.current = null;
        setSnapshot(null);
      }
      await sessionsStore.refresh();
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusyAction(false);
    }
  };

  const handleLoadOlder = async () => {
    const sid = selectedId;
    const before = snapshot?.history?.before;
    if (!sid || !snapshot?.history?.has_more || before == null) return;
    setLoadingOlder(true);
    try {
      const older = (await client.call('sessions.history', {
        session: sid,
        before,
        limit: 40,
      })) as unknown as HistoryPage;
      setSnapshot(prev => {
        if (!prev || prev.session.id !== sid || selectedRef.current !== sid) return prev;
        const merged = { ...mergeProjection(prev, older, true), history: older.history };
        snapshotRef.current = merged;
        return merged;
      });
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (selectedRef.current === sid) {
        setLoadingOlder(false);
      }
    }
  };

  const handleFileUpload = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const target = composerDrafts.captureTarget();
    const fileList = Array.from(files);
    setUploadingTargets(prev => addInFlightTarget(prev, target));
    setError('');
    try {
      const uploaded: RemoteUploadDraft[] = [];
      for (const file of fileList) {
        const res = await ctx.transport.uploadResumable(file, {
          endpoint: '/upload',
          chunkedBase: '/upload/chunked',
        });
        uploaded.push(toRemoteUploadDraft(res));
      }
      composerDrafts.addImages(uploaded, target);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploadingTargets(prev => removeInFlightTarget(prev, target));
    }
  };

  const handleSend = async () => {
    if (awaitingSession || selectedRef.current !== selectedId) return;
    const target = composerDrafts.captureTarget();
    const sub = freezeRemoteSubmission({
      sessionId: selectedId,
      target,
      rawText: composerDrafts.text,
      uploads: composerDrafts.images,
      idempotencyKey: makeIdempotencyKey(),
      revision: composerDrafts.revision,
    });
    if (!sub || sendingTargetsRef.current.has(target)) return;
    const locked = addInFlightTarget(sendingTargetsRef.current, target);
    sendingTargetsRef.current = locked;
    setSendingTargets(locked);
    setError('');
    try {
      let sid = sub.sessionId;
      if (!sid) {
        const created = (await client.call(
          'sessions.create',
          { workspace: '' },
          { idempotencyKey: `${sub.idempotencyKey}-create` },
        )) as unknown as Snapshot;
        sid = created.session.id;
        composerDrafts.move(sid, sub.target);
        if (selectedRef.current === '') {
          selectedRef.current = sid;
          snapshotRef.current = created;
          setSelectedId(sid);
          setSnapshot(created);
        }
        await sessionsStore.refresh();
      }
      const mode = snapshotRef.current?.session.id === sid && snapshotRef.current?.busy ? 'queue' : 'send';
      if (sub.uploads.length > 0) {
        await ctx.transport.post(`/sessions/${encodeURIComponent(sid)}/runs`, {
          request_id: sub.idempotencyKey,
          text: sub.trimmedText,
          mode,
          upload_ids: sub.uploads.map(u => u.upload_id),
        });
      } else {
        await client.call(
          'sessions.send',
          { session: sid, text: sub.trimmedText, mode, attachments: [] },
          { idempotencyKey: sub.idempotencyKey },
        );
      }
      composerDrafts.sent(sub.rawText, [...sub.uploadKeys], sub.target, sub.revision);
      if (selectedRef.current === sid) {
        stickBottomRef.current = true;
        await syncSelected(sid);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      const unlocked = removeInFlightTarget(sendingTargetsRef.current, sub.target);
      sendingTargetsRef.current = unlocked;
      setSendingTargets(unlocked);
    }
  };

  const handleApprove = async (decision: 'once' | 'session' | 'deny') => {
    const sid = selectedId;
    const approvalId = snapshot?.approval?.id;
    if (!sid || !approvalId) return;
    setBusyAction(true);
    setError('');
    try {
      await client.call('sessions.approve', {
        session: sid,
        id: approvalId,
        decision,
      });
      if (selectedRef.current === sid) {
        await syncSelected(sid);
      }
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusyAction(false);
    }
  };

  const handleAnswer = async (optionId?: string, optionLabel?: string) => {
    const sid = selectedId;
    const questionId = snapshot?.question?.id;
    if (!sid || !questionId) return;
    const qKey = answerDraftKey(sid, questionId);
    const rawDraft = answerDrafts[qKey] ?? '';
    const text = optionLabel ?? rawDraft.trim();
    if (!optionId && !text) return;
    setBusyAction(true);
    setError('');
    try {
      await client.call(
        'sessions.answer',
        {
          session: sid,
          id: questionId,
          ...(optionId ? { option_id: optionId, text } : { text }),
        },
        { idempotencyKey: makeIdempotencyKey() },
      );
      dispatchAnswerDraft({ type: 'submitted', key: qKey, text: rawDraft });
      if (selectedRef.current === sid) {
        await syncSelected(sid);
      }
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusyAction(false);
    }
  };

  const handleSelectModel = async (profile: string, effort?: string | null) => {
    const sid = selectedId;
    if (!sid || !profile) return;
    try {
      const updated = (await client.call('sessions.select_model', {
        session: sid,
        profile,
        ...(effort !== undefined ? { effort } : {}),
      })) as unknown as Snapshot;
      if (selectedRef.current === sid) {
        snapshotRef.current = updated;
        setSnapshot(updated);
      }
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const handleSelectApprovalMode = async (mode: ApprovalMode) => {
    const sid = selectedId;
    if (!sid) return;
    try {
      const updated = (await client.call('sessions.select_approval_mode', {
        session: sid,
        mode,
      })) as unknown as Snapshot;
      if (selectedRef.current === sid) {
        snapshotRef.current = updated;
        setSnapshot(updated);
      }
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const handleSelectSubagentMode = async (mode: SubagentMode) => {
    const sid = selectedId;
    if (!sid) return;
    try {
      await client.call('sessions.select_subagent_mode', {
        session: sid,
        mode,
      });
      if (selectedRef.current === sid) {
        await syncSelected(sid);
      }
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const handleOpenArtifact = async (ref: ArtifactRef) => {
    const reqSeq = ++previewSeqRef.current;
    setPreviewRef(ref);
    setPreviewData(null);
    setPreviewError('');
    setPreviewLoading(true);
    try {
      const data = (await client.call('sessions.artifact_preview', {
        session: ref.session,
        call: ref.call,
        index: ref.index,
      })) as unknown as ArtifactPreview;
      if (previewSeqRef.current === reqSeq && selectedRef.current === ref.session) {
        setPreviewData(data);
      }
    } catch (err) {
      if (previewSeqRef.current === reqSeq && selectedRef.current === ref.session) {
        setPreviewError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (previewSeqRef.current === reqSeq) {
        setPreviewLoading(false);
      }
    }
  };

  const handleStop = async () => {
    const sid = selectedId;
    if (!sid) return;
    try {
      await client.call('sessions.stop', { session: sid });
      if (selectedRef.current === sid) {
        await syncSelected(sid);
      }
    } catch (err) {
      if (selectedRef.current === sid) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const modelOptions = useMemo<RemoteModelOption[]>(() => {
    const profiles = (modelsState?.profiles ?? []) as RemoteModelOption[];
    const pool = modelsState?.session_pool;
    if (Array.isArray(pool) && pool.length > 0) {
      const poolSet = new Set(pool);
      const filtered = profiles.filter(p => poolSet.has(p.id));
      if (filtered.length > 0) return filtered;
    }
    return profiles;
  }, [modelsState]);

  const activeProfileId = snapshot?.model_selection?.profile || modelsState?.default_profile || '';
  const activeProfileMeta = useMemo(
    () => modelOptions.find(p => p.id === activeProfileId),
    [modelOptions, activeProfileId],
  );
  const effortOptions = activeProfileMeta?.reasoning?.options ?? [];

  const callsByMsgSeq = useMemo(() => {
    const map = new Map<number, Call[]>();
    for (const c of snapshot?.calls ?? []) {
      if (c.message_seq == null) continue;
      const list = map.get(c.message_seq);
      if (list) list.push(c);
      else map.set(c.message_seq, [c]);
    }
    return map;
  }, [snapshot?.calls]);

  const artifacts = useMemo(
    () => (snapshot ? artifactReferences(snapshot.session.id, snapshot.calls) : []),
    [snapshot],
  );

  const activeRunSteps = useMemo(() => {
    const stepsMap = snapshot?.run_steps;
    if (!stepsMap) return [];
    const latestRun = snapshot?.runs.at(-1);
    return latestRun ? (stepsMap[latestRun.id] ?? []) : [];
  }, [snapshot?.run_steps, snapshot?.runs]);

  const activeSubagentCount = (snapshot?.subagents?.children ?? []).filter(c => c.active).length;

  return (
    <PluginErrorBoundary pluginId="nova-remote">
      <div className="nv-shell" data-nova-remote-root="" data-theme={theme}>
        <RemoteSessionSidebar
          mobileMenuOpen={mobileMenuOpen}
          busyAction={busyAction}
          projects={projects}
          selectedProjectId={selectedProjectId}
          search={search}
          filterMode={filterMode}
          sessions={sessions}
          selectedId={selectedId}
          starredIds={starredIds}
          sessionsLoading={pendingSearch || sessionsSnap.status === 'loading'}
          hasMore={Boolean(sessionsSnap.view?.has_more && sessionsSnap.view.next_cursor)}
          refreshing={pendingSearch || sessionsSnap.refreshing || sessionsSnap.fromCache}
          onLoadMore={() => {
            if (pages.requestMore()) void sessionsStore.refresh();
          }}
          remotePluginCount={remotePlugins.length}
          onCreateSession={() => void handleCreateSession()}
          onCloseMobileMenu={() => setMobileMenuOpen(false)}
          onSelectProjectId={setSelectedProjectId}
          onSearchChange={setSearch}
          onFilterModeChange={setFilterMode}
          onSelectSession={id => {
            setSelectedId(id);
            setMobileMenuOpen(false);
          }}
          onToggleStar={toggleStar}
        />

        <main className="nv-main">
          <RemoteSessionHeader
            selectedId={snapshot?.session.id ?? ''}
            snapshot={snapshot}
            renaming={Boolean(snapshot && renaming)}
            renameDraft={renameDraft}
            busyAction={busyAction}
            activeSubagentCount={activeSubagentCount}
            modelOptions={modelOptions}
            activeProfileId={activeProfileId}
            activeProfileMeta={activeProfileMeta}
            effortOptions={effortOptions}
            onToggleMobileMenu={() => setMobileMenuOpen(v => !v)}
            onRenameDraftChange={setRenameDraft}
            onStartRename={startRename}
            onCancelRename={() => setRenaming(false)}
            onSubmitRename={() => void submitRename()}
            onSelectModel={(profile, effort) => void handleSelectModel(profile, effort)}
            onSelectApprovalMode={mode => void handleSelectApprovalMode(mode)}
            onSelectSubagentMode={mode => void handleSelectSubagentMode(mode)}
            onDeleteSession={() => void handleDeleteSession()}
          />

          <RemoteTimelineView
            timelineRef={timelineRef}
            error={error}
            snapshot={snapshot}
            loadingOlder={loadingOlder}
            callsByMsgSeq={callsByMsgSeq}
            activeRunSteps={activeRunSteps}
            artifacts={artifacts}
            livePreview={snapshot ? livePreview : ''}
            liveThinking={snapshot ? liveThinking : ''}
            busyAction={busyAction}
            answerDraft={answerDraft}
            onScroll={() => {
              const el = timelineRef.current;
              if (!el) return;
              stickBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
            }}
            onLoadOlder={() => void handleLoadOlder()}
            onOpenArtifact={art => void handleOpenArtifact(art)}
            onApprove={decision => void handleApprove(decision)}
            onAnswerDraftChange={value => {
              if (activeAnswerKey) {
                dispatchAnswerDraft({ type: 'set', key: activeAnswerKey, value });
              }
            }}
            onAnswer={(optionId, optionLabel) => void handleAnswer(optionId, optionLabel)}
          />

          {awaitingSession ? (
            <div className="nv-row" role="status">
              {error ? (
                <button type="button" className="nv-btn" onClick={() => void loadSnapshot(selectedId)}>
                  重新加载会话
                </button>
              ) : '正在加载会话…'}
            </div>
          ) : (
            <RemoteComposerBar
              prompt={prompt}
              stagedUploads={stagedUploads}
              busy={Boolean(snapshot?.busy)}
              uploading={uploading}
              sending={sending}
              onPromptChange={value => composerDrafts.setText(value)}
              onRemoveUpload={key => composerDrafts.removeImage(key)}
              onFileUpload={files => void handleFileUpload(files)}
              onStop={() => void handleStop()}
              onSend={() => void handleSend()}
            />
          )}
        </main>

        <RemoteArtifactModal
          previewRef={snapshot ? previewRef : null}
          previewData={previewData}
          previewLoading={previewLoading}
          previewError={previewError}
          onClose={() => setPreviewRef(null)}
        />
      </div>
    </PluginErrorBoundary>
  );
}
