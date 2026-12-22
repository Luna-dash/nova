/**
 * Pure domain helpers for NOVA Desktop ModelManager.
 *
 * Interaction model synthesizes the following MIT references:
 * - Kiki: top default-model bar + clear tab structure + configured-vs-discovered provenance
 * - Deva: provider-centric inline model rows, auto-enable on add, K/M capacity presets
 * - DSH: live-only endpoint interrogation, non-overwriting candidate adoption,
 *        visual reasoning-effort editor, and dropping emptied optional fields cleanly.
 */
import type { CatalogModelSummary, ChannelCatalogSummary, ModelConfiguration } from '../../api';

export const EFFORT_LEVELS = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'] as const;
export type EffortLevel = (typeof EFFORT_LEVELS)[number];

export const PROTOCOL_OPTIONS = [
  { id: 'oai_responses', label: 'OpenAI Responses', short: 'Responses' },
  { id: 'oai_chat', label: 'OpenAI Chat', short: 'Chat' },
  { id: 'anthropic_messages', label: 'Anthropic Messages', short: 'Messages' },
] as const;

export const CONTEXT_PRESETS = [128_000, 200_000, 256_000, 400_000, 1_000_000] as const;
export const CONTEXT_TRIGGER_PRESETS = [48_000, 80_000, 120_000, 160_000, 256_000] as const;
export const OUTPUT_PRESETS = [8_192, 16_384, 32_000, 64_000, 128_000] as const;

export const PURPOSE_META: readonly {
  key: 'main' | 'compaction' | 'text' | 'image';
  label: string;
  emptyLabel: string;
}[] = [
  { key: 'main', label: '默认会话模型', emptyLabel: '未设置' },
  { key: 'compaction', label: '上下文整理模型', emptyLabel: '跟随默认会话模型' },
  { key: 'text', label: '文本用途模型', emptyLabel: '未指定' },
  { key: 'image', label: '图像理解模型', emptyLabel: '未指定' },
];

export function protocolShortLabel(protocol: string | undefined): string {
  const found = PROTOCOL_OPTIONS.find((item) => item.id === protocol);
  return found ? found.short : (protocol || 'Chat');
}

export function formatCapacity(value: number | undefined | null): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return '';
  if (value >= 1_000_000 && value % 1_000_000 === 0) return `${value / 1_000_000}M`;
  if (value >= 1_000 && value % 1_000 === 0) return `${value / 1_000}K`;
  return String(value);
}

/**
 * Parse capacity text supporting raw integers and K/M suffixes (e.g. "128K", "1M", "32,000").
 * Returns `undefined` when blank (inherit default), `null` when invalid.
 */
export function parseCapacity(raw: string): number | undefined | null {
  const trimmed = raw.trim().replace(/[,\s_]+/g, '');
  if (!trimmed) return undefined;
  const match = /^(\d+(?:\.\d+)?)([kKmM])?$/.exec(trimmed);
  if (!match) return null;
  const num = Number(match[1]);
  if (!Number.isFinite(num) || num <= 0) return null;
  const unit = match[2]?.toLowerCase();
  const mult = unit === 'm' ? 1_000_000 : unit === 'k' ? 1_000 : 1;
  const result = Math.round(num * mult);
  return result >= 1 ? result : null;
}

export function inferProtocol(
  modelId: string,
  channel?: string,
  existingModels?: Record<string, Record<string, any>>,
): string {
  const lower = modelId.toLowerCase();
  if (lower.includes('claude')) {
    // Honor channel-local claude convention if user already configured one.
    if (channel && existingModels) {
      const sibling = Object.values(existingModels).find(
        (m) => m.channel === channel && String(m.model_id ?? '').toLowerCase().includes('claude'),
      );
      if (sibling?.protocol) return String(sibling.protocol);
    }
    return 'anthropic_messages';
  }
  if (/^(gpt-|o[134](-|$)|codex)/i.test(modelId)) {
    return 'oai_responses';
  }
  return 'oai_chat';
}

export function inferVision(modelId: string, discoveredVision?: boolean | null): boolean {
  if (discoveredVision === true) return true;
  return /^(gpt-|claude|gemini|o[134](-|$)|glm-5|deepseek-v4|qwen.*vl|kimi-k2)/i.test(modelId);
}

export function inferReasoning(modelId: string): { options: string[]; default: string } | undefined {
  const lower = modelId.toLowerCase();
  if (/^(gpt-.*(sol|astra|pro)|o[134](-|$))/.test(lower)) {
    return { options: ['medium', 'high', 'xhigh', 'max'], default: 'high' };
  }
  if (/^(gpt-.*(luna|terra|mini|nano)|deepseek-v4|glm-5)/.test(lower)) {
    return { options: ['high', 'max'], default: 'max' };
  }
  return undefined;
}

