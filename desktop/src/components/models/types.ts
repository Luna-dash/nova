/** Shared types and pure draft/baseline helpers for the ModelManager feature domain. */
import type { CatalogModelSummary, ChannelCatalogSummary, ModelConfiguration } from '../../api';
import type { ModelsState } from '../../generated/bridgeContract';
import { buildModelPayload, formatCapacity, parseCapacity } from './modelManagerLogic';

export type ModelManagerTab = 'channels' | 'routing' | 'advanced';

export interface VaultRefOption {
  readonly ref: string;
  readonly label: string;
}

export interface ChannelDraftState {
  name: string;
  base_url: string;
  driver: string;
  connect_timeout: string | number;
  api_key: string;
}

export interface ModelDraftState {
  originalId: string;
  profileId: string;
  channel: string;
  model_id: string;
  protocol: string;
  vision: boolean;
  contextText: string;
  maxTokensText: string;
  contextTriggerText: string;
  timeoutText: string;
  readTimeoutText: string;
  reasoningEnabled: boolean;
  reasoningOptions: string[];
  reasoningDefault: string;
  reasoningValues: Record<string, string>;
  parametersJson: string;
  extraFields: Record<string, any>;
}

export interface RoutingDraftState {
  selection: Record<string, string>;
  fallbackMain: string[];
  fallbackCompaction: string[];
  fallbackCooldown: string;
  compactionMaxTokens: string;
  compactionOutputReserve: string;
  context_trigger: string;
  session_models: string[];
}

export interface DeleteModalState {
  kind: 'model' | 'channel';
  id: string;
  replaceWith: string;
  clearOptional: boolean;
}

export interface SyncDialogState {
  mode: 'inspect' | 'upload' | 'fetch' | 'alert';
  title: string;
  message: string;
  overview?: string;
  diffText?: string;
  detail?: string;
  warnings?: string[];
  expectedEtag?: string | null;
  tone?: 'primary' | 'danger';
  confirmLabel?: string;
}

export interface FetchProbeState {
  status: 'idle' | 'loading' | 'done' | 'error';
  message: string;
}

export interface EditorBaselineResolution {
  readonly activeView: ModelsState | null;
  readonly baseRevision: string;
  readonly externalUpdatePending: boolean;
}

export const prettyJson = (value: unknown) => JSON.stringify(value, null, 2);

const KNOWN_MODEL_KEYS = new Set([
  'channel',
  'model_id',
  'protocol',
  'vision',
  'context_window',
  'max_tokens',
  'context_trigger',
  'timeout',
  'read_timeout',
  'reasoning',
  'parameters',
]);

/**
 * Resolve the authoritative editing baseline without duplicating server state:
 * - Clean editor: tracks DomainStore's live `serverView` directly.
 * - Dirty editor: pins `dirtyBaseline` so external updates never clobber unsaved drafts,
 *   and signals `externalUpdatePending` if the server advanced to a newer revision.
 */
export function resolveEditorBaseline(
  serverView: ModelsState | null,
  dirtyBaseline: ModelsState | null,
  anyDirty: boolean,
): EditorBaselineResolution {
  if (!anyDirty) {
    return {
      activeView: serverView,
      baseRevision: serverView?.revision ?? '',
      externalUpdatePending: false,
    };
  }
  const activeView = dirtyBaseline ?? serverView;
  const externalUpdatePending = Boolean(
    serverView && activeView && serverView.revision !== activeView.revision,
  );
  return {
    activeView,
    baseRevision: activeView?.revision ?? '',
    externalUpdatePending,
  };
}

export function withCatalogOverrides(
  config: ModelConfiguration,
  overrides: Record<string, ChannelCatalogSummary>,
): ModelConfiguration {
  const keys = Object.keys(overrides);
  if (keys.length === 0) return config;
  return {
    ...config,
    catalog: {
      ...(config.catalog ?? {}),
      ...overrides,
    },
  };
}

export function createEmptyChannelDraft(): ChannelDraftState {
  return {
    name: '',
    base_url: '',
    driver: '',
    connect_timeout: '',
    api_key: '',
  };
}

