import { create } from 'zustand';
import {
  DEFAULT_ACCENT,
  DEFAULT_THEME_MODE,
  applyThemeToRoot,
  isAccentTheme,
  isThemeMode,
  loadThemePreferences,
  saveThemePreferences,
  subscribeSystemTheme,
  systemPrefersDark,
} from './themeCore';
import type { AccentTheme, EffectiveMode, ThemeMode, ThemePreferences } from './themeCore';

export type {
  AccentTheme,
  EffectiveMode,
  ThemeMode,
  ThemePreferences,
  StoredTheme,
  StorageLike,
  ThemeRootLike,
  MediaQueryListLike,
} from './themeCore';
export {
  ACCENT_THEMES,
  DEFAULT_ACCENT,
  DEFAULT_PREFERENCES,
  DEFAULT_THEME_MODE,
  EFFECTIVE_MODES,
  THEME_MODES,
  THEME_SCHEMA_VERSION,
  THEME_STORAGE_KEY,
  applyThemeToRoot,
  isAccentTheme,
  isThemeMode,
  loadThemePreferences,
  parseStoredTheme,
  resolveEffectiveMode,
  saveThemePreferences,
  serializeTheme,
  subscribeSystemTheme,
  systemPrefersDark,
} from './themeCore';

export interface ThemeState {
  /** 用户偏好：light | dark | system */
  mode: ThemeMode;
  /** 实际生效的明暗模式（system 时跟随系统实时更新） */
  effectiveMode: EffectiveMode;
  /** 强调色：ocean | emerald | amber */
  accent: AccentTheme;
  /** 设置模式并持久化；非法值忽略 */
  setMode: (mode: ThemeMode) => void;
  /** 设置强调色并持久化；非法值忽略 */
  setAccent: (accent: AccentTheme) => void;
  /** 系统配色变化（来自 prefers-color-scheme）时同步有效模式 */
  syncSystem: (prefersDark: boolean) => void;
  /** 从 localStorage 重新加载并应用 */
  hydrate: () => void;
}

function rootTarget(): HTMLElement | null {
  if (typeof document === 'undefined') return null;
  return document.documentElement;
}

function syncRoot(preferences: ThemePreferences, prefersDark: boolean): EffectiveMode {
  const root = rootTarget();
  if (root !== null) return applyThemeToRoot(root, preferences, prefersDark);
  // SSR / 无 DOM：仍给出确定的有效模式，不触碰 document
  return preferences.mode === 'system' ? (prefersDark ? 'dark' : 'light') : preferences.mode;
}

/**
 * 轻量主题 store（zustand，零额外依赖）。
 * 模块加载时立即从 localStorage 初始化并应用到 <html>，早于 React 首次渲染，
 * 与 index.html 内联脚本形成双保险（内联脚本负责首帧前，store 负责运行时切换）。
 */
export const useThemeStore = create<ThemeState>((set, get) => {
  const initial = loadThemePreferences();
  const firstPrefs: ThemePreferences = {
    mode: isThemeMode(initial.mode) ? initial.mode : DEFAULT_THEME_MODE,
    accent: isAccentTheme(initial.accent) ? initial.accent : DEFAULT_ACCENT,
  };
  const initialDark = systemPrefersDark();
  const initialEffective = syncRoot(firstPrefs, initialDark);

  return {
    mode: firstPrefs.mode,
    effectiveMode: initialEffective,
    accent: firstPrefs.accent,

    setMode: (mode) => {
      if (!isThemeMode(mode)) return;
      const { accent } = get();
      const next: ThemePreferences = { mode, accent };
      saveThemePreferences(next);
      const effective = syncRoot(next, systemPrefersDark());
      set({ mode, effectiveMode: effective });
    },

    setAccent: (accent) => {
      if (!isAccentTheme(accent)) return;
      const { mode } = get();
      const next: ThemePreferences = { mode, accent };
      saveThemePreferences(next);
      const effective = syncRoot(next, systemPrefersDark());
      set({ accent, effectiveMode: effective });
    },

    syncSystem: (prefersDark) => {
      const { mode, accent } = get();
      const effective = syncRoot({ mode, accent }, prefersDark);
      if (effective !== get().effectiveMode) set({ effectiveMode: effective });
    },

    hydrate: () => {
      const loaded = loadThemePreferences();
      const next: ThemePreferences = {
        mode: isThemeMode(loaded.mode) ? loaded.mode : DEFAULT_THEME_MODE,
        accent: isAccentTheme(loaded.accent) ? loaded.accent : DEFAULT_ACCENT,
      };
      const effective = syncRoot(next, systemPrefersDark());
      set({ mode: next.mode, accent: next.accent, effectiveMode: effective });
    },
  };
});

/**
 * 让模块级 store 与系统偏好实时同步（引用计数，幂等）：
 * 首次调用建立 prefers-color-scheme 监听并同步一次；返回的函数释放本次持有，
 * 最后一个持有者释放时移除监听（多组件挂载 / 热更新都不会重复订阅）。
 * system 模式随系统变化实时更新有效模式；显式 light/dark 由 syncSystem 内的 resolveEffectiveMode 保证不被覆盖。
 */
let unsubscribeSystem: (() => void) | null = null;
let syncHolders = 0;

export function startThemeSync(): () => void {
  if (unsubscribeSystem === null) {
    useThemeStore.getState().syncSystem(systemPrefersDark());
    unsubscribeSystem = subscribeSystemTheme((prefersDark) => {
      useThemeStore.getState().syncSystem(prefersDark);
    });
  }
  syncHolders += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    syncHolders -= 1;
    if (syncHolders <= 0) {
      syncHolders = 0;
      unsubscribeSystem?.();
      unsubscribeSystem = null;
    }
  };
}
