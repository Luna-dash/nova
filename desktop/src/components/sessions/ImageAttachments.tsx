import { memo, useEffect, useState } from 'react';
import type { AttachmentPreview, ImageDraft } from '../../api';
import { getBridgeClient, pickImages } from '../../bridge';
import { FileText, IconButton, Paperclip, X, ICON_STROKE_WIDTH } from '../ui';

const IMAGE_MIME_TYPES = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp']);
const IMAGE_EXTENSIONS = new Set(['.png', '.jpg', '.jpeg', '.gif', '.webp']);
const DOCUMENT_EXTENSIONS = new Set([
 '.pdf', '.docx', '.xlsx', '.md', '.markdown', '.csv', '.tsv', '.txt', '.log',
 '.json', '.jsonl', '.ndjson', '.yaml', '.yml', '.xml', '.html', '.htm', '.svg',
 '.toml', '.ini', '.cfg', '.conf', '.sql', '.css', '.scss', '.diff', '.patch',
 '.py', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.rs', '.go', '.java',
 '.kt', '.c', '.cc', '.cpp', '.h', '.hpp', '.cs', '.rb', '.php',
 '.sh', '.bash', '.zsh', '.ps1', '.bat', '.cmd',
 '.vue', '.svelte', '.astro', '.swift', '.dart', '.lua', '.r', '.tex',
 '.proto', '.graphql', '.gql', '.tf', '.hcl', '.nix', '.ex', '.exs',
 '.scala', '.zig', '.groovy', '.gradle', '.cmake', '.mk',
 '.gitignore', '.gitattributes', '.editorconfig', '.dockerignore', '.env', '.example',
]);

const ATTACHMENT_ERROR_LABELS: Record<string, string> = {
 directory_attachment_unsupported: '暂不支持直接附加文件夹；请直接选择具体文件，或在对话中说明目录路径',
 attachment_bytes_limit: '附件超过大小上限（本地文件最大 512MB，剪贴板/拖入上传最大 20MB）',
 image_bytes_limit: '图片大小超过 20MB 上限',
 image_pixels_limit: '图片像素总数超过上限',
 image_dimensions_limit: '图片分辨率尺寸超过上限',
 invalid_image: '图片文件损坏或格式无效',
 invalid_document: '文档结构损坏或包含非法二进制内容',
 invalid_document_encoding: '文本编码无法识别（仅支持 UTF-8 / GB18030）',
 encrypted_pdf: '该 PDF 已加密，无法直接提取正文',
 document_too_large: '文档解压体积超过内置解析上限',
 attachment_hash_changed: '外部附件在附加后已被修改；如需继续请重新选择该文件',
 attachment_size_changed: '外部附件大小已变化；如需继续请重新选择该文件',
 image_path_denied: '该路径位于受保护或禁止访问的目录内，不能作为附件',
 empty_attachment: '不能附加空文件',
 empty_image: '不能附加空图片',
 attachment_missing: '找不到该附件文件或文件不可读',
 clipboard_busy: '系统剪贴板正被其他程序占用，请稍后重试',
};

export function formatAttachmentError(error: unknown): string {
 const raw = error instanceof Error ? error.message : String(error ?? '');
 const cleaned = raw.replace(/^(?:AttachmentError|DocumentError|ValueError|Error):\s*/i, '').trim();
 if (cleaned in ATTACHMENT_ERROR_LABELS) return ATTACHMENT_ERROR_LABELS[cleaned];
 for (const [code, label] of Object.entries(ATTACHMENT_ERROR_LABELS)) {
  if (cleaned.includes(code)) return label;
 }
 return cleaned || '附件处理失败';
}

function fileExtension(name: string): string {
 const dot = name.lastIndexOf('.');
 return dot >= 0 ? name.slice(dot).toLowerCase() : '';
}

