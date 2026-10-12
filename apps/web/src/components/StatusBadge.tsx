import type { ReactNode } from 'react';
import type { Tone } from '../lib/labels';

const TONES: Record<Tone, string> = {
  slate: 'border-slate-700 bg-slate-800/70 text-slate-300',
  sky: 'border-sky-500/40 bg-sky-500/10 text-sky-300',
  emerald: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
  amber: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
  rose: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
  violet: 'border-violet-500/40 bg-violet-500/10 text-violet-300',
};

export interface StatusBadgeProps {
  tone?: Tone;
  children: ReactNode;
  title?: string;
  className?: string;
  testId?: string;
}

/** 统一的状态 / 风险 / 徽章样式原子组件。 */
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
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium leading-4 ${TONES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}
