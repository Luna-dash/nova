import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { WorkbenchState } from '../../api';
import { getBridgeClient } from '../../bridge';
import {
 AgentAvatar,
 Badge,
 Button,
 Card,
 Checkbox,
 Input,
 Notice,
 Select,
 Textarea,
} from '../ui';

/** Optional workbench: mounting this page never spawns or authenticates an agent. */
export function WorkbenchPanel({ refreshNonce = 0 }: { refreshNonce?: number } = {}) {
 const [state, setState] = useState<WorkbenchState>({ rooms: [] });
 const [room, setRoom] = useState('');
 const [workspace, setWorkspace] = useState('');
 const [title, setTitle] = useState('AGY + NOVA');
 const [assistant, setAssistant] = useState(false);
 const [binary, setBinary] = useState('');
 const [auth, setAuth] = useState('oauth-personal');
 const [consent, setConsent] = useState(false);
 // Each edit creates a distinct revision, even when the user retypes the same text.
 const [drafts, setDrafts] = useState(new Map<string, { text: string }>());
 const draft = drafts.get(room);
 const text = draft?.text ?? '';
 const [handoff, setHandoff] = useState('');
 const [error, setError] = useState('');
 const inFlight = useRef(new Set<string>());
 const [pendingRooms, setPendingRooms] = useState(new Set<string>());
 const pending = pendingRooms.has(room);
 const generation = useRef(0);
 const request = useRef(0);
 const client = getBridgeClient();

 const refresh = useCallback(async (version: number) => {
  if (generation.current !== version) return;
  const seq = ++request.current;
  const valid = () => generation.current === version && request.current === seq;
  try {
   const result = await client.call('workbench.state', { room: room || null }) as unknown as WorkbenchState;
   if (valid() && (result.room?.id ?? '') === room) setState(result);
  } catch (e) {
   if (valid()) setError(String(e));
  }
 }, [client, room]);

 useLayoutEffect(() => {
  const version = ++generation.current;
  setState(prev => ({ rooms: prev.rooms }));
  setHandoff('');
  setConsent(false);
  setError('');
  void refresh(version);
  const unsub = client.subscribe({
   onEvent: evt => { if (evt.topic === 'workbench') void refresh(version); },
   onResync: () => { void refresh(version); },
  });
  return () => {
   generation.current += 1;
   unsub();
  };
 }, [client, refresh]);

 useEffect(() => {
  if (refreshNonce > 0) void refresh(generation.current);
 }, [refreshNonce, refresh]);

 async function act(action: (current: () => boolean) => Promise<unknown>) {
  if (inFlight.current.has(room)) return;
  const version = generation.current;
  const current = () => generation.current === version;
  inFlight.current.add(room);
  setPendingRooms(new Set(inFlight.current));
  setError('');
  try {
   await action(current);
   await refresh(version);
  } catch (e) {
   if (current()) setError(String(e));
  } finally {
   inFlight.current.delete(room);
   setPendingRooms(new Set(inFlight.current));
  }
 }

 async function send() {
  await client.call('workbench.send', { room, text });
  setDrafts(prev => {
   if (prev.get(room) !== draft) return prev;
   const next = new Map(prev);
   next.delete(room);
   return next;
  });
 }

 const currentRoom = state.room?.id === room ? state.room : undefined;
 const connected = !!currentRoom && (state.status === 'ready' || state.status === 'running');
 const canConnect = !!currentRoom && state.status === 'disconnected' && !pending && consent && !!binary.trim();
 const avatarStatus = error ? 'error' : (state.permissions?.length ?? 0) > 0 ? 'waiting' : state.status === 'running' ? 'working' : state.status === 'ready' ? 'done' : 'idle';
 return <section className="space-y-4" aria-label="协作工作台">
  <Notice tone="warning" role="status">实验功能：尚未真实验证 AGY 兼容性。ACP 不保证账号授权或风控安全。不会自动启动、登录或重连；NOVA 助理任务需逐项批准，共享所选工作目录。</Notice>
  {error && <Notice tone="danger" role="alert">{error}</Notice>}
  <Card elevation="raised" padding="md" className="space-y-3">
   <div className="flex items-center gap-3">
    <AgentAvatar role="workbench" size={32} status={avatarStatus} />
    <h2 className="font-medium text-ink">新建工作台会话</h2>
   </div>
   <label className="block space-y-1.5 text-[13px] text-ink-soft"><span>名称</span><Input className="w-full" value={title} onChange={e => setTitle(e.target.value)}/></label>
   <label className="block space-y-1.5 text-[13px] text-ink-soft"><span>工作目录（绝对路径）</span><Input className="w-full font-mono" value={workspace} onChange={e => setWorkspace(e.target.value)}/></label>
   <div><Checkbox checked={assistant} onChange={setAssistant} label="向 AGY 暴露 NOVA 助理工具（逐项批准）"/></div>
   <div><Button variant="primary" size="md" loading={pending} disabled={pending || !workspace.trim()} onClick={() => void act(async current => {
    const result = await client.call('workbench.create', { title, workspace, assistant }); if (current()) setRoom(result.room);
   })}>创建，不连接</Button></div>
  </Card>
  <label className="block space-y-1.5 text-[13px] text-ink-soft"><span>工作台会话</span><Select className="w-full" value={room} onChange={e => setRoom(e.target.value)}>
   <option value="">请选择</option>{state.rooms.map(r => <option key={r.id} value={r.id}>{r.title} · {r.workspace}</option>)}
  </Select></label>
  {currentRoom && <>
   <Card elevation="raised" padding="md" className="space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
     <p className="text-[13px] text-ink">状态：{state.status || 'disconnected'} · NOVA 助理：{state.room?.assistant ? '启用' : '关闭'}</p>
     <Badge tone={connected ? 'success' : 'neutral'} dot>{state.status || 'disconnected'}</Badge>
    </div>
    <label className="block space-y-1.5 text-[13px] text-ink-soft"><span>官方 AGY 可执行文件（绝对路径）</span><Input className="w-full font-mono" value={binary} onChange={e => setBinary(e.target.value)}/></label>
    <label className="block space-y-1.5 text-[13px] text-ink-soft"><span>认证方式</span><Select className="w-full" value={auth} onChange={e => setAuth(e.target.value)}>
     <option value="oauth-personal">个人 OAuth</option><option value="gemini-api-key">Gemini API Key</option><option value="agent-platform">Agent Platform</option>
    </Select></label>
    <div><Checkbox checked={consent} onChange={setConsent} label="我理解风险，并明确授权本次启动与认证"/></div>
    <div className="flex flex-wrap gap-2"><Button variant="primary" size="sm" disabled={!canConnect} onClick={() => void act(async current => {
     await client.call('workbench.connect', { room, binary, auth_method: auth }); if (current()) setConsent(false);
    })}>{currentRoom?.provider_session ? '恢复当前 AGY 会话' : '连接 AGY'}</Button>
     <Button variant="danger" size="sm" disabled={pending} onClick={() => void act(() => client.call('workbench.disconnect', { room }))}>断开并停止助理</Button>
     <Button variant="secondary" size="sm" disabled={pending || !connected} onClick={() => void act(() => client.call('workbench.stop', { room }))}>停止本轮</Button></div>
    {currentRoom?.provider_session && <details key={currentRoom.provider_session} className="space-y-2 rounded-[10px] border border-hairline bg-well/45 p-3">
     <summary className="cursor-pointer text-[13px] font-medium text-ink">在此房间开启新的 AGY 会话</summary>
     <p className="text-sm text-ink-soft">先断开再新开。成功后，恢复按钮指向新会话；房间记录和 NOVA 任务保留，不会自动重播或重跑。</p>
     <label className="block space-y-1.5 text-[13px] text-ink-soft"><span>交接摘要（可留空，仅随新会话的第一条消息发送）</span>
      <Textarea className="w-full" value={handoff} disabled={pending} onChange={e => setHandoff(e.target.value)} maxLength={20000} rows={3}/>
     </label>
     <Button variant="secondary" size="sm" disabled={!canConnect} onClick={() => void act(async current => {
      await client.call('workbench.new_session', { room, binary, auth_method: auth, handoff }); if (current()) { setConsent(false); setHandoff(''); }
     })}>创建新的 AGY 会话</Button>
    </details>}
   </Card>
   <Card elevation="raised" padding="md" className="space-y-3">
    {state.handoff_pending && <Notice tone="info">已保存交接摘要，将随下一条消息发送，不会重复附加。</Notice>}
    <label className="block space-y-1.5 text-[13px] text-ink-soft"><span>发送给 AGY</span><Textarea className="w-full" value={text} onChange={e => {
     const value = e.target.value;
     setDrafts(prev => new Map(prev).set(room, { text: value }));
    }} rows={3}/></label>
    <div><Button variant="primary" size="sm" disabled={pending || !currentRoom || state.status !== 'ready' || !text.trim()} onClick={() => void act(send)}>发送</Button></div>
   </Card>
   {(state.permissions ?? []).map(p => <Card elevation="raised" padding="md" className="space-y-2" key={p.id}>
    <h3 className="font-medium text-ink">AGY 工具审批</h3><pre className="whitespace-pre-wrap break-all rounded-[8px] border border-hairline bg-well p-2.5 font-mono text-xs text-ink-soft">{p.title}</pre>
    <div className="flex flex-wrap gap-2">{p.options.map(o => <Button variant="secondary" size="sm" key={o.optionId} disabled={pending} onClick={() => void act(() => client.call('workbench.permission', { room, permission: p.id, option: o.optionId }))}>{o.name}</Button>)}
     <Button variant="danger" size="sm" disabled={pending} onClick={() => void act(() => client.call('workbench.permission', { room, permission: p.id, option: null }))}>拒绝</Button></div>
   </Card>)}
   <section className="space-y-2" aria-label="NOVA 助理任务"><h2 className="text-[14px] font-semibold text-ink">NOVA 助理任务</h2>{(state.tasks ?? []).map(t => <Card elevation="raised" padding="md" className="space-y-2" key={t.id}>
    <div className="flex items-center gap-2">
     <AgentAvatar role="subagent" size={24} status={t.status === 'running' ? 'working' : t.status === 'pending' ? 'waiting' : 'idle'} />
     <p className="text-[13px] font-medium text-ink tabular-nums">{t.status} · {t.id.slice(0, 8)}{t.provider_session !== currentRoom?.provider_session ? ' · 历史会话' : ''}</p>
    </div>
    <pre className="whitespace-pre-wrap break-all rounded-[8px] border border-hairline bg-well p-2.5 text-sm text-ink-soft">{t.prompt}</pre>
    {t.session && <p className="text-xs text-ink-faint">独立 NOVA 会话：<span className="font-mono">{t.session}</span>（可在主会话列表查看与处理 NOVA 自身审批）</p>}
    {t.status === 'pending' && <div className="flex gap-2"><Button variant="primary" size="sm" disabled={pending || !connected || t.provider_session !== currentRoom?.provider_session} onClick={() => void act(() => client.call('workbench.task', { room, task: t.id, action: 'approve' }))}>批准启动 NOVA</Button>
     <Button variant="danger" size="sm" disabled={pending} onClick={() => void act(() => client.call('workbench.task', { room, task: t.id, action: 'reject' }))}>拒绝</Button></div>}
    {t.status === 'running' && <Button variant="danger" size="sm" disabled={pending} onClick={() => void act(() => client.call('workbench.task', { room, task: t.id, action: 'cancel' }))}>停止助理</Button>}
   </Card>)}</section>
   <details className="tool-card p-4" open><summary className="cursor-pointer text-[13px] font-medium text-ink">会话事件（最近 200 条；纯文本渲染）</summary><div className="mt-3 max-h-96 space-y-2 overflow-auto">{(state.events ?? []).map(e => <div key={e.seq} className="border-b border-hairline py-2 last:border-b-0"><p className="text-xs text-ink-faint tabular-nums">{e.seq} · {e.kind}</p><pre className="mt-1 whitespace-pre-wrap break-all rounded-[8px] bg-well p-2 font-mono text-xs text-ink-soft">{JSON.stringify(e.payload, null, 2)}</pre></div>)}</div></details>
  </>}
 </section>;
}