export function suggestProfileId(
  modelId: string,
  channel: string,
  takenIds: Iterable<string>,
): string {
  const taken = new Set(takenIds);
  const slugBase =
    modelId
      .toLowerCase()
      .replace(/[^a-z0-9._-]+/g, '-')
      .replace(/^[^a-z0-9]+|[^a-z0-9]+$/g, '')
      .slice(0, 64) || 'model';
  if (!taken.has(slugBase)) return slugBase;
  const prefixed = `${channel}-${slugBase}`.slice(0, 64);
  if (!taken.has(prefixed)) return prefixed;
  for (let i = 2; i < 100; i += 1) {
    const candidate = `${prefixed.slice(0, 60)}-${i}`;
    if (!taken.has(candidate)) return candidate;
  }
  return `${slugBase.slice(0, 56)}-${Date.now().toString(36).slice(-6)}`;
}

export function buildImportedModelDraft(
  candidate: {
    model_id: string;
    context_window?: number | null;
    max_tokens?: number | null;
    vision?: boolean | null;
  },
  channel: string,
  existingModels?: Record<string, Record<string, any>>,
  defaults?: Record<string, any>,
): Record<string, any> {
  const draft: Record<string, any> = {
    channel,
    model_id: candidate.model_id,
    protocol: inferProtocol(candidate.model_id, channel, existingModels),
    vision: inferVision(candidate.model_id, candidate.vision),
  };
  if (candidate.context_window && candidate.context_window > 0) {
    draft.context_window = candidate.context_window;
  } else if (!defaults?.context_window) {
    draft.context_window = 128_000;
  }
  if (candidate.max_tokens && candidate.max_tokens > 0) {
    draft.max_tokens = candidate.max_tokens;
  }
  const reasoning = inferReasoning(candidate.model_id);
  if (reasoning) {
    draft.reasoning = reasoning;
  }
  return draft;
}

/**
 * Clean a model draft before sending to backend:
 * - Drops `undefined` / blank optional fields (instead of storing invalid empties)
 * - Drops empty `parameters: {}` so TOML stays tidy
 * - Preserves untouched unknown/extra fields from the original model entry
 */
export function buildModelPayload(
  draft: Record<string, any>,
  extraParameters?: Record<string, any>,
): Record<string, any> {
  const out: Record<string, any> = {};
  for (const [key, value] of Object.entries(draft)) {
    if (value === undefined || value === null) continue;
    if (key === 'parameters') continue;
    if ((key === 'context_window' || key === 'max_tokens' || key === 'context_trigger' || key === 'timeout' || key === 'read_timeout') && value === '') {
      continue;
    }
    if (key === 'reasoning') {
      if (
        value &&
        typeof value === 'object' &&
        Array.isArray(value.options) &&
        value.options.length > 0 &&
        typeof value.default === 'string' &&
        value.options.includes(value.default)
      ) {
        const cleanedReasoning: Record<string, any> = {
          options: [...value.options],
          default: value.default,
        };
        if (value.values && typeof value.values === 'object' && Object.keys(value.values).length > 0) {
          cleanedReasoning.values = { ...value.values };
        }
        out.reasoning = cleanedReasoning;
      }
      continue;
    }
    out[key] = value;
  }
  const mergedParams = {
    ...(draft.parameters && typeof draft.parameters === 'object' && !Array.isArray(draft.parameters) ? draft.parameters : {}),
    ...(extraParameters && typeof extraParameters === 'object' && !Array.isArray(extraParameters) ? extraParameters : {}),
  };
  if (Object.keys(mergedParams).length > 0) {
    out.parameters = mergedParams;
  }
  return out;
}

export function buildChannelPayload(draft: Record<string, any>): Record<string, any> {
  const out: Record<string, any> = {
    base_url: String(draft.base_url ?? '').trim(),
    api_key: String(draft.api_key ?? '').trim(),
  };
  const driver = String(draft.driver ?? '').trim();
  if (driver) out.driver = driver;
  if (draft.connect_timeout !== undefined && draft.connect_timeout !== '' && draft.connect_timeout !== null) {
    const num = Number(draft.connect_timeout);
    if (Number.isFinite(num)) out.connect_timeout = num;
  }
  return out;
}

export interface ModelReferenceInfo {
  hard: { key: string; label: string }[];
  soft: { key: string; label: string }[];
}

