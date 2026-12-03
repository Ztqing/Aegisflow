import assert from 'node:assert/strict';
import { afterEach, describe, test } from 'node:test';
import {
  ACCENT_THEMES,
  DEFAULT_ACCENT,
  DEFAULT_PREFERENCES,
  DEFAULT_THEME_MODE,
  EFFECTIVE_MODES,
  THEME_MODES,
  THEME_SCHEMA_VERSION,
  THEME_STORAGE_KEY,
  applyThemeToRoot,
  getSystemMediaQuery,
  isAccentTheme,
  isThemeMode,
  loadThemePreferences,
  parseStoredTheme,
  resolveEffectiveMode,
  saveThemePreferences,
  serializeTheme,
  subscribeSystemTheme,
  systemPrefersDark,
} from '../src/lib/themeCore.ts';
import type {
  AccentTheme,
  MediaQueryListLike,
  StorageLike,
  ThemeMode,
  ThemePreferences,
  ThemeRootLike,
} from '../src/lib/themeCore.ts';

// ---- fixtures -------------------------------------------------------------

interface FakeStorage extends StorageLike {
  readonly data: Map<string, string>;
  readonly reads: string[];
  readonly writes: Array<[string, string]>;
}

function makeStorage(seed: Record<string, string> = {}): FakeStorage {
  const data = new Map<string, string>(Object.entries(seed));
  const reads: string[] = [];
  const writes: Array<[string, string]> = [];
  return {
    data,
    reads,
    writes,
    getItem(key) {
      reads.push(key);
      return data.has(key) ? (data.get(key) as string) : null;
    },
    setItem(key, value) {
      writes.push([key, value]);
      data.set(key, value);
    },
  };
}

interface FakeRoot extends ThemeRootLike {
  readonly tokens: Set<string>;
  readonly toggleCalls: Array<[string, boolean | undefined]>;
  hasDark(): boolean;
}

function makeRoot(): FakeRoot {
  const tokens = new Set<string>();
  const toggleCalls: Array<[string, boolean | undefined]> = [];
  return {
    dataset: {},
    tokens,
    toggleCalls,
    classList: {
      toggle(token: string, force?: boolean) {
        toggleCalls.push([token, force]);
        const want = force === undefined ? !tokens.has(token) : force;
        if (want) tokens.add(token);
        else tokens.delete(token);
        return want;
      },
    },
    hasDark() {
      return tokens.has('dark');
    },
  };
}

const originalMatchMedia = Object.getOwnPropertyDescriptor(globalThis, 'matchMedia');

/** 临时替换 globalThis.matchMedia；用例结束后由 restoreMatchMedia 还原为原始状态。 */
function installMatchMedia(fake: unknown): void {
  Object.defineProperty(globalThis, 'matchMedia', {
    configurable: true,
    writable: true,
    enumerable: false,
    value: fake,
  });
}

function restoreMatchMedia(): void {
  if (originalMatchMedia === undefined) {
    delete (globalThis as Record<string, unknown>).matchMedia;
  } else {
    Object.defineProperty(globalThis, 'matchMedia', originalMatchMedia);
  }
}

afterEach(() => {
  restoreMatchMedia();
});

// ---- constants & type guards ---------------------------------------------

describe('常量与默认值', () => {
  test('模式 / 有效模式 / Accent 常量按约定顺序列出且无重复', () => {
    assert.deepEqual([...THEME_MODES], ['light', 'dark', 'system']);
    assert.deepEqual([...EFFECTIVE_MODES], ['light', 'dark']);
    assert.deepEqual([...ACCENT_THEMES], ['ocean', 'emerald', 'amber']);
  });

  test('默认偏好：system + ocean，与预置 DEFAULT_PREFERENCES 一致', () => {
    assert.equal(DEFAULT_THEME_MODE, 'system');
    assert.equal(DEFAULT_ACCENT, 'ocean');
    assert.deepEqual({ ...DEFAULT_PREFERENCES }, { mode: 'system', accent: 'ocean' });
  });

  test('存储契约常量：key 与 schema 版本稳定', () => {
    assert.equal(THEME_STORAGE_KEY, 'aegisflow.theme');
    assert.equal(THEME_SCHEMA_VERSION, 1);
  });
});

