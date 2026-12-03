import { Monitor, Moon, Sun } from 'lucide-react';
import { useSystemThemeSync } from '../lib/useTheme';
import { useThemeStore } from '../lib/theme';
import type { AccentTheme, ThemeMode } from '../lib/themeCore';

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

/**
 * 顶栏主题控件：Light / Dark / System 三段模式 + ocean / emerald / amber 三个 Accent 色点。
 * - 全部是原生 button，Tab 可达、Enter / Space 可操作，选中态用 aria-pressed 表达；
 * - 挂载期间订阅 prefers-color-scheme 的变化（system 模式实时跟随，显式 light/dark 不被覆盖）；
 * - 样式全部走语义 Token，两种模式下都有足够对比度；不修改任何既有 data-testid
 *   （新控件自带的 theme-mode-* / theme-accent-* id 为新增，仅用于可访问性与测试定位）。
 */
export function ThemeControl() {
  useSystemThemeSync();
  const mode = useThemeStore((s) => s.mode);
  const accent = useThemeStore((s) => s.accent);
  const setMode = useThemeStore((s) => s.setMode);
  const setAccent = useThemeStore((s) => s.setAccent);

  return (
    <div className="inline-flex shrink-0 items-center gap-1.5">
      <div
        role="group"
        aria-label="外观模式"
        className="inline-flex items-center gap-0.5 rounded-xl border border-subtle bg-surface p-1"
      >
        {MODE_OPTIONS.map((option) => {
          const Icon = option.icon;
          const selected = mode === option.value;
          return (
            <button
              key={option.value}
              type="button"
              data-testid={`theme-mode-${option.value}`}
              aria-label={option.hint}
              aria-pressed={selected}
              title={option.hint}
              onClick={() => setMode(option.value)}
              className={`inline-flex h-6 w-6 items-center justify-center rounded-lg transition ${
                selected
                  ? 'bg-accent-soft text-accent-text'
                  : 'text-muted hover:bg-elevated hover:text-primary'
              }`}
            >
              <Icon className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          );
        })}
      </div>
      <div
        role="group"
        aria-label="强调色"
        className="inline-flex items-center gap-1 rounded-xl border border-subtle bg-surface p-1"
      >
        {ACCENT_OPTIONS.map((option) => {
          const selected = accent === option.value;
          return (
            <button
              key={option.value}
              type="button"
              data-testid={`theme-accent-${option.value}`}
              aria-label={option.hint}
              aria-pressed={selected}
              title={`${option.hint}${selected ? '（当前）' : ''}`}
              onClick={() => setAccent(option.value)}
              className={`inline-flex h-6 w-6 items-center justify-center rounded-full transition ${
                selected
                  ? 'bg-elevated ring-2 ring-accent ring-offset-2 ring-offset-surface'
                  : 'hover:bg-elevated'
              }`}
            >
              <span
                className={`inline-block h-3 w-3 rounded-full border ${option.swatch} ${
                  selected ? 'border-transparent' : 'border-strong/60'
                }`}
                aria-hidden="true"
              />
            </button>
          );
        })}
      </div>
    </div>
  );
}