export function createChannelDraft(
  cid: string,
  entry?: ModelConfiguration['channels'][string],
): ChannelDraftState {
  if (!cid || !entry) return createEmptyChannelDraft();
  return {
    name: cid,
    base_url: entry.base_url ?? '',
    driver: entry.driver ?? '',
    connect_timeout: entry.connect_timeout ?? '',
    api_key: entry.credential_ref || '',
  };
}

export function createModelDraft(
  id: string,
  entry: Record<string, any>,
  defaults?: Record<string, any>,
): ModelDraftState {
  const reasoning = entry.reasoning;
  const hasReasoning = Boolean(
    reasoning && typeof reasoning === 'object' && Array.isArray(reasoning.options) && reasoning.options.length > 0,
  );
  const reasoningOptions: string[] = hasReasoning ? reasoning.options.map(String) : ['medium', 'high', 'max'];
  const reasoningDefault =
    hasReasoning && typeof reasoning.default === 'string' && reasoningOptions.includes(reasoning.default)
      ? reasoning.default
      : reasoningOptions[0];
  const reasoningValues: Record<string, string> =
    hasReasoning && reasoning.values && typeof reasoning.values === 'object' ? { ...reasoning.values } : {};
  const extraFields: Record<string, any> = {};
  for (const [k, v] of Object.entries(entry)) {
    if (!KNOWN_MODEL_KEYS.has(k)) extraFields[k] = structuredClone(v);
  }
  const hasParams = entry.parameters && typeof entry.parameters === 'object' && Object.keys(entry.parameters).length > 0;
  return {
    originalId: id,
    profileId: id,
    channel: String(entry.channel ?? ''),
    model_id: String(entry.model_id ?? ''),
    protocol: String(entry.protocol ?? 'oai_chat'),
    vision: (entry.vision ?? defaults?.vision ?? false) === true,
    contextText: formatCapacity(entry.context_window),
    maxTokensText: formatCapacity(entry.max_tokens),
    contextTriggerText: formatCapacity(entry.context_trigger),
    timeoutText: entry.timeout !== undefined && entry.timeout !== null ? String(entry.timeout) : '',
    readTimeoutText: entry.read_timeout !== undefined && entry.read_timeout !== null ? String(entry.read_timeout) : '',
    reasoningEnabled: hasReasoning,
    reasoningOptions,
    reasoningDefault,
    reasoningValues,
    parametersJson: hasParams ? prettyJson(entry.parameters) : '',
    extraFields,
  };
}

export function buildRoutingDraft(c: ModelConfiguration): RoutingDraftState {
  const selection = { ...(c.settings?.selection ?? {}) };
  delete selection.approval;
  const fallback = c.settings?.fallback ?? {};
  const compaction = c.settings?.compaction ?? {};
  const legacyProfile = c.settings?.context_profile;
  const rawTrigger =
    typeof c.settings?.context_trigger === 'number' && c.settings.context_trigger > 0
      ? c.settings.context_trigger
      : legacyProfile === 'compact'
        ? 48_000
        : legacyProfile === 'extended'
          ? 96_000
          : undefined;
  return {
    selection,
    fallbackMain: Array.isArray(fallback.main) ? [...fallback.main] : [],
    fallbackCompaction: Array.isArray(fallback.compaction) ? [...fallback.compaction] : [],
    fallbackCooldown: fallback.cooldown !== undefined ? String(fallback.cooldown) : '300',
    compactionMaxTokens: compaction.max_tokens !== undefined ? String(compaction.max_tokens) : '',
    compactionOutputReserve: compaction.output_reserve !== undefined ? String(compaction.output_reserve) : '',
    context_trigger: formatCapacity(rawTrigger),
    session_models: Array.isArray(c.settings?.session_models)
      ? [...c.settings.session_models]
      : Object.keys(c.models?.models ?? {}),
  };
}

export type ValidationResult<T> = { ok: true; value: T } | { ok: false; error: string };