describe('isThemeMode / isAccentTheme', () => {
  test('合法值通过', () => {
    for (const m of ['light', 'dark', 'system']) assert.equal(isThemeMode(m), true);
    for (const a of ['ocean', 'emerald', 'amber']) assert.equal(isAccentTheme(a), true);
  });

  test('非法值被拒绝：拼写错误、大小写、空白、空串、非字符串', () => {
    for (const m of ['Light', 'light ', ' dark', 'auto', '', 'ocean', 'emerald', null, undefined, 1, true, {}, []]) {
      assert.equal(isThemeMode(m), false, `isThemeMode(${JSON.stringify(m)})`);
    }
    for (const a of ['Ocean', 'emerald ', 'blue', 'amber-orange', '', 'ocean|emerald|amber', null, undefined, 0, true, {}, []]) {
      assert.equal(isAccentTheme(a), false, `isAccentTheme(${JSON.stringify(a)})`);
    }
  });
});

// ---- parseStoredTheme -----------------------------------------------------

describe('parseStoredTheme: 合法输入', () => {
  const MODES: ThemeMode[] = ['light', 'dark', 'system'];
  const ACCENTS: AccentTheme[] = ['ocean', 'emerald', 'amber'];

  test('3 mode × 3 accent 全部解析正确（完整往返）', () => {
    let count = 0;
    for (const mode of MODES) {
      for (const accent of ACCENTS) {
        const raw = JSON.stringify({ v: 1, mode, accent });
        assert.deepEqual(parseStoredTheme(raw), { mode, accent });
        count += 1;
      }
    }
    assert.equal(count, 9);
  });

  test('忽略未知附加字段，只取 v/mode/accent', () => {
    const raw = JSON.stringify({ v: 1, mode: 'dark', accent: 'amber', extra: 'ignored', nested: { a: 1 } });
    assert.deepEqual(parseStoredTheme(raw), { mode: 'dark', accent: 'amber' });
  });

  test('键顺序无关', () => {
    assert.deepEqual(parseStoredTheme('{"accent":"emerald","mode":"dark","v":1}'), {
      mode: 'dark',
      accent: 'emerald',
    });
  });

  test('返回的偏好对象不与默认值或内部状态共享引用', () => {
    const raw = serializeTheme({ mode: 'light', accent: 'emerald' });
    const a = parseStoredTheme(raw);
    a.mode = 'dark';
    assert.deepEqual(parseStoredTheme(raw), { mode: 'light', accent: 'emerald' });
  });
});