export function findModelReferences(
  config: ModelConfiguration | null,
  profileId: string,
): ModelReferenceInfo {
  const hard: { key: string; label: string }[] = [];
  const soft: { key: string; label: string }[] = [];
  if (!config || !profileId) return { hard, soft };

  const selection = config.settings?.selection ?? {};
  for (const item of PURPOSE_META) {
    if (selection[item.key] === profileId) {
      hard.push({ key: `selection.${item.key}`, label: item.label });
    }
  }
  const pool: string[] = Array.isArray(config.settings?.session_models)
    ? config.settings.session_models
    : [];
  if (pool.includes(profileId)) {
    soft.push({ key: 'session_models', label: '会话常用池' });
  }
  const fallback = config.settings?.fallback ?? {};
  if (Array.isArray(fallback.main) && fallback.main.includes(profileId)) {
    soft.push({ key: 'fallback.main', label: '主模型备用链' });
  }
  if (Array.isArray(fallback.compaction) && fallback.compaction.includes(profileId)) {
    soft.push({ key: 'fallback.compaction', label: '整理模型备用链' });
  }
  const tags = config.models?.tags ?? {};
  for (const [tag, members] of Object.entries(tags)) {
    if (Array.isArray(members) && members.includes(profileId)) {
      soft.push({ key: `tags.${tag}`, label: `标签 ${tag}` });
    }
  }
  return { hard, soft };
}

export function findChannelReferences(
  config: ModelConfiguration | null,
  channelId: string,
): { modelIds: string[]; hard: { key: string; label: string; profileId: string }[]; softCount: number } {
  if (!config || !channelId) return { modelIds: [], hard: [], softCount: 0 };
  const profiles = config.models?.models ?? {};
  const modelIds = Object.keys(profiles).filter((id) => profiles[id]?.channel === channelId);
  const hard: { key: string; label: string; profileId: string }[] = [];
  let softCount = 0;
  for (const id of modelIds) {
    const refs = findModelReferences(config, id);
    for (const item of refs.hard) {
      hard.push({ ...item, profileId: id });
    }
    softCount += refs.soft.length;
  }
  return { modelIds, hard, softCount };
}

export interface ChannelCatalogClassification {
  /** Live models reported by upstream right now (or in latest valid cache). */
  liveModels: CatalogModelSummary[];
  /** Configured profile IDs in this channel whose upstream model_id is absent/not_seen. */
  absentProfileIds: Set<string>;
}

/**
 * Separate live online models from configured-but-absent (outdated) local profiles.
 * Historical unconfigured `not_seen` entries are intentionally excluded from `liveModels`.
 */
export function classifyChannelCatalog(
  channelId: string,
  profiles: Record<string, Record<string, any>>,
  liveOverride?: CatalogModelSummary[] | null,
  cachedSummary?: ChannelCatalogSummary | null,
): ChannelCatalogClassification {
  const channelProfiles = Object.entries(profiles).filter(([, m]) => m?.channel === channelId);
  const liveModels: CatalogModelSummary[] = (
    liveOverride ?? cachedSummary?.live_models ?? []
  ).filter((item) => item.last_status !== 'not_seen');

  const absentProfileIds = new Set<string>();
  const liveIdSet = new Set(liveModels.map((m) => m.model_id));
  const cachedAbsentIdSet = new Set((cachedSummary?.absent_models ?? []).map((m) => m.model_id));

  for (const [profileId, model] of channelProfiles) {
    const upstreamId = String(model?.model_id ?? '');
    if (!upstreamId) continue;
    if (liveOverride && liveOverride.length > 0) {
      if (!liveIdSet.has(upstreamId)) absentProfileIds.add(profileId);
    } else if (cachedSummary && cachedSummary.state === 'complete') {
      if (cachedAbsentIdSet.has(upstreamId) || (liveIdSet.size > 0 && !liveIdSet.has(upstreamId))) {
        absentProfileIds.add(profileId);
      }
    }
  }
  return { liveModels, absentProfileIds };
}

/** Move an item from `fromIndex` to `toIndex`, returning `null` for no-op or invalid bounds. */
export function moveItemInList<T>(
  items: readonly T[],
  fromIndex: number,
  toIndex: number,
): T[] | null {
  if (
    !Number.isInteger(fromIndex) ||
    !Number.isInteger(toIndex) ||
    fromIndex < 0 ||
    toIndex < 0 ||
    fromIndex >= items.length ||
    toIndex >= items.length ||
    fromIndex === toIndex
  ) {
    return null;
  }
  const next = [...items];
  const [moved] = next.splice(fromIndex, 1);
  next.splice(toIndex, 0, moved);
  return next;
}

/**
 * Reorder a subset of IDs (e.g. profiles belonging to one channel) while preserving
 * the exact slot positions of all other IDs in the global ordered list.
 */
export function reorderSubsetInGlobalOrder(
  allIds: readonly string[],
  subsetIds: readonly string[],
  fromIndex: number,
  toIndex: number,
): string[] | null {
  const reorderedSubset = moveItemInList(subsetIds, fromIndex, toIndex);
  if (!reorderedSubset) return null;
  const subsetSet = new Set(subsetIds);
  let cursor = 0;
  return allIds.map((id) => (subsetSet.has(id) ? reorderedSubset[cursor++] : id));
}
