/** Pure UI formatting & error-mapping helpers for NOVA Model Config Cloud Sync (NVMS1). */
import type {
  InspectSyncStatusOutput,
  SyncBundleDiffView,
} from '../../generated/bridgeContract';
import { isNovaBridgeError } from '../../bridge';

export type ModelSyncAction = 'inspect' | 'upload' | 'fetch';

export const MODEL_SYNC_CONFIRM = {
  upload: {
    title: '将本机模型配置上传到云端？',
    message:
      '本机 channels.toml / models.toml / settings.toml 将通过 AES-256-GCM 端到端加密上传，替换云端当前版本。其他设备随后可下载此配置。',
    confirmText: '确认加密上传',
  },
  fetch: {
    title: '用云端配置替换本机模型配置？',
    message:
      '下载后将原子替换本机三份模型配置文件，现有配置会自动备份到 state/model-sync-backups 目录。本机尚未上传的修改不会保留在当前配置中。',
    confirmText: '下载并替换本机',
  },
} as const;

export function formatSyncKeySourceLabel(source?: string | null): string {
  switch (source) {
    case 'env':
      return '环境变量覆盖';
    case 'wincred':
      return 'Windows 凭据管理器';
    default:
      return '未配置';
  }
}

export function formatSyncStateLabel(status?: Pick<InspectSyncStatusOutput, 'state'> | null): string {
  switch (status?.state) {
    case 'in_sync':
      return '已与云端同步';
    case 'remote_newer':
      return '云端有新版本';
    case 'local_ahead':
      return '本机有未上传修改';
    case 'diverged':
      return '云端与本机存在差异';
    case 'remote_empty':
      return '云端尚无配置（空槽位）';
    case 'local_missing':
      return '本机模型配置缺失';
    default:
      return '尚未检查';
  }
}

export function formatSyncOverview(status: InspectSyncStatusOutput): string {
  const lines: string[] = [`状态：${formatSyncStateLabel(status)}`];
  if (status.remote_meta) {
    const parts = [`云端版本：v${status.remote_meta.version}`];
    if (status.remote_meta.device) parts.push(`来源 ${status.remote_meta.device}`);
    if (status.remote_meta.ts) {
      const ts = new Date(status.remote_meta.ts);
      parts.push(Number.isNaN(ts.getTime()) ? status.remote_meta.ts : ts.toLocaleString('zh-CN', { hour12: false }));
    }
    lines.push(parts.join(' · '));
  }
  if (status.origin || status.latency_ms) {
    lines.push(`链路：直连${status.origin ? `（${status.origin}）` : ''} · ${status.latency_ms} ms`);
  }
  return lines.join('\n');
}

export function formatSyncBundleDiff(diff?: SyncBundleDiffView | null): string {
  if (!diff) return '';
  const lines: string[] = [];

  for (const ch of (diff.channels_added ?? []).slice(0, 6)) {
    lines.push(`+ 新增渠道：${ch.id}${ch.detail ? ` (${ch.detail})` : ''}`);
  }
  for (const ch of (diff.channels_modified ?? []).slice(0, 6)) {
    const fields = ch.changed_fields?.length ? `：改了 ${ch.changed_fields.join(', ')}` : '';
    lines.push(`~ 修改渠道：${ch.id}${fields}`);
  }
  for (const ch of (diff.channels_removed ?? []).slice(0, 6)) {
    lines.push(`- 移除渠道：${ch.id}`);
  }

  for (const m of (diff.models_added ?? []).slice(0, 8)) {
    const tail = m.model_id && m.model_id !== m.id ? ` [${m.model_id}]` : '';
    lines.push(`+ 新增模型：${m.id}${tail}${m.channel ? ` · ${m.channel}` : ''}`);
  }
  if ((diff.models_added?.length ?? 0) > 8) {
    lines.push(`+ 其余 ${diff.models_added.length - 8} 个新增模型…`);
  }

  for (const m of (diff.models_modified ?? []).slice(0, 8)) {
    const fields = m.changed_fields?.length ? `：改了 ${m.changed_fields.join(', ')}` : '';
    lines.push(`~ 修改模型：${m.id}${fields}`);
  }
  if ((diff.models_modified?.length ?? 0) > 8) {
    lines.push(`~ 其余 ${diff.models_modified.length - 8} 个修改模型…`);
  }

  for (const m of (diff.models_removed ?? []).slice(0, 8)) {
    lines.push(`- 移除模型：${m.id}${m.channel ? ` · ${m.channel}` : ''}`);
  }
  if ((diff.models_removed?.length ?? 0) > 8) {
    lines.push(`- 其余 ${diff.models_removed.length - 8} 个移除模型…`);
  }

  if (diff.order_changed) {
    lines.push('~ 调整了模型或渠道排列顺序');
  }
  for (const item of diff.routing_changed ?? []) {
    lines.push(`~ 修改策略：${item}`);
  }

  if (lines.length === 0) {
    return '模型配置结构无增删改（仅格式或注释差异）。';
  }
  if (diff.unchanged_models > 0) {
    lines.push(`（另有 ${diff.unchanged_models} 个模型配置未变化）`);
  }
  return lines.join('\n');
}

