/**
 * Model management shell orchestrating default-model bar, cloud sync, tabs,
 * and dialogs on top of `useModelEditorState` and `useModelSyncActions`.
 */
import {
  Button,
  Check,
  Cloud,
  CloudDownload,
  CloudUpload,
  ICON_STROKE_WIDTH,
  Notice,
  RefreshCw,
  Star,
} from '../ui';
import { SearchableSelect } from '../layout/SearchableSelect';
import { AdvancedJsonTab } from './AdvancedJsonTab';
import { ChannelConnectionCard } from './ChannelConnectionCard';
import { ChannelListRail } from './ChannelListRail';
import { DeleteModelDialog } from './DeleteModelDialog';
import { ModelListPanel } from './ModelListPanel';
import { ModelSyncDialog } from './ModelSyncDialog';
import { RoutingTab } from './RoutingTab';
import { useModelEditorState } from './useModelEditorState';
import { useModelSyncActions } from './useModelSyncActions';
import './ModelManager.css';

export function ModelManager() {
  const editor = useModelEditorState();
  const sync = useModelSyncActions({
    busy: editor.busy,
    anyDirty: editor.anyDirty,
    onError: editor.setError,
    onNotice: editor.setNotice,
    onFetchedModelsState: editor.applyExternalFetchedState,
  });

  const { config, profiles, profileIds, channelIds } = editor;

  return (
    <div className="model-manager" data-model-manager>
      {/* Sticky top DefaultModelBar */}
      <div className="mm-default-bar" data-default-model-bar>
        <div className="mm-default-bar-main">
          <span className="mm-default-label">
            <Star size={14} strokeWidth={ICON_STROKE_WIDTH} className="text-accent" aria-hidden="true" />
            <span>新会话默认模型</span>
          </span>
          <div className="mm-default-picker">
            <SearchableSelect
              id="mm-default-model-select"
              options={editor.defaultModelOptions}
              value={editor.defaultMainId}
              onChange={(val) => void editor.setGlobalDefault(val, sync.syncBusy)}
              ariaLabel="新会话默认模型"
              emptyText="选择默认模型"
              searchPlaceholder="搜索模型或渠道…"
              disabled={editor.busy || sync.syncBusy !== null || profileIds.length === 0}
              density="compact"
              panelMinWidth={340}
              buttonClassName="mm-default-select-btn"
              triggerLabel={
                editor.defaultMainId ? (
                  <span className="flex min-w-0 items-baseline gap-1.5">
                    <span className="truncate font-medium text-ink">{editor.defaultMainId}</span>
                    {profiles[editor.defaultMainId]?.channel && (
                      <span className="truncate text-[11.5px] text-ink-faint">
                        {profiles[editor.defaultMainId].channel}
                      </span>
                    )}
                  </span>
                ) : undefined
              }
            />
          </div>
          {editor.defaultSavedTick && (
            <span className="mm-saved-tick" role="status">
              <Check size={13} strokeWidth={2.2} aria-hidden="true" />
              <span>已保存</span>
            </span>
          )}
        </div>
        <div className="mm-default-bar-aside">
          {config && (
            <span className="mm-stats-pill tabular-nums">
              {channelIds.length} 渠道 · {profileIds.length} 模型 · {editor.effectivePool.length} 常用
            </span>
          )}
          <div className="mm-sync-actions" role="group" aria-label="云端模型配置同步">
            <Button
              variant="secondary"
              size="sm"
              disabled={editor.busy || sync.syncBusy !== null}
              title="对比云端与本机模型配置差异"
              onClick={() => void sync.handleInspectCloudSync()}
            >
              <Cloud size={13} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" />
              <span>{sync.syncBusy === 'inspect' ? '对比中…' : '对比云端'}</span>
            </Button>
            <Button
              variant="secondary"
              size="sm"
              disabled={editor.busy || sync.syncBusy !== null || (editor.syncCfg !== null && !editor.syncCfg.can_upload)}
              title={
                editor.syncCfg && !editor.syncCfg.can_upload
                  ? '当前设备未配置高级上传口令（只读模式），请在「设置 → 模型同步」配置'
                  : '加密上传本机模型配置到云端'
              }
              onClick={() => void sync.handlePrepareUploadSync()}
            >
              <CloudUpload size={13} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" />
              <span>{sync.syncBusy === 'upload' ? '上传中…' : '上传'}</span>
            </Button>
            <Button
              variant="secondary"
              size="sm"
              disabled={editor.busy || sync.syncBusy !== null}
              title="从云端下载最新加密配置并覆盖本机（覆盖前自动备份）"
              onClick={() => void sync.handlePrepareFetchSync()}
            >
              <CloudDownload size={13} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" />
              <span>{sync.syncBusy === 'fetch' ? '下载中…' : '下载'}</span>
            </Button>
          </div>
          <Button
            variant="secondary"
            size="sm"
            disabled={editor.busy || sync.syncBusy !== null}
            onClick={() => void editor.load(false, sync.syncBusy)}
          >
            <RefreshCw size={13} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" />
            <span>重新载入</span>
          </Button>
        </div>
      </div>

      {editor.syncCfg?.auto_sync?.result === 'update_available' && (
        <Notice tone="info" className="mb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{editor.syncCfg.auto_sync.message}</span>
            <Button
              variant="primary"
              size="xs"
              disabled={editor.busy || sync.syncBusy !== null}
              onClick={() => void sync.handlePrepareFetchSync()}
            >
              对比并下载
            </Button>
          </div>
        </Notice>
      )}

      {editor.externalUpdatePending && (
        <Notice tone="warning" className="mb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>模型配置已在外部更新，当前页面保留着你的未保存草稿基线；如需基于最新版编辑，请重新载入。</span>
            <Button
              variant="secondary"
              size="xs"
              disabled={editor.busy || sync.syncBusy !== null}
              onClick={() => void editor.load(false, sync.syncBusy)}
            >
              放弃草稿并载入新版
            </Button>
          </div>
        </Notice>
      )}

      {editor.draftConflictMessage && (
        <Notice tone="warning" role="alert" className="mb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{editor.draftConflictMessage}</span>
            <Button
              variant="secondary"
              size="xs"
              disabled={editor.busy || sync.syncBusy !== null}
              onClick={() => void editor.load(false, sync.syncBusy)}
            >
              放弃草稿并载入新版
            </Button>
          </div>
        </Notice>
      )}

      {/* 3-tab navigation */}
      <div role="tablist" aria-label="模型管理分区" className="mm-tabs">
        {(
          [
            ['channels', '渠道与模型'],
            ['routing', '用途与备用链'],
            ['advanced', '高级配置'],
          ] as const
        ).map(([id, label]) => {
          const active = editor.tab === id;
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={active}
              data-model-tab={id}
              className={`mm-tab${active ? ' is-active' : ''}`}
              onClick={() => editor.setTab(id)}
            >
              {label}
            </button>
          );
        })}
      </div>

      {editor.error && (
        <Notice tone="danger" role="alert" className="mb-3">
          {editor.error}
        </Notice>
      )}
      {editor.notice && (
        <Notice tone="info" role="status" className="mb-3">
          {editor.notice}
        </Notice>
      )}

      {!config ? (
        <p className="py-8 text-center text-ink-soft">{editor.busy ? '正在载入模型配置…' : '模型配置未载入'}</p>
      ) : editor.tab === 'channels' ? (
        <div className="mm-workspace">
          <ChannelListRail
            channels={config.channels}
            channelIds={channelIds}
            profiles={profiles}
            profileIds={profileIds}
            channelStats={editor.channelStats}
            selectedChannel={editor.selectedChannel}
            creatingChannel={editor.creatingChannel}
            treeQuery={editor.treeQuery}
            busy={editor.busy}
            onTreeQueryChange={editor.setTreeQuery}
            onSelectChannel={editor.selectChannel}
            onStartNewChannel={editor.startNewChannel}
            onReorderChannels={(from, to) => void editor.reorderChannels(from, to, sync.syncBusy)}
          />

          <section className="mm-provider-pane" aria-label="渠道与模型详情">
            <ChannelConnectionCard
              mode={editor.creatingChannel || !editor.currentChannelMeta ? 'create' : 'edit'}
              selectedChannel={editor.selectedChannel}
              channelIds={channelIds}
              channelMeta={editor.currentChannelMeta}
              channelFormOpen={editor.channelFormOpen}
              channelDraft={editor.channelDraft}
              channelDirty={editor.channelDirty}
              vaultRefs={editor.vaultRefs}
              fetchState={editor.fetchState}
              busy={editor.busy}
              onToggleFormOpen={() => editor.setChannelFormOpen((v) => !v)}
              onDraftChange={editor.updateChannelDraft}
              onSave={() => void editor.saveChannel(sync.syncBusy)}
              onCancelCreate={editor.cancelNewChannel}
              onMigrateToVault={(cid) => void editor.migrateChannelToVault(cid, sync.syncBusy)}
              onDeleteChannel={editor.openDeleteChannelModal}
              onProbeDraft={() => void editor.fetchChannelModels('', true)}
              onCancelProbe={() => {
                editor.abortActiveProbe();
                editor.setFetchState({ status: 'idle', message: '' });
              }}
            />

            {!editor.creatingChannel && editor.currentChannelMeta && (
              <ModelListPanel
                selectedChannel={editor.selectedChannel}
                channelIds={channelIds}
                profiles={profiles}
                profileIds={profileIds}
                currentChannelModels={editor.currentChannelModels}
                defaults={config.models?.defaults}
                defaultMainId={editor.defaultMainId}
                compactionModelId={editor.compactionModelId}
                fallbackMainSet={editor.fallbackMainSet}
                effectivePool={editor.effectivePool}
                liveModels={editor.currentChannelCatalog.liveModels}
                absentProfileIds={editor.currentChannelCatalog.absentProfileIds}
                treeQuery={editor.treeQuery}
                busy={editor.busy}
                addPanelOpen={editor.addPanelOpen}
                fetchState={editor.fetchState}
                editingModel={editor.editingModel}
                replacingProfileId={editor.replacingProfileId}
                onRefreshCatalog={() => void editor.fetchChannelModels(editor.selectedChannel, editor.channelDirty)}
                onToggleAddPanel={() =>
                  editor.addPanelOpen ? editor.setAddPanelOpen(false) : editor.openAddModelPanel()
                }
                onCloseAddPanel={() => editor.setAddPanelOpen(false)}
                onCancelProbe={() => {
                  editor.abortActiveProbe();
                  editor.setFetchState({ status: 'idle', message: '' });
                }}
                onConfirmAddModels={(targetIds) => editor.confirmAddModels(targetIds, sync.syncBusy)}
                onReorderModels={(from, to) => void editor.reorderChannelModels(from, to, sync.syncBusy)}
                onSetDefault={(id) => void editor.setGlobalDefault(id, sync.syncBusy)}
                onToggleEditModel={editor.openModelEditor}
                onChangeEditingModel={editor.setEditingModel}
                onSaveModelDraft={() => void editor.saveModelDraft(sync.syncBusy)}
                onCancelEditModel={() => editor.setEditingModel(null)}
                onDeleteModel={editor.openDeleteModelModal}
                onTogglePool={(id, checked) => void editor.toggleModelInPool(id, checked, sync.syncBusy)}
                onSetReplacingProfileId={editor.setReplacingProfileId}
                onConfirmQuickReplace={(oldId, targetId, alsoRename) =>
                  void editor.confirmQuickReplace(oldId, targetId, alsoRename, sync.syncBusy)
                }
              />
            )}
          </section>
        </div>
      ) : editor.tab === 'routing' && editor.routingDraft ? (
        <RoutingTab
          draft={editor.routingDraft}
          dirty={editor.routingDirty}
          busy={editor.busy}
          channelIds={channelIds}
          profileIds={profileIds}
          profiles={profiles}
          onChange={editor.updateRoutingDraft}
          onSave={() => void editor.saveRouting(sync.syncBusy)}
        />
      ) : (
        <AdvancedJsonTab
          value={editor.advancedJson}
          dirty={editor.advancedDirty}
          busy={editor.busy}
          onChange={editor.updateAdvancedJson}
          onSave={() => void editor.saveAdvanced(sync.syncBusy)}
        />
      )}

      <ModelSyncDialog
        dialog={sync.syncDialog}
        syncBusy={sync.syncBusy}
        onClose={() => sync.setSyncDialog(null)}
        onConfirm={() => void sync.confirmSyncDialogAction()}
      />

      <DeleteModelDialog
        config={config}
        profiles={profiles}
        profileIds={profileIds}
        deleteModal={editor.deleteModal}
        busy={editor.busy}
        onChange={editor.setDeleteModal}
        onConfirm={() => void editor.confirmDelete(sync.syncBusy)}
      />
    </div>
  );
}
