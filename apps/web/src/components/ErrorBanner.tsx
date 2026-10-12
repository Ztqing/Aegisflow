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
      className="flex items-start gap-3 rounded-xl border border-rose-500/50 bg-rose-950/40 px-4 py-3 text-sm text-rose-100"
    >
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-300" aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-rose-200">{actionLabel(error.action)}失败</span>
          <code className="rounded bg-rose-500/20 px-1.5 py-0.5 font-mono text-[11px] text-rose-200">
            {error.code}
          </code>
          {error.status !== null && (
            <span className="text-[11px] text-rose-300">HTTP {error.status}</span>
          )}
          <span className="text-[11px] text-rose-300/70">action: {error.action}</span>
        </div>
        <p className="break-words text-rose-100/90">{error.message}</p>
        {hint !== null && <p className="text-xs text-amber-200/90">提示：{hint}</p>}
        <details className="text-[11px] text-rose-200/70">
          <summary className="cursor-pointer select-none">时间与详情</summary>
          <div className="mt-1 space-y-0.5 font-mono">
            <div>{error.at}</div>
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
        className="rounded-md p-1 text-rose-200/80 transition hover:bg-rose-500/20 hover:text-rose-100"
      >
        <X className="h-4 w-4" aria-hidden="true" />
      </button>
    </div>
  );
}