export function describeSyncFailure(
  action: ModelSyncAction,
  error: unknown,
): { title: string; message: string; detail: string; needsSetup?: boolean } {
  const code = isNovaBridgeError(error) ? error.code : '';
  const syncCode = isNovaBridgeError(error) && typeof error.details?.sync_error === 'string'
    ? error.details.sync_error
    : code.replace(/^model_sync\//, '');
  const reqId = isNovaBridgeError(error) && typeof error.details?.request_id === 'string'
    ? error.details.request_id
    : '';
  const rawMessage = error instanceof Error ? error.message : String(error);
  const detail = reqId ? `${rawMessage}\n\n请求编号（X-Request-ID）：${reqId}` : rawMessage;

  if (syncCode === 'sync_url_not_configured' || syncCode === 'sync_key_not_configured') {
    return {
      title: '尚未配置模型同步',
      message: '请先前往「设置 → 模型同步」填写同步服务域名与只读同步密钥（或直接粘贴接入码）。',
      detail,
      needsSetup: true,
    };
  }
  if (syncCode === 'sync_write_key_not_configured') {
    return {
      title: '当前设备为只读模式',
      message: '未配置高级上传口令，禁止覆盖云端配置。如需发布，请在「设置 → 模型同步」填写上传口令。',
      detail,
      needsSetup: true,
    };
  }
  if (syncCode === 'sync_conflict') {
    return {
      title: '云端配置已被其他设备更新',
      message: '另一台设备刚刚上传了新版本，本次上传已自动拦截（HTTP 412 / 冲突检测）。请先点击「对比云端」查看差异。',
      detail,
    };
  }
  if (syncCode === 'sync_write_unconfirmed') {
    return {
      title: '上传结果暂未确认',
      message: '云端可能已收到这份配置。请勿立即重复上传，请先点「对比云端」核对是否已更新。',
      detail,
    };
  }
  if (syncCode === 'sync_auth_failed') {
    return {
      title: '上传口令认证失败',
      message: '请确认「设置 → 模型同步」中的高级上传口令与服务端一致。',
      detail,
    };
  }
  if (syncCode === 'sync_decrypt_failed') {
    return {
      title: '云端配置解密校验失败',
      message: '请确认本机与其他设备使用了相同的只读同步密钥。',
      detail,
    };
  }
  if (syncCode === 'sync_remote_not_found') {
    return {
      title: '云端尚无 NOVA 模型配置',
      message: '当前云端槽位为空（404），请先在主设备点击「上传到云端」发布首份配置。',
      detail,
    };
  }
  if (syncCode === 'sync_tls_error') {
    return {
      title: 'TLS 安全连接校验失败',
      message: '无法验证同步服务的 HTTPS 证书，请检查系统时间或同步服务域名。',
      detail,
    };
  }
  const title = action === 'upload'
    ? '暂时未能完成上传'
    : action === 'fetch'
      ? '暂时未能完成下载'
      : '未能检查云端状态';
  return { title, message: rawMessage, detail };
}
