/** Channel models card: discovery/batch-add panel, reorderable model list, quick replace & inline editor. */
import { useEffect, useMemo, useState } from 'react';
import type { CatalogModelSummary } from '../../api';
import {
  AlertTriangle,
  ArrowUpRight,
  Badge,
  Button,
  Check,
  ChevronDown,
  ChevronUp,
  GripVertical,
  ICON_STROKE_WIDTH,
  LoaderCircle,
  Notice,
  Pencil,
  Plus,
  RefreshCw,
  Star,
  Switch,
  Trash2,
  X,
} from '../ui';
import { buildImportedModelDraft, formatCapacity, protocolShortLabel } from './modelManagerLogic';
import { ModelProfileEditor } from './ModelProfileEditor';
import type { FetchProbeState, ModelDraftState } from './types';

export interface ModelListPanelProps {
  readonly selectedChannel: string;
  readonly channelIds: string[];
  readonly profiles: Record<string, Record<string, any>>;
  readonly profileIds: string[];
  readonly currentChannelModels: string[];
  readonly defaults?: Record<string, any>;
  readonly defaultMainId: string;
  readonly compactionModelId: string;
  readonly fallbackMainSet: Set<string>;
  readonly effectivePool: string[];
  readonly liveModels: CatalogModelSummary[];
  readonly absentProfileIds: Set<string>;
  readonly treeQuery: string;
  readonly busy: boolean;
  readonly addPanelOpen: boolean;
  readonly fetchState: FetchProbeState;
  readonly editingModel: ModelDraftState | null;
  readonly replacingProfileId: string | null;
  readonly onRefreshCatalog: () => void;
  readonly onToggleAddPanel: () => void;
  readonly onCloseAddPanel: () => void;
  readonly onCancelProbe: () => void;
  readonly onConfirmAddModels: (targetIds: string[]) => Promise<boolean>;
  readonly onReorderModels: (fromIndex: number, toIndex: number) => void;
  readonly onSetDefault: (id: string) => void;
  readonly onToggleEditModel: (id: string) => void;
  readonly onChangeEditingModel: (updater: (old: ModelDraftState | null) => ModelDraftState | null) => void;
  readonly onSaveModelDraft: () => void;
  readonly onCancelEditModel: () => void;
  readonly onDeleteModel: (id: string) => void;
  readonly onTogglePool: (id: string, checked: boolean) => void;
  readonly onSetReplacingProfileId: (id: string | null) => void;
  readonly onConfirmQuickReplace: (oldProfileId: string, targetModelId: string, alsoRename: boolean) => void;
}

