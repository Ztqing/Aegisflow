import { Loader2 } from 'lucide-react';

/**
 * 右侧工程面板懒加载时的轻量骨架：只做状态提示与占位，
 * 使用语义令牌与轻量脉冲（prefers-reduced-motion 下关闭动画），不冒充任何业务内容或既有 data-testid。
 */
export function PanelLoading() {
  return (
    <div
      role="status"
      aria-busy="true"
      aria-live="polite"
      data-testid="panel-loading"
      className="space-y-3 text-xs text-muted"
    >
      <div className="flex items-center gap-2">
        <Loader2
          className="h-3.5 w-3.5 animate-spin text-accent-text motion-reduce:animate-none"
          aria-hidden="true"
        />
        <span>正在加载面板…</span>
      </div>
      <div
        aria-hidden="true"
        className="animate-pulse space-y-2 rounded-xl border border-subtle bg-surface p-3 motion-reduce:animate-none"
      >
        <div className="h-3 w-1/3 rounded bg-elevated" />
        <div className="h-3 w-4/5 rounded bg-elevated" />
        <div className="h-3 w-2/3 rounded bg-elevated" />
        <div className="h-16 w-full rounded-lg bg-elevated/60" />
      </div>
    </div>
  );
}
