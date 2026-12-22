/** Remote workload artifact preview modal dialog. */
import type { ArtifactPreview } from '../api';
import type { ArtifactRef } from '../components/timeline/artifactReferences';
import { RemoteMarkdown } from './remoteMarkdown';

export interface RemoteArtifactModalProps {
  previewRef: ArtifactRef | null;
  previewData: ArtifactPreview | null;
  previewLoading: boolean;
  previewError: string;
  onClose: () => void;
}

export function RemoteArtifactModal({
  previewRef,
  previewData,
  previewLoading,
  previewError,
  onClose,
}: RemoteArtifactModalProps) {
  if (!previewRef) return null;
  return (
    <div className="nv-modal-backdrop" role="dialog" aria-modal="true" aria-label={`产物预览：${previewRef.title}`}>
      <div className="nv-modal">
        <div className="nv-modal-head">
          <strong>{previewRef.title}</strong>
          <button type="button" className="nv-btn" onClick={onClose}>
            关闭
          </button>
        </div>
        <div className="nv-modal-body">
          {previewLoading && <p style={{ color: 'var(--nv-ink-faint)' }}>正在读取产物预览…</p>}
          {previewError && <div className="nv-error">{previewError}</div>}
          {previewData?.url && previewData.kind === 'image' && (
            <img src={previewData.url} alt={previewRef.title} style={{ maxWidth: '100%', borderRadius: '8px' }} />
          )}
          {previewData?.text !== undefined && (
            previewRef.path.toLowerCase().endsWith('.md')
              ? <RemoteMarkdown text={previewData.text} />
              : <pre className="nv-md-pre"><code>{previewData.text}</code></pre>
          )}
        </div>
      </div>
    </div>
  );
}