describe('parseStoredTheme: 缺失 / 非法输入整体回退默认', () => {
  const DEFAULT = { mode: 'system', accent: 'ocean' };

  test('null / undefined / 空串', () => {
    assert.deepEqual(parseStoredTheme(null), DEFAULT);
    assert.deepEqual(parseStoredTheme(undefined), DEFAULT);
    assert.deepEqual(parseStoredTheme(''), DEFAULT);
  });

  test('非法 JSON 与空白串', () => {
    for (const raw of ['{', 'not json', '{"v":1,"mode":"dark","accent":"ocean"', "'ocean'", '   ', 'NaN', 'undefined']) {
      assert.deepEqual(parseStoredTheme(raw), DEFAULT, raw);
    }
  });

  test('JSON 非对象：数组、数字、字符串、布尔、null', () => {
    for (const raw of ['[]', '["dark","ocean"]', '42', '0', '"dark"', '"ocean"', 'true', 'false', 'null']) {
      assert.deepEqual(parseStoredTheme(raw), DEFAULT, raw);
    }
  });

  test('对象但缺字段（v / mode / accent 任意缺失）', () => {
    const cases = [
      {},
      { mode: 'dark', accent: 'amber' }, // 缺 v
      { v: 1, accent: 'amber' }, // 缺 mode
      { v: 1, mode: 'dark' }, // 缺 accent
      { v: 1, mode: 'dark', accent: undefined },
      { v: 1, mode: undefined, accent: 'amber' },
    ];
    for (const obj of cases) {
      assert.deepEqual(parseStoredTheme(JSON.stringify(obj)), DEFAULT, JSON.stringify(obj));
    }
  });

  test('版本 v 错误（0 / 2 / "1" / true / null）即使 mode+accent 合法也整体回退', () => {
    for (const v of [0, 2, -1, '1', true, null, undefined]) {
      const raw = JSON.stringify({ v, mode: 'dark', accent: 'emerald' });
      assert.deepEqual(parseStoredTheme(raw), DEFAULT, raw);
    }
  });

  test('非法 mode（大小写错、拼错、非字符串）整体回退，不保留合法 accent', () => {
    for (const mode of ['DARK', 'Dark', 'auto', 'auto-dark', '', 'dark ', 1, null, true, [], {}]) {
      const raw = JSON.stringify({ v: 1, mode, accent: 'emerald' });
      assert.deepEqual(parseStoredTheme(raw), DEFAULT, raw);
    }
  });

  test('非法 accent 整体回退，不保留合法 mode', () => {
    for (const accent of ['OCEAN', 'blue', 'sky', 'emerald-teal', '', ' amber', 2, null, false, [], {}]) {
      const raw = JSON.stringify({ v: 1, mode: 'dark', accent });
      assert.deepEqual(parseStoredTheme(raw), DEFAULT, raw);
    }
  });

  test('v 错 × mode 错 × accent 错的交叉组合全部回退为 system/ocean', () => {
    const vs = [1, 2, '1', undefined];
    const modes = ['dark', 'system', 'bogus', 'LIGHT', undefined];
    const accents = ['amber', 'ocean', 'purple', 'EMERALD', undefined];
    let checked = 0;
    for (const v of vs) {
      for (const mode of modes) {
        for (const accent of accents) {
          const obj: Record<string, unknown> = { mode, accent };
          if (v !== undefined) obj.v = v;
          const raw = JSON.stringify(obj);
          const expected =
            v === 1 && (mode === 'light' || mode === 'dark' || mode === 'system') &&
            (accent === 'ocean' || accent === 'emerald' || accent === 'amber')
              ? { mode, accent }
              : DEFAULT;
          assert.deepEqual(parseStoredTheme(raw), expected, raw);
          checked += 1;
        }
      }
    }
    assert.equal(checked, 4 * 5 * 5);
  });
});

// ---- serializeTheme -------------------------------------------------------

describe('serializeTheme', () => {
  test('产出带版本 v=1 的紧凑 JSON，字段为 v/mode/accent', () => {
    const raw = serializeTheme({ mode: 'dark', accent: 'amber' });
    assert.equal(raw, '{"v":1,"mode":"dark","accent":"amber"}');
    assert.deepEqual(Object.keys(JSON.parse(raw)), ['v', 'mode', 'accent']);
    assert.equal(JSON.parse(raw).v, THEME_SCHEMA_VERSION);
  });

  test('serialize → parse 往返保持等价（3 mode × 3 accent）', () => {
    for (const mode of THEME_MODES) {
      for (const accent of ACCENT_THEMES) {
        const prefs: ThemePreferences = { mode, accent };
        const back = parseStoredTheme(serializeTheme(prefs));
        assert.deepEqual(back, prefs);
      }
    }
  });

  test('serialize 不接受多余字段（payload 只含契约字段）', () => {
    const raw = serializeTheme({ mode: 'light', accent: 'ocean', extra: 'x' } as ThemePreferences);
    assert.deepEqual(JSON.parse(raw), { v: 1, mode: 'light', accent: 'ocean' });
  });
});

// ---- load / save with injected storage ------------------------------------

