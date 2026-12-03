import type { ReactNode } from 'react';
import type { Tone } from '../lib/labels';

/**
 * 状态色调 → 语义 Token 类。
 * 每个色调在 Light / Dark 下都是「浅底 + 同色系深/亮文字 + 柔和边框」，
 * 文本对比度均 ≥ WCAG AA 4.5:1（详见 index.css 各语义令牌注释与校验记录）。
 * 风险色调（sky / amber / rose）与三级风险语义色同源：
 * sky → risk.read、amber → risk.write、rose → risk.irreversible。
 */
const TONES: Record<Tone, string> = {
  slate: 'border-subtle bg-elevated text-secondary',
  sky: 'border-risk-read/50 bg-risk-read-soft text-risk-read',
  emerald: 'border-tone-success-border/60 bg-tone-success-bg text-tone-success-text',
  amber: 'border-risk-write/50 bg-risk-write-soft text-risk-write',
  rose: 'border-risk-irreversible/50 bg-risk-irreversible-soft text-risk-irreversible',
  violet: 'border-tone-violet-border/60 bg-tone-violet-bg text-tone-violet-text',
};

export interface StatusBadgeProps {
  tone?: Tone;
  children: ReactNode;
  title?: string;
  className?: string;
  testId?: string;
}

/** 统一的状态 / 风险 / 徽章样式原子组件。数值型内容默认等宽数字对齐。 */
export function StatusBadge({
  tone = 'slate',
  children,
  title,
  className = '',
  testId,
}: StatusBadgeProps) {
  return (
    <span
      title={title}
      data-testid={testId}
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium leading-4 tabular-nums ${TONES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}
