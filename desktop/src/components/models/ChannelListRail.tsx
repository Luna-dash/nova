/** Left provider channel rail with search filter and drag/button reordering. */
import { useState } from 'react';
import type { ModelConfiguration } from '../../api';
import { Button, ChevronDown, ChevronUp, ICON_STROKE_WIDTH, Plus, Search } from '../ui';

export interface ChannelListRailProps {
  readonly channels: ModelConfiguration['channels'];
  readonly channelIds: string[];
  readonly profiles: Record<string, Record<string, any>>;
  readonly profileIds: string[];
  readonly channelStats: Record<string, { count: number; absentCount: number }>;
  readonly selectedChannel: string;
  readonly creatingChannel: boolean;
  readonly treeQuery: string;
  readonly busy: boolean;
  readonly onTreeQueryChange: (q: string) => void;
  readonly onSelectChannel: (cid: string) => void;
  readonly onStartNewChannel: () => void;
  readonly onReorderChannels: (fromIndex: number, toIndex: number) => void;
}

export function ChannelListRail({
  channels,
  channelIds,
  profiles,
  profileIds,
  channelStats,
  selectedChannel,
  creatingChannel,
  treeQuery,
  busy,
  onTreeQueryChange,
  onSelectChannel,
  onStartNewChannel,
  onReorderChannels,
}: ChannelListRailProps) {
  const [draggingChannelId, setDraggingChannelId] = useState<string | null>(null);
  const [dragOverChannel, setDragOverChannel] = useState<{ id: string; pos: 'before' | 'after' } | null>(null);

  return (
    <aside className="mm-provider-rail" aria-label="模型渠道列表">
      <div className="mm-rail-search">
        <Search size={13} strokeWidth={ICON_STROKE_WIDTH} className="text-ink-faint" aria-hidden="true" />
        <input
          type="text"
          aria-label="搜索渠道或模型"
          placeholder="筛选渠道 / 模型"
          value={treeQuery}
          onChange={(e) => onTreeQueryChange(e.target.value)}
        />
      </div>

      <div className="mm-rail-list">
        {channelIds.map((cid, chIdx) => {
          const ch = channels[cid];
          const stats = channelStats[cid] ?? { count: 0, absentCount: 0 };
          const active = !creatingChannel && selectedChannel === cid;
          const q = treeQuery.trim().toLowerCase();
          if (
            q &&
            !cid.toLowerCase().includes(q) &&
            !profileIds.some(
              (id) =>
                profiles[id]?.channel === cid &&
                `${id} ${profiles[id]?.model_id ?? ''}`.toLowerCase().includes(q),
            )
          ) {
            return null;
          }
          const canReorderCh = !busy && !q && channelIds.length > 1;
          const isDraggingCh = draggingChannelId === cid;
          const dropPosCh = dragOverChannel?.id === cid ? dragOverChannel.pos : null;
          return (
            <div
              key={cid}
              draggable={canReorderCh}
              onDragStart={(e) => {
                if (!canReorderCh) return;
                setDraggingChannelId(cid);
                e.dataTransfer.effectAllowed = 'move';
                e.dataTransfer.setData('text/plain', cid);
              }}
              onDragOver={(e) => {
                if (!canReorderCh || !draggingChannelId || draggingChannelId === cid) return;
                e.preventDefault();
                e.dataTransfer.dropEffect = 'move';
                const rect = e.currentTarget.getBoundingClientRect();
                const pos = e.clientY < rect.top + rect.height / 2 ? 'before' : 'after';
                setDragOverChannel((prev) => (prev?.id === cid && prev.pos === pos ? prev : { id: cid, pos }));
              }}
              onDragLeave={() => {
                setDragOverChannel((prev) => (prev?.id === cid ? null : prev));
              }}
              onDrop={(e) => {
                e.preventDefault();
                const srcId = draggingChannelId || e.dataTransfer.getData('text/plain');
                const pos = dragOverChannel?.id === cid ? dragOverChannel.pos : 'after';
                setDraggingChannelId(null);
                setDragOverChannel(null);
                if (!canReorderCh || !srcId || srcId === cid) return;
                const fromIndex = channelIds.indexOf(srcId);
                if (fromIndex < 0) return;
                const rawTarget = pos === 'before' ? chIdx : chIdx + 1;
                const toIndex = fromIndex < rawTarget ? rawTarget - 1 : rawTarget;
                onReorderChannels(fromIndex, toIndex);
              }}
              onDragEnd={() => {
                setDraggingChannelId(null);
                setDragOverChannel(null);
              }}
              className={`mm-provider-row${active ? ' is-selected' : ''}${isDraggingCh ? ' is-dragging' : ''}${
                dropPosCh === 'before' ? ' is-drop-before' : dropPosCh === 'after' ? ' is-drop-after' : ''
              }`}
            >
              <button
                type="button"
                aria-current={active ? 'page' : undefined}
                className="mm-provider-item"
                disabled={busy}
                onClick={() => onSelectChannel(cid)}
              >
                <span
                  className={`mm-status-dot${ch.credential_configured ? ' is-ok' : ' is-warn'}`}
                  title={ch.credential_configured ? '已配置密钥' : '未配置密钥'}
                />
                <span className="mm-provider-item-body">
                  <span className="mm-provider-item-name">{cid}</span>
                  <span className="mm-provider-item-meta tabular-nums">
                    {stats.count} 个模型
                    {stats.absentCount > 0 && (
                      <span className="mm-provider-item-absent"> · {stats.absentCount} 已下线</span>
                    )}
                  </span>
                </span>
              </button>
              {canReorderCh && (
                <div className="mm-provider-order-btns" aria-label={`调整渠道 ${cid} 顺序`}>
                  <button
                    type="button"
                    className="mm-mini-order-btn"
                    title="上移渠道"
                    aria-label={`上移渠道 ${cid}`}
                    disabled={busy || chIdx === 0}
                    onClick={(e) => {
                      e.stopPropagation();
                      onReorderChannels(chIdx, chIdx - 1);
                    }}
                  >
                    <ChevronUp size={12} />
                  </button>
                  <button
                    type="button"
                    className="mm-mini-order-btn"
                    title="下移渠道"
                    aria-label={`下移渠道 ${cid}`}
                    disabled={busy || chIdx === channelIds.length - 1}
                    onClick={(e) => {
                      e.stopPropagation();
                      onReorderChannels(chIdx, chIdx + 1);
                    }}
                  >
                    <ChevronDown size={12} />
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="mm-rail-footer">
        <Button variant="secondary" size="sm" className="w-full justify-center" disabled={busy} onClick={onStartNewChannel}>
          <Plus size={14} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" />
          <span>添加渠道</span>
        </Button>
      </div>
    </aside>
  );
}