export function validateModelDraft(
  draft: ModelDraftState,
): ValidationResult<{ profileId: string; renamed: boolean; payload: Record<string, any> }> {
  const nextProfileId = draft.profileId.trim();
  const nextUpstreamId = draft.model_id.trim();
  if (!nextProfileId) return { ok: false, error: '配置标识不能为空' };
  if (!nextUpstreamId) return { ok: false, error: '上游模型 ID 不能为空' };

  const ctxVal = parseCapacity(draft.contextText);
  if (ctxVal === null) return { ok: false, error: '上下文窗口格式无效，请填正整数或如 128K / 200K / 1M' };
  const maxVal = parseCapacity(draft.maxTokensText);
  if (maxVal === null) return { ok: false, error: '最大输出 Token 格式无效，请填正整数或如 16K / 32K' };
  const triggerVal = parseCapacity(draft.contextTriggerText);
  if (triggerVal === null || (triggerVal !== undefined && triggerVal < 4000)) {
    return { ok: false, error: '上下文触发水位格式无效，请留空或填 >= 4000 的正整数（如 80K / 160K）' };
  }
  if (triggerVal !== undefined && ctxVal !== undefined && triggerVal > ctxVal) {
    return { ok: false, error: '上下文触发水位不能大于模型上下文窗口' };
  }

  const timeoutVal = draft.timeoutText.trim() === '' ? undefined : Number(draft.timeoutText);
  if (timeoutVal !== undefined && (!Number.isFinite(timeoutVal) || timeoutVal <= 0)) {
    return { ok: false, error: '连接超时必须是大于 0 的数字' };
  }
  const readTimeoutVal = draft.readTimeoutText.trim() === '' ? undefined : Number(draft.readTimeoutText);
  if (readTimeoutVal !== undefined && (!Number.isFinite(readTimeoutVal) || readTimeoutVal <= 0)) {
    return { ok: false, error: '读取超时必须是大于 0 的数字' };
  }

  let parsedParams: Record<string, any> | undefined;
  if (draft.parametersJson.trim()) {
    try {
      const parsed = JSON.parse(draft.parametersJson);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return { ok: false, error: 'parameters 必须是 JSON 对象' };
      }
      parsedParams = parsed;
    } catch (e) {
      return { ok: false, error: `parameters JSON 语法错误：${String(e)}` };
    }
  }

  const rawDraft: Record<string, any> = {
    ...draft.extraFields,
    channel: draft.channel,
    model_id: nextUpstreamId,
    protocol: draft.protocol,
    vision: draft.vision,
    ...(ctxVal !== undefined ? { context_window: ctxVal } : {}),
    ...(maxVal !== undefined ? { max_tokens: maxVal } : {}),
    ...(triggerVal !== undefined ? { context_trigger: triggerVal } : {}),
    ...(timeoutVal !== undefined ? { timeout: timeoutVal } : {}),
    ...(readTimeoutVal !== undefined ? { read_timeout: readTimeoutVal } : {}),
    ...(draft.reasoningEnabled && draft.reasoningOptions.length > 0
      ? {
          reasoning: {
            options: draft.reasoningOptions,
            default: draft.reasoningOptions.includes(draft.reasoningDefault)
              ? draft.reasoningDefault
              : draft.reasoningOptions[0],
            ...(Object.keys(draft.reasoningValues).length > 0 ? { values: draft.reasoningValues } : {}),
          },
        }
      : {}),
  };
  return {
    ok: true,
    value: {
      profileId: nextProfileId,
      renamed: Boolean(draft.originalId && nextProfileId !== draft.originalId),
      payload: buildModelPayload(rawDraft, parsedParams),
    },
  };
}

