import { createContext, memo, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ArrowUpRight, Check, Copy, FileText, FolderOpen, Info, Maximize2, Minimize2, MoreHorizontal, RefreshCw, X, ZoomIn, ZoomOut, ICON_STROKE_WIDTH } from '../ui/icons';
import type { ArtifactInfo, ArtifactPreview, Call } from '../../api';
import { getBridgeClient } from '../../bridge';
import { publishHtmlPreview } from '../../bridge/nativeHost';
import { artifactReferences, type ArtifactRef } from './artifactReferences';
import { code } from '../../lib/codePlugin';
import { StaticDocument } from './StaticDocument';

const labels: Record<string, string> = { html: '网页', image: '图片', markdown: 'Markdown', text: '文本', file: '文件', directory: '文件夹' };
const ARTIFACT_FOCUSABLE_SELECTOR =
 'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], details > summary:first-of-type, iframe, [tabindex]:not([tabindex="-1"])';
function isArtifactFocusableVisible(el: HTMLElement, allowActive = false): boolean {
 if (el.getAttribute('tabindex') === '-1') return false;
 if (getComputedStyle(el).visibility === 'hidden') return false;
 let closedDetails = el.closest('details:not([open])');
 while (closedDetails) {
  const ownSummary = Array.from(closedDetails.children).find(child => child.tagName === 'SUMMARY');
  if (!ownSummary || !ownSummary.contains(el)) return false;
  closedDetails = closedDetails.parentElement?.closest('details:not([open])') ?? null;
 }
 if (el.offsetParent === null) {
  if (!(allowActive && el === document.activeElement)) return false;
 }
 return true;
}
function message(error: unknown) {
 const text = String(error);
 if (/missing|not_found|No such file/.test(text)) return '文件已不存在，请重新生成。';
 if (/size_limit|too_large/.test(text)) return '文件过大，暂不支持内嵌预览，请外部打开。';
 if (/utf8/.test(text)) return '暂不支持此文件编码，请外部打开。';
 if (/denied|unavailable|private|link/.test(text)) return '此文件不在可访问范围内，或已被安全规则拦截。';
 return '操作失败：' + text.slice(0, 300);
}
const Selection = createContext<(ref: ArtifactRef) => void>(() => {});
export function useArtifactSelection() { return useContext(Selection); }
export function ArtifactWorkspace({ children, hidden = false }: { children: ReactNode; hidden?: boolean }) {
 const [selected, select] = useState<ArtifactRef | null>(null);
 const origin = useRef<HTMLElement | null>(null);
 const handleSelect = useCallback((ref: ArtifactRef) => {
  origin.current = document.activeElement as HTMLElement;
  select(ref);
 }, []);
 const close = () => {
  const target = origin.current;
  select(null);
  requestAnimationFrame(() => { if (target?.isConnected) target.focus(); });
 };
 return <Selection.Provider value={handleSelect}>
  <div hidden={hidden} style={hidden ? { display: 'none' } : undefined} className="artifact-host flex h-full min-h-0 min-w-0 flex-1 overflow-hidden">
   <div className="artifact-main flex min-h-0 min-w-0 flex-1 flex-col">{children}</div>
   {selected && !hidden && <ArtifactPanel key={`${selected.call}:${selected.index}`} reference={selected} close={close}/>}
  </div>
 </Selection.Provider>;
}

function HtmlPreview({ html }: { html: string }) {
 const [url, setUrl] = useState('');
 const [error, setError] = useState('');
 useEffect(() => {
  let alive = true;
  void publishHtmlPreview(html).then(nextUrl => { if (alive) setUrl(nextUrl); }).catch(e => { if (alive) setError(message(e)); });
  return () => { alive = false; void publishHtmlPreview(null).catch(() => {}); };
 }, [html]);
 return error ? <p role="alert" className="p-4 text-[13px] text-danger">{error}</p> : url ? <iframe title="HTML产物" sandbox="allow-scripts" referrerPolicy="no-referrer" src={url} className="h-full min-h-[300px] w-full border-0 bg-white"/> : <p className="p-4 text-[13px] text-ink-soft">正在加载预览…</p>;
}

