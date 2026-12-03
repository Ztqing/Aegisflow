/**
 * 主题纯逻辑模块（零 React / DOM 副作用，可被 Node 单测直接导入）。
 *
 * 存储契约（与 index.html 的同步内联脚本逐项一致）：
 * - localStorage 键 `aegisflow.theme`，值形如 `{"v":1,"mode":"dark","accent":"ocean"}`
 * - 解析时逐字段校验：mode ∈ light|dark|system，accent ∈ ocean|emerald|amber；
 *   任一项非法即整体回退默认值（mode=system、accent=ocean），不会半途混合。
 * - localStorage 不可读 / 抛错 / JSON 非法时回退默认值；写入失败静默降级为仅内存态。
 *
 * 应用契约：
 * - `document.documentElement.dataset.mode` 仅写有效模式 `light` | `dark`（system 已解析）
 * - `document.documentElement.classList.toggle('dark', effective === 'dark')`（Tailwind darkMode: class）
 * - `document.documentElement.dataset.accent` 写 `ocean` | `emerald` | `amber`
 */

export type ThemeMode = 'light' | 'dark' | 'system';
export type EffectiveMode = 'light' | 'dark';
export type AccentTheme = 'ocean' | 'emerald' | 'amber';

export const THEME_MODES: readonly ThemeMode[] = ['light', 'dark', 'system'];
export const EFFECTIVE_MODES: readonly EffectiveMode[] = ['light', 'dark'];
export const ACCENT_THEMES: readonly AccentTheme[] = ['ocean', 'emerald', 'amber'];

export const DEFAULT_THEME_MODE: ThemeMode = 'system';
export const DEFAULT_ACCENT: AccentTheme = 'ocean';
export const THEME_STORAGE_KEY = 'aegisflow.theme';
export const THEME_SCHEMA_VERSION = 1;

/** 持久化结构（版本化，便于后续迁移）。 */
export interface StoredTheme {
  v: typeof THEME_SCHEMA_VERSION;
  mode: ThemeMode;
  accent: AccentTheme;
}

/** 运行时主题偏好。 */
export interface ThemePreferences {
  mode: ThemeMode;
  accent: AccentTheme;
}

export const DEFAULT_PREFERENCES: Readonly<ThemePreferences> = {
  mode: DEFAULT_THEME_MODE,
  accent: DEFAULT_ACCENT,
};

/** 读取本地存储所需的最小接口（便于在 Node 下注入假实现）。 */
export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

/** 可应用主题的最小 DOM 目标（便于在 Node 下注入假实现）。 */
export interface ThemeRootLike {
  dataset: Record<string, string | undefined>;
  classList: { toggle(token: string, force?: boolean): unknown };
}

/** 监听 prefers-color-scheme 所需的最小媒体查询接口。 */
export interface MediaQueryListLike {
  readonly matches: boolean;
  addEventListener?(type: 'change', listener: (event: { matches: boolean }) => void): void;
  removeEventListener?(type: 'change', listener: (event: { matches: boolean }) => void): void;
  addListener?(listener: (event: { matches: boolean }) => void): void;
  removeListener?(listener: (event: { matches: boolean }) => void): void;
}

export function isThemeMode(value: unknown): value is ThemeMode {
  return typeof value === 'string' && (THEME_MODES as readonly string[]).includes(value);
}

export function isAccentTheme(value: unknown): value is AccentTheme {
  return typeof value === 'string' && (ACCENT_THEMES as readonly string[]).includes(value);
}

/** 解析原始字符串（localStorage 值 / 内联脚本同款逻辑）；非法输入回退默认值。 */
export function parseStoredTheme(raw: string | null | undefined): ThemePreferences {
  if (typeof raw !== 'string' || raw === '') return { ...DEFAULT_PREFERENCES };
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return { ...DEFAULT_PREFERENCES };
  }
  const record = parsed as Record<string, unknown>;
  if (record.v !== THEME_SCHEMA_VERSION) return { ...DEFAULT_PREFERENCES };
  const { mode, accent } = record;
  if (!isThemeMode(mode) || !isAccentTheme(accent)) return { ...DEFAULT_PREFERENCES };
  return { mode, accent };
}