export function ModelListPanel({
  selectedChannel,
  channelIds,
  profiles,
  profileIds,
  currentChannelModels,
  defaults,
  defaultMainId,
  compactionModelId,
  fallbackMainSet,
  effectivePool,
  liveModels,
  absentProfileIds,
  treeQuery,
  busy,
  addPanelOpen,
  fetchState,
  editingModel,
  replacingProfileId,
  onRefreshCatalog,
  onToggleAddPanel,
  onCloseAddPanel,
  onCancelProbe,
  onConfirmAddModels,
  onReorderModels,
  onSetDefault,
  onToggleEditModel,
  onChangeEditingModel,
  onSaveModelDraft,
  onCancelEditModel,
  onDeleteModel,
  onTogglePool,
  onSetReplacingProfileId,
  onConfirmQuickReplace,
}: ModelListPanelProps) {
  // Local UI-only state scoped to this panel
  const [addInput, setAddInput] = useState('');
  const [selectedAddIds, setSelectedAddIds] = useState<Set<string>>(() => new Set());
  const [replaceTargetModelId, setReplaceTargetModelId] = useState('');
  const [replaceAlsoRename, setReplaceAlsoRename] = useState(true);
  const [draggingModelId, setDraggingModelId] = useState<string | null>(null);
  const [dragOverModel, setDragOverModel] = useState<{ id: string; pos: 'before' | 'after' } | null>(null);

  // Reset discovery selection when channel switches or add panel closes
  useEffect(() => {
    setAddInput('');
    setSelectedAddIds(new Set());
  }, [selectedChannel, addPanelOpen]);

  const configuredUpstreamByChannel = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const id of profileIds) {
      const m = profiles[id];
      if (m?.channel !== selectedChannel) continue;
      const mid = String(m.model_id ?? '');
      if (!mid) continue;
      map.set(mid, [...(map.get(mid) ?? []), id]);
    }
    return map;
  }, [profileIds, profiles, selectedChannel]);

  const filteredLiveCandidates = useMemo(() => {
    const q = addInput.trim().toLowerCase();
    return liveModels.filter((item) => {
      if (!q) return true;
      return `${item.model_id} ${item.name ?? ''}`.toLowerCase().includes(q);
    });
  }, [liveModels, addInput]);

  const unconfiguredVisibleCandidates = useMemo(
    () => filteredLiveCandidates.filter((item) => !configuredUpstreamByChannel.has(item.model_id)),
    [filteredLiveCandidates, configuredUpstreamByChannel],
  );

  const allUnconfiguredSelected =
    unconfiguredVisibleCandidates.length > 0 &&
    unconfiguredVisibleCandidates.every((item) => selectedAddIds.has(item.model_id));

  async function submitAddModels() {
    const targetIds = selectedAddIds.size > 0 ? [...selectedAddIds] : addInput.trim() ? [addInput.trim()] : [];
    if (targetIds.length === 0) return;
    const ok = await onConfirmAddModels(targetIds);
    if (ok) {
      setAddInput('');
      setSelectedAddIds(new Set());
    }
  }

  return (
    <div className="mm-card mm-models-card">
      <div className="mm-card-head">
        <div className="flex flex-wrap items-center gap-2">
          <h3>渠道模型列表</h3>
          <Badge tone="neutral">{currentChannelModels.length}</Badge>
          {currentChannelModels.length > 1 && !treeQuery.trim() && (
            <span className="text-xs text-ink-faint">支持拖动或上下调整顺序，同步到会话模型菜单</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || fetchState.status === 'loading'}
            onClick={onRefreshCatalog}
          >
            <RefreshCw
              size={13}
              strokeWidth={ICON_STROKE_WIDTH}
              className={fetchState.status === 'loading' ? 'animate-spin' : ''}
              aria-hidden="true"
            />
            <span>刷新目录</span>
          </Button>
          <Button variant="primary" size="sm" disabled={busy} onClick={onToggleAddPanel}>
            <Plus size={14} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" />
            <span>{addPanelOpen ? '收起添加' : '添加 / 同步模型'}</span>
          </Button>
        </div>
      </div>

      {absentProfileIds.size > 0 && (
        <Notice tone="warning" className="mb-3">
          检测到 <strong>{absentProfileIds.size}</strong> 个已配置模型在「{selectedChannel}」上游目录中已下线。可在下方直接点「替换」更新为当前在线模型，或点垃圾桶清理。
        </Notice>
      )}

      {addPanelOpen && (
        <div className="mm-sync-panel" data-sync-panel>
          <div className="mm-sync-input-row">
            <input
              className="tool-field font-mono"
              aria-label="搜索上游模型或输入模型 ID"
              placeholder="搜索在线模型，或直接输入上游模型 ID 手动添加…"
              value={addInput}
              onChange={(e) => setAddInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  void submitAddModels();
                }
                if (e.key === 'Escape') {
                  onCloseAddPanel();
                }
              }}
            />
            <Button
              variant="primary"
              size="sm"
              disabled={busy || (selectedAddIds.size === 0 && !addInput.trim())}
              onClick={() => void submitAddModels()}
            >
              <Check size={13} aria-hidden="true" />
              <span>{selectedAddIds.size > 0 ? `添加所选 (${selectedAddIds.size})` : '手动添加'}</span>
            </Button>
            <Button variant="ghost" size="sm" aria-label="关闭添加面板" onClick={onCloseAddPanel}>
              <X size={14} />
            </Button>
          </div>

          {fetchState.status === 'loading' && (
            <div className="mm-sync-hint">
              <LoaderCircle size={14} className="animate-spin" aria-hidden="true" />
              <span>{fetchState.message || '正在向渠道拉取实时在线模型…'}</span>
              <button type="button" className="mm-link-btn ml-auto" onClick={onCancelProbe}>
                取消探测
              </button>
            </div>
          )}

          {fetchState.status === 'error' && (
            <div className="mm-sync-err">
              <AlertTriangle size={14} className="shrink-0" aria-hidden="true" />
              <span>拉取目录失败：{fetchState.message}。仍可在上方直接输入模型 ID 并点击「手动添加」。</span>
            </div>
          )}

          {liveModels.length > 0 && (
            <>
              <div className="mm-sync-toolbar">
                <span className="tabular-nums">
                  上游实时在线 {liveModels.length} 个 · 未添加 {unconfiguredVisibleCandidates.length} 个
                </span>
                {unconfiguredVisibleCandidates.length > 0 && (
                  <button
                    type="button"
                    className="mm-link-btn"
                    onClick={() => {
                      setSelectedAddIds((prev) => {
                        const next = new Set(prev);
                        if (allUnconfiguredSelected) {
                          for (const item of unconfiguredVisibleCandidates) next.delete(item.model_id);
                        } else {
                          for (const item of unconfiguredVisibleCandidates) next.add(item.model_id);
                        }
                        return next;
                      });
                    }}
                  >
                    {allUnconfiguredSelected ? '取消全选' : '全选未添加'}
                  </button>
                )}
              </div>
              <div className="mm-sync-list">
                {filteredLiveCandidates.length === 0 ? (
                  <p className="py-3 text-center text-xs text-ink-faint">
                    无匹配的在线模型；可直接点上方「手动添加」创建「{addInput.trim()}」
                  </p>
                ) : (
                  filteredLiveCandidates.map((item) => {
                    const boundProfiles = configuredUpstreamByChannel.get(item.model_id);
                    const alreadyConfigured = Boolean(boundProfiles && boundProfiles.length > 0);
                    const checked = selectedAddIds.has(item.model_id);
                    return (
                      <label
                        key={item.model_id}
                        className={`mm-sync-row${checked ? ' is-picked' : ''}${alreadyConfigured ? ' is-existing' : ''}`}
                      >
                        <input
                          type="checkbox"
                          className="tool-checkbox"
                          disabled={alreadyConfigured}
                          checked={checked}
                          onChange={() => {
                            setSelectedAddIds((prev) => {
                              const next = new Set(prev);
                              if (next.has(item.model_id)) next.delete(item.model_id);
                              else next.add(item.model_id);
                              return next;
                            });
                          }}
                        />
                        <span className="mm-sync-row-id font-mono" title={item.model_id}>
                          {item.model_id}
                        </span>
                        {item.context_window ? (
                          <span className="mm-pill">{formatCapacity(item.context_window)}</span>
                        ) : null}
                        {alreadyConfigured ? (
                          <span className="mm-sync-row-bound">已配置 ({boundProfiles!.join(', ')})</span>
                        ) : (
                          <span className="mm-pill mm-pill-subtle">
                            {protocolShortLabel(buildImportedModelDraft(item, selectedChannel, profiles).protocol)}
                          </span>
                        )}
                      </label>
                    );
                  })
                )}
              </div>
            </>
          )}
        </div>
      )}

      <div className="mm-model-list">
        {currentChannelModels.length === 0 ? (
          <div className="mm-empty-models">
            <p>{treeQuery.trim() ? '没有匹配筛选条件的模型' : '该渠道尚未配置模型'}</p>
            {!treeQuery.trim() && (
              <Button variant="secondary" size="sm" onClick={onToggleAddPanel}>
                <Plus size={13} aria-hidden="true" />
                <span>拉取或添加第一个模型</span>
              </Button>
            )}
          </div>
        ) : (
          currentChannelModels.map((id, modelIdx) => {
            const m = profiles[id];
            const isDefault = defaultMainId === id;
            const isCompaction = compactionModelId === id;
            const isFallback = fallbackMainSet.has(id);
            const isInPool = effectivePool.includes(id);
            const isAbsent = absentProfileIds.has(id);
            const isEditing = editingModel?.originalId === id;
            const isReplacing = replacingProfileId === id;
            const reasoningOpts: string[] = Array.isArray(m.reasoning?.options) ? m.reasoning.options : [];
            const effectiveVision = (m.vision ?? defaults?.vision ?? false) === true;
            const canReorderModel = !busy && !treeQuery.trim() && currentChannelModels.length > 1;
            const canDragRow = canReorderModel && !isEditing && !isReplacing;
            const isDraggingRow = draggingModelId === id;
            const dropPosRow = dragOverModel?.id === id ? dragOverModel.pos : null;

            return (
              <div
                key={id}
                data-model-row={id}
                draggable={canDragRow}
                onDragStart={(e) => {
                  if (!canDragRow) return;
                  setDraggingModelId(id);
                  e.dataTransfer.effectAllowed = 'move';
                  e.dataTransfer.setData('text/plain', id);
                }}
                onDragOver={(e) => {
                  if (!canReorderModel || !draggingModelId || draggingModelId === id) return;
                  e.preventDefault();
                  e.dataTransfer.dropEffect = 'move';
                  const rect = e.currentTarget.getBoundingClientRect();
                  const pos = e.clientY < rect.top + rect.height / 2 ? 'before' : 'after';
                  setDragOverModel((prev) => (prev?.id === id && prev.pos === pos ? prev : { id, pos }));
                }}
                onDragLeave={() => {
                  setDragOverModel((prev) => (prev?.id === id ? null : prev));
                }}
                onDrop={(e) => {
                  e.preventDefault();
                  const srcId = draggingModelId || e.dataTransfer.getData('text/plain');
                  const pos = dragOverModel?.id === id ? dragOverModel.pos : 'after';
                  setDraggingModelId(null);
                  setDragOverModel(null);
                  if (!canReorderModel || !srcId || srcId === id) return;
                  const fromIndex = currentChannelModels.indexOf(srcId);
                  if (fromIndex < 0) return;
                  const rawTarget = pos === 'before' ? modelIdx : modelIdx + 1;
                  const toIndex = fromIndex < rawTarget ? rawTarget - 1 : rawTarget;
                  onReorderModels(fromIndex, toIndex);
                }}
                onDragEnd={() => {
                  setDraggingModelId(null);
                  setDragOverModel(null);
                }}
                className={`mm-model-entry${isEditing ? ' is-editing' : ''}${isAbsent ? ' is-absent' : ''}${
                  isDraggingRow ? ' is-dragging' : ''
                }${dropPosRow === 'before' ? ' is-drop-before' : dropPosRow === 'after' ? ' is-drop-after' : ''}`}
              >
                <div className="mm-model-row">
                  {canReorderModel && (
                    <span
                      className={`mm-drag-handle${canDragRow ? '' : ' is-disabled'}`}
                      title={canDragRow ? '按住拖动调整顺序' : '收起编辑后可拖动排序'}
                      aria-hidden="true"
                    >
                      <GripVertical size={14} />
                    </span>
                  )}
                  <div className="mm-model-row-info">
                    <div className="mm-model-row-title-line">
                      <span className="mm-model-row-name">{id}</span>
                      {m.model_id && m.model_id !== id && (
                        <span className="mm-model-row-upstream font-mono" title={`上游 ID: ${m.model_id}`}>
                          {m.model_id}
                        </span>
                      )}
                      {isAbsent && (
                        <Badge tone="warning">
                          <AlertTriangle size={11} aria-hidden="true" />
                          <span>上游已下线</span>
                        </Badge>
                      )}
                    </div>
                    <div className="mm-model-row-badges">
                      <span className="mm-pill">{protocolShortLabel(m.protocol)}</span>
                      {effectiveVision && <span className="mm-pill">视觉</span>}
                      {reasoningOpts.length > 0 && (
                        <span className="mm-pill">思考:{m.reasoning?.default ?? reasoningOpts[0]}</span>
                      )}
                      {m.context_window && (
                        <span className="mm-pill tabular-nums">{formatCapacity(m.context_window)}</span>
                      )}
                      {isDefault && <Badge tone="accent">默认</Badge>}
                      {isCompaction && <Badge tone="selected">整理</Badge>}
                      {isFallback && <Badge tone="neutral">备用</Badge>}
                    </div>
                  </div>

                  <div className="mm-model-row-actions">
                    {canReorderModel && (
                      <div className="mm-order-group" role="group" aria-label={`调整模型 ${id} 顺序`}>
                        <button
                          type="button"
                          className="mm-icon-act"
                          title="上移模型"
                          aria-label={`上移模型 ${id}`}
                          disabled={busy || modelIdx === 0}
                          onClick={() => onReorderModels(modelIdx, modelIdx - 1)}
                        >
                          <ChevronUp size={14} />
                        </button>
                        <button
                          type="button"
                          className="mm-icon-act"
                          title="下移模型"
                          aria-label={`下移模型 ${id}`}
                          disabled={busy || modelIdx === currentChannelModels.length - 1}
                          onClick={() => onReorderModels(modelIdx, modelIdx + 1)}
                        >
                          <ChevronDown size={14} />
                        </button>
                      </div>
                    )}
                    {isAbsent && liveModels.length > 0 && (
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={busy}
                        onClick={() => {
                          if (isReplacing) {
                            onSetReplacingProfileId(null);
                          } else {
                            onCancelEditModel();
                            onSetReplacingProfileId(id);
                            setReplaceTargetModelId(liveModels[0]?.model_id ?? '');
                            setReplaceAlsoRename(true);
                          }
                        }}
                      >
                        <ArrowUpRight size={13} aria-hidden="true" />
                        <span>替换</span>
                      </Button>
                    )}
                    <button
                      type="button"
                      className={`mm-icon-act${isDefault ? ' is-star-on' : ''}`}
                      title={isDefault ? '当前默认会话模型' : '设为默认会话模型'}
                      aria-label={isDefault ? '当前默认会话模型' : `将 ${id} 设为默认模型`}
                      disabled={busy || isDefault}
                      onClick={() => onSetDefault(id)}
                    >
                      <Star size={14} fill={isDefault ? 'currentColor' : 'none'} />
                    </button>
                    <button
                      type="button"
                      className={`mm-icon-act model-tree-model${isEditing ? ' is-active' : ''}`}
                      title="编辑模型参数"
                      aria-label={`编辑模型 ${id}`}
                      aria-expanded={isEditing}
                      disabled={busy}
                      onClick={() => onToggleEditModel(id)}
                    >
                      <Pencil size={14} />
                    </button>
                    <button
                      type="button"
                      className="mm-icon-act mm-icon-danger"
                      title="删除模型"
                      aria-label={`删除模型 ${id}`}
                      disabled={busy}
                      onClick={() => onDeleteModel(id)}
                    >
                      <Trash2 size={14} />
                    </button>
                    <Switch
                      size="sm"
                      checked={isInPool}
                      disabled={busy}
                      aria-label={`在会话菜单中显示 ${id}`}
                      onCheckedChange={(checked) => onTogglePool(id, checked)}
                    />
                  </div>
                </div>

                {isReplacing && (
                  <div className="mm-replace-bar">
                    <label className="mm-replace-select-wrap">
                      <span>替换为在线模型</span>
                      <select
                        className="tool-field font-mono"
                        value={replaceTargetModelId}
                        onChange={(e) => setReplaceTargetModelId(e.target.value)}
                      >
                        {liveModels.map((item) => (
                          <option key={item.model_id} value={item.model_id}>
                            {item.model_id}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="flex cursor-pointer items-center gap-2 text-xs text-ink-soft">
                      <input
                        type="checkbox"
                        className="tool-checkbox"
                        checked={replaceAlsoRename}
                        onChange={(e) => setReplaceAlsoRename(e.target.checked)}
                      />
                      <span>同步更新配置标识（路由与备用链自动跟随）</span>
                    </label>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="primary"
                        size="sm"
                        disabled={busy || !replaceTargetModelId}
                        onClick={() => onConfirmQuickReplace(id, replaceTargetModelId, replaceAlsoRename)}
                      >
                        确认替换
                      </Button>
                      <Button variant="ghost" size="sm" onClick={() => onSetReplacingProfileId(null)}>
                        取消
                      </Button>
                    </div>
                  </div>
                )}

                {isEditing && editingModel && (
                  <ModelProfileEditor
                    draft={editingModel}
                    selectedChannel={selectedChannel}
                    channelIds={channelIds}
                    liveModels={liveModels}
                    defaults={defaults}
                    busy={busy}
                    onChange={onChangeEditingModel}
                    onSubmit={onSaveModelDraft}
                    onCancel={onCancelEditModel}
                  />
                )}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