function ImagePreview({ url, title }: { url?: string; title: string }) {
 const [zoom, setZoom] = useState(1);
 const [size, setSize] = useState({ width: 0, height: 0 });
 const [natural, setNatural] = useState({ width: 0, height: 0 });
 const [failed, setFailed] = useState(false);
 const viewport = useRef<HTMLDivElement>(null);
 useEffect(() => {
  const node = viewport.current;
  if (!node) return;
  const measure = () => setSize({ width: node.clientWidth, height: node.clientHeight });
  const observer = new ResizeObserver(measure); observer.observe(node); measure();
  return () => observer.disconnect();
 }, []);
 const fit = natural.width ? Math.min(1, Math.max(1, size.width - 48) / natural.width, Math.max(1, size.height - 88) / natural.height) : 1;
 return <div className="artifact-image-view">
  <div ref={viewport} className="artifact-image-scroll">
   <div className="artifact-image-stage">
    {failed ? <p role="alert" className="text-[13px] text-danger">图片加载失败，请重新加载或外部打开。</p> : <img alt={title} src={url}
     onLoad={e => setNatural({ width: e.currentTarget.naturalWidth, height: e.currentTarget.naturalHeight })}
     onError={() => setFailed(true)} style={natural.width ? { width: natural.width * fit * zoom, height: natural.height * fit * zoom } : { maxWidth: '100%' }}/>}</div>
  </div>
  <div className="artifact-image-tools" role="group" aria-label="图片缩放">
   <button className="artifact-icon-button" title="缩小图片" aria-label="缩小图片" disabled={zoom <= .25} onClick={() => setZoom(n => Math.max(.25, n - .25))}><ZoomOut size={16} strokeWidth={ICON_STROKE_WIDTH}/></button>
   <button className="artifact-fit-button" title="恢复适应尺寸（不放大小图）" onClick={() => setZoom(1)}>{zoom === 1 ? '适应' : `${Math.round(zoom * 100)}%`}</button>
   <button className="artifact-icon-button" title="放大图片" aria-label="放大图片" disabled={zoom >= 4} onClick={() => setZoom(n => Math.min(4, n + .25))}><ZoomIn size={16} strokeWidth={ICON_STROKE_WIDTH}/></button>
  </div>
 </div>;
}

