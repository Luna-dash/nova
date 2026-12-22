import { useEffect, useState } from 'react';
import type { CodeGraphStatus } from '../../api';
import { getBridgeClient } from '../../bridge';

const labels: Record<CodeGraphStatus['state'], string> = {
 off: '未初始化', not_built: '未构建', checking: '检查中', building: '构建中', updating: '更新中',
 ready: '已就绪', stale: '待更新', failed: '索引不可用',
};
const errors: Record<string, string> = {
 writer_missing: '未找到可用的 CodeGraph 引擎。请前往「设置 → 权限与运行 → 外置扩展服务」一键安装，或导入本地压缩包。',
 writer_version: '写入器版本不兼容，需要 CodeGraph 1.6.x。',
 index_incompatible: '已有索引不兼容，NOVA 不会覆盖它。',
 index_busy_or_unsafe: '索引正在被其他程序写入，或索引路径不安全。',
 workspace_not_allowed: '此工作目录不允许创建索引。',
 workspace_too_large: '工作目录过大，未完成变更检查。',
 workspace_too_small: '当前目录源码规模较小，直接文本搜索更快，不开放代码图索引。',
};

export function shouldShowCodeGraph(status: CodeGraphStatus | null): boolean {
 if (!status) return false;
 if (status.enabled || status.has_index) return true;
 if (status.eligibility && !status.eligibility.allowed) return false;
 return true;
}

export function codeGraphInitLabel(status: CodeGraphStatus): string {
 if (status.enabled) return '关闭索引';
 return status.eligibility?.tier === 'large' ? '确认初始化索引' : '手动初始化索引';
}

export function ProjectCodeGraph({
 session,
 disconnected,
 variant = 'card',
}: {
 session: string;
 disconnected: boolean;
 variant?: 'card' | 'section';
}) {
 const [status, setStatus] = useState<CodeGraphStatus | null>(null);
 const [pending, setPending] = useState(false);
 const [error, setError] = useState('');
 const client = getBridgeClient();
 useEffect(() => {
  if (disconnected || pending) return;
  let live = true;
  async function load(initial: boolean) {
   try {
    const res = await client.call('codegraph.status', { session, check: initial });
    if (!live) return;
    setStatus((res.status as unknown as CodeGraphStatus | null) ?? null);
    setError('');
   } catch (e) {
    if (live) setError(e instanceof Error ? e.message : String(e));
   }
  }
  void load(true);
  const unsub = client.subscribe({
   onEvent: evt => {
    if (evt.topic === 'codegraph') void load(false);
   },
   onResync: () => { void load(false); },
  });
  return () => { live = false; unsub(); };
 }, [client, session, disconnected, pending]);

 if (!error && !shouldShowCodeGraph(status)) {
  return null;
 }

 async function apply(refresh: boolean) {
  if (!status || pending) return;
  setPending(true);
  setError('');
  try {
   const res = refresh
    ? await client.call('codegraph.refresh', { session })
    : await client.call('codegraph.set_enabled', { session, enabled: !status.enabled });
   setStatus((res.status as unknown as CodeGraphStatus | null) ?? null);
  } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  finally { setPending(false); }
 }
 const updating = status && ['checking', 'building', 'updating'].includes(status.state);
 const issue = error || (status?.error ? errors[status.error] || `本地索引操作失败（${status.error}）。` : '');
 const elig = status?.eligibility;
 const scaleSummary = elig && elig.source_files > 0
  ? `约 ${elig.source_files}${elig.source_files_capped ? '+' : ''} 个源码文件${elig.languages.length ? ` · ${elig.languages.join(' / ')}` : ''}`
  : '';
 const card = <div className="rounded-[10px] border border-hairline bg-well/60 p-2.5 shadow-[var(--shadow-well)]">
  <div className="flex flex-wrap items-center gap-2">
   <strong>代码索引 · CodeGraph</strong>
   <span role="status" className="text-ink-soft">{disconnected ? '连接已断开' : status ? labels[status.state] : '状态未知'}</span>
   {status && <button type="button" className="btn btn-secondary h-6 px-2 text-[11px]" disabled={pending || disconnected} aria-pressed={status.enabled}
    onClick={() => void apply(false)}>{codeGraphInitLabel(status)}</button>}
   {status?.enabled && <button type="button" className="btn btn-secondary h-6 px-2 text-[11px]" disabled={pending || disconnected || !!updating}
    onClick={() => void apply(true)}>立即刷新</button>}
  </div>
  {status && !status.enabled ? (
   <p className="mt-1 text-ink-soft">
    {scaleSummary ? `${scaleSummary}。` : ''}{elig?.reason || '可手动初始化代码图以加速跨文件符号导航。'}
   </p>
  ) : (
   <p className="mt-1 text-ink-soft">就绪后，当前工作区会话与子代理可只读使用代码导航；每轮文件变更后将自动后台同步。关闭不会删除索引。</p>
  )}
  {status?.files !== undefined && status.bytes !== undefined && <p className="mt-0.5 tabular-nums text-ink-soft">{status.files} 个文件 · {(status.bytes / 1048576).toFixed(1)} MiB
   {status.writer_source && ` · ${status.writer_source === 'managed' ? '托管版' : '系统 PATH'}`}
   {status.updated_at && ` · ${new Date(status.updated_at).toLocaleString()}`}</p>}
  {issue && <p role="alert" className="mt-1 text-danger">{issue}</p>}
 </div>;
 if (variant === 'section') {
  return <section aria-label="工作区代码索引" className="space-y-2 rounded-[12px] border border-hairline bg-panel p-3.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
   {card}
  </section>;
 }
 return card;
}