describe('loadThemePreferences', () => {
  test('从注入 storage 读取 key 并解析合法值', () => {
    const storage = makeStorage({ [THEME_STORAGE_KEY]: serializeTheme({ mode: 'light', accent: 'amber' }) });
    assert.deepEqual(loadThemePreferences(storage), { mode: 'light', accent: 'amber' });
    assert.deepEqual(storage.reads, [THEME_STORAGE_KEY]);
  });

  test('storage 中无此 key（getItem 返回 null）→ 默认值', () => {
    const storage = makeStorage();
    assert.deepEqual(loadThemePreferences(storage), { mode: 'system', accent: 'ocean' });
    assert.deepEqual(storage.reads, [THEME_STORAGE_KEY]);
  });

  test('storage 中值损坏 → 默认值', () => {
    assert.deepEqual(loadThemePreferences(makeStorage({ [THEME_STORAGE_KEY]: '###' })), {
      mode: 'system',
      accent: 'ocean',
    });
    assert.deepEqual(
      loadThemePreferences(makeStorage({ [THEME_STORAGE_KEY]: '{"v":9,"mode":"dark","accent":"amber"}' })),
      { mode: 'system', accent: 'ocean' },
    );
  });

  test('storage 为 null / undefined 显式传入 → 默认值，不触碰全局', () => {
    assert.deepEqual(loadThemePreferences(null), { mode: 'system', accent: 'ocean' });
    assert.deepEqual(loadThemePreferences(undefined), { mode: 'system', accent: 'ocean' });
  });

  test('getItem 抛错（隐私模式 / 配额 / 被禁用）→ 默认值且不向外抛', () => {
    const throwing: StorageLike = {
      getItem() {
        throw new Error('SecurityError: storage disabled');
      },
      setItem() {},
    };
    assert.deepEqual(loadThemePreferences(throwing), { mode: 'system', accent: 'ocean' });
  });

  test('返回值与 DEFAULT_PREFERENCES 不共享引用', () => {
    const loaded = loadThemePreferences(null);
    loaded.mode = 'dark';
    assert.equal(DEFAULT_PREFERENCES.mode, 'system');
    loaded.mode = 'system';
    loaded.accent = 'amber';
    assert.equal(DEFAULT_PREFERENCES.accent, 'ocean');
  });
});

describe('saveThemePreferences', () => {
  test('写入约定 key 并序列化，返回 true', () => {
    const storage = makeStorage();
    const ok = saveThemePreferences({ mode: 'dark', accent: 'emerald' }, storage);
    assert.equal(ok, true);
    assert.deepEqual(storage.writes, [
      [THEME_STORAGE_KEY, '{"v":1,"mode":"dark","accent":"emerald"}'],
    ]);
    assert.equal(storage.data.get(THEME_STORAGE_KEY), '{"v":1,"mode":"dark","accent":"emerald"}');
  });

  test('save → load 往返', () => {
    const storage = makeStorage();
    for (const mode of THEME_MODES) {
      for (const accent of ACCENT_THEMES) {
        assert.equal(saveThemePreferences({ mode, accent }, storage), true);
        assert.deepEqual(loadThemePreferences(storage), { mode, accent });
      }
    }
  });

  test('覆盖旧值（后写胜出）', () => {
    const storage = makeStorage();
    saveThemePreferences({ mode: 'dark', accent: 'ocean' }, storage);
    saveThemePreferences({ mode: 'light', accent: 'amber' }, storage);
    assert.deepEqual(loadThemePreferences(storage), { mode: 'light', accent: 'amber' });
    assert.equal(storage.data.size, 1);
  });

  test('storage 为 null / undefined → 返回 false，不抛错', () => {
    assert.equal(saveThemePreferences({ mode: 'dark', accent: 'ocean' }, null), false);
    assert.equal(saveThemePreferences({ mode: 'dark', accent: 'ocean' }, undefined), false);
  });

  test('setItem 抛错（配额满 / 隐私模式）→ 返回 false，不向外抛', () => {
    const throwing: StorageLike = {
      getItem() {
        return null;
      },
      setItem() {
        throw new Error('QuotaExceededError');
      },
    };
    assert.equal(saveThemePreferences({ mode: 'light', accent: 'emerald' }, throwing), false);
  });

  test('写入失败不影响随后读取旧值', () => {
    let fail = true;
    const backing = makeStorage();
    const flaky: StorageLike = {
      getItem: (k) => backing.getItem(k),
      setItem: (k, v) => {
        if (fail) throw new Error('boom');
        backing.setItem(k, v);
      },
    };
    assert.equal(saveThemePreferences({ mode: 'dark', accent: 'amber' }, flaky), false);
    assert.equal(backing.data.size, 0);
    fail = false;
    assert.equal(saveThemePreferences({ mode: 'dark', accent: 'amber' }, flaky), true);
    assert.deepEqual(loadThemePreferences(flaky), { mode: 'dark', accent: 'amber' });
  });
});

