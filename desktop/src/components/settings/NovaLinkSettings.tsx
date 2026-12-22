import { useEffect, useRef, useState } from 'react';
import type { NovaLinkStatus } from '../../api';
import { getBridgeClient, useDomainStore } from '../../bridge';
import { getNovaLinkStore } from '../../bridge/stores';
import { Badge, Button, Card, Input, Notice, Switch } from '../ui';

type Action =
  | 'set_enabled'
  | 'set_origin'
  | 'set_auto_connect'
  | 'quick_pair'
  | 'open_pair_page'
  | 'pair_start'
  | 'pair_connect'
  | 'connect'
  | 'disconnect'
  | 'unpair';

const STATES: Record<string, string> = {
  disabled: '尚未配对，点击下方按钮前往网页确认即可完成配对',
  paired: '已配对，等待连接',
  pairing: '请在打开的网页点击「批准配对」，完成后本页会自动连接',
  connecting: '正在建立远程连接…',
  connected: '已连接 · 可在网页或手机端远程使用',
  reconnecting: '连接中断，正在自动重连…',
  error: '连接失败',
  unavailable: '当前不可用',
};

const PROGRESS: Record<Action, string> = {
  set_enabled: '正在保存开关…',
  set_origin: '正在保存服务地址…',
  set_auto_connect: '正在保存自动连接设置…',
  quick_pair: '正在打开授权网页…',
  open_pair_page: '正在打开授权网页…',
  pair_start: '正在获取配对码…',
  pair_connect: '正在检查配对结果…',
  connect: '正在连接…',
  disconnect: '正在断开…',
  unpair: '正在清除本机配对…',
};

const CAP_LABELS: Record<string, string> = {
  control_events: '事件推送',
  generic_stream: '通用实时流',
  resumable_upload: '断点上传',
  chunked_upload: '分片直传',
  extended_transfers: '文件传输',
  approval_modes: '权限模式',
  projects: '项目目录',
  session_management: '会话管理',
  artifacts: '交付物预览',
  ask_user: '反问交互',
};

