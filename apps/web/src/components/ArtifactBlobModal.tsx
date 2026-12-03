import { useEffect } from 'react';
import { Database, Loader2, X } from 'lucide-react';
import type { ArtifactBlob } from '@aegisflow/agent-sdk';
import { formatTime, formatTokens } from '../lib/format';
import { toolLabel } from '../lib/labels';

export interface ArtifactBlobModalProps {
  blobId: string;
  blobs: ArtifactBlob[];
  loading?: boolean;
  onClose: () => void;
}

/** 被压缩工具输出的原文回读弹窗（数据来自 store.blobs / store.fetchArtifactBlob）。 */
export function ArtifactBlobModal({
  blobId,
  blobs,
  loading = false,
  onClose,
}: ArtifactBlobModalProps) {
  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent): void => {
      if (ev.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  const blob = blobs.find((b) => b.blob_id === blobId) ?? null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-overlay p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="压缩原文回读"
      data-testid="artifact-blob-modal"
      onClick={onClose}
    >
      <div
        className="flex max-h-[85vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-subtle bg-surface shadow-2xl"
        onClick={(ev) => ev.stopPropagation()}
      >
        <div className="flex shrink-0 items-center gap-2 border-b border-subtle px-4 py-3">
          <Database className="h-4 w-4 text-tone-warning-text" aria-hidden="true" />
          <span className="text-sm font-semibold text-primary">压缩原文回读</span>
          <code className="truncate rounded bg-elevated px-1.5 py-0.5 font-mono text-[11px] text-secondary">
            {blobId}
          </code>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭原文回读弹窗"
            className="ml-auto rounded-md p-1 text-muted transition hover:bg-elevated hover:text-primary"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="scrollbar-thin min-h-0 flex-1 overflow-y-auto p-4 text-sm">
          {loading && (
            <div className="flex items-center gap-2 text-xs text-muted">
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              正在加载原文…
            </div>
          )}
          {!loading && blob === null && (
            <div className="rounded-lg border border-dashed border-strong/60 px-3 py-6 text-center text-xs text-muted">
              原文尚未同步，请稍后重试
            </div>
          )}
          {!loading && blob !== null && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
                <span className="font-medium text-primary">{toolLabel(blob.source_tool)}</span>
                <code className="font-mono text-[11px] text-muted">{blob.source_tool}</code>
                <span className="text-muted">|</span>
                <span className="font-mono text-[11px] tabular-nums">
                  {formatTokens(blob.raw_tokens)} → {formatTokens(blob.compressed_tokens)} tokens
                </span>
                <span
                  className="ml-auto text-[11px] tabular-nums text-muted"
                  title={blob.created_at}
                >
                  {formatTime(blob.created_at)}
                </span>
              </div>
              {blob.summary_text !== '' && (
                <div className="rounded-lg border border-subtle bg-inset px-3 py-2 text-xs text-secondary">
                  <div className="mb-1 text-[11px] text-muted">压缩摘要</div>
                  <div className="whitespace-pre-wrap break-words">{blob.summary_text}</div>
                </div>
              )}
              <div>
                <div className="mb-1 text-xs text-muted">原始内容 raw_content</div>
                <pre className="scrollbar-thin max-h-[50vh] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-subtle bg-inset p-3 font-mono text-xs leading-relaxed text-primary">
                  {blob.raw_content}
                </pre>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
