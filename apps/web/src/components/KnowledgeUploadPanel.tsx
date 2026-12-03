import { useState } from 'react';
import type { ChangeEvent, DragEvent } from 'react';
import { CheckCircle2, FileText, Loader2, Upload } from 'lucide-react';
import { useStore } from 'zustand';
import { agentStore } from '../agentStore';
import { StatusBadge } from './StatusBadge';
import { formatBytes } from '../lib/format';
import { domainLabel, errorHint } from '../lib/labels';

const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
const RECOMMENDED_EXTENSIONS: readonly string[] = ['.md', '.markdown', '.txt'];

/**
 * 知识库上传面板：
 * 只读当前作用域 activeDomain；客户端先做 10 MiB / 文件名 / 扩展名预校验；
 * 上传经 SDK store.uploadKnowledge（multipart: domain_id + file）。
 */
export function KnowledgeUploadPanel() {
  const activeDomain = useStore(agentStore, (s) => s.activeDomain);
  const isUploadingKnowledge = useStore(agentStore, (s) => s.isUploadingKnowledge);
  const lastUpload = useStore(agentStore, (s) => s.lastUpload);
  const error = useStore(agentStore, (s) => s.error);
  const uploadKnowledge = useStore(agentStore, (s) => s.uploadKnowledge);

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [inputKey, setInputKey] = useState<number>(0);
  const [localError, setLocalError] = useState<string | null>(null);
  const [dragActive, setDragActive] = useState<boolean>(false);

  const pickFile = (file: File | null): void => {
    setLocalError(null);
    if (file === null) {
      setSelectedFile(null);
      return;
    }
    if (file.name === '') {
      setSelectedFile(file);
      setLocalError('文件缺少文件名，无法上传');
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      setSelectedFile(file);
      setLocalError('文件超过 10 MiB 上限，后端会拒绝');
      return;
    }
    setSelectedFile(file);
  };

  const extWarning =
    selectedFile !== null &&
    selectedFile.name !== '' &&
    !RECOMMENDED_EXTENSIONS.some((ext) => selectedFile.name.toLowerCase().endsWith(ext));

  const uploadDisabled =
    selectedFile === null || localError !== null || isUploadingKnowledge || activeDomain === '';

  const handleUpload = async (): Promise<void> => {
    if (selectedFile === null || localError !== null || isUploadingKnowledge) return;
    const res = await uploadKnowledge(selectedFile, selectedFile.name);
    if (res !== null) {
      setSelectedFile(null);
      setLocalError(null);
      setInputKey((k) => k + 1);
    }
    // 失败时保留已选文件可重试；错误由 store.error（全局 ErrorBanner + 下方内联）展示
  };

  const handleInputChange = (ev: ChangeEvent<HTMLInputElement>): void => {
    const file = ev.target.files?.[0] ?? null;
    pickFile(file);
  };

  const handleDrop = (ev: DragEvent<HTMLDivElement>): void => {
    ev.preventDefault();
    setDragActive(false);
    const file = ev.dataTransfer.files[0] ?? null;
    pickFile(file);
  };

  const uploadError = error !== null && error.action === 'uploadKnowledge' ? error : null;
  const uploadErrorHint = uploadError !== null ? errorHint(uploadError.code) : null;
  const staleSuccessHidden =
    isUploadingKnowledge || uploadError !== null || localError !== null;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold text-primary">知识库上传</h2>
        <StatusBadge tone="sky">当前场景：{domainLabel(activeDomain)}</StatusBadge>
        <code className="text-[11px] text-muted">domain_id: {activeDomain}</code>
      </div>

      <div className="space-y-3 rounded-xl border border-subtle bg-surface p-3 text-xs">
        <p className="leading-relaxed text-secondary">
          上传 UTF-8 Markdown / 文本文件（≤ 10 MiB）。后端会切分为知识切片并写入向量库，上传目标始终为当前场景。
        </p>

        <input
          key={inputKey}
          type="file"
          accept=".md,.markdown,.txt,text/markdown,text/plain"
          data-testid="knowledge-file-input"
          aria-label="选择知识库文件"
          onChange={handleInputChange}
          className="block w-full cursor-pointer rounded-lg border border-strong/70 bg-surface px-3 py-2 text-xs text-secondary file:mr-3 file:cursor-pointer file:rounded-md file:border-0 file:bg-accent file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-accent-fg hover:file:bg-accent-strong"
        />

        <div
          onDragOver={(ev) => {
            ev.preventDefault();
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={handleDrop}
          className={`flex flex-col items-center justify-center gap-1 rounded-xl border border-dashed px-3 py-4 text-center transition ${
            dragActive
              ? 'border-accent bg-accent-soft text-accent-text'
              : 'border-strong/50 bg-inset text-muted'
          }`}
        >
          <Upload className="h-4 w-4" aria-hidden="true" />
          <span>或将 .md / .markdown / .txt 文件拖拽到此处</span>
        </div>

        {selectedFile !== null && (
          <div
            data-testid="knowledge-selected-file"
            className="flex flex-wrap items-center gap-2 rounded-lg border border-subtle bg-inset px-3 py-2"
          >
            <FileText className="h-4 w-4 shrink-0 text-accent-text" aria-hidden="true" />
            <span className="break-all font-medium text-primary">{selectedFile.name || '（无文件名）'}</span>
            <span className="font-mono text-[11px] tabular-nums text-muted">
              {formatBytes(selectedFile.size)}
            </span>
            {selectedFile.type !== '' && (
              <span className="font-mono text-[11px] text-muted">{selectedFile.type}</span>
            )}
            <button
              type="button"
              onClick={() => {
                setSelectedFile(null);
                setLocalError(null);
                setInputKey((k) => k + 1);
              }}
              className="ml-auto rounded-md border border-subtle px-2 py-0.5 text-[11px] text-secondary transition hover:bg-elevated"
            >
              移除
            </button>
          </div>
        )}

        {localError !== null && (
          <div
            role="alert"
            data-testid="knowledge-local-error"
            className="rounded-lg border border-tone-danger-border/60 bg-tone-danger-bg px-3 py-2 text-tone-danger-text"
          >
            本地校验：{localError}
          </div>
        )}
        {extWarning && localError === null && (
          <div
            data-testid="knowledge-ext-warning"
            className="rounded-lg border border-tone-warning-border/60 bg-tone-warning-bg px-3 py-2 text-tone-warning-text"
          >
            提示：所选文件不是 .md / .markdown / .txt 扩展名；后端只要求 UTF-8 文本，仍可上传。
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            data-testid="knowledge-upload-button"
            onClick={() => void handleUpload()}
            disabled={uploadDisabled}
            className="inline-flex items-center gap-2 rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-accent-fg transition hover:bg-accent-strong disabled:cursor-not-allowed disabled:opacity-40"
          >
            {isUploadingKnowledge ? (
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            ) : (
              <Upload className="h-4 w-4" aria-hidden="true" />
            )}
            {isUploadingKnowledge ? '上传中…' : '上传到知识库'}
          </button>
          <span className="text-[11px] text-muted">
            上传期间请勿切换场景；成功后会显示 doc_id 与 chunks_count。
          </span>
        </div>

        {isUploadingKnowledge && (
          <div className="flex items-center gap-2 text-[11px] text-accent-text">
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            正在上传并切分知识切片…
          </div>
        )}

        {uploadError !== null && (
          <div
            role="alert"
            data-testid="knowledge-upload-error"
            className="space-y-1 rounded-lg border border-tone-danger-border/60 bg-tone-danger-bg px-3 py-2 text-tone-danger-text"
          >
            <div>
              <span className="font-semibold text-tone-danger-text">上传失败</span>{' '}
              <code className="rounded bg-tone-danger-border/20 px-1 py-0.5 font-mono text-[11px]">
                {uploadError.code}
              </code>
              {uploadError.status !== null && (
                <span className="ml-1.5 text-[11px] tabular-nums text-tone-danger-text">
                  HTTP {uploadError.status}
                </span>
              )}
            </div>
            <div className="break-words">{uploadError.message}</div>
            {uploadErrorHint !== null && (
              <div className="text-[11px] text-tone-warning-text">提示：{uploadErrorHint}</div>
            )}
          </div>
        )}

        {lastUpload !== null && !staleSuccessHidden && (
          <div
            data-testid="knowledge-upload-result"
            className="space-y-1 rounded-xl border border-tone-success-border/60 bg-tone-success-bg px-3 py-2.5 text-xs"
          >
            <div className="flex flex-wrap items-center gap-2 text-tone-success-text">
              <CheckCircle2 className="h-4 w-4 text-tone-success-solid" aria-hidden="true" />
              <span className="font-medium">上传成功</span>
              <StatusBadge tone="emerald">
                已写入 {lastUpload.chunks_count} 个知识切片
              </StatusBadge>
            </div>
            <div className="break-all font-mono text-secondary">
              doc_id: {lastUpload.doc_id}
            </div>
            <div className="font-mono tabular-nums text-muted">
              chunks_count: {lastUpload.chunks_count}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