export function validateRoutingDraft(
  draft: RoutingDraftState,
): ValidationResult<{
  selection: Record<string, string>;
  fallback: { main: string[]; compaction: string[]; cooldown: number };
  compaction: Record<string, number>;
  context_trigger?: number;
  clear_context_trigger?: boolean;
  session_models: string[];
}> {
  const triggerVal = parseCapacity(draft.context_trigger);
  if (triggerVal === null || (triggerVal !== undefined && triggerVal < 4000)) {
    return { ok: false, error: '全局上下文触发水位需留空（默认 80K）或填 >= 4000 的正整数（如 80K / 120K）' };
  }

  const cooldownNum = Number(draft.fallbackCooldown || '300');
  if (!Number.isFinite(cooldownNum) || cooldownNum < 0) {
    return { ok: false, error: '备用冷却时间必须是非负数字' };
  }

  const compaction: Record<string, number> = {};
  if (draft.compactionMaxTokens.trim() !== '') {
    const n = Number(draft.compactionMaxTokens);
    if (!Number.isInteger(n) || n <= 0) return { ok: false, error: '整理最大输出必须是正整数' };
    compaction.max_tokens = n;
  }
  if (draft.compactionOutputReserve.trim() !== '') {
    const n = Number(draft.compactionOutputReserve);
    if (!Number.isInteger(n) || n < 0) return { ok: false, error: '整理输出预留必须是非负整数' };
    compaction.output_reserve = n;
  }

  return {
    ok: true,
    value: {
      selection: draft.selection,
      fallback: {
        main: draft.fallbackMain,
        compaction: draft.fallbackCompaction,
        cooldown: cooldownNum,
      },
      compaction,
      ...(triggerVal !== undefined ? { context_trigger: triggerVal } : { clear_context_trigger: true }),
      session_models: draft.session_models,
    },
  };
}

export function modelsStateToLegacyConfig(state: ModelsState): ModelConfiguration {
  const channels: ModelConfiguration['channels'] = {};
  const catalog: Record<string, ChannelCatalogSummary> = {};
  for (const ch of state.channels) {
    channels[ch.id] = {
      base_url: ch.base_url,
      ...(ch.driver ? { driver: ch.driver } : {}),
      ...(ch.connect_timeout !== undefined && ch.connect_timeout !== null ? { connect_timeout: ch.connect_timeout } : {}),
      credential_configured: ch.credential_configured,
      credential_source: ch.credential_source,
      credential_ref: ch.credential_ref,
    };
    if (ch.catalog) {
      catalog[ch.id] = {
        state: ch.catalog.state,
        refreshed_at: ch.catalog.refreshed_at ?? null,
        last_error: (ch.catalog.last_error as { kind?: string; message?: string } | null) ?? null,
        live_models: (ch.catalog.live_models ?? []) as CatalogModelSummary[],
        absent_models: (ch.catalog.absent_models ?? []) as CatalogModelSummary[],
      };
    }
  }
  const modelsMap: Record<string, Record<string, unknown>> = {};
  for (const p of state.profiles) {
    const entry: Record<string, unknown> = {
      ...(p.raw_extra ?? {}),
      channel: p.channel,
      model_id: p.model_id,
      protocol: p.protocol,
      vision: p.vision,
    };
    if (p.context_window !== null && p.context_window !== undefined) entry.context_window = p.context_window;
    if (p.max_tokens !== null && p.max_tokens !== undefined) entry.max_tokens = p.max_tokens;
    if (p.context_trigger !== null && p.context_trigger !== undefined) entry.context_trigger = p.context_trigger;
    if (p.reasoning) entry.reasoning = p.reasoning;
    if (p.parameters) entry.parameters = p.parameters;
    modelsMap[p.id] = entry;
  }
  return {
    revision: state.revision,
    channels,
    models: {
      models: modelsMap,
      tags: state.tags,
      defaults: state.defaults,
    },
    settings: state.settings,
    catalog,
    synced_sessions: state.synced_sessions ?? 0,
  };
}

export function parseAdvancedModelsJson(
  text: string,
): ValidationResult<{
  models: Record<string, unknown>;
  tags?: Record<string, string[]>;
  defaults?: Record<string, unknown>;
}> {
  try {
    const parsed = JSON.parse(text);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ok: false, error: '高级配置必须是 JSON 对象' };
    }
    return {
      ok: true,
      value: {
        models: (parsed.models as Record<string, unknown>) ?? {},
        ...(parsed.tags !== undefined ? { tags: parsed.tags as Record<string, string[]> } : {}),
        ...(parsed.defaults !== undefined ? { defaults: parsed.defaults as Record<string, unknown> } : {}),
      },
    };
  } catch (e) {
    return { ok: false, error: `JSON 语法错误：${String(e)}` };
  }
}