// ---- resolveEffectiveMode -------------------------------------------------

describe('resolveEffectiveMode', () => {
  test('显式 light 不被系统深色覆盖', () => {
    assert.equal(resolveEffectiveMode('light', true), 'light');
    assert.equal(resolveEffectiveMode('light', false), 'light');
  });

  test('显式 dark 不被系统浅色覆盖', () => {
    assert.equal(resolveEffectiveMode('dark', false), 'dark');
    assert.equal(resolveEffectiveMode('dark', true), 'dark');
  });

  test('system 跟随系统：深色 → dark，浅色 → light', () => {
    assert.equal(resolveEffectiveMode('system', true), 'dark');
    assert.equal(resolveEffectiveMode('system', false), 'light');
  });
});

// ---- applyThemeToRoot -----------------------------------------------------

describe('applyThemeToRoot', () => {
  test('显式 light × 3 accent：data-mode=light、.dark 移除、data-accent 生效，返回 light', () => {
    for (const accent of ACCENT_THEMES) {
      for (const sysDark of [false, true]) {
        const root = makeRoot();
        if (sysDark) root.classList.toggle('dark', true); // 预置残留的 dark 类
        const effective = applyThemeToRoot(root, { mode: 'light', accent }, sysDark);
        assert.equal(effective, 'light');
        assert.equal(root.dataset.mode, 'light');
        assert.equal(root.dataset.accent, accent);
        assert.equal(root.hasDark(), false, '显式 light 必须移除残留 dark 类');
      }
    }
  });

  test('显式 dark × 3 accent：data-mode=dark、.dark 存在、data-accent 生效，返回 dark', () => {
    for (const accent of ACCENT_THEMES) {
      for (const sysDark of [false, true]) {
        const root = makeRoot();
        const effective = applyThemeToRoot(root, { mode: 'dark', accent }, sysDark);
        assert.equal(effective, 'dark');
        assert.equal(root.dataset.mode, 'dark');
        assert.equal(root.dataset.accent, accent);
        assert.equal(root.hasDark(), true);
        assert.equal(root.tokens.size, 1);
      }
    }
  });

  test('system × 3 accent 随系统：深色写 dark+class，浅色写 light 且清 class', () => {
    for (const accent of ACCENT_THEMES) {
      const darkRoot = makeRoot();
      assert.equal(applyThemeToRoot(darkRoot, { mode: 'system', accent }, true), 'dark');
      assert.equal(darkRoot.dataset.mode, 'dark');
      assert.equal(darkRoot.hasDark(), true);
      assert.equal(darkRoot.dataset.accent, accent);

      // 同一个 root 上系统由深转浅：状态必须可逆
      assert.equal(applyThemeToRoot(darkRoot, { mode: 'system', accent }, false), 'light');
      assert.equal(darkRoot.dataset.mode, 'light');
      assert.equal(darkRoot.hasDark(), false);
      assert.equal(darkRoot.dataset.accent, accent);
    }
  });

  test('dataset.mode 永远是有效明暗（不写 system），classList.toggle 带显式 force', () => {
    const root = makeRoot();
    applyThemeToRoot(root, { mode: 'system', accent: 'ocean' }, false);
    assert.notEqual(root.dataset.mode, 'system');
    assert.ok(['light', 'dark'].includes(root.dataset.mode as string));
    assert.deepEqual(root.toggleCalls, [['dark', false]]);
    applyThemeToRoot(root, { mode: 'system', accent: 'ocean' }, true);
    assert.deepEqual(root.toggleCalls, [
      ['dark', false],
      ['dark', true],
    ]);
  });

  test('运行时非法 accent 兜底为 ocean（防御式）', () => {
    const root = makeRoot();
    applyThemeToRoot(root, { mode: 'dark', accent: 'neon' as AccentTheme }, false);
    assert.equal(root.dataset.accent, 'ocean');
    assert.equal(root.dataset.mode, 'dark');
  });

  test('连续切换不残留旧值（light→dark→system 浅色）', () => {
    const root = makeRoot();
    applyThemeToRoot(root, { mode: 'light', accent: 'amber' }, false);
    applyThemeToRoot(root, { mode: 'dark', accent: 'emerald' }, false);
    applyThemeToRoot(root, { mode: 'system', accent: 'ocean' }, false);
    assert.deepEqual({ ...root.dataset }, { mode: 'light', accent: 'ocean' });
    assert.equal(root.hasDark(), false);
  });
});

