import { useCallback, useEffect, useSyncExternalStore } from 'react';
import { startThemeSync, useThemeStore } from './theme';

/**
 * 订阅系统配色变化（prefers-color-scheme 的 change 事件），让 system 模式实时跟随系统；
 * 组件卸载时释放订阅（引用计数，多实例安全）。仅由顶部主题控件在挂载时调用一次。
 */
export function useSystemThemeSync(): void {
  useEffect(() => startThemeSync(), []);
}

function subscribeEffectiveMode(onStoreChange: () => void): () => void {
  return useThemeStore.subscribe((state, prev) => {
    if (state.effectiveMode !== prev.effectiveMode) onStoreChange();
  });
}

function getEffectiveMode(): 'light' | 'dark' {
  return useThemeStore.getState().effectiveMode;
}

function getServerEffectiveMode(): 'light' | 'dark' {
  // SSR 兜底：与 index.css 的 Light 默认令牌一致
  return 'light';
}

/**
 * 读取当前生效的明暗模式（'light' | 'dark'）。仅用于需要知道明暗模式的展示逻辑。
 */
export function useEffectiveMode(): 'light' | 'dark' {
  return useSyncExternalStore(
    useCallback(subscribeEffectiveMode, []),
    getEffectiveMode,
    getServerEffectiveMode,
  );
}

function subscribeThemeRevision(onStoreChange: () => void): () => void {
  return useThemeStore.subscribe((state, prev) => {
    if (state.effectiveMode !== prev.effectiveMode || state.accent !== prev.accent) {
      onStoreChange();
    }
  });
}

function getThemeRevision(): string {
  const state = useThemeStore.getState();
  return `${state.effectiveMode}:${state.accent}`;
}

function getServerThemeRevision(): string {
  return 'light:ocean';
}

/**
 * 主题版本号（`${effectiveMode}:${accent}`）。供 Recharts 等需要「具体色值」而非 CSS 类的图表组件订阅：
 * 主题任一维度变化都触发重渲染，重新用 getComputedStyle 读取 CSS 变量（此刻 data-mode / data-accent 已同步更新）。
 */
export function useThemeRevision(): string {
  return useSyncExternalStore(
    useCallback(subscribeThemeRevision, []),
    getThemeRevision,
    getServerThemeRevision,
  );
}

/**
 * 读取当前主题下某个 CSS 变量的计算值（供 Recharts 的 SVG 属性 / 内联 style 使用）。
 * 无 DOM（SSR / Node）或变量缺失时返回 fallback；调用方需在主题版本变化时重渲染（useThemeRevision）。
 */
export function readThemeColor(name: string, fallback: string): string {
  if (typeof window === 'undefined' || typeof document === 'undefined') return fallback;
  try {
    const value = window.getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value !== '' ? value : fallback;
  } catch {
    return fallback;
  }
}
