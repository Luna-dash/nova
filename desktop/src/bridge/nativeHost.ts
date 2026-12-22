/** Native desktop host seam isolating all @tauri-apps/* APIs from shared UI code. */
import { convertFileSrc, invoke } from '@tauri-apps/api/core';
import { getCurrentWebview } from '@tauri-apps/api/webview';

export function isDesktopHost(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
}

export function pickImages(): Promise<string[]> {
  if (!isDesktopHost()) return Promise.resolve([]);
  return invoke<string[]>('pick_images');
}

export function pickDirectory(initial?: string): Promise<string | null> {
  if (!isDesktopHost()) return Promise.resolve(null);
  return invoke<string | null>('pick_workspace', { initial: initial || null });
}

export async function publishHtmlPreview(html: string | null): Promise<string> {
  if (!isDesktopHost()) return '';
  const id = await invoke<string>('publish_preview', { html });
  return id ? convertFileSrc(id, 'nova-preview') : '';
}

export function subscribeNativeFileDrop(onDrop: (paths: string[]) => void): () => void {
  if (!isDesktopHost()) {
    return () => {};
  }
  const subscription = getCurrentWebview().onDragDropEvent(event => {
    if (event.payload.type === 'drop') {
      onDrop(event.payload.paths);
    }
  });
  return () => {
    void subscription.then(unlisten => unlisten());
  };
}
