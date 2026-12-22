/** App-owned desktop chrome; never rendered in the browser preview. */
import { useEffect, useState } from 'react';
import { getCurrentWindow } from '@tauri-apps/api/window';
import { Copy, ICON_STROKE_WIDTH, Minus, Square, X } from '../ui';

export function WindowChrome() {
 const [maximized, setMaximized] = useState(false);
 const [error, setError] = useState('');
 useEffect(() => {
  const win = getCurrentWindow();
  let alive = true;
  const update = () => { void win.isMaximized().then(value => { if (alive) setMaximized(value); }).catch(() => {}); };
  update();
  const listening = win.onResized(update);
  return () => { alive = false; void listening.then(unlisten => unlisten()).catch(() => {}); };
 }, []);
 const act = async (action: 'minimize' | 'toggleMaximize' | 'close') => {
  try { setError(''); await getCurrentWindow()[action](); }
  catch { setError('窗口操作失败，请重试；也可使用 Alt+F4 关闭窗口。'); }
 };
 return <>
  <header className="nova-window-chrome" aria-label="窗口标题栏">
   <div data-tauri-drag-region className="nova-window-drag" title="拖动窗口 · 双击最大化或还原" />
   <div className="nova-window-controls">
    <button type="button" aria-label="最小化窗口" title="最小化" onClick={() => void act('minimize')}><Minus size={14} strokeWidth={ICON_STROKE_WIDTH}/></button>
    <button type="button" aria-label={maximized ? '还原窗口' : '最大化窗口'} title={maximized ? '还原' : '最大化'} onClick={() => void act('toggleMaximize')}>{maximized ? <Copy size={13} strokeWidth={ICON_STROKE_WIDTH}/> : <Square size={12} strokeWidth={ICON_STROKE_WIDTH}/>}</button>
    <button type="button" className="nova-window-close" aria-label="关闭窗口" title="关闭" onClick={() => void act('close')}><X size={16} strokeWidth={ICON_STROKE_WIDTH}/></button>
   </div>
  </header>
  {error && <div role="alert" className="nova-window-error">{error}</div>}
 </>;
}