// ---- media query helpers --------------------------------------------------

describe('getSystemMediaQuery', () => {
  test('返回标准的 prefers-color-scheme: dark 媒体查询', () => {
    assert.equal(getSystemMediaQuery(), '(prefers-color-scheme: dark)');
  });

  test('systemPrefersDark 用同一个查询去问 matchMedia', () => {
    const queries: string[] = [];
    installMatchMedia((q: string) => {
      queries.push(q);
      return { matches: false };
    });
    systemPrefersDark();
    assert.deepEqual(queries, [getSystemMediaQuery()]);
  });
});

describe('systemPrefersDark', () => {
  test('matchMedia 缺失 → false（按浅色处理）', () => {
    installMatchMedia(undefined);
    assert.equal(systemPrefersDark(), false);
  });

  test('matchMedia 不是函数 → false', () => {
    installMatchMedia('nope');
    assert.equal(systemPrefersDark(), false);
  });

  test('matches=true → true；matches=false → false', () => {
    installMatchMedia(() => ({ matches: true }));
    assert.equal(systemPrefersDark(), true);
    installMatchMedia(() => ({ matches: false }));
    assert.equal(systemPrefersDark(), false);
  });

  test('matches 为 truthy 非布尔不误判为深色', () => {
    installMatchMedia(() => ({ matches: 'yes' }));
    assert.equal(systemPrefersDark(), false);
  });

  test('matchMedia 抛错 → false，不向外抛', () => {
    installMatchMedia(() => {
      throw new Error('matchMedia failed');
    });
    assert.equal(systemPrefersDark(), false);
  });

  test('返回 undefined / null 的异常实现不触发 TypeError', () => {
    installMatchMedia(() => undefined);
    assert.equal(systemPrefersDark(), false);
    installMatchMedia(() => null);
    assert.equal(systemPrefersDark(), false);
  });
});

type Listener = (event: { matches: boolean }) => void;

interface MediaMock extends MediaQueryListLike {
  readonly listeners: Set<Listener>;
  readonly legacyListeners: Set<Listener>;
  readonly log: string[];
  emit(matches: boolean): void;
  emitLegacy(matches: boolean): void;
}

function makeMedia(matches: boolean, opts: { legacy?: boolean } = {}): MediaMock {
  const listeners = new Set<Listener>();
  const legacyListeners = new Set<Listener>();
  const log: string[] = [];
  const media: MediaMock = {
    matches,
    listeners,
    legacyListeners,
    log,
    emit(m) {
      media.matches = m;
      for (const l of [...listeners]) l({ matches: m });
    },
    emitLegacy(m) {
      media.matches = m;
      for (const l of [...legacyListeners]) l({ matches: m });
    },
  };
  if (opts.legacy === true) {
    media.addListener = (l) => {
      log.push('addListener');
      legacyListeners.add(l);
    };
    media.removeListener = (l) => {
      log.push('removeListener');
      legacyListeners.delete(l);
    };
  } else {
    media.addEventListener = (type, l) => {
      log.push(`addEventListener:${type}`);
      listeners.add(l);
    };
    media.removeEventListener = (type, l) => {
      log.push(`removeEventListener:${type}`);
      listeners.delete(l);
    };
  }
  return media;
}

