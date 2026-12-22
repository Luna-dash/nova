import { useEffect, useState } from 'react';
import { Plus, ShieldCheck, ICON_STROKE_WIDTH } from '../ui/icons.ts';
import type { CredentialAuditEntry, CredentialCard, CredentialStatus } from '../../api';
import { getBridgeClient, useDomainStore } from '../../bridge';
import { getCredentialsStore } from '../../bridge/stores';

type Kind = NonNullable<CredentialCard['kind']>;
const kinds: Record<Kind, string> = {login: '账号密码', api_key: 'API Key', key_pair: '双密钥', custom: '自定义'};
const labels: Record<string, string> = {username: '账号', password: '密码', api_key: 'API Key', access_key: 'Access Key', secret_key: 'Secret Key'};
const auditActionLabels: Record<string, string> = {
 code_run_bind: '脚本注入',
 credential_request: '固定请求',
 model_channel: '模型渠道',
 vault_unlock: '解锁保险库',
 vault_lock: '锁定保险库',
 card_save: '保存凭证',
 card_delete: '删除凭证',
 field_rollback: '版本回滚',
 vault_backup: '加密备份',
 channel_migrate: '渠道迁移',
};
const auditOutcomeLabels: Record<CredentialAuditEntry['outcome'], string> = {
 ok: '成功',
 denied: '拒绝',
 error: '错误',
};
const idleChoices: { seconds: number; label: string }[] = [
 {seconds: 900, label: '15分钟'},
 {seconds: 3600, label: '1小时'},
 {seconds: 14400, label: '4小时'},
 {seconds: 0, label: '运行期间不锁'},
];
export const templateFields = (kind: Kind): CredentialCard['fields'] =>
 (kind === 'login' ? ['username', 'password'] : kind === 'api_key' ? ['api_key'] : kind === 'key_pair' ? ['access_key', 'secret_key'] : ['field_1'])
 .map(name => ({
  name,
  label: labels[name] ?? '',
  value: '',
  header: '',
  prefix: '',
  env_var: '',
  sensitive: true,
 }));
