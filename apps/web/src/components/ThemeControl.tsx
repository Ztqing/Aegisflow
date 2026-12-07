import { useEffect, useRef, useState } from 'react';
import { Monitor, Moon, Palette, Sun } from 'lucide-react';
import { useSystemThemeSync } from '../lib/useTheme';
import { useThemeStore } from '../lib/theme';
import type { AccentTheme, ThemeMode } from '../lib/themeCore';
import { useIsDesktop } from '../lib/useIsDesktop';

interface ModeOption {
  value: ThemeMode;
  label: string;
  hint: string;
  icon: typeof Sun;
}

const MODE_OPTIONS: ReadonlyArray<ModeOption> = [
  { value: 'light', label: '浅色', hint: '切换为浅色模式', icon: Sun },
  { value: 'dark', label: '深色', hint: '切换为深色模式', icon: Moon },
  { value: 'system', label: '跟随系统', hint: '跟随系统外观（自动响应系统深浅色变化）', icon: Monitor },
];

interface AccentOption {
  value: AccentTheme;
  name: string;
  hint: string;
  swatch: string;
}

const ACCENT_OPTIONS: ReadonlyArray<AccentOption> = [
  { value: 'ocean', name: '科技蓝', hint: '强调色：科技蓝（ocean）', swatch: 'bg-swatch-ocean' },
  { value: 'emerald', name: '极客青绿', hint: '强调色：极客青绿（emerald）', swatch: 'bg-swatch-emerald' },
  { value: 'amber', name: '暖琥珀', hint: '强调色：暖琥珀（amber）', swatch: 'bg-swatch-amber' },
];

const MOBILE_POPOVER_ID = 'mobile-theme-popover';

interface ModeButtonsProps {
  variant: 'desktop' | 'mobile';
  mode: ThemeMode;
  onSelect: (mode: ThemeMode) => void;
}

/**
 * 模式按钮组：桌面为 24px 图标按钮（保持阶段一原样），移动端弹层内为带可见文字的 44px 触控按钮。
 * 同一个组件保证 data-testid / aria-label / aria-pressed 只在一处定义；两种形态任一时刻只挂载一个。
 */
function ModeButtons({ variant, mode, onSelect }: ModeButtonsProps) {
  return (
    <>
      {MODE_OPTIONS.map((option) => {
        const Icon = option.icon;
        const selected = mode === option.value;
        const variantClass =
          variant === 'desktop'
            ? `inline-flex h-6 w-6 items-center justify-center rounded-lg transition ${
                selected
                  ? 'bg-accent-soft text-accent-text'
                  : 'text-muted hover:bg-elevated hover:text-primary'
              }`
            : `inline-flex h-11 min-w-0 items-center justify-center gap-1.5 rounded-xl border px-1.5 text-xs font-medium transition ${
                selected
                  ? 'border-accent/50 bg-accent-soft text-accent-text'
                  : 'border-subtle bg-surface text-secondary hover:bg-elevated hover:text-primary'
              }`;
        return (
          <button
            key={option.value}
            type="button"
            data-testid={`theme-mode-${option.value}`}
            aria-label={option.hint}
            aria-pressed={selected}
            title={option.hint}
            onClick={() => onSelect(option.value)}
            className={variantClass}
          >
            <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            {variant === 'mobile' && <span className="truncate">{option.label}</span>}
          </button>
        );
      })}
    </>
  );
}

interface AccentButtonsProps {
  variant: 'desktop' | 'mobile';
  accent: AccentTheme;
  onSelect: (accent: AccentTheme) => void;
}

/** Accent 色点按钮组：桌面 24px 圆点（阶段一原样），移动端弹层内为 44px 色点 + 名称。 */
function AccentButtons({ variant, accent, onSelect }: AccentButtonsProps) {
  return (
    <>
      {ACCENT_OPTIONS.map((option) => {
        const selected = accent === option.value;
        const variantClass =
          variant === 'desktop'
            ? `inline-flex h-6 w-6 items-center justify-center rounded-full transition ${
                selected
                  ? 'bg-elevated ring-2 ring-accent ring-offset-2 ring-offset-surface'
                  : 'hover:bg-elevated'
              }`
            : `inline-flex h-11 min-w-0 items-center justify-center gap-1.5 rounded-xl border px-1.5 text-xs font-medium transition ${
                selected
                  ? 'border-accent/50 bg-accent-soft text-accent-text'
                  : 'border-subtle bg-surface text-secondary hover:bg-elevated hover:text-primary'
              }`;
        return (
          <button
            key={option.value}
            type="button"
            data-testid={`theme-accent-${option.value}`}
            aria-label={option.hint}
            aria-pressed={selected}
            title={`${option.hint}${selected ? '（当前）' : ''}`}
            onClick={() => onSelect(option.value)}
            className={variantClass}
          >
            <span
              className={`inline-block h-3 w-3 shrink-0 rounded-full border ${option.swatch} ${
                selected ? 'border-transparent' : 'border-strong/60'
              }`}
              aria-hidden="true"
            />
            {variant === 'mobile' && <span className="truncate">{option.name}</span>}
          </button>
        );
      })}
    </>
  );
}