describe('subscribeSystemTheme', () => {
  test('addEventListener 分支：订阅 change，事件 matches → listener(prefersDark)', () => {
    const media = makeMedia(false);
    let asked: string | null = null;
    installMatchMedia((q: string) => {
      asked = q;
      return media;
    });
    const got: boolean[] = [];
    const unsubscribe = subscribeSystemTheme((dark) => got.push(dark));
    assert.equal(asked, '(prefers-color-scheme: dark)');
    assert.deepEqual(media.log, ['addEventListener:change']);
    assert.equal(media.listeners.size, 1);

    media.emit(true);
    media.emit(false);
    media.emit(true);
    assert.deepEqual(got, [true, false, true]);

    unsubscribe();
    assert.deepEqual(media.log, ['addEventListener:change', 'removeEventListener:change']);
    assert.equal(media.listeners.size, 0);
    media.emit(false);
    assert.deepEqual(got, [true, false, true], '取消订阅后不再收到通知');
  });

  test('事件 matches 非布尔 true 不误报深色；仅 matches === true 才传 true', () => {
    const media = makeMedia(false);
    media.emit = (m: unknown) => {
      for (const l of [...media.listeners]) (l as (e: { matches: unknown }) => void)({ matches: m });
    };
    installMatchMedia(() => media);
    const got: boolean[] = [];
    const unsubscribe = subscribeSystemTheme((dark) => got.push(dark));
    media.emit(1);
    media.emit('true');
    media.emit(undefined);
    media.emit(true);
    assert.deepEqual(got, [false, false, false, true]);
    unsubscribe();
  });

  test('旧 addListener / removeListener 分支：仅有旧接口时可用且能释放', () => {
    const media = makeMedia(true, { legacy: true });
    installMatchMedia(() => media);
    const got: boolean[] = [];
    const unsubscribe = subscribeSystemTheme((dark) => got.push(dark));
    assert.deepEqual(media.log, ['addListener']);
    assert.equal(media.legacyListeners.size, 1);
    assert.equal(media.listeners.size, 0);

    media.emitLegacy(false);
    media.emitLegacy(true);
    assert.deepEqual(got, [false, true]);

    unsubscribe();
    assert.deepEqual(media.log, ['addListener', 'removeListener']);
    assert.equal(media.legacyListeners.size, 0);
    media.emitLegacy(false);
    assert.deepEqual(got, [false, true]);
  });

  test('两种接口都存在时优先 addEventListener，不重复注册旧接口', () => {
    const media = makeMedia(false);
    media.addListener = (l) => media.legacyListeners.add(l);
    media.removeListener = (l) => media.legacyListeners.delete(l);
    installMatchMedia(() => media);
    const unsubscribe = subscribeSystemTheme(() => undefined);
    assert.equal(media.listeners.size, 1);
    assert.equal(media.legacyListeners.size, 0);
    unsubscribe();
    assert.equal(media.listeners.size, 0);
  });

  test('重复调用取消订阅后不再持有监听（幂等，即使底层 remove 被多次调用也安全）', () => {
    const media = makeMedia(false);
    installMatchMedia(() => media);
    const unsubscribe = subscribeSystemTheme(() => undefined);
    assert.equal(media.listeners.size, 1);
    unsubscribe();
    assert.equal(media.listeners.size, 0);
    // 底层 Set.delete 对不存在的元素是安全的，再次调用不应抛错或复活监听
    assert.doesNotThrow(() => unsubscribe());
    assert.doesNotThrow(() => unsubscribe());
    assert.equal(media.listeners.size, 0);
    media.emit(true);
    assert.equal(media.listeners.size, 0, '取消订阅后不会重新挂上监听');
  });

  test('多 listener 各自独立订阅与释放', () => {
    const media = makeMedia(false);
    installMatchMedia(() => media);
    const a: boolean[] = [];
    const b: boolean[] = [];
    const ua = subscribeSystemTheme((dark) => a.push(dark));
    const ub = subscribeSystemTheme((dark) => b.push(dark));
    assert.equal(media.listeners.size, 2);
    media.emit(true);
    assert.deepEqual([a, b], [[true], [true]]);
    ua();
    media.emit(false);
    assert.deepEqual([a, b], [[true], [true, false]]);
    ub();
    assert.equal(media.listeners.size, 0);
  });

  test('无 matchMedia → 返回可调用的空操作，不抛错', () => {
    installMatchMedia(undefined);
    let unsubscribe: (() => void) | undefined;
    assert.doesNotThrow(() => {
      unsubscribe = subscribeSystemTheme(() => {
        throw new Error('不应被调用');
      });
    });
    assert.equal(typeof unsubscribe, 'function');
    assert.doesNotThrow(() => unsubscribe?.());
  });

  test('matchMedia 抛错 → 空操作，不抛错', () => {
    installMatchMedia(() => {
      throw new Error('blocked');
    });
    let unsubscribe: (() => void) | undefined;
    assert.doesNotThrow(() => {
      unsubscribe = subscribeSystemTheme(() => undefined);
    });
    assert.doesNotThrow(() => unsubscribe?.());
  });

  test('matchMedia 返回 null → 空操作', () => {
    installMatchMedia(() => null);
    const unsubscribe = subscribeSystemTheme(() => undefined);
    assert.equal(typeof unsubscribe, 'function');
    unsubscribe();
  });

  test('媒体对象没有任何监听接口 → 空操作，不抛错', () => {
    installMatchMedia(() => ({ matches: true }));
    const unsubscribe = subscribeSystemTheme(() => undefined);
    assert.equal(typeof unsubscribe, 'function');
    unsubscribe();
  });

  test('addEventListener 抛错 → 降级为空操作，不向外抛', () => {
    const media: MediaQueryListLike = {
      matches: false,
      addEventListener() {
        throw new Error('NotSupported');
      },
    };
    installMatchMedia(() => media);
    let unsubscribe: (() => void) | undefined;
    assert.doesNotThrow(() => {
      unsubscribe = subscribeSystemTheme(() => undefined);
    });
    assert.doesNotThrow(() => unsubscribe?.());
  });

  test('addListener 存在但 removeListener 缺失时取消订阅不向外抛', () => {
    installMatchMedia(() => ({ matches: false, addListener() {} }));
    const u2 = subscribeSystemTheme(() => undefined);
    assert.equal(typeof u2, 'function');
    assert.doesNotThrow(() => u2());
  });

  test('[已知边界，非阻断] 底层 removeEventListener 本身抛错时，取消订阅会把异常透传给调用方', () => {
    // 契约只承诺「不支持监听接口时为空操作」；浏览器原生 removeEventListener / removeListener 不会抛错，
    // 因此该边界不影响正常使用。记录现状：取消订阅函数没有对移除调用做 try/catch。
    installMatchMedia(() => ({
      matches: false,
      addEventListener() {},
      removeEventListener() {
        throw new Error('remove failed');
      },
    }));
    const u1 = subscribeSystemTheme(() => undefined);
    assert.throws(() => u1(), /remove failed/);

    installMatchMedia(() => ({
      matches: false,
      addListener() {},
      removeListener() {
        throw new Error('legacy remove failed');
      },
    }));
    const u2 = subscribeSystemTheme(() => undefined);
    assert.throws(() => u2(), /legacy remove failed/);
  });

  test('用例结束后 globalThis.matchMedia 已恢复，不污染后续用例', () => {
    assert.equal(Object.getOwnPropertyDescriptor(globalThis, 'matchMedia'), originalMatchMedia);
  });
});