function ArtifactPanel({ reference, close }: { reference: ArtifactRef; close: () => void }) {
 const [info, setInfo] = useState<ArtifactInfo | null>(null);
 const [preview, setPreview] = useState<ArtifactPreview | null>(null);
 const [error, setError] = useState('');
 const [revision, setRevision] = useState(0);
 const [source, setSource] = useState(false);
 const [maximized, setMaximized] = useState(false);
 const [details, setDetails] = useState(false);
 const [notice, setNotice] = useState('');
 const panel = useRef<HTMLDialogElement>(null);
 const menu = useRef<HTMLDetailsElement>(null);
 const closeButton = useRef<HTMLButtonElement>(null);
 const backdropPress = useRef(false);
 // Native dialog backdrop events also target the dialog; exclude its interior and borders.
 function isBackdrop(event: { target: EventTarget; currentTarget: HTMLDialogElement; clientX: number; clientY: number }) {
  if (event.target !== event.currentTarget) return false;
  const rect = event.currentTarget.getBoundingClientRect();
  return event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom;
 }
 const {session, call, index} = reference;
 useEffect(() => {
  const dialog = panel.current;
  dialog?.showModal(); closeButton.current?.focus();
  return () => dialog?.close();
 }, []);
 useEffect(() => {
  const dismiss = (event: PointerEvent) => { if (event.target instanceof Node && !menu.current?.contains(event.target)) menu.current?.removeAttribute('open'); };
  document.addEventListener('pointerdown', dismiss);
  return () => document.removeEventListener('pointerdown', dismiss);
 }, []);
 useEffect(() => {
  let alive = true;
  setError(''); setPreview(null); setInfo(null); setNotice('');
  void (async () => {
   try {
    const next = await getBridgeClient().call('sessions.artifact_info', {session, call, index}) as unknown as ArtifactInfo;
    if (!alive) return; setInfo(next);
    if (next.state !== 'available') throw new Error('artifact_' + next.state);
    const data = await getBridgeClient().call('sessions.artifact_preview', {session, call, index}) as unknown as ArtifactPreview;
    if (alive) setPreview(data);
   } catch (e) { if (alive) setError(message(e)); }
  })();
  return () => { alive = false; };
 }, [session, call, index, revision]);
 async function action(action: 'open' | 'reveal') {
  try {
   setError('');
   if (action === 'open' && info?.kind === 'html' && !window.confirm('外部浏览器不受 NOVA 预览隔离限制，页面可能访问网络。确定打开？')) return;
   await getBridgeClient().call('sessions.artifact_action', {session, call, index, action});
  } catch (e) { setError(message(e)); }
 }
 function dismissMenu() { menu.current?.removeAttribute('open'); menu.current?.querySelector('summary')?.focus(); }
 const canSource = preview && ['markdown', 'html'].includes(preview.kind);
 return <dialog ref={panel} role="dialog" data-artifact-panel data-maximized={maximized || undefined} className="artifact-dialog" aria-modal="true" aria-label={`产物预览：${reference.title}`}
  onPointerDown={e => { backdropPress.current = e.button === 0 && isBackdrop(e); }}
  onPointerCancel={() => { backdropPress.current = false; }}
  onPointerUp={e => { const shouldClose = backdropPress.current && e.button === 0 && isBackdrop(e); backdropPress.current = false; if (shouldClose) close(); }}
  onCancel={e => { e.preventDefault(); close(); }}
  onKeyDown={e => {
   if (e.key === 'Tab') {
    const targets = Array.from(
     panel.current?.querySelectorAll<HTMLElement>(ARTIFACT_FOCUSABLE_SELECTOR) || [],
    ).filter(node => isArtifactFocusableVisible(node, true));
    if (targets.length === 0) {
     e.preventDefault();
     return;
    }
    const first = targets[0];
    const last = targets[targets.length - 1];
    const active = document.activeElement;
    if (e.shiftKey) {
     if (active === first || !targets.includes(active as HTMLElement)) {
      e.preventDefault();
      last.focus();
     }
    } else if (active === last || !targets.includes(active as HTMLElement)) {
     e.preventDefault();
     first.focus();
    }
   }
   if (e.key === 'Escape') {
    e.preventDefault();
    e.stopPropagation();
    if (menu.current?.open) dismissMenu();
    else close();
   }
  }}>
  <header className="artifact-toolbar">
   <FileText size={18} strokeWidth={ICON_STROKE_WIDTH} className="artifact-file-icon" aria-hidden="true"/>
   <div className="artifact-title" title={reference.title}>{reference.title}</div>
   {canSource && <div className="artifact-mode" role="group" aria-label="显示模式">
    <button aria-pressed={!source} onClick={() => setSource(false)}>预览</button>
    <button aria-pressed={source} onClick={() => setSource(true)}>源码</button>
   </div>}
   <button className="artifact-external-button" title="在外部应用打开" aria-label="在外部应用打开" disabled={!info?.openable} onClick={() => void action('open')}><ArrowUpRight size={16} strokeWidth={ICON_STROKE_WIDTH}/><span>外部打开</span></button>
   <details ref={menu} className="artifact-menu">
    <summary className="artifact-icon-button" title="更多操作" aria-label="更多操作"><MoreHorizontal size={19} strokeWidth={ICON_STROKE_WIDTH}/></summary>
    <div className="artifact-menu-items">
     <button onClick={() => { dismissMenu(); setRevision(v => v + 1); }}><RefreshCw size={15} strokeWidth={ICON_STROKE_WIDTH}/>重新加载</button>
     <button disabled={info?.state !== 'available'} onClick={() => { dismissMenu(); void action('reveal'); }}><FolderOpen size={15} strokeWidth={ICON_STROKE_WIDTH}/>所在文件夹</button>
     <button onClick={() => { dismissMenu(); void navigator.clipboard.writeText(reference.path).then(() => setNotice('路径已复制')).catch(e => setError(message(e))); }}><Copy size={15} strokeWidth={ICON_STROKE_WIDTH}/>复制路径</button>
     <button aria-expanded={details} onClick={() => { dismissMenu(); setDetails(v => !v); }}><Info size={15} strokeWidth={ICON_STROKE_WIDTH}/>文件详情{details && <Check size={14} strokeWidth={ICON_STROKE_WIDTH}/>}</button>
    </div>
   </details>
   <button className="artifact-icon-button artifact-maximize" title={maximized ? '还原预览大小' : '最大化预览'} aria-label={maximized ? '还原预览大小' : '最大化预览'} onClick={() => setMaximized(v => !v)}>{maximized ? <Minimize2 size={16} strokeWidth={ICON_STROKE_WIDTH}/> : <Maximize2 size={16} strokeWidth={ICON_STROKE_WIDTH}/>}</button>
   <button ref={closeButton} className="artifact-icon-button" title="关闭预览（Esc）" aria-label="关闭产物预览" onClick={close}><X size={18} strokeWidth={ICON_STROKE_WIDTH}/></button>
  </header>
  {details && <div className="artifact-file-details">
   <p>{reference.path}{info?.bytes !== undefined && <span className="tabular-nums"> · {info.bytes.toLocaleString()} 字节</span>}</p>
   <p>显示的是当前文件，不是历史内容快照。HTML 预览隔离运行、默认禁用联网；动态加载和多页跳转请使用外部浏览器。</p>
  </div>}
  {error && <p role="alert" className="artifact-alert border-b border-danger/25 bg-danger-soft/65 text-danger">{error}</p>}
  {notice && <p role="status" className="artifact-alert border-b border-selected-ink/20 bg-info-soft/65 text-info">{notice}</p>}
  {preview?.warnings?.map(w => <p key={w} className="artifact-alert border-b border-amber-rule/35 bg-amber-card/75 text-amber-ink">{w}</p>)}
  <div className="artifact-content" data-artifact-content data-kind={source ? 'source' : preview?.kind}>
   {!preview && !error && <p role="status" className="artifact-loading">正在加载产物…</p>}
   {preview && (source ? <pre className="artifact-source">{preview.text}</pre>
    : preview.kind === 'html' ? <HtmlPreview key={revision} html={preview.text || ''}/>
    : preview.kind === 'image' ? <ImagePreview key={revision} title={reference.title} url={preview.url}/>
    : preview.kind === 'markdown' ? <article className="artifact-document artifact-markdown"><StaticDocument mode="static" plugins={{code}}>{preview.text}</StaticDocument></article>
    : <pre className="artifact-source">{preview.text}</pre>)}
  </div>
 </dialog>;
}