/** 序列化为持久化字符串。 */
export function serializeTheme(preferences: ThemePreferences): string {
  const payload: StoredTheme = {
    v: THEME_SCHEMA_VERSION,
    mode: preferences.mode,
    accent: preferences.accent,
  };
  return JSON.stringify(payload);
}

/** 安全读取 localStorage（无 window / 被禁用 / 抛错都回退默认值）。 */
export function loadThemePreferences(
  storage: StorageLike | null | undefined = defaultStorage(),
): ThemePreferences {
  if (storage === null || storage === undefined) return { ...DEFAULT_PREFERENCES };
  try {
    return parseStoredTheme(storage.getItem(THEME_STORAGE_KEY));
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
}

/** 安全写入 localStorage；返回是否成功落盘。 */
export function saveThemePreferences(
  preferences: ThemePreferences,
  storage: StorageLike | null | undefined = defaultStorage(),
): boolean {
  if (storage === null || storage === undefined) return false;
  try {
    storage.setItem(THEME_STORAGE_KEY, serializeTheme(preferences));
    return true;
  } catch {
    return false;
  }
}

/** 把偏好解析为实际生效的模式：显式 light/dark 不受系统影响，system 跟随媒体查询。 */
export function resolveEffectiveMode(mode: ThemeMode, systemPrefersDark: boolean): EffectiveMode {
  if (mode === 'system') return systemPrefersDark ? 'dark' : 'light';
  return mode;
}

/**
 * 把主题写到根元素：data-mode（有效模式）、.dark 类、data-accent。
 * 这是页面样式唯一依赖的 DOM 契约。
 */
export function applyThemeToRoot(
  root: ThemeRootLike,
  preferences: ThemePreferences,
  systemPrefersDark: boolean,
): EffectiveMode {
  const effective = resolveEffectiveMode(preferences.mode, systemPrefersDark);
  const accent = isAccentTheme(preferences.accent) ? preferences.accent : DEFAULT_ACCENT;
  root.dataset.mode = effective;
  root.dataset.accent = accent;
  root.classList.toggle('dark', effective === 'dark');
  return effective;
}

/** 与内联脚本保持一致的 HTML 转义（仅用于内联脚本里的 key 字面量）。 */
export function getSystemMediaQuery(): string {
  return '(prefers-color-scheme: dark)';
}

function defaultStorage(): StorageLike | null {
  try {
    const scope = globalThis as { localStorage?: StorageLike };
    return scope.localStorage ?? null;
  } catch {
    return null;
  }
}

/** 读取系统深色偏好；无 matchMedia（SSR / Node）时按浅色处理。 */
export function systemPrefersDark(): boolean {
  try {
    const scope = globalThis as { matchMedia?: (query: string) => MediaQueryListLike };
    if (typeof scope.matchMedia !== 'function') return false;
    return scope.matchMedia(getSystemMediaQuery()).matches === true;
  } catch {
    return false;
  }
}

/** 订阅系统配色变化；返回取消订阅函数（不支持监听接口时为空操作）。 */
export function subscribeSystemTheme(
  listener: (prefersDark: boolean) => void,
): () => void {
  let media: MediaQueryListLike | null = null;
  try {
    const scope = globalThis as { matchMedia?: (query: string) => MediaQueryListLike };
    if (typeof scope.matchMedia !== 'function') return () => undefined;
    media = scope.matchMedia(getSystemMediaQuery());
  } catch {
    return () => undefined;
  }
  if (media === null) return () => undefined;
  const handler = (event: { matches: boolean }): void => listener(event.matches === true);
  try {
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', handler);
      return () => media?.removeEventListener?.('change', handler);
    }
    if (typeof media.addListener === 'function') {
      media.addListener(handler);
      return () => media?.removeListener?.(handler);
    }
  } catch {
    return () => undefined;
  }
  return () => undefined;
}