function formatByteSize(bytes?: number): string {
 if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '';
 if (bytes < 1024) return `${bytes} B`;
 if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
 return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function documentMetaLine(format?: string, summary?: string, byteCount?: number, modified?: boolean): string {
 const sizeText = formatByteSize(byteCount);
 const parts = [
  format ? format.toUpperCase() : '',
  summary || '',
  sizeText && !(summary && summary.includes(sizeText)) ? sizeText : '',
  modified ? '原文件已更新' : '',
 ].filter(Boolean);
 return parts.join(' · ');
}

export async function readImages(files: File[]): Promise<ImageDraft[]> {
 if (files.length > 8) throw new Error('每条消息最多8个附件');
 return Promise.all(files.map(async file => {
  const ext = fileExtension(file.name);
  const isImage = IMAGE_MIME_TYPES.has(file.type) || (!file.type && IMAGE_EXTENSIONS.has(ext));
  const isDoc = !isImage && DOCUMENT_EXTENSIONS.has(ext);
  if (file.size <= 0) throw new Error('不能附加空文件');
  if (file.size > 20 * 1024 * 1024) throw new Error('剪贴板/拖入上传单个附件不能超过20MB；大文件请点击回形针选择本地文件');
  const url = await new Promise<string>((resolve, reject) => {
   const r = new FileReader();
   r.onload = () => resolve(String(r.result));
   r.onerror = () => reject(new Error('附件读取失败'));
   r.readAsDataURL(file);
  });
  return {
   key: crypto.randomUUID(),
   name: file.name,
   url,
   kind: isImage ? 'image' : (isDoc ? 'document' : 'file'),
   format: ext ? ext.slice(1) : undefined,
   byte_count: file.size,
  };
 }));
}

export async function referenceImages(paths: string[]): Promise<ImageDraft[]> {
 if (paths.length > 8) throw new Error('每条消息最多8个附件');
 return Promise.all(paths.map(async path => ({
  key: crypto.randomUUID(),
  path,
  ...(await getBridgeClient().call('sessions.source_preview', { path }) as Omit<ImageDraft, 'key' | 'path'>),
 })));
}

export function ImagePicker({onPaths, disabled}: {onPaths: (paths: string[]) => void; disabled?: boolean}) {
 return (
  <IconButton
   size="sm"
   variant="ghost"
   disabled={disabled}
   aria-label="添加文件或图片"
   title="添加图片、文档、代码或任意本地文件（大文件支持路径直传）"
   icon={<Paperclip size={16} strokeWidth={ICON_STROKE_WIDTH}/>}
   onClick={() => { void pickImages().then(onPaths).catch(() => onPaths([])); }}
  />
 );
}

export function ImageDrafts({images, remove}: {images: ImageDraft[]; remove: (key: string) => void}) {
 return (
  <div className="flex flex-wrap gap-2 px-3 pt-3" data-image-drafts>
   {images.map(image => {
    const isDocument = image.kind === 'document' || image.kind === 'file' || !image.url;
    const meta = documentMetaLine(image.format, image.summary, image.byte_count);
    return (
     <div key={image.key} className="relative">
      {isDocument ? (
       <div
        title={[image.path || image.name, image.preview].filter(Boolean).join('\n')}
        className="flex h-16 max-w-56 items-center gap-2 rounded-[8px] border border-hairline bg-surface px-2.5 py-1.5 pr-5 shadow-[var(--shadow-card)]"
       >
        <FileText size={18} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-accent" aria-hidden="true"/>
        <div className="min-w-0">
         <div className="truncate text-[12.5px] font-medium text-ink">{image.name}</div>
         {meta && <div className="truncate text-[11px] text-ink-faint">{meta}</div>}
        </div>
       </div>
      ) : (
       <img
        src={image.url}
        alt={image.name}
        title={image.path || image.name}
        className="h-16 w-20 rounded-[8px] border border-hairline object-cover shadow-[var(--shadow-card)]"
       />
      )}
      <button
       type="button"
       aria-label={`移除附件 ${image.name}`}
       onClick={() => remove(image.key)}
       className="absolute -right-1 -top-1 inline-flex h-5 w-5 items-center justify-center rounded-full border border-hairline bg-panel text-ink shadow-[var(--shadow-card)] hover:bg-hover motion-press focus-visible:outline-2 focus-visible:outline-selected-ink"
      >
       <X size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true"/>
      </button>
     </div>
    );
   })}
  </div>
 );
}

function StoredAttachment({session, id, name}: {session: string; id: string; name: string}) {
 const [data, setData] = useState<AttachmentPreview | null>(null);
 const [error, setError] = useState('');
 useEffect(() => {
  let alive = true;
  void getBridgeClient().call('sessions.attachment_preview', { session, attachment: id })
   .then(res => { if (alive) setData(res as unknown as AttachmentPreview); })
   .catch(() => { if (alive) setError('附件不可用'); });
  return () => { alive = false; };
 }, [session, id]);
 if (error) {
  return <span className="text-[12px] text-danger">{error} · {name}</span>;
 }
 if (!data) {
  return <span className="text-[12px] text-ink-faint">载入附件… · {name}</span>;
 }
 if (data.kind === 'document' || data.kind === 'file' || !data.url) {
  const displayName = data.name || name;
  const meta = documentMetaLine(data.format, data.summary, data.byte_count, data.modified_since_attach);
  return (
   <div
    title={data.preview || displayName}
    className="inline-flex max-w-full items-start gap-2 rounded-[8px] border border-hairline bg-panel/80 px-2.5 py-1.5 shadow-[var(--shadow-card)]"
    data-document-attachment
   >
    <FileText size={16} strokeWidth={ICON_STROKE_WIDTH} className="mt-0.5 shrink-0 text-accent" aria-hidden="true"/>
    <div className="min-w-0">
     <div className="truncate text-[12.5px] font-medium text-ink">{displayName}</div>
     {meta && <div className="truncate text-[11px] text-ink-faint">{meta}</div>}
     {data.preview && <div className="mt-0.5 line-clamp-2 text-[11.5px] text-ink-soft">{data.preview}</div>}
    </div>
   </div>
  );
 }
 return (
  <a href={data.url} target="_blank" rel="noreferrer" title={data.name || name}>
   <img
    src={data.url}
    alt={data.name || name}
    className="max-h-48 max-w-60 rounded-[8px] border border-hairline object-contain shadow-[var(--shadow-card)]"
   />
  </a>
 );
}

export const MessageImages = memo(function MessageImages({session, content}: {session: string; content: unknown}) {
 const refs = content && typeof content === 'object'
  ? (content as {attachments?: {artifact_id: string; name?: string}[]}).attachments
  : undefined;
 if (!Array.isArray(refs) || !refs.length) return null;
 return (
  <div className="flex flex-wrap gap-2 pb-1" data-message-images>
   {refs.map(ref => <StoredAttachment key={ref.artifact_id} session={session} id={ref.artifact_id} name={ref.name || '附件'}/>)}
  </div>
 );
});