function ArtifactCard({reference}: {reference: ArtifactRef}) {
 const open = useContext(Selection);
 const [info, setInfo] = useState<ArtifactInfo | null>(null);
 const [thumb, setThumb] = useState('');
 useEffect(() => {
  let alive = true;
  void getBridgeClient().call('sessions.artifact_info', { session: reference.session, call: reference.call, index: reference.index }).then(async raw => {
   const result = raw as unknown as ArtifactInfo;
   if (!alive) return; setInfo(result);
   if (result.kind === 'image' && result.state === 'available' && (result.bytes || 0) <= 512 * 1024) {
    try { const image = await getBridgeClient().call('sessions.artifact_preview', { session: reference.session, call: reference.call, index: reference.index }); if (alive) setThumb(image.url || ''); } catch { /* Card remains usable without thumbnail. */ }
   }
  }).catch(() => { if (alive) setInfo({ ...reference, state: 'unavailable', kind: 'file', openable: false }); });
  return () => { alive = false; };
 }, [reference.session, reference.call, reference.index]);
 const state = !info ? '正在检查…' : info.state === 'missing' ? '文件已不存在' : info.state !== 'available' ? '文件不可访问' : `${labels[info.kind] || '文件'}${info.kind !== 'directory' ? ` · ${(info.bytes || 0).toLocaleString()} 字节` : ''}`;
 return <button type="button" data-artifact-card className="flex min-w-0 items-center gap-3 rounded-[12px] border border-hairline bg-panel p-3 text-left shadow-[var(--shadow-rim-top),var(--shadow-card)] transition-[border-color,background-color,box-shadow] duration-[var(--kiki-motion-quick)] hover:border-hairline-strong hover:bg-hover hover:shadow-[var(--shadow-rim-top),var(--shadow-card-hover)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink" onClick={() => open(reference)}>
  {thumb && <img src={thumb} alt="" loading="lazy" className="h-14 w-16 shrink-0 rounded-[8px] border border-hairline object-cover"/>}
  <span className="min-w-0 flex-1"><strong className="block truncate text-[13px] text-ink" title={reference.title}>{reference.title}</strong><span className="block truncate tabular-nums text-[11px] text-ink-soft">{state}</span></span>
  <span className="shrink-0 whitespace-nowrap text-[12px] font-medium text-accent-ink">查看</span>
 </button>;
}
export const ArtifactCards = memo(function ArtifactCards({session, calls}: {session: string; calls: Call[]}) {
 const main = useMemo(() => artifactReferences(session, calls).filter(r => r.role === 'deliverable'), [session, calls]);
 if (!main.length) return null;
 const cards = (items: ArtifactRef[]) => <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">{items.map(r => <ArtifactCard key={`${r.call}:${r.index}`} reference={r}/>)}</div>;
 return <section aria-label="本轮产物" data-artifacts className="my-3 space-y-2">
  {cards(main.slice(0, 4))}
  {main.length > 4 && <details><summary className="cursor-pointer text-[12px] text-ink-soft">其余 {main.length - 4} 个产物</summary>{cards(main.slice(4))}</details>}
 </section>;
});
