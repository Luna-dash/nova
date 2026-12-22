export interface FontCatalogItem {
 id: string;
 name: string;
 category: 'sans' | 'cjk' | 'serif' | 'mono';
 family: string;
 bundled: boolean;
 cached: boolean;
 status: 'bundled' | 'cached' | 'available';
 size_hint: string;
 bytes: number;
 description: string;
}
export interface FontCatalogResult {
 fonts: FontCatalogItem[];
 cache_bytes: number;
}
export interface FontDownloadResult {
 id: string;
 family: string;
 bytes: number;
 files: number;
 catalog: FontCatalogResult;
}
export interface FontCssResult {
 id: string;
 family: string;
 css: string;
 cached?: boolean;
 bundled?: boolean;
}
export interface NovaLinkStatus {
 enabled: boolean;
 state: string;
 portal: string | null;
 code: string | null;
 confirm_url?: string | null;
 device: string | null;
 paired: boolean;
 protocol?: number | null;
 connector_version?: string | null;
 reconnect_count?: number;
 capabilities?: string[];
 workloads?: { id: string; title: string; kind?: string; ui_entry?: string }[];
 auto_connect?: boolean;
 error: string | null;
}
import type { UsageSample, UsageCounts } from './usageHistory';
export interface AutomationSpec { name: string; prompt: string; kind: 'once' | 'interval' | 'daily' | 'weekly' | 'cron' | 'file' | 'script'; mode: 'remind' | 'auto'; enabled: boolean; max_steps: number; time_budget: number; interval?: number; at?: number; time?: string; timezone?: string; weekday?: number; weekdays?: number[]; cron?: string; path?: string; trusted_script?: boolean; model_profile?: string; model_effort?: string; session_policy?: 'reuse' | 'fresh'; keep_sessions?: number; permission_profile?: 'inherit' | 'readonly' | 'trusted'; notify_on?: 'never' | 'failed' | 'completed' | 'always'; notify_desktop?: boolean; notify_webhook?: string; suppress_noop?: boolean; }
export interface AutomationTask { id: string; source: string; session: string; revision: number; spec: AutomationSpec; due: number | null; error: string; effective_model?: { profile: string; effort?: string | null } | null; target_valid?: boolean; target_issue?: string; last_skipped_at?: number | null; last_skip_reason?: string; missed_count?: number; last_missed_at?: number | null; }
export interface AutomationInstanceUsage { steps: number; reported_steps: number; prompt_tokens: number; completion_tokens: number; total_tokens: number; }
export interface AutomationDeliveryChannel { status: 'pending' | 'done' | 'failed'; error?: string; }
export type AutomationDeliveryState = Partial<Record<'script' | 'webhook' | 'desktop', AutomationDeliveryChannel>>;
export interface AutomationInstanceSnapshot { name: string; prompt: string; kind: string; mode: string; max_steps?: number; time_budget?: number; trigger?: string | null; model_profile?: string | null; model_effort?: string | null; session_policy?: string; permission_profile?: string; coalesced_missed?: number; notify_on?: string; notify_desktop?: boolean; has_webhook?: boolean; }
export interface AutomationInstance { id: string; task: string; revision?: number; task_revision?: number | null; stale?: boolean; spec?: string; snapshot?: AutomationInstanceSnapshot | null; session: string; status: string; callback: string; error: string; created: number; summary?: string; duration_s?: number | null; usage?: AutomationInstanceUsage | null; delivery?: AutomationDeliveryState | null; seen?: boolean; }
export interface AutomationData { tasks: AutomationTask[]; instances: AutomationInstance[]; actionable?: AutomationInstance[]; actionable_total?: number; actionable_has_more?: boolean; history?: AutomationInstance[]; history_has_more?: boolean; max_concurrent?: number; unseen_count?: number; error: string; }
export type ImageDraft = {
 key: string;
 name: string;
 url: string;
 artifact_id?: string;
 kind?: 'image' | 'document' | 'file';
 media_type?: string;
 format?: string;
 byte_count?: number;
 summary?: string;
 preview?: string;
 path?: string;
 sha256?: string;
};
export type Attachment = {
 id: string;
 name: string;
 kind?: 'image' | 'document' | 'file';
 format?: string;
 media_type?: string;
 byte_count?: number;
 summary?: string;
 preview?: string;
 width: number | null;
 height: number | null;
};
export type AttachmentPreview = {
 url: string;
 kind?: 'image' | 'document' | 'file';
 name?: string;
 media_type?: string;
 format?: string;
 byte_count?: number;
 summary?: string;
 preview?: string;
 modified_since_attach?: boolean;
};
import { pickDirectory, pickImages } from './bridge/nativeHost';
export interface FileCheckpoint { id: string; run: string | null; phase: string; complete: boolean; created_at: string; }
export interface CheckpointList { enabled: boolean; checkpoints: FileCheckpoint[]; scope: string; }
export interface RestorePlan { id: string; target: string; changes: { path: string; action: string; conflict: boolean; diff: string }[]; skipped_large?: string[]; }
export interface BranchResult { session: string; draft: string | { text?: string; attachments?: { artifact_id: string; name?: string }[] }; }
export interface RestoreResult { status: string; error: string | null; completed: string[]; undo: string; }
export interface ModelOption { id: string; model: string; channel: string; protocol: string; efforts: string[]; default_effort: string | null; }
export interface WebSearchAccountConfig {
 id: string;
 label: string;
 enabled: boolean;
 api_base?: string;
 search_url?: string;
 fetch_url?: string;
 has_key: boolean;
 key_source?: 'file' | 'env' | 'none';
 endpoint_invalid?: boolean;
 key_masked: string;
 cooldown_reason?: string | null;
 cooldown_remaining_s?: number;
}
export interface WebSearchProviderConfig {
 enabled: boolean;
 api_base?: string;
 search_url?: string;
 fetch_url?: string;
 search_depth?: 'basic' | 'advanced';
 has_key: boolean;
 key_masked: string;
 configured_count: number;
 active_count: number;
 accounts: WebSearchAccountConfig[];
}
export interface WebSearchConfig {
 enabled: boolean;
 search_order: string[];
 fetch_order: string[];
 map_order: string[];
 allow_firecrawl_fallback: boolean;
 proxy?: string;
 proxy_has_auth?: boolean;
 revision?: string;
 tavily: WebSearchProviderConfig;
 tinyfish: WebSearchProviderConfig;
 firecrawl: WebSearchProviderConfig;
}
export interface BrowserBridgeStatus {
 dependencies_ok: boolean;
 missing_dependencies: string[];
 driver_started: boolean;
 connected: boolean;
 tabs_count: number;
 extension_dir: string;
 port?: number | null;
 ws_secret_path?: string | null;
 ws_secret_exists?: boolean | null;
 extension_version?: string | null;
 expected_extension_version?: string | null;
 extension_update_required?: boolean | null;
 last_auth_error?: string | null;
}
export interface WebSearchTestResult {
 ok: boolean;
 provider: string;
 account_id?: string | null;
 account_used?: string | null;
 mode: 'search' | 'fetch' | 'map';
 elapsed_ms: number;
 count?: number;
 chars?: number;
 error?: string | null;
}
export interface ModelSettings { models: ModelOption[]; default_profile: string; session_models?: string[]; }
export type ApprovalMode = 'trusted' | 'auto';
export type FileScope = 'workspace' | 'trusted_paths' | 'full';
export type ContextProfile = 'compact' | 'balanced' | 'extended';
export interface DesktopFeatures {
 automation?: boolean;
 workbench?: boolean;
 projects?: boolean;
 skills?: boolean;
 codegraph?: boolean;
}
export interface RuntimeOptions {
 enable_file_writes: boolean;
 enable_code_run: boolean;
 enable_web: boolean;
 enable_gui: boolean;
 subagent_host_execute?: boolean;
 auto_project_rules?: boolean;
 enable_automation?: boolean;
 enable_workbench?: boolean;
 enable_projects?: boolean;
 enable_skills?: boolean;
 enable_codegraph_plugin?: boolean;
 default_approval_mode: ApprovalMode;
 default_subagent_mode?: SubagentMode;
 default_subagent_model?: string | null;
 file_scope: FileScope;
 trusted_paths: string[];
}
export interface CatalogModelSummary {
 channel: string;
 model_id: string;
 name?: string | null;
 context_window?: number | null;
 max_tokens?: number | null;
 vision?: boolean | null;
 last_status?: 'seen' | 'not_seen' | string;
 configured?: boolean;
 profiles?: string[];
}
export interface ChannelCatalogSummary {
 state: 'missing' | 'complete' | 'stale' | string;
 refreshed_at?: string | null;
 last_error?: { kind?: string; message?: string } | null;
 live_models: CatalogModelSummary[];
 absent_models: CatalogModelSummary[];
}
export interface ModelConfiguration {
 revision: string;
 channels: Record<string, { base_url: string; driver?: string; connect_timeout?: number; credential_configured: boolean; credential_source?: 'vault' | 'plaintext' | 'none'; credential_ref?: string }>;
 models: { models?: Record<string, Record<string, any>>; tags?: Record<string, string[]>; defaults?: Record<string, any> };
 settings: Record<string, any>;
 catalog?: Record<string, ChannelCatalogSummary>;
 synced_sessions?: number;
}
export interface ModelSelection { profile: string; effort?: string | null; }
export interface CodeGraphEligibility {
 tier: 'non_code' | 'small' | 'recommended' | 'large';
 source_files: number;
 source_files_capped: boolean;
 languages: string[];
 recommended: boolean;
 allowed: boolean;
 min_source_files: number;
 reason: string;
}
export interface CodeGraphStatus {
 enabled: boolean;
 state: 'off' | 'not_built' | 'checking' | 'building' | 'updating' | 'ready' | 'stale' | 'failed';
 has_index?: boolean;
 eligibility?: CodeGraphEligibility;
 files?: number;
 bytes?: number;
 updated_at?: string;
 writer_source?: 'managed' | 'system';
 error?: string | null;
}
export interface Session { id: string; workspace: string; workspace_kind?: 'directory' | 'scratch' | 'retained'; title?: string | null; created_at: string; updated_at?: string; task_preview?: string; status?: string; model_profile?: string; pinned_at?: string | null; skeletonized_at?: string | null; }
export interface DeletedSessionItem {
 id: string;
 workspace: string;
 workspace_kind: string;
 created_at: string;
 deleted_at: string;
 message_count: number;
 child_session_count: number;
 estimated_bytes: number;
 title?: string | null;
 workspace_name?: string | null;
 task_preview?: string | null;
 skeletonized_at?: string | null;
}
export interface ArtifactInfo { index: number; path: string; title: string; role: string; state: string; kind: string; bytes?: number; openable: boolean; }
export interface ArtifactPreview { kind: string; text?: string; url?: string; warnings?: string[]; }
export interface Message { created_at?: string | null; id: number; run: string; role: string; content: unknown; interrupted: boolean; }
export interface Call { id: string; message_seq: number | null; ordinal: number; intent_seq?: number; result_seq?: number; provider_call_id: string; run_id: string; tool_name: string; state: string; effect?: string; args_json: string; result_json?: string; }
export type StepStatus = 'pending' | 'in_progress' | 'done' | 'skipped' | 'failed';
export interface RunStepItem { title: string; status: StepStatus; }
export interface Run { id: string; status: string; end_reason?: string }
export interface Projection { messages: Message[]; runs: Run[]; calls: Call[]; run_steps?: Record<string, RunStepItem[]> }
export interface HistoryPage extends Projection { history: { before: number | null; has_more: boolean } }
export type SyncPage = { reset: true } | (Omit<Snapshot, "cursor" | "history"> & { reset: false; from_cursor: number; next_cursor: number; has_more: boolean });
export interface MaintenanceWarning { seq: number; diagnostic: { category: string; stage: string; retryable: boolean; elapsed: number; code?: string }; published_since: boolean }
 export interface TaskMaintenance {
 task_id: string; run_id: string; checkpoint: Record<string, string> | null;
 checkpoint_run: string | null; source_through_seq: number | null;
 needs_refresh: boolean | null; refresh_basis: string;
 ledger: null | {path: string; evidence: string; run_id: string; verification: string;
  observation: null | {status: string; bytes: number | null; sha256: string | null; observed_at: string | null}};
}
export interface RecoveryStatus {
 task?: TaskMaintenance | null;
 unresolved_reviews?: string[];
 latest_run: null | { id: string; status: string; end_reason?: string | null; review_resolved?: boolean; outcome?: { status?: string; source?: string; content?: { status?: string; file_verification?: { files?: { status: string }[] } } } | null };
 inputs: { accepted: number; applied: number; queued: number; rejected: number; pending: { id: string; kind: string; state: string; run_id: string | null; accepted_seq: number }[]; has_more: boolean };
 unknown_calls: { count: number; items: { id: string; tool_name: string; state: string; effect: string; run_id: string }[]; has_more: boolean };
 approvals: { count: number; items: { id: string; state: string; tool_name: string; call_state: string; run_id: string }[]; has_more: boolean };
 note: { version: number; through_seq: number; trimmed_seq: number; newer_messages: number; latest_event_seq: number; live_diagnostic: null | { building: boolean; publication?: string | null; deferrals: number; input_estimate?: number | null; prepare?: number | null; trigger?: number | null; target?: number | null; profile?: string | null; meter_scale?: number | null } };
}
export interface LiveProgress { run_id: string; request_id?: string; call_id?: string; phase: 'model' | 'retry' | 'tool' | 'approval' | 'maintenance'; label?: string; text: string; thinking?: string; tool?: string; truncated?: boolean; retry?: number; delay?: number; }
export type SubagentMode = 'off' | 'auto';
export type SubagentBaseRole = 'research' | 'general';
export interface SubagentScenario {
 id: string;
 name: string;
 base: SubagentBaseRole;
 enabled: boolean;
 when: string;
 prompt: string;
 model: string | null;
}
export interface SubagentScenariosState {
 scenarios: SubagentScenario[];
 customized: boolean;
 corrupted?: boolean;
 error?: string | null;
 defaults: SubagentScenario[];
 limits: {
  max_scenarios: number;
  max_id_len: number;
  max_name_len: number;
  max_when_len: number;
  max_prompt_len: number;
 };
}
export interface SubagentChild {
 id: string;
 origin_call_id?: string | null;
 parent_run: string;
 task: string;
 summary?: string | null;
 role?: SubagentBaseRole | string;
 scenario?: string | null;
 scenario_name?: string | null;
 mode?: string;
 model?: string | null;
 attempts?: number;
 steps?: number;
 elapsed_seconds?: number | null;
 status: string;
 end_reason?: string | null;
 error?: string | null;
 active: boolean;
 live?: LiveProgress | null;
 usage?: { input_tokens: number; output_tokens: number; total_tokens: number } | null;
 report: string | null;
 approval?: Snapshot["approval"];
 questions?: {id: string; envelope_id: string; text: string; options: {id: string; label: string}[]}[];
}
export interface SubagentState {
 mode: SubagentMode;
 follow_main?: boolean;
 explicit_follow_main?: boolean;
 default_model?: string | null;
 global_default_model?: string | null;
 selection: { profile: string; model: string } | null;
 children: SubagentChild[];
}
export interface ProjectInfo { id: string; version: number; goal: string; criteria: string[]; constraints: string; control: string; workspace: string; }
export interface ProjectDelivery { missing_artifacts: string[]; pending_reviews: string[]; rework: string[]; stale_acceptance: string[]; validation_current: boolean; ready_to_deliver: boolean; next_actions: {item: string | null; next_step: string}[]; }
export interface ProjectSummary { project: ProjectInfo; ready: {id: string; goal: string; next_step: string}[]; active_attempts: {id: string; item: string; owner: string; state: string; execution_settled?: boolean}[]; blocked: {id: string; reason: string; next_step: string}[]; awaiting_review: string[]; completed: string[]; unfinished: string[]; reviews: {item: string; decision: string; reason: string}[]; delivery?: ProjectDelivery; }
export interface SessionUsage extends UsageCounts {
 steps: number; input_reported_steps: number; output_reported_steps: number; total_reported_steps: number;
 estimated_cost?: number; cost_currency?: string; cost_reported_steps?: number; cost_by_currency?: Record<string, number>;
}
export interface ApprovalDisplay {
 title: string;
 action_label: string;
 risk_level: 'high' | 'medium' | 'low';
 risk_label: string;
 route_label: string;
 why: string;
 consequence: string;
 facts: { label: string; value: string }[];
 detail_kind: 'script' | 'diff' | 'json';
 detail_label: string;
 detail_text: string;
 tool: string;
}
export interface Snapshot { usage?: SessionUsage; project?: ProjectSummary | null; subagents?: SubagentState; approval_mode?: ApprovalMode; file_scope?: FileScope; trusted_paths_count?: number; live?: LiveProgress | null; recovery?: RecoveryStatus; maintenance_warning?: MaintenanceWarning | null; history: HistoryPage["history"]; cursor: number; session: Session; model_selection: ModelSelection | null; messages: Message[]; calls: Call[]; runs: { id: string; status: string; end_reason?: string }[]; run_steps?: Record<string, RunStepItem[]>; busy: boolean; queued_count: number; question: null | { id: string; text: string; options: {id: string; label: string}[] }; approval: null | {id: string; snapshot: {tool: string; version?: string; arguments: unknown; preview?: unknown}; decision?: boolean | null; session_grant_key?: string | null; session_grant_label?: string | null; assessment?: {summary: string; reason: string; risk: string; route: string} | null; display?: ApprovalDisplay | null}; error?: string; }
export interface MemoryEntrySummary {
 id: string; kind: 'fact' | 'preference' | 'playbook' | 'project'; scope: string;
 title: string; summary: string; tags: string[]; aliases?: string[]; pinned?: boolean;
 basis: 'user' | 'verified' | 'inferred'; basis_note?: string;
 validity_check?: string; valid_until?: string; applicability?: 'active' | 'recheck' | 'expired';
 workspace_name?: string; superseded_by?: string;
 archived: boolean; updated_at: string; sha256: string;
 hit_count?: number; last_used_at?: string;
 body?: string; snippet?: string;
}
export interface MemoryEntryDetail extends MemoryEntrySummary {
 body: string; found?: boolean; error?: string; archived_at?: string; archive_reason?: string;
}
export interface MemorySimilarItem {
 id: string; kind: string; scope: string; title: string; summary: string; sha256: string;
}
export interface MemoryJournalItem {
 op_id: string; timestamp: string; actor: string; action: string;
 id: string; title: string; scope: string; reason: string;
 before_sha256: string | null; after_sha256: string | null;
 reverts_op_id: string | null; can_undo: boolean; diff: string;
}
export interface MemoryHealth {
 root: string; index_path: string; active_count: number; archived_count: number;
 pinned_count?: number; pinned_limit?: number;
 by_kind: Record<string, number>; by_scope: Record<string, number>;
 workspaces?: Record<string, string>;
 soft_limit: number; catalog_cap: number; consider_tidy: boolean;
 body_limits?: Record<string, number>;
 soft_token_targets?: Record<string, number>;
 soft_pinned_token_target?: number;
 legacy_files: string[]; warnings: string[];
 near_limit: { id: string; chars: number; limit: number }[];
 over_soft_target?: { id: string; tokens: number; target: number; chars: number; kind: string }[];
 expired_entries?: { id: string; title: string; valid_until: string }[];
 recheck_entries?: { id: string; title: string; validity_check: string }[];
 stale_unused?: { id: string; title: string; updated_at: string }[];
 possible_duplicates: { a: string; b: string; titles: string[]; similarity: number }[];
 journal_ops?: number;
}
export interface MemoryListResult {
 entries: MemoryEntrySummary[]; health: MemoryHealth | null;
 workspace: string | null; warning: string;
}
export interface MemoryMigrateResult {
 applied: boolean; backup_dir: string; legacy_files: string[]; retired_meta_files: string[];
 planned: { id: string; kind: string; scope: string; title: string; summary: string; source: string; bytes: number }[];
}
export interface SidebarData {
 text?: string; warning?: string; read_only?: boolean;
 entries?: MemoryEntrySummary[]; health?: MemoryHealth;
 steps?: number; reported_steps?: number; cached_tokens?: number; cache_input_tokens?: number; cache_reported_steps?: number; samples?: UsageSample[]; prompt_tokens?: number; completion_tokens?: number; total_tokens?: number;
 history?: (UsageCounts & { run: string; session: string; date: string; workspace: string; steps: number; reported_steps: number; prompt_tokens: number; completion_tokens: number; total_tokens: number; estimated_cost?: number; cost_currency?: string })[];
 personas?: { id: string; name: string; description: string; source: string; error?: string }[];
 tools?: { name: string; description: string; version: string }[]; tools_loaded?: boolean; session?: string | null;
}
export interface CredentialFieldHistory { version: number; saved_at: string; replaced_at: string }
export interface CredentialField { label?: string; name: string; header: string; prefix: string; env_var?: string; sensitive?: boolean; reference?: string; value?: string; version?: number; updated_at?: string; history?: CredentialFieldHistory[] }
export interface CredentialCard { website?: string; kind?: 'login' | 'api_key' | 'key_pair' | 'custom'; tags?: string[]; notes?: string; name: string; title: string; endpoint: string; method: string; enabled: boolean; fields: CredentialField[] }
export interface CredentialStatus { initialized: boolean; locked: boolean; idle_seconds: number; remember_supported?: boolean; remembered?: boolean; presets: string[]; cards: CredentialCard[] }
export interface CredentialAuditEntry { ts: string; action: string; outcome: 'ok' | 'denied' | 'error'; actor: string; service: string; references: string[]; session_id: string; run_id: string; call_id: string; detail: string }
export interface CredentialBackupResult { filename: string; size: number; sha256: string; format: string; path?: string; content_base64?: string }
export interface CredentialMigrateResult { channel: string; reference: string; config: ModelConfiguration; vault: CredentialStatus }
export interface WorkbenchRoom { id: string; title: string; workspace: string; provider_session: string | null; native_session: string | null; assistant: number }
export interface WorkbenchState {
 rooms: WorkbenchRoom[]; room?: WorkbenchRoom; status?: string; handoff_pending?: boolean;
 events?: {seq: number; kind: string; payload: Record<string, unknown>}[];
 tasks?: {id: string; prompt: string; session: string | null; status: string; provider_session: string | null}[];
 permissions?: {id: string; title: string; options: {optionId: string; name: string; kind?: string}[]}[];
}
let bridgeFailure = '';
const bridgeListeners = new Set<(failure: string) => void>();
export function onBridgeClosed(listener: (failure: string) => void): () => void {
 bridgeListeners.add(listener);
 if (bridgeFailure) listener(bridgeFailure);
 return () => { bridgeListeners.delete(listener); };
}
export function bridgeClosed(): boolean { return !!bridgeFailure; }
// Only render known startup codes. Never display raw bridge errors or stderr.
export function startupFailureNotice(reason: string): string {
 switch (reason) {
  case 'bridge_closed: startup/root': return '后台启动失败：未找到 NOVA 源码。请检查 NOVA_ROOT 是否指向包含 src/nova/desktop.py 的目录，然后重新打开应用。';
  case 'bridge_closed: startup/data': return '后台启动失败：无法解析数据目录。请检查 NOVA_DATA_DIR 和 .nova-data-dir，然后重新打开应用。';
  case 'bridge_closed: startup/python': return '后台启动失败：无法启动 Python。请检查 NOVA_PYTHON 是否指向可运行的 Python 解释器，然后重新打开应用。';
  case 'bridge_closed: startup/home_locked': return '后台启动失败：无法锁定数据目录。请先关闭使用同一数据目录的 NOVA 实例，检查目录权限后重新打开应用。';
  case 'bridge_closed: startup/backend': return '后台启动失败：Python 服务在握手前退出。请检查数据目录下的 runtime/desktop-stderr.log，修复后重新打开应用。';
  default: return '';
 }
}
export function markBridgeClosed(reason: string): void {
 const message = reason.startsWith('bridge_closed:') ? reason : `bridge_closed: ${reason}`;
 if (bridgeFailure) return;
 bridgeFailure = message;
 bridgeListeners.forEach(listener => listener(message));
}
export function textOf(content: unknown): string {
 if (typeof content === 'string') return content;
 if (!content || typeof content !== 'object') return '';
 const value = content as Record<string, unknown>;
 return typeof value.text === 'string' ? value.text : typeof value.content === 'string' ? value.content : '';
}

export { pickImages, pickDirectory };
