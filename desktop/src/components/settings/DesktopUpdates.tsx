import { useEffect, useState } from 'react';
import { invoke, isTauri } from '@tauri-apps/api/core';
import { Button } from '../ui';

type Update = {
  version: string;
  source?: boolean;
  available?: string;
  pending?: string;
  digest?: string;
  bytes?: number;
};

export function DesktopUpdates() {
  const [info, setInfo] = useState<Update>();
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState('');

  async function run(action: string, digest?: string) {
    setBusy(action);
    setMessage('');
    try {
      const result = await invoke<Update | null>('desktop_update', { action, digest });
      if (!result) return;
      setInfo(result);
      if (action === 'check' && !result.available && !result.pending) setMessage('已是最新稳定版。');
    } catch (error) {
      setMessage(`更新操作失败：${String(error)}`);
    } finally {
      setBusy('');
    }
  }

  useEffect(() => {
    if (isTauri()) void run('status');
  }, []);
  if (!isTauri()) return null;
  return (
    <section className="nova-settings-card mt-4 space-y-3 p-4 sm:p-5" aria-label="桌面更新">
      <h3 className="nova-settings-topic-title">桌面更新 {info && `· ${info.version}`}</h3>
      <div className="text-[13px] text-ink-soft break-words" role="status">
        {info?.source ? '源码或非托管版本，请通过原安装渠道更新。' : info?.pending ? (
          `已准备 ${info.pending}。保存工作并退出，下次从 NOVA.exe 启动时将备份状态并升级。`
        ) : busy ? (busy === 'stage' ? '正在下载并校验组件…' : '正在读取并校验版本信息…') : message || (
          info?.available ? `发现 ${info.available}，需下载约 ${((info.bytes ?? 0) / 1e6).toFixed(1)} MB。` :
          '手动检查稳定版，或选择官方完整 ZIP 离线升级。请勿直接覆盖安装目录。'
        )}
      </div>
      {!info?.source && !info?.pending && (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="secondary" disabled={!!busy} onClick={() => void run('check')}>检查更新</Button>
          {info?.available && <Button size="sm" disabled={!!busy} onClick={() => void run('stage', info.digest)}>下载 {info.available}</Button>}
          <Button size="sm" variant="secondary" disabled={!!busy} onClick={() => void run('offline')}>导入离线包</Button>
        </div>
      )}
    </section>
  );
}