export function NovaLinkSettings() {
  const store = getNovaLinkStore();
  const snap = useDomainStore(store);
  const status = snap.view ?? undefined;
  const [originDraft, setOriginDraft] = useState('');
  const [pending, setPending] = useState<Action>();
  const [confirmUnpair, setConfirmUnpair] = useState(false);
  const [error, setError] = useState('');
  const originEdited = useRef(false);

  useEffect(() => {
    if (!originEdited.current) {
      setOriginDraft(status?.portal ?? '');
    }
  }, [status?.portal]);

  async function command(action: Action, extra?: { enabled?: boolean; origin?: string }) {
    setPending(action);
    setError('');
    setConfirmUnpair(false);
    try {
      const next = await getBridgeClient().call('novalink.command', { action, ...extra }) as unknown as NovaLinkStatus;
      store.acceptView(next);
      if (action === 'set_origin' && next.portal) {
        originEdited.current = false;
        setOriginDraft(next.portal);
      }
    } catch (cause) {
      setError(String(cause));
    } finally {
      setPending(undefined);
    }
  }

  const state = status?.state;
  const unavailable = state === 'unavailable';
  const enabled = Boolean(status?.enabled);
  const unsaved = originDraft.trim() !== (status?.portal ?? '');
  const canConnect = !!status?.portal && !unsaved;
  const active = state === 'connecting' || state === 'connected' || state === 'reconnecting';
  const statusTone = state === 'connected' ? 'success' : state === 'error' ? 'warning' : 'info';

  const metaParts: string[] = [];
  if (status?.protocol) metaParts.push(`协议 v${status.protocol}`);
  if (status?.connector_version) metaParts.push(`适配 ${status.connector_version}`);
  if ((status?.reconnect_count ?? 0) > 0 && active) metaParts.push(`已重连 ${status?.reconnect_count} 次`);
  const visibleCaps = (status?.capabilities ?? []).filter((cap) => CAP_LABELS[cap]);
  const hasTechDetails =
    metaParts.length > 0 ||
    (Array.isArray(status?.workloads) && status.workloads.length > 0) ||
    visibleCaps.length > 0;

  const portalDevicesUrl = status?.portal ? `${status.portal.replace(/\/+$/, '')}/devices` : 'NovaLink /devices';
  const statusBadge = active ? '在线' : status?.paired ? '已配对' : enabled ? '未配对' : '未启用';

  return (
    <section
      data-settings-card="st-card-novalink"
      data-settings-subtopic="novalink"
      className="scroll-mt-4"
    >
      <div className="nova-settings-topic-head">
        <div className="flex items-center gap-2.5">
          <h3 className="nova-settings-topic-title">NovaLink 远程连接</h3>
          <Badge tone={active ? 'success' : status?.paired ? 'selected' : 'neutral'} dot={active}>{statusBadge}</Badge>
        </div>
      </div>

      <div className="nova-settings-card space-y-4 p-4 sm:p-5">
        <p className="text-[12.5px] leading-relaxed text-ink-faint">
          从网页或手机端远程查看会话、发送任务；浏览器批准配对后自动连接上线。
        </p>

        {!unavailable && (
          <div className="space-y-3 border-t border-hairline/70 pt-3.5">
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="w-16 shrink-0 text-ink-faint">服务地址</span>
              <Input
                size="sm"
                className="min-w-[220px] flex-1"
                aria-label="NovaLink 服务端地址"
                placeholder="https://novalink.example.com"
                value={originDraft}
                disabled={!status || active || !!pending || state === 'pairing'}
                onChange={(e) => {
                  originEdited.current = true;
                  setOriginDraft(e.target.value);
                }}
              />
              <Button
                variant="secondary"
                size="sm"
                disabled={!status || active || !!pending || state === 'pairing' || !originDraft.trim() || !unsaved}
                loading={pending === 'set_origin'}
                onClick={() => void command('set_origin', { origin: originDraft.trim() })}
              >
                保存地址
              </Button>
            </div>
            {!status?.portal ? (
              <p className="text-[12px] text-ink-faint">请先填写并保存你信任的 NovaLink 服务器地址，再启用远程连接。</p>
            ) : unsaved && (
              <p className="text-[12px] text-ink-faint">请先保存地址。切换服务器会关闭自动连接，首次使用新服务器需要重新配对。</p>
            )}
            <Switch
              checked={enabled}
              disabled={!!pending || (!enabled && !canConnect)}
              onCheckedChange={(next) => void command('set_enabled', { enabled: next })}
              label="启用远程连接"
              description="关闭后立即断开远程访问，已配对的设备记录仍会保留。"
            />
            {!enabled && !status?.paired && status?.portal && !unsaved && (
              <div className="flex flex-wrap items-center gap-2.5 pt-0.5">
                <Button
                  variant="primary"
                  size="md"
                  loading={pending === 'quick_pair'}
                  disabled={!!pending || !canConnect}
                  onClick={() => void command('quick_pair')}
                >
                  启用并前往网页配对
                </Button>
                <span className="text-[12px] text-ink-faint">
                  将打开 {status.portal}
                </span>
              </div>
            )}
          </div>
        )}

        {(enabled || unavailable) && (
          <div className="space-y-3.5 border-t border-hairline/70 pt-3.5">
            <Notice tone={statusTone} role="status">
              {pending ? PROGRESS[pending] : state ? STATES[state] || state : '正在读取状态…'}
            </Notice>

            {!unavailable && (
              <div className="space-y-2.5 text-[12px] text-ink-soft">
                {status?.paired && status?.device && (
                  <div className="flex flex-wrap items-center gap-2.5">
                    <span className="w-16 shrink-0 text-ink-faint">设备 ID</span>
                    <code className="select-all font-mono text-[12px] text-ink">{status.device}</code>
                  </div>
                )}

                {hasTechDetails && (
                  <details className="rounded-[8px] border border-hairline/70 bg-well/45 px-3 py-2 text-[11.5px] text-ink-faint">
                    <summary className="cursor-pointer select-none font-medium text-ink-soft hover:text-ink">
                      连接详情{metaParts.length > 0 ? `（${metaParts[0]}）` : ''}
                    </summary>
                    <div className="mt-2 space-y-2 border-t border-hairline/60 pt-2">
                      {metaParts.length > 0 && <div>{metaParts.join(' · ')}</div>}
                      {Array.isArray(status?.workloads) && status.workloads.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span>工作负载：</span>
                          {status.workloads.map((wl) => (
                            <Badge key={wl.id} tone="neutral">
                              {wl.title || wl.id}
                            </Badge>
                          ))}
                        </div>
                      )}
                      {visibleCaps.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {visibleCaps.map((cap) => (
                            <Badge key={cap} tone="neutral">
                              {CAP_LABELS[cap]}
                            </Badge>
                          ))}
                        </div>
                      )}
                    </div>
                  </details>
                )}
              </div>
            )}

            {!unavailable && (status?.paired || status?.auto_connect) && (
              <div className="border-t border-hairline/70 pt-3">
                <Switch
                  checked={!!status?.auto_connect}
                  disabled={!!pending || !canConnect}
                  onCheckedChange={(next) => void command('set_auto_connect', { enabled: next })}
                  label="打开软件时自动连接"
                  description="本机已配对时，启动桌面端即自动上线。"
                />
              </div>
            )}

            {status?.code && (
              <Card elevation="flat" padding="sm" className="space-y-1.5 bg-well/55 text-[12.5px] text-ink">
                <div>
                  请在打开的网页 <strong className="break-all">{status.confirm_url || portalDevicesUrl}</strong> 点击「批准配对」，批准后本窗口将自动连上。
                </div>
                <div className="text-[12px] text-ink-faint">
                  若未自动填入，可手动输入配对码：<strong className="select-all font-mono text-ink">{status.code}</strong>
                </div>
              </Card>
            )}

            {!unavailable && (
              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                {state === 'paired' && (
                  <Button variant="primary" size="md" loading={pending === 'connect'} disabled={!!pending || !canConnect} onClick={() => void command('connect')}>
                    立即连接
                  </Button>
                )}
                {(state === 'disabled' || state === 'paired' || state === 'error') && (
                  <Button
                    variant={state === 'disabled' || state === 'error' ? 'primary' : 'secondary'}
                    size="md"
                    loading={pending === 'quick_pair'}
                    disabled={!!pending || !canConnect}
                    onClick={() => void command('quick_pair')}
                  >
                    {status?.paired ? '重新配对' : '去网页授权配对'}
                  </Button>
                )}
                {status?.code && (
                  <>
                    <Button variant="primary" size="md" loading={pending === 'open_pair_page'} disabled={!!pending} onClick={() => void command('open_pair_page')}>
                      重新打开授权网页
                    </Button>
                    <Button variant="secondary" size="md" loading={pending === 'pair_connect'} disabled={!!pending} onClick={() => void command('pair_connect')}>
                      刷新配对状态
                    </Button>
                  </>
                )}
                {(active || status?.code) && (
                  <Button variant="danger" size="md" loading={pending === 'disconnect'} disabled={!!pending} onClick={() => void command('disconnect')}>
                    {status?.code ? '取消配对' : '断开连接'}
                  </Button>
                )}
                {status?.paired && !confirmUnpair && (
                  <Button variant="ghost" size="md" disabled={!!pending} onClick={() => setConfirmUnpair(true)}>
                    清除配对
                  </Button>
                )}
                {status?.paired && confirmUnpair && (
                  <>
                    <Button variant="danger" size="md" loading={pending === 'unpair'} disabled={!!pending} onClick={() => void command('unpair')}>
                      确认清除配对
                    </Button>
                    <Button variant="ghost" size="md" disabled={!!pending} onClick={() => setConfirmUnpair(false)}>
                      取消
                    </Button>
                  </>
                )}
              </div>
            )}
          </div>
        )}

        {(error || status?.error) && (
          <Notice tone="danger" role="alert">
            {error || status?.error}
          </Notice>
        )}
      </div>
    </section>
  );
}
