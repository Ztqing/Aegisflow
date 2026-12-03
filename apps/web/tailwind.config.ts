import type { Config } from 'tailwindcss';

/**
 * 把 index.css 中的 CSS 变量映射为 Tailwind 颜色，同时保留透明度修饰符能力。
 *
 * index.css 的语义令牌是完整色值（如 #f8fafc / rgba(255,255,255,0.08)），不是 RGB 通道三元组，
 * 因此不能写 rgb(var(--x) / <alpha-value>)。这里用 Tailwind 支持的「函数色」写法：
 * - 不带透明度：bg-surface      → var(--bg-surface)
 * - 带透明度：  bg-surface/70   → color-mix(in srgb, var(--bg-surface) calc(0.7 * 100%), transparent)
 * 两种令牌形态（十六进制 / rgba）都成立，切主题时随 CSS 变量即时生效。
 */
// Tailwind 运行时支持函数色（({ opacityValue }) => string），但 Config 类型只声明了 string 与嵌套对象；
// 这里在类型层面按 string 暴露（运行时仍是函数），避免整份配置失去类型检查。
type TokenColorFn = (opts: { opacityValue?: string }) => string;

const token = (name: string): string =>
  (({ opacityValue }: { opacityValue?: string }): string =>
    opacityValue === undefined
      ? `var(${name})`
      : `color-mix(in srgb, var(${name}) calc(${opacityValue} * 100%), transparent)`) as unknown as string &
    TokenColorFn;

const config: Config = {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  // 由 <html class="dark"> + data-mode 同源驱动（内联脚本在首帧前设置，theme store 运行时同步）
  darkMode: 'class',
  // 三级风险语义色始终随产物生成（供运行期动态选择风险等级时使用），不依赖内容扫描是否命中
  safelist: [
    'text-risk-read',
    'text-risk-write',
    'text-risk-irreversible',
    'bg-risk-read-soft',
    'bg-risk-write-soft',
    'bg-risk-irreversible-soft',
    'border-risk-read/50',
    'border-risk-write/50',
    'border-risk-irreversible/50',
  ],
  theme: {
    extend: {
      colors: {
        // ---- 表面 ----
        canvas: token('--bg-canvas'),
        surface: token('--bg-surface'),
        elevated: token('--bg-elevated'),
        inset: token('--bg-inset'), // 卡片内更弱的底色（代码块、说明块、只读摘要）
        overlay: 'var(--bg-overlay)',
        // ---- 边框 ----
        subtle: token('--border-subtle'),
        strong: token('--border-strong'),
        // ---- 文字 ----
        primary: token('--text-primary'),
        secondary: token('--text-secondary'),
        muted: token('--text-muted'),
        // ---- 主题强调色（随 data-accent / data-mode 变化）----
        accent: {
          DEFAULT: token('--accent'),
          strong: token('--accent-strong'),
          soft: token('--accent-soft'),
          fg: token('--accent-fg'),
          text: token('--accent-text'),
        },
        // ---- 语义状态色：tone-{info,success,warning,danger,violet} ----
        tone: {
          info: {
            DEFAULT: token('--info-text'),
            text: token('--info-text'),
            bg: token('--info-bg'),
            border: token('--info-border'),
            soft: 'var(--info-border-soft)',
            solid: token('--info-solid'),
            'solid-hover': token('--info-solid-hover'),
            'on-solid': token('--info-on-solid'),
          },
          success: {
            DEFAULT: token('--success-text'),
            text: token('--success-text'),
            bg: token('--success-bg'),
            border: token('--success-border'),
            soft: 'var(--success-border-soft)',
            solid: token('--success-solid'),
            'solid-hover': token('--success-solid-hover'),
            'on-solid': token('--success-on-solid'),
          },
          warning: {
            DEFAULT: token('--warning-text'),
            text: token('--warning-text'),
            bg: token('--warning-bg'),
            border: token('--warning-border'),
            soft: 'var(--warning-border-soft)',
            solid: token('--warning-solid'),
            'solid-hover': token('--warning-solid-hover'),
            'on-solid': token('--warning-on-solid'),
          },
          danger: {
            DEFAULT: token('--danger-text'),
            text: token('--danger-text'),
            bg: token('--danger-bg'),
            border: token('--danger-border'),
            soft: 'var(--danger-border-soft)',
            solid: token('--danger-solid'),
            'solid-hover': token('--danger-solid-hover'),
            'on-solid': token('--danger-on-solid'),
          },
          violet: {
            DEFAULT: token('--violet-text'),
            text: token('--violet-text'),
            bg: token('--violet-bg'),
            border: token('--violet-border'),
            soft: 'var(--violet-border-soft)',
            solid: token('--violet-solid'),
            'solid-hover': token('--violet-solid-hover'),
            'on-solid': token('--violet-on-solid'),
          },
        },
        // ---- 三级风险语义色（只读 / 可逆写 / 不可逆高危），键名保持原契约 ----
        risk: {
          read: token('--risk-read'),
          write: token('--risk-write'),
          irreversible: token('--risk-irreversible'),
          'read-soft': token('--risk-read-soft'),
          'write-soft': token('--risk-write-soft'),
          'irreversible-soft': token('--risk-irreversible-soft'),
        },
        // ---- 强调色色点预览（仅用于顶栏主题控件的小圆点）----
        swatch: {
          ocean: token('--swatch-ocean'),
          emerald: token('--swatch-emerald'),
          amber: token('--swatch-amber'),
        },
        // ---- 图表系列色（Recharts 的 SVG 属性不继承 CSS 变量，需在运行时读取计算值）----
        chart: {
          1: token('--chart-series-1'),
          2: token('--chart-series-2'),
          3: token('--chart-series-3'),
          4: token('--chart-series-4'),
          5: token('--chart-series-5'),
          6: token('--chart-series-6'),
          grid: 'var(--chart-grid)',
          axis: 'var(--chart-axis)',
          'axis-text': 'var(--chart-axis-text)',
          'threshold-warning': 'var(--chart-threshold-warning)',
          'threshold-danger': 'var(--chart-threshold-danger)',
        },
      },
      fontFamily: {
        mono: [
          'ui-monospace',
          'SFMono-Regular',
          'Menlo',
          'Monaco',
          'Consolas',
          '"Liberation Mono"',
          '"Courier New"',
          'monospace',
        ],
      },
    },
  },
  plugins: [],
};

export default config;