/**
 * 主题控件：
 * - >=1024px 桌面：Light / Dark / System 三段图标按钮 + ocean / emerald / amber 三个 Accent 色点（阶段一原样）；
 * - <1024px 移动：一个紧凑原生按钮（data-testid="mobile-theme-toggle"）打开小弹层（role=dialog），
 *   弹层内含全部模式与 Accent 原生按钮，共享同一 useThemeStore，不产生重复的 theme-mode-* / theme-accent-* 节点；
 * - 弹层：Esc 关闭并把焦点还给触发按钮、点击外部关闭、视口回到桌面时自动收起、z-50 高于底部导航 z-40；
 * - 全部是原生 button，Tab 可达、Enter / Space 可操作，选中态用 aria-pressed 表达；
 * - 样式全部走语义 Token，两种模式下都有足够对比度；不修改任何既有 data-testid。
 */
export function ThemeControl() {
  useSystemThemeSync();
  const isDesktop = useIsDesktop();
  const mode = useThemeStore((s) => s.mode);
  const accent = useThemeStore((s) => s.accent);
  const setMode = useThemeStore((s) => s.setMode);
  const setAccent = useThemeStore((s) => s.setAccent);

  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);

  // 视口切回桌面（移动按钮不再渲染）时收起弹层，避免状态残留
  useEffect(() => {
    if (isDesktop && open) setOpen(false);
  }, [isDesktop, open]);

  // 弹层打开期间：Esc 关闭并归还焦点；点击弹层与触发按钮以外的任何位置关闭
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: KeyboardEvent): void => {
      if (ev.key === 'Escape') {
        ev.stopPropagation();
        setOpen(false);
        buttonRef.current?.focus();
      }
    };
    const onOutside = (ev: Event): void => {
      const root = rootRef.current;
      const target = ev.target;
      if (root !== null && target instanceof Node && !root.contains(target)) setOpen(false);
    };
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('pointerdown', onOutside);
    document.addEventListener('mousedown', onOutside);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('pointerdown', onOutside);
      document.removeEventListener('mousedown', onOutside);
    };
  }, [open]);

  // 打开后把焦点移到当前选中的模式按钮，键盘用户可立即切换
  useEffect(() => {
    if (!open || isDesktop) return;
    const selected = panelRef.current?.querySelector<HTMLButtonElement>('button[aria-pressed="true"]');
    selected?.focus();
  }, [open, isDesktop]);

  if (isDesktop) {
    return (
      <div className="inline-flex shrink-0 items-center gap-1.5">
        <div
          role="group"
          aria-label="外观模式"
          className="inline-flex items-center gap-0.5 rounded-xl border border-subtle bg-surface p-1"
        >
          <ModeButtons variant="desktop" mode={mode} onSelect={setMode} />
        </div>
        <div
          role="group"
          aria-label="强调色"
          className="inline-flex items-center gap-1 rounded-xl border border-subtle bg-surface p-1"
        >
          <AccentButtons variant="desktop" accent={accent} onSelect={setAccent} />
        </div>
      </div>
    );
  }

  return (
    <div ref={rootRef} className="relative shrink-0">
      <button
        ref={buttonRef}
        type="button"
        data-testid="mobile-theme-toggle"
        aria-label="主题设置"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={MOBILE_POPOVER_ID}
        title="主题设置（外观模式与强调色）"
        onClick={() => setOpen((v) => !v)}
        className={`inline-flex h-10 w-10 items-center justify-center rounded-xl border transition ${
          open
            ? 'border-accent/60 bg-accent-soft text-accent-text'
            : 'border-subtle bg-surface text-secondary hover:bg-elevated hover:text-primary'
        }`}
      >
        <Palette className="h-4 w-4" aria-hidden="true" />
      </button>
      {open && (
        <div
          ref={panelRef}
          id={MOBILE_POPOVER_ID}
          role="dialog"
          aria-label="主题设置"
          data-testid="mobile-theme-popover"
          className="fixed right-2 top-[calc(3.5rem_+_0.25rem)] z-50 max-h-[calc(100dvh_-_4.5rem)] w-[min(17rem,calc(100vw_-_1rem))] space-y-3 overflow-y-auto rounded-2xl border border-strong/40 bg-surface p-3 text-primary shadow-lg"
        >
          <div>
            <div className="mb-1.5 text-[11px] font-medium text-muted">外观模式</div>
            <div role="group" aria-label="外观模式" className="grid grid-cols-3 gap-1.5">
              <ModeButtons variant="mobile" mode={mode} onSelect={setMode} />
            </div>
          </div>
          <div>
            <div className="mb-1.5 text-[11px] font-medium text-muted">强调色</div>
            <div role="group" aria-label="强调色" className="grid grid-cols-3 gap-1.5">
              <AccentButtons variant="mobile" accent={accent} onSelect={setAccent} />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