const emptyCard = (): CredentialCard => ({
 name: '',
 title: '',
 website: '',
 kind: 'login',
 tags: [],
 notes: '',
 endpoint: '',
 method: 'GET',
 enabled: false,
 fields: templateFields('login'),
});
const input = 'tool-field';
const btnPrimary = 'btn btn-primary';
const btnSecondary = 'btn btn-secondary';
const btnDanger = 'btn tool-btn-danger-outline';
const siteName = (card: CredentialCard) => {
 try { return new URL(card.website || card.endpoint).host; } catch { return '未设置网址'; }
};
const normalizeWebsite = (raw: string) => {
 const trimmed = raw.trim();
 if (!trimmed) return '';
 return /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed) ? trimmed : `https://${trimmed}`;
};
const formatIdle = (seconds: number) => {
 if (seconds <= 0) return '运行期间不自动锁';
 if (seconds % 3600 === 0) return `闲置 ${seconds / 3600} 小时自动锁`;
 return `闲置 ${Math.round(seconds / 60)} 分钟自动锁`;
};
const formatAuditTime = (iso: string) => {
 if (!iso) return '';
 try {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString('zh-CN', {hour12: false});
 } catch { return iso; }
};
const triggerBase64Download = (filename: string, base64: string) => {
 if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function' || typeof atob !== 'function') return false;
 try {
  const raw = atob(base64);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  const blob = new Blob([bytes], {type: 'application/octet-stream'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
 } catch { return false; }
};

export function CredentialToolbox() {
 const client = getBridgeClient();
 const credStore = getCredentialsStore();
 const credSnap = useDomainStore(credStore);
 const status = credSnap.view;
 const [password, setPassword] = useState('');
 const [confirmation, setConfirmation] = useState('');
 const [rememberOnUnlock, setRememberOnUnlock] = useState(true);
 const [draft, setDraft] = useState<CredentialCard | null>(null);
 const [tagsInput, setTagsInput] = useState('');
 const [editing, setEditing] = useState(false);
 const [deleting, setDeleting] = useState<string | null>(null);
 const [busy, setBusy] = useState(false);
 const [error, setError] = useState('');
 const [notice, setNotice] = useState('');
 const [showAudit, setShowAudit] = useState(false);
 const [auditEntries, setAuditEntries] = useState<CredentialAuditEntry[]>([]);
 const [historyCard, setHistoryCard] = useState<string | null>(null);
 useEffect(() => {
  if (credSnap.error) setError(credSnap.error.message);
 }, [credSnap.error]);
 useEffect(() => {
  if (status?.locked) {
   setDraft(null); setDeleting(null); setHistoryCard(null); setShowAudit(false); setPassword(''); setConfirmation('');
  }
 }, [status?.locked]);
 const run = async (action: () => Promise<unknown>, success = '') => {
  setBusy(true); setError(''); setNotice('');
  try {
   const next = await action() as CredentialStatus;
   credStore.acceptView(next);
   setNotice(success);
   return true;
  }
  catch (err) { setError(err instanceof Error ? err.message : String(err)); return false; }
  finally { setBusy(false); }
 };
 const loadAudit = async () => {
  setBusy(true); setError('');
  try {
   const res = await client.call('credentials.audit', {limit: 50});
   setAuditEntries((res.entries ?? []) as unknown as CredentialAuditEntry[]);
  } catch (err) { setError(err instanceof Error ? err.message : String(err)); }
  finally { setBusy(false); }
 };
 const toggleAudit = async () => {
  const next = !showAudit;
  setShowAudit(next);
  if (next) await loadAudit();
 };
 const exportBackup = async () => {
  setBusy(true); setError(''); setNotice('');
  try {
   const res = await client.call('credentials.backup', {save_local: true});
   if (res.content_base64) triggerBase64Download(res.filename, res.content_base64);
   const location = res.path ? `（已同时备份至 ${res.path}）` : '';
   setNotice(`已导出加密备份 ${res.filename} · SHA-256 ${res.sha256.slice(0, 12)}${location}，仍需主密码解密`);
  } catch (err) { setError(err instanceof Error ? err.message : String(err)); }
  finally { setBusy(false); }
 };
 const rollbackField = async (cardName: string, fieldName: string, version: number) => {
  await run(() => client.call('credentials.rollback', {name: cardName, field: fieldName, version}), `已将 ${fieldName} 回滚至 v${version} 的值（当前旧值已自动保留到历史版本）`);
 };
 const unlock = async () => {
  if (!status?.initialized && password !== confirmation) { setError('两次主密码不一致'); return; }
  const value = password; setPassword(''); setConfirmation('');
  const payload: { password: string; create: boolean; remember?: boolean } = {password: value, create: !status?.initialized};
  if (status?.remember_supported) payload.remember = rememberOnUnlock;
  await run(() => client.call('credentials.unlock', payload));
 };
 const unlockRemembered = async () => {
  setPassword(''); setConfirmation('');
  await run(() => client.call('credentials.unlock', {use_remembered: true}), '已通过本机凭据管理器解锁');
 };
 const lock = async (forget = false) => {
  setDraft(null); setDeleting(null); setHistoryCard(null); setShowAudit(false); setAuditEntries([]); setPassword(''); setConfirmation('');
  await run(() => client.call('credentials.lock', forget ? {forget: true} : {}), forget ? '已锁定并清除本机记忆' : '');
 };
 const configure = async (patch: { idle_seconds?: number; remember?: boolean }, success: string) => {
  await run(() => client.call('credentials.configure', patch), success);
 };
 const save = async () => {
  if (!draft) return;
  const parsedTags = tagsInput.split(/[,，\s]+/).map(item => item.trim()).filter(Boolean);
  const card: CredentialCard = {
   ...draft,
   name: draft.name.trim(),
   website: normalizeWebsite(draft.website ?? ''),
   tags: parsedTags,
   notes: (draft.notes ?? '').trim(),
   fields: draft.fields.map(item => ({
    ...item,
    name: item.name.trim(),
    env_var: (item.env_var ?? '').trim(),
    sensitive: item.sensitive !== false,
   })),
  };
  setDraft({...card, fields: card.fields.map(field => ({...field, value: ''}))});
  if (await run(() => client.call('credentials.save', {card: card as unknown as Record<string, unknown>}), '凭证已加密保存')) setDraft(null);
 };
 const field = (index: number, values: Partial<CredentialCard['fields'][number]>) => {
  setDraft(current => current && ({...current, fields: current.fields.map((item, i) => i === index ? {...item, ...values} : item)}));
 };
 const start = (card?: CredentialCard) => {
  setError(''); setNotice(''); setDeleting(null); setEditing(Boolean(card));
  setTagsInput((card?.tags ?? []).join(', '));
  setDraft(card ? {
   ...card,
   website: card.website ?? card.endpoint,
   kind: card.kind ?? 'custom',
   tags: card.tags ?? [],
   notes: card.notes ?? '',
   fields: card.fields.map(f => ({...f, env_var: f.env_var ?? '', sensitive: f.sensitive !== false, value: ''})),
  } : emptyCard());
 };
 const addField = () => {
  if (!draft) return;
  let n = 1; while (draft.fields.some(f => f.name === `field_${n}`)) n++;
  setDraft({...draft, fields: [...draft.fields, {name: `field_${n}`, label: '', value: '', header: '', prefix: '', env_var: '', sensitive: true}]});
 };
 return <section aria-label="凭证工具箱" className="space-y-4 text-ink">
  <div className="tool-card tool-vault-status">
   <span className="tool-avatar"><ShieldCheck size={20} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true"/></span>
   <div className="min-w-0 flex-1">
    <h2>{!status ? '本地保险库' : status.locked ? '保险库已锁定' : '保险库已解锁'}</h2>
    <p>敏感值本地 AES-GCM 加密，不进入对话；{status ? formatIdle(status.idle_seconds) : '正在读取状态'}。</p>
   </div>
   <div className="flex flex-wrap gap-1.5">
    <span className="tool-badge">本地加密</span>
    {status?.remembered && <span className="tool-badge">本机自动解锁</span>}
   </div>
  </div>
  {error && <p role="alert" className="tool-notice tool-notice-danger">{error}</p>}
  {notice && <p role="status" className="tool-notice tool-notice-success">{notice}</p>}
  {!status ? <p role="status" className="text-sm text-ink-faint">正在读取保险库状态…</p> : status.locked ?
   <div className="tool-card tool-vault-unlock">
    <div>
     <h3>{status.initialized ? '解锁保险库' : '创建保险库'}</h3>
     <p>主密码遗忘无法恢复；请勿将凭证填入聊天。</p>
     {status.remembered && <div className="mt-3 flex flex-wrap gap-2">
      <button type="button" className={btnPrimary} disabled={busy} onClick={() => void unlockRemembered()}>使用本机记忆解锁</button>
      <button type="button" className={btnSecondary} disabled={busy} onClick={() => void configure({remember: false}, '已清除本机自动解锁记忆')}>清除本机记忆</button>
     </div>}
    </div>
    <form className="space-y-3" onSubmit={event => { event.preventDefault(); void unlock(); }}>
     <label className="block space-y-1.5 text-sm text-ink-soft"><span>主密码</span><input className={input} type="password" autoComplete={status.initialized ? 'current-password' : 'new-password'} value={password} onChange={e => setPassword(e.target.value)}/></label>
     {!status.initialized && <label className="block space-y-1.5 text-sm text-ink-soft"><span>确认主密码</span><input className={input} type="password" autoComplete="new-password" value={confirmation} onChange={e => setConfirmation(e.target.value)}/></label>}
     {status.remember_supported && <label className="flex cursor-pointer items-start gap-2 text-xs text-ink-soft"><input type="checkbox" className="tool-checkbox mt-0.5" checked={rememberOnUnlock} onChange={e => setRememberOnUnlock(e.target.checked)}/><span>记住到本机 Windows 凭据管理器（重启桌面与 CLI 自动解锁，仅当前系统用户可用）</span></label>}
     <button type="submit" className={btnPrimary} disabled={busy || password.length < (status.initialized ? 1 : 12)}>{status.initialized ? '解锁' : '创建保险库'}</button>
    </form>
   </div> : <>
    <div className="flex flex-wrap items-center justify-between gap-2">
     <span className="text-sm text-ink-faint tabular-nums">{status.cards.length} 个凭证</span>
     <div className="flex flex-wrap gap-2">
      <button type="button" className={btnPrimary} disabled={busy} onClick={() => start()}>添加凭证</button>
      <button type="button" className={btnSecondary} disabled={busy} onClick={() => void exportBackup()}>导出加密备份</button>
      <button type="button" className={btnSecondary} disabled={busy} onClick={() => void toggleAudit()}>{showAudit ? '收起审计日志' : '访问审计'}</button>
      <button type="button" className={btnSecondary} disabled={busy} onClick={() => void lock(false)}>立即锁定</button>
      {status.remembered && <button type="button" className={btnSecondary} disabled={busy} onClick={() => void lock(true)}>锁定并清除记忆</button>}
     </div>
    </div>
    {showAudit && <div className="tool-card space-y-2.5 p-4 text-xs" aria-label="凭证访问审计">
     <div className="flex items-center justify-between gap-2">
      <span className="font-medium text-ink">本地访问审计（仅记录元数据，不含密值）</span>
      <button type="button" className={`${btnSecondary} tool-btn-sm`} disabled={busy} onClick={() => void loadAudit()}>刷新审计</button>
     </div>
     {!auditEntries.length ? <p className="text-ink-faint">暂无审计记录。</p> : <div className="max-h-56 space-y-1.5 overflow-y-auto">
      {auditEntries.map((item, idx) => <div key={`${item.ts}-${idx}`} className="flex flex-wrap items-center justify-between gap-2 rounded-[8px] border border-hairline bg-well/25 px-2.5 py-1.5">
       <div className="flex flex-wrap items-center gap-1.5">
        <span className="tool-badge">{auditActionLabels[item.action] ?? item.action}</span>
        <span className={`tool-badge ${item.outcome === 'ok' ? '' : 'text-danger'}`}>{auditOutcomeLabels[item.outcome] ?? item.outcome}</span>
        {item.service && <code className="font-mono text-[11px] text-ink">{item.service}</code>}
        {item.references?.length > 0 && <code className="font-mono text-[11px] text-ink-faint">{item.references.join(', ')}</code>}
        {item.detail && <span className="text-ink-faint">· {item.detail}</span>}
       </div>
       <span className="tabular-nums text-[11px] text-ink-faint">{formatAuditTime(item.ts)}</span>
      </div>)}
     </div>}
    </div>}
    <div className="tool-card flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs text-ink-soft">
     <div className="flex flex-wrap items-center gap-1.5">
      <span className="text-ink-faint">自动锁定：</span>
      {idleChoices.map(choice => <button key={choice.seconds} type="button" disabled={busy} className={`btn tool-btn-sm ${status.idle_seconds === choice.seconds ? 'btn-primary' : 'btn-ghost'}`} onClick={() => void configure({idle_seconds: choice.seconds}, `已更新为${choice.label}`)}>{choice.label}</button>)}
     </div>
     {status.remember_supported && <button type="button" disabled={busy} className={`${btnSecondary} tool-btn-sm`} onClick={() => void configure({remember: !status.remembered}, status.remembered ? '已关闭本机自动解锁' : '已开启本机自动解锁（桌面与 CLI 均生效）')}>
      {status.remembered ? '关闭本机自动解锁' : '开启本机自动解锁'}
     </button>}
    </div>
    {draft && <form className="tool-card tool-vault-form space-y-4" aria-label={editing ? '编辑凭证' : '添加凭证'} onSubmit={event => { event.preventDefault(); void save(); }}>
     <h3 className="font-medium text-ink">{editing ? '编辑凭证' : '添加凭证'}</h3>
     <fieldset disabled={busy} className="min-w-0 space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
       <label className="block space-y-1.5 text-sm text-ink-soft"><span>名称</span><input className={input} required maxLength={100} value={draft.title} placeholder="例如：腾讯云 EdgeOne" onChange={e => setDraft(current => current && ({...current, title: e.target.value}))}/></label>
       <label className="block space-y-1.5 text-sm text-ink-soft"><span>网址（可选）</span><input className={input} type="text" value={draft.website ?? ''} placeholder="https://console.cloud.tencent.com" onChange={e => setDraft(current => current && ({...current, website: e.target.value}))}/></label>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
       <label className="block space-y-1.5 text-sm text-ink-soft"><span>服务代号（可选，小写字母/数字/_/-）</span><input className={`${input} font-mono`} disabled={editing} maxLength={64} value={draft.name} placeholder="例如：edgeone（留空自动生成）" onChange={e => setDraft(current => current && ({...current, name: e.target.value}))}/></label>
       <label className="block space-y-1.5 text-sm text-ink-soft"><span>凭证类型</span><select className={input} value={draft.kind ?? 'custom'} disabled={editing} onChange={e => { const kind = e.target.value as Kind; setDraft(current => current && ({...current, kind, fields: templateFields(kind)})); }}>{Object.entries(kinds).map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}</select></label>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
       <label className="block space-y-1.5 text-sm text-ink-soft"><span>检索标签（可选，逗号或空格分隔）</span><input className={input} maxLength={200} value={tagsInput} placeholder="例如：edgeone, teo, cdn, tencent" onChange={e => setTagsInput(e.target.value)}/></label>
       <label className="block space-y-1.5 text-sm text-ink-soft"><span>用途说明（可选，不含密值）</span><input className={input} maxLength={240} value={draft.notes ?? ''} placeholder="例如：example.com 域名与 L7 规则 API" onChange={e => setDraft(current => current && ({...current, notes: e.target.value}))}/></label>
      </div>
      {editing && <p className="text-xs text-ink-faint">敏感值不会回显，留空保留原值；可添加其他字段或补充标签与变量建议。</p>}
      <div className="space-y-3">{draft.fields.map((item, index) => <div key={item.reference ?? `${index}-${item.name}`} className="space-y-2 rounded-[10px] border border-hairline bg-well/25 p-3">
       <div className="flex flex-wrap items-center justify-between gap-2">
        {labels[item.name] && item.label === labels[item.name] ? <label className="text-sm font-medium text-ink-soft" htmlFor={`credential-value-${index}`}>{item.label}</label> : <input className={`${input} max-w-[220px]`} aria-label={`字段名称 ${index + 1}`} placeholder="显示名（如 Secret Key）" maxLength={64} required value={item.label ?? labels[item.name] ?? item.name} onChange={e => field(index, {label: e.target.value})}/>}
        <div className="flex items-center gap-2">
         <input className={`${input} max-w-[160px] font-mono text-xs`} aria-label={`字段代号 ${index + 1}`} disabled={Boolean(item.reference)} maxLength={64} required value={item.name} placeholder="secret_key" onChange={e => field(index, {name: e.target.value})}/>
         <button type="button" className="btn btn-ghost tool-btn-sm shrink-0 text-ink-faint hover:text-danger" disabled={draft.fields.length <= 1} onClick={() => setDraft({...draft, fields: draft.fields.filter((_, i) => i !== index)})}>移除<span className="sr-only">字段 {index + 1}</span></button>
        </div>
       </div>
       <input id={`credential-value-${index}`} className={input} aria-label={`字段值 ${index + 1}`} type={item.sensitive === false ? 'text' : 'password'} autoComplete="new-password" required={!editing || !item.reference} value={item.value ?? ''} placeholder={editing && item.reference ? '留空保留原值' : '输入后加密保存'} onChange={e => field(index, {value: e.target.value})}/>
       <div className="flex flex-wrap items-center justify-between gap-2">
        <input className={`${input} max-w-[260px] font-mono text-xs`} aria-label={`建议环境变量 ${index + 1}`} maxLength={64} value={item.env_var ?? ''} placeholder="建议环境变量（如 TENCENTCLOUD_SECRET_KEY）" onChange={e => field(index, {env_var: e.target.value})}/>
        <label className="flex cursor-pointer items-center gap-1.5 text-xs text-ink-faint"><input type="checkbox" className="tool-checkbox" checked={item.sensitive !== false} onChange={e => field(index, {sensitive: e.target.checked})}/><span>输出自动脱敏</span></label>
       </div>
      </div>)}</div>
      <button type="button" className="btn btn-ghost tool-btn-sm text-ink-soft" disabled={draft.fields.length >= 32} onClick={addField}><Plus size={14} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true"/><span>添加其他字段</span></button>
      <details className="rounded-[10px] border border-hairline bg-well/40 px-3.5 py-2.5 text-sm">
       <summary className="cursor-pointer font-medium text-ink-soft">固定请求（可选）</summary>
       <div className="mt-3 space-y-3">
        <p className="text-xs text-ink-faint">普通脚本与 API 调用不必配置此项：解锁后模型会自动通过 credential_catalog 和 code_run credential_env 注入环境变量。以下仅用于单向盲发的固定 HTTPS 请求。</p>
        <p className="break-all font-mono text-xs text-ink-faint">内部代号：{draft.name || '保存时自动生成'}</p>
        {editing && <div className="space-y-1">{draft.fields.filter(f => f.reference).map(f => <code key={f.name} className="block break-all text-xs text-ink-faint">{f.reference}{f.env_var ? ` -> ${f.env_var}` : ''}</code>)}</div>}
        <label className="block space-y-1.5 text-ink-soft"><span>固定 HTTPS 请求地址</span><input className={input} type="url" value={draft.endpoint} placeholder="https://api.example.com/v1/action" onChange={e => setDraft({...draft, endpoint: e.target.value})}/></label>
        <label className="block space-y-1.5 text-ink-soft"><span>请求方法</span><select className={input} value={draft.method} onChange={e => setDraft({...draft, method: e.target.value})}>{['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map(method => <option key={method}>{method}</option>)}</select></label>
        {draft.fields.map((item, index) => <div key={item.name} className="grid gap-2 sm:grid-cols-2"><label className="block space-y-1.5 text-ink-soft"><span>{item.label || labels[item.name] || item.name} · 请求头</span><input className={input} aria-label={`请求头 ${index + 1}`} value={item.header} placeholder="例如：Authorization" onChange={e => field(index, {header: e.target.value})}/></label><label className="block space-y-1.5 text-ink-soft"><span>前缀</span><input className={input} aria-label={`发送前缀 ${index + 1}`} value={item.prefix} placeholder="例如：Bearer 后加空格" onChange={e => field(index, {prefix: e.target.value})}/></label></div>)}
        <label className="flex cursor-pointer items-start gap-2.5 text-sm text-ink"><input type="checkbox" className="tool-checkbox mt-0.5" checked={draft.enabled} onChange={e => setDraft({...draft, enabled: e.target.checked})}/><span>允许助手执行此接口请求（仍须工具审批）</span></label>
       </div>
      </details>
      <div className="flex gap-2"><button type="submit" className={btnPrimary}>加密保存</button><button type="button" className={btnSecondary} onClick={() => setDraft(null)}>取消</button></div>
     </fieldset>
    </form>}
    {!status.cards.length && !draft && <div className="tool-card py-10 text-center text-sm text-ink-faint">还没有凭证，添加一个网站或服务即可开始。</div>}
    <div className="space-y-3">{status.cards.map(card => <article key={card.name} className="tool-card p-4">
     <div className="flex items-start gap-3">
      <div className="min-w-0 flex-1 space-y-1">
       <div className="flex flex-wrap items-center gap-2">
        <h3 className="truncate text-sm font-medium text-ink">{card.title}</h3>
        <code className="tool-badge font-mono">{card.name}</code>
        {(card.tags ?? []).map(tag => <span key={tag} className="tool-badge">{tag}</span>)}
       </div>
       <p className="truncate text-xs text-ink-faint">{siteName(card)} · {kinds[card.kind ?? 'custom']} · {card.enabled ? '固定请求已启用' : '按次环境变量注入'}</p>
       {card.notes && <p className="truncate text-xs text-ink-soft">{card.notes}</p>}
       <div className="flex flex-wrap gap-x-3 gap-y-1 pt-0.5">{card.fields.map(f => <code key={f.name} className="text-[11px] text-ink-faint">{f.reference ?? `credential://${card.name}/${f.name}`}{f.env_var ? ` (${f.env_var})` : ''}{(f.version ?? 1) > 1 ? ` · v${f.version}` : ''}</code>)}</div>
      </div>
      {card.fields.some(f => (f.history?.length ?? 0) > 0) && <button type="button" className={`${btnSecondary} tool-btn-sm shrink-0`} disabled={busy} onClick={() => setHistoryCard(current => current === card.name ? null : card.name)}>{historyCard === card.name ? '收起历史' : '历史版本'}</button>}
      <button type="button" className={`${btnSecondary} tool-btn-sm`} disabled={busy} onClick={() => start(card)} aria-label={`编辑 ${card.title}`}>编辑</button>
      <button type="button" className={`${btnDanger} tool-btn-sm shrink-0`} disabled={busy} onClick={() => { setDraft(null); setDeleting(card.name); }}>删除<span className="sr-only"> {card.title}</span></button>
     </div>
     {historyCard === card.name && <div className="mt-3 space-y-2 rounded-[10px] border border-hairline bg-well/25 p-3 text-xs">
      <p className="font-medium text-ink-soft">字段历史版本（加密存储，不回显密值；回滚会保留当前值）</p>
      {card.fields.filter(f => (f.history?.length ?? 0) > 0).map(f => <div key={f.name} className="space-y-1">
       <div className="font-mono text-[11px] text-ink">{f.label || f.name}（当前 v{f.version ?? 1}）</div>
       <div className="space-y-1">{(f.history ?? []).map(item => <div key={`${f.name}-${item.version}`} className="flex flex-wrap items-center justify-between gap-2 rounded-[6px] border border-hairline/70 px-2 py-1">
        <span className="text-ink-faint">v{item.version}{item.replaced_at ? ` · 替换于 ${formatAuditTime(item.replaced_at)}` : ''}</span>
        <button type="button" className={`${btnSecondary} tool-btn-sm`} disabled={busy} onClick={() => void rollbackField(card.name, f.name, item.version)}>{`回滚到 v${item.version}`}</button>
       </div>)}</div>
      </div>)}
     </div>}
     {deleting === card.name && <div className="mt-3 space-y-2 rounded-[10px] border border-danger/25 bg-danger-soft p-3 text-sm text-ink"><p>永久删除此凭证的全部字段？此操作无法撤销。</p><div className="flex gap-2"><button type="button" className="btn btn-danger tool-btn-sm" disabled={busy} onClick={() => void run(() => client.call('credentials.delete', {name: card.name}), '凭证已删除').then(ok => { if (ok) setDeleting(null); })}>确认删除</button><button type="button" className={`${btnSecondary} tool-btn-sm`} disabled={busy} onClick={() => setDeleting(null)}>取消</button></div></div>}
    </article>)}</div>
   </>}
 </section>;
}
