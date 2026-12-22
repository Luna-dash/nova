/** Self-contained cloud model-config sync workflow & confirmation dialog state (NVMS1). */
import { useState } from 'react';
import { getBridgeClient } from '../../bridge';
import { getModelSyncStore } from '../../bridge/stores';
import type { InspectSyncStatusOutput, ModelsState } from '../../generated/bridgeContract';
import {
  describeSyncFailure,
  formatSyncBundleDiff,
  formatSyncOverview,
  MODEL_SYNC_CONFIRM,
} from './modelSyncUi';
import type { SyncDialogState } from './types';

export interface UseModelSyncActionsOptions {
  readonly busy: boolean;
  readonly anyDirty: boolean;
  readonly onError: (msg: string) => void;
  readonly onNotice: (msg: string) => void;
  readonly onFetchedModelsState: (state: ModelsState) => void;
}

export function useModelSyncActions(options: UseModelSyncActionsOptions) {
  const client = getBridgeClient();
  const syncStore = getModelSyncStore();
  const [syncBusy, setSyncBusy] = useState<'inspect' | 'upload' | 'fetch' | null>(null);
  const [syncDialog, setSyncDialog] = useState<SyncDialogState | null>(null);

  async function handleInspectCloudSync() {
    if (syncBusy || options.busy) return;
    setSyncBusy('inspect');
    options.onError('');
    try {
      const status: InspectSyncStatusOutput = await client.call('model_sync.inspect_status', {});
      const diffText = status.in_sync
        ? '本机三份模型配置文件（channels / models / settings.toml）与云端完全一致。'
        : status.remote_exists
          ? formatSyncBundleDiff(status.fetch_diff)
          : '云端目前尚无 NOVA 模型配置记录（404），可由主设备点击「上传」发布首份配置。';
      setSyncDialog({
        mode: 'inspect',
        title: '云端模型同步状态',
        message: status.in_sync ? '当前已与云端同步。' : '以下为云端与本机的差异对比（云端 → 本机）：',
        overview: formatSyncOverview(status),
        diffText,
        warnings: status.vault_ref_warnings ?? [],
      });
      void syncStore.refresh({ background: true });
    } catch (e) {
      const fb = describeSyncFailure('inspect', e);
      setSyncDialog({ mode: 'alert', title: fb.title, message: fb.message, detail: fb.detail });
    } finally {
      setSyncBusy(null);
    }
  }

  async function handlePrepareUploadSync() {
    if (syncBusy || options.busy) return;
    if (options.anyDirty && !window.confirm('当前页面有尚未保存到本地的草稿，云端上传仅包含已保存的磁盘配置，继续？')) {
      return;
    }
    setSyncBusy('upload');
    options.onError('');
    try {
      const status = await client.call('model_sync.inspect_status', {});
      if (status.in_sync) {
        options.onNotice('云端已是最新模型配置，无需重复上传。');
        return;
      }
      setSyncDialog({
        mode: 'upload',
        title: MODEL_SYNC_CONFIRM.upload.title,
        message: MODEL_SYNC_CONFIRM.upload.message,
        overview: formatSyncOverview(status),
        diffText: formatSyncBundleDiff(status.upload_diff),
        warnings: status.vault_ref_warnings ?? [],
        expectedEtag: status.remote_meta?.etag ?? null,
        tone: 'primary',
        confirmLabel: MODEL_SYNC_CONFIRM.upload.confirmText,
      });
    } catch (e) {
      const fb = describeSyncFailure('upload', e);
      setSyncDialog({ mode: 'alert', title: fb.title, message: fb.message, detail: fb.detail });
    } finally {
      setSyncBusy(null);
    }
  }

  async function handlePrepareFetchSync() {
    if (syncBusy || options.busy) return;
    if (options.anyDirty && !window.confirm('下载云端配置会放弃本页尚未保存的本地草稿，继续？')) {
      return;
    }
    setSyncBusy('fetch');
    options.onError('');
    try {
      const status = await client.call('model_sync.inspect_status', {});
      if (!status.remote_exists) {
        setSyncDialog({
          mode: 'alert',
          title: '云端尚无配置',
          message: '云端目前还没有可下载的 NOVA 模型配置（404）。请先在主设备点击「上传」发布首份配置。',
        });
        return;
      }
      if (status.in_sync) {
        options.onNotice('本机配置已与云端完全一致，无需下载。');
        return;
      }
      setSyncDialog({
        mode: 'fetch',
        title: MODEL_SYNC_CONFIRM.fetch.title,
        message: MODEL_SYNC_CONFIRM.fetch.message,
        overview: formatSyncOverview(status),
        diffText: formatSyncBundleDiff(status.fetch_diff),
        warnings: status.vault_ref_warnings ?? [],
        tone: 'danger',
        confirmLabel: MODEL_SYNC_CONFIRM.fetch.confirmText,
      });
    } catch (e) {
      const fb = describeSyncFailure('fetch', e);
      setSyncDialog({ mode: 'alert', title: fb.title, message: fb.message, detail: fb.detail });
    } finally {
      setSyncBusy(null);
    }
  }

  async function confirmSyncDialogAction() {
    if (!syncDialog || syncBusy) return;
    if (syncDialog.mode === 'upload') {
      const expectedEtag = syncDialog.expectedEtag ?? null;
      setSyncBusy('upload');
      options.onError('');
      try {
        const res = await client.call('model_sync.upload', { expected_etag: expectedEtag });
        setSyncDialog(null);
        void syncStore.refresh({ background: true });
        if (res.pending_confirmation) {
          setSyncDialog({
            mode: 'alert',
            title: '配置已提交，回读暂未确认',
            message: res.message,
            warnings: res.vault_ref_warnings ?? [],
          });
        } else {
          options.onNotice(res.message);
        }
      } catch (e) {
        const fb = describeSyncFailure('upload', e);
        setSyncDialog({ mode: 'alert', title: fb.title, message: fb.message, detail: fb.detail });
      } finally {
        setSyncBusy(null);
      }
      return;
    }

    if (syncDialog.mode === 'fetch') {
      setSyncBusy('fetch');
      options.onError('');
      try {
        const res = await client.call('model_sync.fetch', {});
        setSyncDialog(null);
        void syncStore.refresh({ background: true });
        if (res.changed && res.models_state) {
          options.onFetchedModelsState(res.models_state);
        }
        const backupNote = res.backup_path ? `（备份位置：${res.backup_path}）` : '';
        if (res.vault_ref_warnings && res.vault_ref_warnings.length > 0) {
          setSyncDialog({
            mode: 'alert',
            title: '云端模型配置已同步到本机',
            message: `${res.message}${backupNote}`,
            warnings: res.vault_ref_warnings,
          });
        } else {
          options.onNotice(`${res.message}${backupNote}`);
        }
      } catch (e) {
        const fb = describeSyncFailure('fetch', e);
        setSyncDialog({ mode: 'alert', title: fb.title, message: fb.message, detail: fb.detail });
      } finally {
        setSyncBusy(null);
      }
    }
  }

  return {
    syncBusy,
    syncDialog,
    setSyncDialog,
    handleInspectCloudSync,
    handlePrepareUploadSync,
    handlePrepareFetchSync,
    confirmSyncDialogAction,
  };
}
