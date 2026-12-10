import { useEffect, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { Check, Monitor, Moon, Sun } from 'lucide-react';
import { useSystemThemeSync } from '../lib/useTheme';
import { useThemeStore } from '../lib/theme';
import type { ThemeMode } from '../lib/themeCore';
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
  {
    value: 'system',
    label: '跟随系统',
    hint: '跟随系统外观，自动响应系统深浅色变化',
    icon: Monitor,
  },
];

/**
 * 主题切换器：桌面端与移动端共用同一个紧凑图标触发器 + 右对齐下拉菜单。
 * - 触发器图标对应当前偏好模式（Sun / Moon / Monitor）；
 * - 菜单包含浅色 / 深色 / 跟随系统三项，左侧图标 + 文案 + 选中勾选；
 * - 保留既有 data-testid：theme-mode-*、mobile-theme-toggle、mobile-theme-popover；
 * - 点击外部关闭、Esc 关闭并把焦点归还触发器，切换视口时自动收起；
 * - 菜单用 role=menu / menuitemradio + aria-checked 表达，支持上下方向键与 Home/End。
 */
export function ThemeControl() {
  useSystemThemeSync();
  const isDesktop = useIsDesktop();
  const mode = useThemeStore((s) => s.mode);
  const setMode = useThemeStore((s) => s.setMode);

  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);

  const current = MODE_OPTIONS.find((option) => option.value === mode) ?? MODE_OPTIONS[2]!;
  const CurrentIcon = current.icon;
  const popoverId = isDesktop ? 'theme-popover' : 'mobile-theme-popover';
  const triggerClass = `inline-flex h-8 w-8 items-center justify-center rounded-lg border bg-surface transition ${
    open
      ? 'border-strong text-primary'
      : 'border-subtle text-secondary hover:bg-elevated hover:text-primary'
  }`;

  // 视口跨过 1024px 断点时收起菜单，避免状态残留在另一套布局里
  useEffect(() => {
    setOpen(false);
  }, [isDesktop]);

  // 打开期间：Esc 关闭并归还焦点；点击触发器与菜单外部区域关闭
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: globalThis.KeyboardEvent): void => {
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

  // 打开后把焦点移到当前选中的菜单项，键盘用户可直接操作
  useEffect(() => {
    if (!open) return;
    const selected = panelRef.current?.querySelector<HTMLButtonElement>(
      '[role="menuitemradio"][aria-checked="true"]',
    );
    selected?.focus();
  }, [open]);

  const selectMode = (next: ThemeMode): void => {
    setMode(next);
    setOpen(false);
    buttonRef.current?.focus();
  };

  const onMenuKeyDown = (ev: KeyboardEvent<HTMLDivElement>): void => {
    const keys = ['ArrowDown', 'ArrowUp', 'Home', 'End'];
    if (!keys.includes(ev.key)) return;
    const items = Array.from(
      panelRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]') ?? [],
    );
    if (items.length === 0) return;
    ev.preventDefault();
    const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement);
    let nextIndex = currentIndex;
    if (currentIndex === -1) {
      nextIndex = ev.key === 'ArrowUp' || ev.key === 'End' ? items.length - 1 : 0;
    } else if (ev.key === 'Home') nextIndex = 0;
    else if (ev.key === 'End') nextIndex = items.length - 1;
    else if (ev.key === 'ArrowDown') nextIndex = (currentIndex + 1 + items.length) % items.length;
    else nextIndex = (currentIndex - 1 + items.length) % items.length;
    items[nextIndex]?.focus();
  };

  return (
    <div ref={rootRef} className="relative shrink-0">
      {isDesktop ? (
        <button
          ref={buttonRef}
          type="button"
          data-testid="theme-toggle"
          aria-label="主题设置"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={popoverId}
          title={`主题设置（当前：${current.label}）`}
          onClick={() => setOpen((value) => !value)}
          className={triggerClass}
        >
          <CurrentIcon className="h-4 w-4" aria-hidden="true" />
        </button>
      ) : (
        <button
          ref={buttonRef}
          type="button"
          data-testid="mobile-theme-toggle"
          aria-label="主题设置"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={popoverId}
          title={`主题设置（当前：${current.label}）`}
          onClick={() => setOpen((value) => !value)}
          className={triggerClass}
        >
          <CurrentIcon className="h-4 w-4" aria-hidden="true" />
        </button>
      )}

      {open && (
        <div
          ref={panelRef}
          id={popoverId}
          role="menu"
          aria-label="外观模式"
          data-testid="mobile-theme-popover"
          onKeyDown={onMenuKeyDown}
          className="fixed right-3 top-14 z-50 w-36 rounded-xl border border-subtle bg-surface p-1 shadow-lg lg:right-4"
        >
          {MODE_OPTIONS.map((option) => {
            const selected = option.value === mode;
            const Icon = option.icon;
            return (
              <button
                key={option.value}
                type="button"
                role="menuitemradio"
                aria-checked={selected}
                aria-label={option.hint}
                data-testid={`theme-mode-${option.value}`}
                title={`${option.hint}${selected ? '（当前）' : ''}`}
                onClick={() => selectMode(option.value)}
                className={`flex h-9 w-full items-center gap-2 rounded-lg px-2 text-left text-xs transition ${
                  selected
                    ? 'bg-elevated font-medium text-primary'
                    : 'text-secondary hover:bg-elevated hover:text-primary'
                }`}
              >
                <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span>{option.label}</span>
                {selected && (
                  <Check className="ml-auto h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                )}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
