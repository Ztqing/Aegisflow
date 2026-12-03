import { AlertTriangle, X } from 'lucide-react';
import type { StoreError } from '@aegisflow/agent-sdk';
import { actionLabel, errorHint } from '../lib/labels';
import { prettyJson } from '../lib/format';

export interface ErrorBannerProps {
  error: StoreError | null;
  onClose: () => void;
}

/** 全局错误横幅：动作 + 错误码 + 信息 + 可关闭。 */
export function ErrorBanner({ error, onClose }: ErrorBannerProps) {
  if (error === null) return null;
  const hint = errorHint(error.code);
  return (
    <div
      role="alert"
      data-testid="error-banner"
      className="flex items-start gap-3 rounded-xl border border-tone-danger-border/70 bg-tone-danger-bg px-4 py-3 text-sm text-tone-danger-text"
    >
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-tone-danger-solid" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-tone-danger-text">{actionLabel(error.action)}失败</span>
          <code className="rounded bg-tone-danger-border/20 px-1.5 py-0.5 font-mono text-[11px] text-tone-danger-text">
            {error.code}
          </code>
          {error.status !== null && (
            <span className="tabular-nums text-[11px] text-tone-danger-text">
              HTTP {error.status}
            </span>
          )}
          <span className="text-[11px] text-tone-danger-text">action: {error.action}</span>
        </div>
        <p className="break-words text-primary">{error.message}</p>
        {hint !== null && <p className="text-xs text-tone-warning-text">提示：{hint}</p>}
        <details className="text-[11px] text-tone-danger-text">
          <summary className="cursor-pointer select-none">时间与详情</summary>
          <div className="mt-1 space-y-0.5 font-mono">
            <div className="tabular-nums">{error.at}</div>
            {error.detail !== null && (
              <pre className="whitespace-pre-wrap break-all">{prettyJson(error.detail)}</pre>
            )}
          </div>
        </details>
      </div>
      <button
        type="button"
        onClick={onClose}
        aria-label="关闭错误提示"
        className="rounded-md p-1 text-tone-danger-text transition hover:bg-tone-danger-border/20 hover:text-tone-danger-text"
      >
        <X className="h-4 w-4" aria-hidden="true" />
      </button>
    </div>
  );
}
