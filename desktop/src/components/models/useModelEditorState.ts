/**
 * Three-layer ModelManager state coordinator:
 * 1. Authoritative server state: DomainStore `ModelsState` (`modelsSnap.view`)
 * 2. Editing baseline + per-area drafts (`editorTransitions.ts`): pins `dirtyBaseline`
 *    for external updates while reconciling local mutations with field-level 3-way merge,
 *    per-draft `baseRevision` conflict locks, and edit-version guards for in-flight saves.
 * 3. Scoped mutation orchestration (probe streaming lives in `useChannelProbe`)
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import type { CredentialStatus, ModelConfiguration } from '../../api';
import { getBridgeClient, useDomainStore } from '../../bridge';
import {
  getCredentialsStore,
  getModelSyncStore,
  getModelsStore,
} from '../../bridge/stores';
import type { ModelsState } from '../../generated/bridgeContract';
import {
  cancelNewChannelDraft,
  createInitialModelEditorDrafts,
  describeDraftConflicts,
  editAdvancedJsonDraft,
  editChannelDraft,
  editRoutingDraft,
  isAnyDraftDirty,
  reconcileDraftsAfterMutation,
  selectChannelDraft,
  setModelDraft,
  startNewChannelDraft,
  syncCleanDraftsFromConfig,
  type ModelEditorDrafts,
  type MutationApplyOrigin,
} from './editorTransitions';
import {
  buildChannelPayload,
  buildImportedModelDraft,
  buildModelPayload,
  classifyChannelCatalog,
  findChannelReferences,
  findModelReferences,
  moveItemInList,
  reorderSubsetInGlobalOrder,
  suggestProfileId,
} from './modelManagerLogic';
import {
  createModelDraft,
  modelsStateToLegacyConfig,
  parseAdvancedModelsJson,
  resolveEditorBaseline,
  validateModelDraft,
  validateRoutingDraft,
  withCatalogOverrides,
  type ChannelDraftState,
  type DeleteModalState,
  type ModelDraftState,
  type ModelManagerTab,
  type RoutingDraftState,
  type VaultRefOption,
} from './types';
import { useChannelProbe } from './useChannelProbe';

export function useModelEditorState() {
  const client = getBridgeClient();
  const modelsStore = getModelsStore();
  const credStore = getCredentialsStore();
  const syncStore = getModelSyncStore();
  const modelsSnap = useDomainStore(modelsStore);
  const credSnap = useDomainStore(credStore);
  const syncSnap = useDomainStore(syncStore);
  const probe = useChannelProbe();

  const serverView = modelsSnap.view;
  const vault = credSnap.view;
  const syncCfg = syncSnap.view;

  // Editing baseline pinned only while user holds unsaved drafts
  const [dirtyBaseline, setDirtyBaseline] = useState<ModelsState | null>(null);

  // Per-area drafts with independent baseRevision, edit versions & conflict markers
  const [drafts, setDraftsState] = useState<ModelEditorDrafts>(() => {
    const base = createInitialModelEditorDrafts();
    return serverView ? syncCleanDraftsFromConfig(base, modelsStateToLegacyConfig(serverView)) : base;
  });
  const draftsRef = useRef<ModelEditorDrafts>(drafts);
  draftsRef.current = drafts;

  function commitDrafts(updater: (prev: ModelEditorDrafts) => ModelEditorDrafts): ModelEditorDrafts {
    const next = updater(draftsRef.current);
    draftsRef.current = next;
    setDraftsState(next);
    return next;
  }

  // Tab & view-only panel toggles
  const [tab, setTab] = useState<ModelManagerTab>('channels');
  const [channelFormOpen, setChannelFormOpen] = useState(false);
  const [treeQuery, setTreeQuery] = useState('');
  const [replacingProfileId, setReplacingProfileId] = useState<string | null>(null);
  const [addPanelOpen, setAddPanelOpen] = useState(false);

  // Delete modal & general feedback
  const [deleteModal, setDeleteModal] = useState<DeleteModalState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [defaultSavedTick, setDefaultSavedTick] = useState(false);

  const anyDirty = isAnyDraftDirty(drafts);
  const draftConflictMessage = useMemo(() => describeDraftConflicts(drafts), [drafts]);
  const { activeView, baseRevision, externalUpdatePending } = useMemo(
    () => resolveEditorBaseline(serverView, dirtyBaseline, anyDirty),
    [serverView, dirtyBaseline, anyDirty],
  );

  // Authoritative view projected once into ModelConfiguration shape (zero duplicated useState copy)
  const config = useMemo<ModelConfiguration | null>(
    () => (activeView ? withCatalogOverrides(modelsStateToLegacyConfig(activeView), probe.catalogOverrides) : null),
    [activeView, probe.catalogOverrides],
  );
  const configRef = useRef<ModelConfiguration | null>(config);
  configRef.current = config;

  const profiles = config?.models?.models ?? {};
  const profileIds = useMemo(() => Object.keys(profiles), [profiles]);
  const channelIds = useMemo(() => Object.keys(config?.channels ?? {}), [config?.channels]);

  const selectedChannel = useMemo(
    () =>
      drafts.selectedChannel && channelIds.includes(drafts.selectedChannel)
        ? drafts.selectedChannel
        : (channelIds[0] ?? ''),
    [drafts.selectedChannel, channelIds],
  );

  const creatingChannel = drafts.channel.creating;
  const channelDraft = drafts.channel.draft;
  const channelDirty = drafts.channel.dirty;
  const editingModel = drafts.model.draft;
  const routingDraft = drafts.routing.draft;
  const routingDirty = drafts.routing.dirty;
  const advancedJson = drafts.advanced.text;
  const advancedDirty = drafts.advanced.dirty;

  const vaultRefs = useMemo<VaultRefOption[]>(
    () =>
      vault && !vault.locked && Array.isArray(vault.cards)
        ? vault.cards.flatMap((card) =>
            (card.fields ?? []).map((f) => ({
              ref: f.reference ?? `credential://${card.name}/${f.name}`,
              label: `${card.title} · ${f.label || f.name} (${f.reference ?? `credential://${card.name}/${f.name}`})`,
            })),
          )
        : [],
    [vault],
  );

  const effectivePool = useMemo(() => {
    const raw = config?.settings?.session_models;
    return Array.isArray(raw) ? raw : profileIds;
  }, [config?.settings?.session_models, profileIds]);

  const defaultMainId = String(config?.settings?.selection?.main ?? '');

  const defaultModelOptions = useMemo(
    () =>
      profileIds.map((id) => ({
        value: id,
        label: id,
        description: profiles[id]?.model_id && profiles[id].model_id !== id ? String(profiles[id].model_id) : undefined,
        group: String(profiles[id]?.channel ?? ''),
        keywords: `${id} ${profiles[id]?.model_id ?? ''} ${profiles[id]?.channel ?? ''}`,
      })),
    [profileIds, profiles],
  );

  const channelStats = useMemo(() => {
    const map: Record<string, { count: number; absentCount: number }> = {};
    for (const cid of channelIds) {
      const cls = classifyChannelCatalog(cid, profiles, probe.liveByChannel[cid] ?? null, config?.catalog?.[cid] ?? null);
      const count = profileIds.filter((id) => profiles[id]?.channel === cid).length;
      map[cid] = { count, absentCount: cls.absentProfileIds.size };
    }
    return map;
  }, [channelIds, profiles, profileIds, probe.liveByChannel, config?.catalog]);

  const currentChannelCatalog = useMemo(
    () =>
      selectedChannel
        ? classifyChannelCatalog(
            selectedChannel,
            profiles,
            probe.liveByChannel[selectedChannel] ?? null,
            config?.catalog?.[selectedChannel] ?? null,
          )
        : { liveModels: [], absentProfileIds: new Set<string>() },
    [selectedChannel, profiles, probe.liveByChannel, config?.catalog],
  );

  const currentChannelModels = useMemo(() => {
    const q = treeQuery.trim().toLowerCase();
    return profileIds.filter((id) => {
      const m = profiles[id];
      if (!m || m.channel !== selectedChannel) return false;
      if (!q) return true;
      return `${id} ${m.model_id ?? ''} ${m.protocol ?? ''}`.toLowerCase().includes(q);
    });
  }, [profileIds, profiles, selectedChannel, treeQuery]);

  const currentChannelMeta = selectedChannel ? config?.channels?.[selectedChannel] : undefined;
  const fallbackMainSet = useMemo(
    () => new Set<string>(Array.isArray(config?.settings?.fallback?.main) ? config.settings.fallback.main : []),
    [config?.settings?.fallback?.main],
  );
  const compactionModelId = String(config?.settings?.selection?.compaction ?? '');

  function pinBaselineForEdit() {
    if (!dirtyBaseline && activeView) {
      setDirtyBaseline(activeView);
    }
  }

  useEffect(() => {
    if (!config) return;
    if (!anyDirty) {
      if (dirtyBaseline !== null) setDirtyBaseline(null);
      commitDrafts((prev) => syncCleanDraftsFromConfig(prev, config));
    }
  }, [config?.revision, anyDirty]);

  useEffect(() => {
    if (modelsSnap.error) setError(modelsSnap.error.message);
  }, [modelsSnap.error]);

  useEffect(() => {
    const prevent = (e: BeforeUnloadEvent) => {
      if (anyDirty) e.preventDefault();
    };
    window.addEventListener('beforeunload', prevent);
    return () => window.removeEventListener('beforeunload', prevent);
  }, [anyDirty]);

  function notifyChanged(
    saved: ModelsState | ModelConfiguration,
    message: string,
    opts?: { keptInFlightEdits?: boolean; mentionBusyBoundary?: boolean },
  ) {
    const synced = saved.synced_sessions ?? 0;
    const syncNote = synced > 0
      ? `（已同步更新 ${synced} 个空闲会话的模型绑定；运行中的会话将继续使用原配置，结束后重选该模型即可生效）`
      : opts?.mentionBusyBoundary
        ? '（运行中的会话将继续使用原配置，结束后重选该模型即可生效）'
        : '';
    const baseMsg = `${message}${syncNote}`;
    setNotice(
      opts?.keptInFlightEdits
        ? `${baseMsg}（编辑区仍保留了保存期间的新修改，请再次点击保存）`
        : baseMsg,
    );
  }

  function applyModelsState(state: ModelsState, origin: MutationApplyOrigin) {
    const prevConfig = configRef.current;
    const projected = modelsStateToLegacyConfig(state);
    modelsStore.acceptView(state);
    probe.clearCatalogOverrides();
    const reconciled = reconcileDraftsAfterMutation(draftsRef.current, prevConfig, projected, origin);
    draftsRef.current = reconciled.drafts;
    setDraftsState(reconciled.drafts);
    setDirtyBaseline(reconciled.anyDirty ? state : null);
    configRef.current = projected;
    return { projected, ...reconciled };
  }

  async function runMutation<T>(
    syncBusy: string | null,
    task: () => Promise<T>,
    opts?: { clearNotice?: boolean },
  ): Promise<{ ok: true; value: T } | { ok: false }> {
    if (busy || syncBusy) return { ok: false };
    setBusy(true);
    setError('');
    if (opts?.clearNotice) setNotice('');
    try {
      return { ok: true, value: await task() };
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return { ok: false };
    } finally {
      setBusy(false);
    }
  }

  function applyExternalFetchedState(state: ModelsState) {
    setReplacingProfileId(null);
    setAddPanelOpen(false);
    applyModelsState(state, { kind: 'reset_all' });
  }

  async function load(force = false, syncBusy: string | null = null) {
    if (busy || syncBusy) return;
    if (!force && anyDirty && !window.confirm('重新载入将放弃尚未保存的修改，继续？')) return;
    probe.abortActiveProbe();
    await runMutation(syncBusy, async () => {
      const [state] = await Promise.all([
        modelsStore.refresh({ background: false }),
        credStore.refresh({ background: true }).catch(() => null),
      ]);
      setReplacingProfileId(null);
      setAddPanelOpen(false);
      if (state) {
        applyModelsState(state, { kind: 'reset_all' });
      }
    });
  }

  function selectChannel(cid: string) {
    if (busy) return;
    if (cid === selectedChannel && !creatingChannel) return;
    if ((channelDirty || editingModel) && !window.confirm('放弃当前未保存的修改？')) return;
    probe.resetProbeState();
    setChannelFormOpen(false);
    setReplacingProfileId(null);
    setAddPanelOpen(false);
    setError('');
    setNotice('');
    commitDrafts((prev) => selectChannelDraft(prev, cid, configRef.current));
  }

  function startNewChannel() {
    if (busy) return;
    if ((channelDirty || editingModel) && !window.confirm('放弃当前未保存的修改？')) return;
    probe.resetProbeState();
    pinBaselineForEdit();
    setTab('channels');
    setChannelFormOpen(true);
    setReplacingProfileId(null);
    setAddPanelOpen(false);
    setError('');
    setNotice('');
    commitDrafts((prev) => startNewChannelDraft(prev, configRef.current));
  }

  function cancelNewChannel() {
    if (busy) return;
    commitDrafts((prev) => cancelNewChannelDraft(prev, configRef.current));
  }

  function updateChannelDraft(updater: (prev: ChannelDraftState) => ChannelDraftState) {
    pinBaselineForEdit();
    commitDrafts((prev) => editChannelDraft(prev, updater, configRef.current));
  }

  function updateEditingModel(
    nextOrUpdater: ModelDraftState | null | ((old: ModelDraftState | null) => ModelDraftState | null),
  ) {
    if (nextOrUpdater !== null) {
      pinBaselineForEdit();
    }
    commitDrafts((prev) => setModelDraft(prev, nextOrUpdater, configRef.current));
  }

  function openModelEditor(id: string) {
    if (busy) return;
    const m = profiles[id];
    if (!m) return;
    setReplacingProfileId(null);
    if (editingModel?.originalId === id) {
      updateEditingModel(null);
      return;
    }
    pinBaselineForEdit();
    updateEditingModel(createModelDraft(id, m, config?.models?.defaults));
    setError('');
  }

  function updateRoutingDraft(next: RoutingDraftState) {
    pinBaselineForEdit();
    commitDrafts((prev) => editRoutingDraft(prev, next, configRef.current));
  }

  function updateAdvancedJson(value: string) {
    pinBaselineForEdit();
    commitDrafts((prev) => editAdvancedJsonDraft(prev, value, configRef.current));
  }

  async function setGlobalDefault(profileId: string, syncBusy: string | null = null) {
    if (!config || !profileId || profileId === defaultMainId) return;
    await runMutation(syncBusy, async () => {
      const nextSelection = { ...(config.settings?.selection ?? {}), main: profileId };
      delete nextSelection.approval;
      const saved = await client.call('models.update_routing', {
        revision: baseRevision,
        selection: nextSelection,
      });
      applyModelsState(saved, { kind: 'immediate_mutation' });
      setDefaultSavedTick(true);
      setTimeout(() => setDefaultSavedTick(false), 1800);
    });
  }

  async function reorderChannelModels(fromIndex: number, toIndex: number, syncBusy: string | null = null) {
    if (!config || treeQuery.trim()) return;
    const nextOrder = reorderSubsetInGlobalOrder(profileIds, currentChannelModels, fromIndex, toIndex);
    if (!nextOrder) return;
    await runMutation(syncBusy, async () => {
      const saved = await client.call('models.reorder_profiles', { revision: baseRevision, order: nextOrder });
      applyModelsState(saved, { kind: 'immediate_mutation', preferChannel: selectedChannel });
    });
  }

  async function reorderChannels(fromIndex: number, toIndex: number, syncBusy: string | null = null) {
    if (!config || treeQuery.trim()) return;
    const nextOrder = moveItemInList(channelIds, fromIndex, toIndex);
    if (!nextOrder) return;
    await runMutation(syncBusy, async () => {
      const saved = await client.call('models.reorder_channels', { revision: baseRevision, order: nextOrder });
      applyModelsState(saved, { kind: 'immediate_mutation', preferChannel: selectedChannel });
    });
  }

  async function toggleModelInPool(profileId: string, enabled: boolean, syncBusy: string | null = null) {
    if (!config) return;
    await runMutation(syncBusy, async () => {
      const base = Array.isArray(config.settings?.session_models)
        ? [...config.settings.session_models]
        : [...profileIds];
      const nextPool = enabled
        ? (base.includes(profileId) ? base : [...base, profileId])
        : base.filter((id) => id !== profileId);
      const saved = await client.call('models.update_routing', { revision: baseRevision, session_models: nextPool });
      applyModelsState(saved, { kind: 'immediate_mutation' });
    });
  }

  async function saveChannel(syncBusy: string | null = null) {
    if (!config) return;
    const slot = draftsRef.current.channel;
    const cid = String(slot.draft.name ?? '').trim();
    if (!cid) {
      setError('请填写渠道标识（例如 axonhub、openai）');
      return;
    }
    const saveVersion = slot.version;
    const saveRevision = slot.baseRevision || baseRevision;
    await runMutation(
      syncBusy,
      async () => {
        const values = buildChannelPayload(slot.draft);
        const saved = await client.call('models.save_channel', {
          revision: saveRevision,
          id: cid,
          base_url: String(values.base_url ?? ''),
          ...(values.api_key !== undefined ? { api_key: String(values.api_key) } : {}),
          ...(values.driver ? { driver: String(values.driver) } : {}),
          ...(values.connect_timeout !== undefined ? { connect_timeout: Number(values.connect_timeout) } : {}),
        });
        const applied = applyModelsState(saved, {
          kind: 'save_channel',
          preferChannel: cid,
          saveVersion,
        });
        if (!applied.keptInFlightEdits) {
          setChannelFormOpen(false);
        }
        notifyChanged(saved, `已保存渠道「${cid}」连接设置。`, {
          keptInFlightEdits: applied.keptInFlightEdits,
          mentionBusyBoundary: true,
        });
      },
      { clearNotice: true },
    );
  }

  async function migrateChannelToVault(cid: string, syncBusy: string | null = null) {
    await runMutation(
      syncBusy,
      async () => {
        const res = await client.call('credentials.migrate_channel', { channel: cid });
        credStore.acceptView(res.vault as unknown as CredentialStatus);
        applyModelsState(res.models_state, { kind: 'migrate_channel', preferChannel: cid });
        setNotice(`已迁移至加密保险库：${res.reference}（原明文已从 channels.toml 移除）`);
      },
      { clearNotice: true },
    );
  }

  function fetchChannelModels(cid: string, useDraftOverride = false) {
    return probe.fetchChannelModels(cid, useDraftOverride, channelDraft);
  }

  function openAddModelPanel() {
    setAddPanelOpen(true);
    updateEditingModel(null);
    setReplacingProfileId(null);
    if (selectedChannel) {
      void fetchChannelModels(selectedChannel, channelDirty);
    }
  }

  async function confirmAddModels(targetIds: string[], syncBusy: string | null = null): Promise<boolean> {
    if (!config || !selectedChannel || targetIds.length === 0) return false;
    const liveMap = new Map(currentChannelCatalog.liveModels.map((m) => [m.model_id, m]));
    const res = await runMutation(
      syncBusy,
      async () => {
        const taken = new Set(profileIds);
        const batch: Record<string, Record<string, any>> = {};
        for (const upstreamId of targetIds) {
          const pid = suggestProfileId(upstreamId, selectedChannel, taken);
          taken.add(pid);
          batch[pid] = buildImportedModelDraft(
            liveMap.get(upstreamId) ?? { model_id: upstreamId },
            selectedChannel,
            profiles,
            config.models?.defaults,
          );
        }
        const saved = await client.call('models.batch_add_profiles', {
          revision: baseRevision,
          models: batch,
          add_to_pool: true,
        });
        applyModelsState(saved, { kind: 'immediate_mutation', preferChannel: selectedChannel });
        setAddPanelOpen(false);
        notifyChanged(saved, `已添加 ${Object.keys(batch).length} 个模型并加入会话常用池。`);
      },
      { clearNotice: true },
    );
    return res.ok;
  }

  async function saveModelDraft(syncBusy: string | null = null) {
    const slot = draftsRef.current.model;
    if (!config || !slot.draft) return;
    const draftSnapshot = slot.draft;
    const validated = validateModelDraft(draftSnapshot);
    if (!validated.ok) {
      setError(validated.error);
      return;
    }
    const { profileId: nextProfileId, renamed, payload: cleaned } = validated.value;
    const saveVersion = slot.version;
    const saveRevision = slot.baseRevision || baseRevision;
    await runMutation(
      syncBusy,
      async () => {
        const saved = renamed
          ? await client.call('models.rename_profile', {
              revision: saveRevision,
              id: draftSnapshot.originalId,
              new_name: nextProfileId,
              model: cleaned,
            })
          : await client.call('models.save_profile', {
              revision: saveRevision,
              id: nextProfileId,
              model: cleaned,
              add_to_pool: !draftSnapshot.originalId,
            });
        const applied = applyModelsState(saved, {
          kind: 'save_model',
          preferChannel: draftSnapshot.channel,
          saveVersion,
          ...(renamed ? { renamedFrom: draftSnapshot.originalId, renamedTo: nextProfileId } : {}),
        });
        notifyChanged(
          saved,
          renamed
            ? `已将模型「${draftSnapshot.originalId}」更新为「${nextProfileId}」，所有路由引用已同步。`
            : `已保存模型「${nextProfileId}」。`,
          { keptInFlightEdits: applied.keptInFlightEdits, mentionBusyBoundary: Boolean(draftSnapshot.originalId) },
        );
      },
      { clearNotice: true },
    );
  }

  async function confirmQuickReplace(
    oldProfileId: string,
    targetModelId: string,
    alsoRename: boolean,
    syncBusy: string | null = null,
  ) {
    if (!config || !targetModelId) return;
    const existing = profiles[oldProfileId];
    if (!existing) return;
    const takenWithoutSelf = new Set(profileIds.filter((id) => id !== oldProfileId));
    const suggestedNewName = alsoRename
      ? suggestProfileId(targetModelId, String(existing.channel), takenWithoutSelf)
      : oldProfileId;
    const updatedModel = buildModelPayload({ ...existing, model_id: targetModelId });
    await runMutation(
      syncBusy,
      async () => {
        const saved =
          suggestedNewName !== oldProfileId
            ? await client.call('models.rename_profile', {
                revision: baseRevision,
                id: oldProfileId,
                new_name: suggestedNewName,
                model: updatedModel,
              })
            : await client.call('models.save_profile', {
                revision: baseRevision,
                id: oldProfileId,
                model: updatedModel,
                add_to_pool: false,
              });
        setReplacingProfileId(null);
        applyModelsState(saved, { kind: 'immediate_mutation', preferChannel: String(existing.channel) });
        notifyChanged(
          saved,
          suggestedNewName !== oldProfileId
            ? `已将过时模型「${oldProfileId}」替换为「${suggestedNewName}」（上游 ${targetModelId}）。`
            : `已将「${oldProfileId}」的上游模型更新为 ${targetModelId}。`,
          { mentionBusyBoundary: true },
        );
      },
      { clearNotice: true },
    );
  }

  function openDeleteModelModal(profileId: string) {
    const others = profileIds.filter((id) => id !== profileId);
    const hasMainRef = findModelReferences(config, profileId).hard.some((r) => r.key === 'selection.main');
    setDeleteModal({
      kind: 'model',
      id: profileId,
      replaceWith: hasMainRef ? (others[0] ?? '') : '',
      clearOptional: !hasMainRef,
    });
  }

  function openDeleteChannelModal(cid: string) {
    const otherModels = profileIds.filter((id) => profiles[id]?.channel !== cid);
    const hasMainRef = findChannelReferences(config, cid).hard.some((r) => r.key === 'selection.main');
    setDeleteModal({
      kind: 'channel',
      id: cid,
      replaceWith: hasMainRef ? (otherModels[0] ?? '') : '',
      clearOptional: !hasMainRef,
    });
  }

  async function confirmDelete(syncBusy: string | null = null) {
    if (!config || !deleteModal) return;
    const modal = deleteModal;
    await runMutation(
      syncBusy,
      async () => {
        if (modal.kind === 'model') {
          const saved = await client.call('models.delete_profile', {
            revision: baseRevision,
            id: modal.id,
            cascade: true,
            ...(modal.replaceWith ? { replace_with: modal.replaceWith } : {}),
            clear_optional: modal.clearOptional,
          });
          setDeleteModal(null);
          applyModelsState(saved, { kind: 'delete_model', deletedId: modal.id, preferChannel: selectedChannel });
          notifyChanged(saved, `已删除模型「${modal.id}」并自动清理相关引用。`);
        } else {
          const saved = await client.call('models.delete_channel', {
            revision: baseRevision,
            id: modal.id,
            cascade: true,
            remove_models: true,
            ...(modal.replaceWith ? { replace_with: modal.replaceWith } : {}),
            clear_optional: modal.clearOptional,
          });
          setDeleteModal(null);
          setChannelFormOpen(false);
          applyModelsState(saved, { kind: 'delete_channel' });
          notifyChanged(saved, `已删除渠道「${modal.id}」及其关联模型。`);
        }
      },
      { clearNotice: true },
    );
  }

  async function saveRouting(syncBusy: string | null = null) {
    const slot = draftsRef.current.routing;
    if (!config || !slot.draft) return;
    const validated = validateRoutingDraft(slot.draft);
    if (!validated.ok) {
      setError(validated.error);
      return;
    }
    const saveVersion = slot.version;
    const saveRevision = slot.baseRevision || baseRevision;
    await runMutation(
      syncBusy,
      async () => {
        const saved = await client.call('models.update_routing', {
          revision: saveRevision,
          ...validated.value,
        });
        const applied = applyModelsState(saved, {
          kind: 'save_routing',
          preferChannel: selectedChannel,
          saveVersion,
        });
        notifyChanged(saved, '已保存用途路由与备用策略。', { keptInFlightEdits: applied.keptInFlightEdits });
      },
      { clearNotice: true },
    );
  }

  async function saveAdvanced(syncBusy: string | null = null) {
    if (!config) return;
    const slot = draftsRef.current.advanced;
    const parsed = parseAdvancedModelsJson(slot.text);
    if (!parsed.ok) {
      setError(parsed.error);
      return;
    }
    const saveVersion = slot.version;
    const saveRevision = slot.baseRevision || baseRevision;
    await runMutation(
      syncBusy,
      async () => {
        const saved = await client.call('models.replace_advanced_document', {
          revision: saveRevision,
          ...parsed.value,
        });
        const applied = applyModelsState(saved, {
          kind: 'save_advanced',
          preferChannel: selectedChannel,
          saveVersion,
        });
        notifyChanged(saved, '已保存高级模型配置。', {
          keptInFlightEdits: applied.keptInFlightEdits,
          mentionBusyBoundary: true,
        });
      },
      { clearNotice: true },
    );
  }

  return {
    config,
    syncCfg,
    profiles,
    profileIds,
    channelIds,
    vaultRefs,
    effectivePool,
    defaultMainId,
    defaultModelOptions,
    channelStats,
    currentChannelCatalog,
    currentChannelModels,
    currentChannelMeta,
    fallbackMainSet,
    compactionModelId,

    tab,
    setTab,
    selectedChannel,
    creatingChannel,
    channelFormOpen,
    setChannelFormOpen,
    channelDraft,
    channelDirty,
    treeQuery,
    setTreeQuery,
    editingModel,
    setEditingModel: updateEditingModel,
    replacingProfileId,
    setReplacingProfileId,
    addPanelOpen,
    setAddPanelOpen,
    fetchState: probe.fetchState,
    setFetchState: probe.setFetchState,
    routingDraft,
    routingDirty,
    advancedJson,
    advancedDirty,
    deleteModal,
    setDeleteModal,

    busy,
    error,
    setError,
    notice,
    setNotice,
    defaultSavedTick,
    anyDirty,
    externalUpdatePending,
    draftConflictMessage,

    abortActiveProbe: probe.abortActiveProbe,
    applyExternalFetchedState,
    load,
    selectChannel,
    startNewChannel,
    cancelNewChannel,
    updateChannelDraft,
    openModelEditor,
    updateRoutingDraft,
    updateAdvancedJson,
    setGlobalDefault,
    reorderChannelModels,
    reorderChannels,
    toggleModelInPool,
    saveChannel,
    migrateChannelToVault,
    fetchChannelModels,
    openAddModelPanel,
    confirmAddModels,
    saveModelDraft,
    confirmQuickReplace,
    openDeleteModelModal,
    openDeleteChannelModal,
    confirmDelete,
    saveRouting,
    saveAdvanced,
  };
}
