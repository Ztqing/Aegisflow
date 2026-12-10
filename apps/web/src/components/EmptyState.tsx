import type { ReactNode } from 'react';

export interface EmptyStateProps {
  children: ReactNode;
  className?: string;
}

/**
 * 右侧工程面板共用的柔和空态卡片：
 * 实线发丝边框 + surface/60 浅底 + 居中弱化文字，替代原有的虚线空态框。
 */
export function EmptyState({ children, className = '' }: EmptyStateProps) {
  const base =
    'rounded-xl border border-subtle bg-surface/60 px-4 py-6 text-center text-xs text-muted';
  return (
    <div data-empty-state="true" className={className === '' ? base : `${base} ${className}`}>
      {children}
    </div>
  );
}
