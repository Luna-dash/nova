import type { Session } from '../../api';

export function sessionLabel(session: Session): string {
 return session.title || session.workspace.split(/[\\/]/).filter(Boolean).pop() || '工作会话';
}

export function sessionGroups(sessions: Session[], query = '', now = new Date()) {
 const needle = query.trim().toLocaleLowerCase();
 const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate());
 const yesterday = new Date(midnight); yesterday.setDate(yesterday.getDate() - 1);
 const week = new Date(midnight); week.setDate(week.getDate() - 6);
 const month = new Date(midnight); month.setDate(month.getDate() - 29);
 const groups = ['今天', '昨天', '近 7 天', '近 30 天', '更早'].map(label => ({ label, sessions: [] as Session[] }));
 const time = (s: Session) => {
  const value = Date.parse(s.updated_at || s.created_at);
  return Number.isFinite(value) ? value : 0;
 };
 for (const session of [...sessions].sort((a, b) => time(b) - time(a) || a.id.localeCompare(b.id))) {
  if (needle && ![sessionLabel(session), session.workspace, session.task_preview || '', session.id]
   .some(value => value.toLocaleLowerCase().includes(needle))) continue;
  const stamp = time(session);
  const index = stamp >= +midnight ? 0 : stamp >= +yesterday ? 1 : stamp >= +week ? 2 : stamp >= +month ? 3 : 4;
  groups[index].sessions.push(session);
 }
 return groups.filter(group => group.sessions.length);
}

export function sessionNeedsAttention(status?: string): boolean {
 return status === 'waiting_user' || status === 'waiting_approval' || status === 'needs_review';
}

export function sessionSections(sessions: Session[], query = '', now = new Date()) {
 const attention: Session[] = [];
 const pinned: Session[] = [];
 const rest: Session[] = [];
 const needle = query.trim().toLocaleLowerCase();
 const time = (s: Session) => {
  const value = Date.parse(s.updated_at || s.created_at);
  return Number.isFinite(value) ? value : 0;
 };
 const pinTime = (s: Session) => {
  const value = s.pinned_at ? Date.parse(s.pinned_at) : 0;
  return Number.isFinite(value) ? value : 0;
 };
 for (const session of [...sessions].sort((a, b) => time(b) - time(a) || a.id.localeCompare(b.id))) {
  if (needle && ![sessionLabel(session), session.workspace, session.task_preview || '', session.id]
   .some(value => value.toLocaleLowerCase().includes(needle))) continue;
  if (sessionNeedsAttention(session.status)) attention.push(session);
  else if (session.pinned_at) pinned.push(session);
  else rest.push(session);
 }
 pinned.sort((a, b) => pinTime(b) - pinTime(a) || a.id.localeCompare(b.id));
 return { attention, pinned, groups: sessionGroups(rest, '', now) };
}

export function sessionStatus(status?: string): { label: string; tone: string; spinning?: boolean } {
 switch (status) {
  case 'queued': return { label: '排队中', tone: 'text-ink-faint' };
  case 'running': return { label: '运行中', tone: 'text-accent', spinning: true };
  case 'stopping': return { label: '停止中', tone: 'text-attention', spinning: true };
  case 'waiting_user': return { label: '等待回答', tone: 'text-attention' };
  case 'waiting_approval': return { label: '等待批准', tone: 'text-attention' };
  case 'needs_review': return { label: '需要检查', tone: 'text-attention' };
  case 'failed': return { label: '执行失败', tone: 'text-danger' };
  case 'interrupted': return { label: '已中断', tone: 'text-attention' };
  case 'cancelled': return { label: '已停止', tone: 'text-ink-faint' };
  case 'completed': return { label: '已完成', tone: 'text-ink-faint' };
  default: return { label: '未开始', tone: 'text-ink-faint' };
 }
}
