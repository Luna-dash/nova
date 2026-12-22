/**
 * Pure state-transition rules for ModelManager's multi-area drafts.
 *
 * Guarantees three core invariants:
 * 1. Unsaved user input never disappears silently (in-flight saves check per-draft edit versions).
 * 2. A newer server revision never silently advances a stale or conflicting draft's `baseRevision`.
 * 3. Orthogonal updates (e.g. changing default model while editing fallback cooldown) merge cleanly
 *    at field granularity, whereas overlapping edits surface an explicit conflict instead of clobbering.
 */
import type { ModelConfiguration } from '../../api';
import {
  buildRoutingDraft,
  createChannelDraft,
  createEmptyChannelDraft,
  prettyJson,
  type ChannelDraftState,
  type ModelDraftState,
  type RoutingDraftState,
} from './types';

export interface ChannelDraftSlot {
  readonly draft: ChannelDraftState;
  readonly dirty: boolean;
  readonly creating: boolean;
  readonly baseRevision: string;
  readonly version: number;
  readonly conflict: boolean;
}

export interface ModelDraftSlot {
  readonly draft: ModelDraftState | null;
  readonly baseRevision: string;
  readonly version: number;
  readonly conflict: boolean;
}

export interface RoutingDraftSlot {
  readonly draft: RoutingDraftState | null;
  readonly baseline: RoutingDraftState | null;
  readonly dirty: boolean;
  readonly baseRevision: string;
  readonly version: number;
  readonly conflict: boolean;
}

export interface AdvancedDraftSlot {
  readonly text: string;
  readonly dirty: boolean;
  readonly baseRevision: string;
  readonly version: number;
  readonly conflict: boolean;
}

export interface ModelEditorDrafts {
  readonly selectedChannel: string;
  readonly channel: ChannelDraftSlot;
  readonly model: ModelDraftSlot;
  readonly routing: RoutingDraftSlot;
  readonly advanced: AdvancedDraftSlot;
}

export type MutationApplyOrigin =
  | { readonly kind: 'reset_all'; readonly preferChannel?: string }
  | { readonly kind: 'save_channel'; readonly preferChannel: string; readonly saveVersion: number }
  | {
      readonly kind: 'save_model';
      readonly preferChannel: string;
      readonly saveVersion: number;
      readonly renamedFrom?: string;
      readonly renamedTo?: string;
    }
  | { readonly kind: 'save_routing'; readonly preferChannel?: string; readonly saveVersion: number }
  | { readonly kind: 'save_advanced'; readonly preferChannel?: string; readonly saveVersion: number }
  | { readonly kind: 'migrate_channel'; readonly preferChannel: string }
  | { readonly kind: 'delete_channel' }
  | { readonly kind: 'delete_model'; readonly deletedId: string; readonly preferChannel?: string }
  | { readonly kind: 'immediate_mutation'; readonly preferChannel?: string };

export interface RoutingMergeResult {
  readonly draft: RoutingDraftState;
  readonly conflict: boolean;
  readonly conflictFields: string[];
}

export interface ReconcileResult {
  readonly drafts: ModelEditorDrafts;
  readonly keptInFlightEdits: boolean;
  readonly anyDirty: boolean;
  readonly hasConflict: boolean;
}

function stableStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => stableStringify(item)).join(',')}]`;
  }
  const obj = value as Record<string, unknown>;
  const keys = Object.keys(obj).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stableStringify(obj[k])}`).join(',')}}`;
}

function arraysEqual(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function normalizedSelectionValue(sel: Record<string, string>, key: string): string {
  return String(sel[key] ?? '');
}

export function routingDraftsEqual(a: RoutingDraftState, b: RoutingDraftState): boolean {
  const selKeys = new Set([...Object.keys(a.selection), ...Object.keys(b.selection)]);
  for (const key of selKeys) {
    if (normalizedSelectionValue(a.selection, key) !== normalizedSelectionValue(b.selection, key)) {
      return false;
    }
  }
  return (
    arraysEqual(a.fallbackMain, b.fallbackMain) &&
    arraysEqual(a.fallbackCompaction, b.fallbackCompaction) &&
    a.fallbackCooldown === b.fallbackCooldown &&
    a.compactionMaxTokens === b.compactionMaxTokens &&
    a.compactionOutputReserve === b.compactionOutputReserve &&
    a.context_trigger === b.context_trigger &&
    arraysEqual(a.session_models, b.session_models)
  );
}

/**
 * Three-way field-level merge for RoutingDraftState:
 * - Unchanged by user -> accept incoming server value
 * - Unchanged by server -> keep user's draft value
 * - Both changed identically -> accept value
 * - Both changed differently -> report conflict without clobbering user draft
 */
export function mergeRoutingDraft(
  base: RoutingDraftState,
  draft: RoutingDraftState,
  incoming: RoutingDraftState,
  prevProfileIds?: readonly string[],
  nextProfileIds?: readonly string[],
): RoutingMergeResult {
  const conflictFields: string[] = [];

  const mergedSelection: Record<string, string> = {};
  const selKeys = new Set([
    ...Object.keys(base.selection),
    ...Object.keys(draft.selection),
    ...Object.keys(incoming.selection),
  ]);
  for (const key of selKeys) {
    const bVal = normalizedSelectionValue(base.selection, key);
    const dVal = normalizedSelectionValue(draft.selection, key);
    const iVal = normalizedSelectionValue(incoming.selection, key);
    let chosen: string;
    if (dVal === bVal) {
      chosen = iVal;
    } else if (iVal === bVal || dVal === iVal) {
      chosen = dVal;
    } else {
      conflictFields.push(`selection.${key}`);
      chosen = dVal;
    }
    if (chosen) mergedSelection[key] = chosen;
  }

  function mergeString(field: string, bVal: string, dVal: string, iVal: string): string {
    if (dVal === bVal) return iVal;
    if (iVal === bVal || dVal === iVal) return dVal;
    conflictFields.push(field);
    return dVal;
  }

  function mergeArray(field: string, bVal: string[], dVal: string[], iVal: string[]): string[] {
    if (arraysEqual(dVal, bVal)) return [...iVal];
    if (arraysEqual(iVal, bVal) || arraysEqual(dVal, iVal)) return [...dVal];
    conflictFields.push(field);
    return [...dVal];
  }

  const merged: RoutingDraftState = {
    selection: mergedSelection,
    fallbackMain: mergeArray('fallback.main', base.fallbackMain, draft.fallbackMain, incoming.fallbackMain),
    fallbackCompaction: mergeArray(
      'fallback.compaction',
      base.fallbackCompaction,
      draft.fallbackCompaction,
      incoming.fallbackCompaction,
    ),
    fallbackCooldown: mergeString('fallback.cooldown', base.fallbackCooldown, draft.fallbackCooldown, incoming.fallbackCooldown),
    compactionMaxTokens: mergeString(
      'compaction.max_tokens',
      base.compactionMaxTokens,
      draft.compactionMaxTokens,
      incoming.compactionMaxTokens,
    ),
    compactionOutputReserve: mergeString(
      'compaction.output_reserve',
      base.compactionOutputReserve,
      draft.compactionOutputReserve,
      incoming.compactionOutputReserve,
    ),
    context_trigger: mergeString('context_trigger', base.context_trigger, draft.context_trigger, incoming.context_trigger),
    session_models: mergeArray('session_models', base.session_models, draft.session_models, incoming.session_models),
  };

  // Detect dangling profile references introduced by another mutation deleting or renaming a model
  if (prevProfileIds && nextProfileIds) {
    const nextSet = new Set(nextProfileIds);
    const removedSet = new Set(prevProfileIds.filter((id) => !nextSet.has(id)));
    if (removedSet.size > 0) {
      for (const [key, val] of Object.entries(merged.selection)) {
        if (val && removedSet.has(val)) conflictFields.push(`selection.${key}`);
      }
      if (merged.fallbackMain.some((id) => removedSet.has(id))) conflictFields.push('fallback.main');
      if (merged.fallbackCompaction.some((id) => removedSet.has(id))) conflictFields.push('fallback.compaction');
      if (merged.session_models.some((id) => removedSet.has(id))) conflictFields.push('session_models');
    }
  }

  if (conflictFields.length > 0) {
    return { draft, conflict: true, conflictFields };
  }
  return { draft: merged, conflict: false, conflictFields: [] };
}

export function createInitialModelEditorDrafts(): ModelEditorDrafts {
  return {
    selectedChannel: '',
    channel: {
      draft: createEmptyChannelDraft(),
      dirty: false,
      creating: false,
      baseRevision: '',
      version: 0,
      conflict: false,
    },
    model: {
      draft: null,
      baseRevision: '',
      version: 0,
      conflict: false,
    },
    routing: {
      draft: null,
      baseline: null,
      dirty: false,
      baseRevision: '',
      version: 0,
      conflict: false,
    },
    advanced: {
      text: '{}',
      dirty: false,
      baseRevision: '',
      version: 0,
      conflict: false,
    },
  };
}

export function isAnyDraftDirty(drafts: ModelEditorDrafts): boolean {
  return drafts.channel.dirty || drafts.routing.dirty || drafts.advanced.dirty || drafts.model.draft !== null;
}

export function describeDraftConflicts(drafts: ModelEditorDrafts): string {
  const names: string[] = [];
  if (drafts.channel.conflict) names.push('渠道连接设置');
  if (drafts.model.conflict) names.push('模型参数编辑');
  if (drafts.routing.conflict) names.push('用途路由与备用链');
  if (drafts.advanced.conflict) names.push('高级 JSON 配置');
  if (names.length === 0) return '';
  return `${names.join('、')}的未保存草稿与最新配置存在冲突，已保留你的草稿和原版本号以防静默覆盖；请重新载入后再编辑。`;
}

function resolveTargetChannel(
  channels: ModelConfiguration['channels'] | undefined,
  currentSelected: string,
  preferChannel?: string,
): string {
  const chIds = Object.keys(channels ?? {});
  if (preferChannel && chIds.includes(preferChannel)) return preferChannel;
  if (currentSelected && chIds.includes(currentSelected)) return currentSelected;
  return chIds[0] ?? '';
}

export function syncCleanDraftsFromConfig(
  prev: ModelEditorDrafts,
  config: ModelConfiguration,
  preferChannel?: string,
): ModelEditorDrafts {
  const targetCh = resolveTargetChannel(config.channels, prev.selectedChannel, preferChannel);
  return {
    selectedChannel: targetCh,
    channel: prev.channel.dirty
      ? prev.channel
      : {
          ...prev.channel,
          draft: createChannelDraft(targetCh, targetCh ? config.channels[targetCh] : undefined),
          creating: false,
          dirty: false,
          baseRevision: config.revision,
          conflict: false,
        },
    model: prev.model.draft !== null
      ? prev.model
      : {
          ...prev.model,
          baseRevision: config.revision,
          conflict: false,
        },
    routing: prev.routing.dirty
      ? prev.routing
      : {
          ...prev.routing,
          draft: buildRoutingDraft(config),
          baseline: null,
          dirty: false,
          baseRevision: config.revision,
          conflict: false,
        },
    advanced: prev.advanced.dirty
      ? prev.advanced
      : {
          ...prev.advanced,
          text: prettyJson(config.models),
          dirty: false,
          baseRevision: config.revision,
          conflict: false,
        },
  };
}

export function selectChannelDraft(
  prev: ModelEditorDrafts,
  cid: string,
  config: ModelConfiguration | null,
): ModelEditorDrafts {
  return {
    ...prev,
    selectedChannel: cid,
    channel: {
      draft: createChannelDraft(cid, config?.channels?.[cid]),
      dirty: false,
      creating: false,
      baseRevision: config?.revision ?? '',
      version: prev.channel.version + 1,
      conflict: false,
    },
    model: {
      draft: null,
      baseRevision: config?.revision ?? '',
      version: prev.model.version + 1,
      conflict: false,
    },
  };
}

export function startNewChannelDraft(
  prev: ModelEditorDrafts,
  config: ModelConfiguration | null,
): ModelEditorDrafts {
  return {
    ...prev,
    channel: {
      draft: createEmptyChannelDraft(),
      dirty: true,
      creating: true,
      baseRevision: config?.revision ?? '',
      version: prev.channel.version + 1,
      conflict: false,
    },
    model: {
      draft: null,
      baseRevision: config?.revision ?? '',
      version: prev.model.version + 1,
      conflict: false,
    },
  };
}

export function cancelNewChannelDraft(
  prev: ModelEditorDrafts,
  config: ModelConfiguration | null,
): ModelEditorDrafts {
  const firstId = Object.keys(config?.channels ?? {})[0] ?? '';
  return {
    ...prev,
    selectedChannel: firstId || prev.selectedChannel,
    channel: {
      draft: createChannelDraft(firstId, firstId ? config?.channels?.[firstId] : undefined),
      dirty: false,
      creating: false,
      baseRevision: config?.revision ?? '',
      version: prev.channel.version + 1,
      conflict: false,
    },
  };
}

export function editChannelDraft(
  prev: ModelEditorDrafts,
  updater: (old: ChannelDraftState) => ChannelDraftState,
  config: ModelConfiguration | null,
): ModelEditorDrafts {
  const nextDraft = updater(prev.channel.draft);
  return {
    ...prev,
    channel: {
      ...prev.channel,
      draft: nextDraft,
      dirty: true,
      baseRevision: prev.channel.dirty && prev.channel.baseRevision ? prev.channel.baseRevision : (config?.revision ?? ''),
      version: prev.channel.version + 1,
    },
  };
}

export function setModelDraft(
  prev: ModelEditorDrafts,
  nextOrUpdater: ModelDraftState | null | ((old: ModelDraftState | null) => ModelDraftState | null),
  config: ModelConfiguration | null,
): ModelEditorDrafts {
  const nextDraft = typeof nextOrUpdater === 'function' ? nextOrUpdater(prev.model.draft) : nextOrUpdater;
  if (nextDraft === null) {
    return {
      ...prev,
      model: {
        draft: null,
        baseRevision: config?.revision ?? '',
        version: prev.model.version + 1,
        conflict: false,
      },
    };
  }
  const openingFresh = prev.model.draft === null || prev.model.draft.originalId !== nextDraft.originalId;
  return {
    ...prev,
    model: {
      draft: nextDraft,
      baseRevision: openingFresh ? (config?.revision ?? '') : (prev.model.baseRevision || config?.revision || ''),
      version: prev.model.version + 1,
      conflict: openingFresh ? false : prev.model.conflict,
    },
  };
}

export function editRoutingDraft(
  prev: ModelEditorDrafts,
  next: RoutingDraftState,
  config: ModelConfiguration | null,
): ModelEditorDrafts {
  const baseline = prev.routing.dirty
    ? prev.routing.baseline
    : (config ? buildRoutingDraft(config) : prev.routing.draft);
  const baseRevision =
    prev.routing.dirty && prev.routing.baseRevision ? prev.routing.baseRevision : (config?.revision ?? '');
  return {
    ...prev,
    routing: {
      ...prev.routing,
      draft: next,
      baseline,
      dirty: true,
      baseRevision,
      version: prev.routing.version + 1,
    },
  };
}

export function editAdvancedJsonDraft(
  prev: ModelEditorDrafts,
  text: string,
  config: ModelConfiguration | null,
): ModelEditorDrafts {
  const baseRevision =
    prev.advanced.dirty && prev.advanced.baseRevision ? prev.advanced.baseRevision : (config?.revision ?? '');
  return {
    ...prev,
    advanced: {
      ...prev.advanced,
      text,
      dirty: true,
      baseRevision,
      version: prev.advanced.version + 1,
    },
  };
}

export function reconcileDraftsAfterMutation(
  prev: ModelEditorDrafts,
  prevConfig: ModelConfiguration | null,
  nextConfig: ModelConfiguration,
  origin: MutationApplyOrigin,
): ReconcileResult {
  const preferChannel = 'preferChannel' in origin ? origin.preferChannel : undefined;
  const targetCh = resolveTargetChannel(nextConfig.channels, prev.selectedChannel, preferChannel);

  if (origin.kind === 'reset_all') {
    const reset: ModelEditorDrafts = {
      selectedChannel: targetCh,
      channel: {
        draft: createChannelDraft(targetCh, targetCh ? nextConfig.channels[targetCh] : undefined),
        dirty: false,
        creating: false,
        baseRevision: nextConfig.revision,
        version: prev.channel.version + 1,
        conflict: false,
      },
      model: {
        draft: null,
        baseRevision: nextConfig.revision,
        version: prev.model.version + 1,
        conflict: false,
      },
      routing: {
        draft: buildRoutingDraft(nextConfig),
        baseline: null,
        dirty: false,
        baseRevision: nextConfig.revision,
        version: prev.routing.version + 1,
        conflict: false,
      },
      advanced: {
        text: prettyJson(nextConfig.models),
        dirty: false,
        baseRevision: nextConfig.revision,
        version: prev.advanced.version + 1,
        conflict: false,
      },
    };
    return { drafts: reset, keptInFlightEdits: false, anyDirty: false, hasConflict: false };
  }

  let keptInFlightEdits = false;
  const prevProfileIds = Object.keys(prevConfig?.models?.models ?? {});
  const nextProfileIds = Object.keys(nextConfig.models?.models ?? {});

  // 1. Reconcile channel draft
  let nextChannel: ChannelDraftSlot;
  if (origin.kind === 'save_channel') {
    if (prev.channel.version === origin.saveVersion) {
      nextChannel = {
        draft: createChannelDraft(targetCh, targetCh ? nextConfig.channels[targetCh] : undefined),
        dirty: false,
        creating: false,
        baseRevision: nextConfig.revision,
        version: prev.channel.version,
        conflict: false,
      };
    } else {
      keptInFlightEdits = true;
      const draftId = String(prev.channel.draft.name ?? '').trim();
      const stillCreating = prev.channel.creating && !(draftId && draftId in nextConfig.channels);
      nextChannel = {
        ...prev.channel,
        dirty: true,
        creating: stillCreating,
        baseRevision: nextConfig.revision,
        conflict: false,
      };
    }
  } else if (origin.kind === 'migrate_channel' || origin.kind === 'delete_channel') {
    nextChannel = {
      draft: createChannelDraft(targetCh, targetCh ? nextConfig.channels[targetCh] : undefined),
      dirty: false,
      creating: false,
      baseRevision: nextConfig.revision,
      version: prev.channel.version + 1,
      conflict: false,
    };
  } else if (!prev.channel.dirty) {
    nextChannel = {
      ...prev.channel,
      draft: createChannelDraft(targetCh, targetCh ? nextConfig.channels[targetCh] : undefined),
      creating: false,
      dirty: false,
      baseRevision: nextConfig.revision,
      conflict: false,
    };
  } else if (prev.channel.conflict) {
    nextChannel = prev.channel;
  } else if (prev.channel.creating) {
    const newName = String(prev.channel.draft.name ?? '').trim();
    const collides = Boolean(newName && newName in nextConfig.channels);
    nextChannel = collides
      ? { ...prev.channel, conflict: true }
      : { ...prev.channel, baseRevision: nextConfig.revision, conflict: false };
  } else {
    const cid = String(prev.channel.draft.name ?? '').trim();
    const prevEntry = cid ? prevConfig?.channels?.[cid] : undefined;
    const nextEntry = cid ? nextConfig.channels?.[cid] : undefined;
    const unchanged = prevConfig !== null && stableStringify(prevEntry) === stableStringify(nextEntry);
    nextChannel = unchanged
      ? { ...prev.channel, baseRevision: nextConfig.revision, conflict: false }
      : { ...prev.channel, conflict: true };
  }

  // 2. Reconcile inline model draft
  let nextModel: ModelDraftSlot;
  if (origin.kind === 'save_model') {
    if (prev.model.version === origin.saveVersion) {
      nextModel = {
        draft: null,
        baseRevision: nextConfig.revision,
        version: prev.model.version,
        conflict: false,
      };
    } else {
      keptInFlightEdits = true;
      let preserved = prev.model.draft;
      if (preserved && origin.renamedFrom && origin.renamedTo && preserved.originalId === origin.renamedFrom) {
        preserved = { ...preserved, originalId: origin.renamedTo };
      }
      nextModel = {
        draft: preserved,
        baseRevision: nextConfig.revision,
        version: prev.model.version,
        conflict: false,
      };
    }
  } else if (origin.kind === 'delete_model' && prev.model.draft?.originalId === origin.deletedId) {
    nextModel = {
      draft: null,
      baseRevision: nextConfig.revision,
      version: prev.model.version + 1,
      conflict: false,
    };
  } else if (prev.model.draft === null) {
    nextModel = {
      ...prev.model,
      baseRevision: nextConfig.revision,
      conflict: false,
    };
  } else if (prev.model.conflict) {
    nextModel = prev.model;
  } else {
    const origId = prev.model.draft.originalId;
    const prevProfile = prevConfig?.models?.models?.[origId];
    const nextProfile = nextConfig.models?.models?.[origId];
    const sameProfile =
      prevConfig !== null &&
      nextProfile !== undefined &&
      stableStringify(prevProfile) === stableStringify(nextProfile) &&
      stableStringify(prevConfig.models?.defaults) === stableStringify(nextConfig.models?.defaults);
    nextModel = sameProfile
      ? { ...prev.model, baseRevision: nextConfig.revision, conflict: false }
      : { ...prev.model, conflict: true };
  }

  // 3. Reconcile routing draft (field-level 3-way merge)
  const incomingRouting = buildRoutingDraft(nextConfig);
  let nextRouting: RoutingDraftSlot;
  if (origin.kind === 'save_routing') {
    if (prev.routing.version === origin.saveVersion) {
      nextRouting = {
        draft: incomingRouting,
        baseline: null,
        dirty: false,
        baseRevision: nextConfig.revision,
        version: prev.routing.version,
        conflict: false,
      };
    } else {
      keptInFlightEdits = true;
      nextRouting = {
        ...prev.routing,
        baseline: incomingRouting,
        dirty: true,
        baseRevision: nextConfig.revision,
        conflict: false,
      };
    }
  } else if (!prev.routing.dirty || !prev.routing.draft) {
    nextRouting = {
      ...prev.routing,
      draft: incomingRouting,
      baseline: null,
      dirty: false,
      baseRevision: nextConfig.revision,
      conflict: false,
    };
  } else if (prev.routing.conflict) {
    nextRouting = prev.routing;
  } else {
    const baseRouting = prev.routing.baseline ?? (prevConfig ? buildRoutingDraft(prevConfig) : null);
    if (!baseRouting) {
      nextRouting = { ...prev.routing, conflict: true };
    } else {
      const merged = mergeRoutingDraft(baseRouting, prev.routing.draft, incomingRouting, prevProfileIds, nextProfileIds);
      if (merged.conflict) {
        nextRouting = { ...prev.routing, conflict: true };
      } else if (routingDraftsEqual(merged.draft, incomingRouting)) {
        nextRouting = {
          draft: incomingRouting,
          baseline: null,
          dirty: false,
          baseRevision: nextConfig.revision,
          version: prev.routing.version,
          conflict: false,
        };
      } else {
        nextRouting = {
          draft: merged.draft,
          baseline: incomingRouting,
          dirty: true,
          baseRevision: nextConfig.revision,
          version: prev.routing.version,
          conflict: false,
        };
      }
    }
  }

  // 4. Reconcile advanced models.toml JSON draft
  const nextAdvancedText = prettyJson(nextConfig.models);
  let nextAdvanced: AdvancedDraftSlot;
  if (origin.kind === 'save_advanced') {
    if (prev.advanced.version === origin.saveVersion) {
      nextAdvanced = {
        text: nextAdvancedText,
        dirty: false,
        baseRevision: nextConfig.revision,
        version: prev.advanced.version,
        conflict: false,
      };
    } else {
      keptInFlightEdits = true;
      nextAdvanced = {
        ...prev.advanced,
        dirty: true,
        baseRevision: nextConfig.revision,
        conflict: false,
      };
    }
  } else if (!prev.advanced.dirty) {
    nextAdvanced = {
      ...prev.advanced,
      text: nextAdvancedText,
      dirty: false,
      baseRevision: nextConfig.revision,
      conflict: false,
    };
  } else if (prev.advanced.conflict) {
    nextAdvanced = prev.advanced;
  } else {
    const modelsUnchanged = prevConfig !== null && prettyJson(prevConfig.models) === nextAdvancedText;
    nextAdvanced = modelsUnchanged
      ? { ...prev.advanced, baseRevision: nextConfig.revision, conflict: false }
      : { ...prev.advanced, conflict: true };
  }

  const nextDrafts: ModelEditorDrafts = {
    selectedChannel: targetCh,
    channel: nextChannel,
    model: nextModel,
    routing: nextRouting,
    advanced: nextAdvanced,
  };
  const anyDirty = isAnyDraftDirty(nextDrafts);
  const hasConflict =
    nextChannel.conflict || nextModel.conflict || nextRouting.conflict || nextAdvanced.conflict;
  return { drafts: nextDrafts, keptInFlightEdits, anyDirty, hasConflict };
}
