import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from '../lib/recharts';
import type { ParsedChart } from '../lib/metricChart';
import { StatusBadge } from './StatusBadge';
import { formatAxisTime } from '../lib/format';
import { readThemeColor, useThemeRevision } from '../lib/useTheme';

/**
 * Recharts 折线图（第二阶段拆出的独立异步模块：只有 UiBlockCard 真正渲染 metric_chart
 * 或评测面板被选中时才按需加载；入口 / 非图表卡片不包含 Recharts 代码）。
 *
 * 主题行为与阶段一一致：
 * - 系列色 / 网格 / 轴 / 阈值色全部读取 index.css 的 CSS 变量计算值（readThemeColor）；
 * - useThemeRevision 订阅模式与 Accent 变化并重渲染重新取色；
 * - 自定义 Tooltip 走语义令牌，坐标轴文字与数值 tabular-nums。
 */

const PALETTE_VARS: readonly string[] = [
  '--chart-series-1',
  '--chart-series-2',
  '--chart-series-3',
  '--chart-series-4',
  '--chart-series-5',
  '--chart-series-6',
];

// 读取失败或 SSR 时的兜底：Light 系列色可读，Dark 由 CSS 变量优先
const FALLBACK_COLORS: readonly string[] = [
  '#2563eb',
  '#b45309',
  '#047857',
  '#7c3aed',
  '#be123c',
  '#0e7490',
];

/**
 * 把后端阈值语义色名（amber / red / orange / …）映射到主题变量，保证浅色下也足够深。
 * 不认识的色名原样返回（由后端数据方负责其取值）。
 */
const THRESHOLD_COLOR_VARS: Record<string, string> = {
  amber: '--chart-threshold-warning',
  orange: '--chart-threshold-warning',
  yellow: '--chart-threshold-warning',
  gold: '--chart-threshold-warning',
  warning: '--chart-threshold-warning',
  red: '--chart-threshold-danger',
  rose: '--chart-threshold-danger',
  crimson: '--chart-threshold-danger',
  danger: '--chart-threshold-danger',
  critical: '--chart-threshold-danger',
};

interface ChartPalette {
  colors: string[];
  warning: string;
  danger: string;
  grid: string;
  axis: string;
  axisText: string;
  cursor: string;
}

function readChartPalette(): ChartPalette {
  const colors = PALETTE_VARS.map((name, i) => readThemeColor(name, FALLBACK_COLORS[i] ?? '#2563eb'));
  return {
    colors,
    warning: readThemeColor('--chart-threshold-warning', '#b45309'),
    danger: readThemeColor('--chart-threshold-danger', '#be123c'),
    grid: readThemeColor('--chart-grid', '#e2e8f0'),
    axis: readThemeColor('--chart-axis', '#94a3b8'),
    axisText: readThemeColor('--chart-axis-text', '#475569'),
    cursor: readThemeColor('--chart-cursor', 'rgba(15, 23, 42, 0.06)'),
  };
}

interface TooltipEntry {
  dataKey?: string | number;
  name?: string | number;
  value?: unknown;
  color?: string;
}

interface ChartTooltipProps {
  active?: boolean;
  payload?: ReadonlyArray<TooltipEntry>;
  label?: string | number;
  units: Record<string, string>;
}

function formatTooltipValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'number' || typeof value === 'string') return String(value);
  return JSON.stringify(value) ?? String(value);
}

/** 图表 Tooltip：背景 / 边框 / 文字全部走语义令牌，明暗模式下都可读。 */
function ChartTooltip({ active, payload, label, units }: ChartTooltipProps) {
  if (active !== true || payload === undefined || payload.length === 0) return null;
  return (
    <div className="rounded-lg border border-strong/60 bg-surface px-3 py-2 text-xs text-primary shadow-xl">
      <div className="mb-1 tabular-nums text-muted">{formatAxisTime(label)}</div>
      {payload.map((entry, i) => {
        const key = String(entry.dataKey ?? entry.name ?? i);
        const unit = units[key];
        const color = entry.color ?? FALLBACK_COLORS[i % FALLBACK_COLORS.length] ?? '#2563eb';
        return (
          <div key={key} className="flex items-center gap-2">
            <span
              className="inline-block h-2 w-2 rounded-full"
              style={{ backgroundColor: color }}
            />
            <span className="text-secondary">{key}</span>
            <span className="ml-auto pl-3 font-mono tabular-nums text-primary">
              {formatTooltipValue(entry.value)}
              {unit !== undefined ? ` ${unit}` : ''}
            </span>
          </div>
        );
      })}
    </div>
  );
}

/**
 * 主题化的坐标轴 / 网格公共属性。
 * 通过 CSS 变量字符串 + Recharts 的 SVG 属性传递，模式切换时由浏览器即时重算颜色；
 * 同时订阅 useThemeRevision 触发重渲染，确保图例 / Tooltip 等 JS 侧取色也刷新。
 */
export function MetricChart({ chart }: { chart: ParsedChart }) {
  // 订阅主题版本：切换 Light/Dark 或 Accent 时重渲染，重新读取当前 CSS 变量计算值
  useThemeRevision();
  if (chart.series.length === 0 || chart.yKeys.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-subtle px-3 py-6 text-center text-xs text-muted">
        暂无可视化数据（series 为空）
      </div>
    );
  }
  const palette = readChartPalette();
  const highlightEntries = Object.entries(chart.highlight);
  return (
    <div className="space-y-2">
      <div className="w-full" style={{ height: 220 }}>
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={chart.series} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke={palette.grid} />
            <XAxis
              dataKey={chart.xKey}
              tickFormatter={formatAxisTime}
              tick={{ fill: palette.axisText, fontSize: 11 }}
              stroke={palette.axis}
              minTickGap={24}
            />
            <YAxis
              tick={{ fill: palette.axisText, fontSize: 11 }}
              stroke={palette.axis}
              width={48}
            />
            <Tooltip
              content={<ChartTooltip units={chart.units} />}
              cursor={{ fill: palette.cursor }}
            />
            <Legend wrapperStyle={{ fontSize: 12, color: palette.axisText }} />
            {chart.yKeys.map((key, i) => (
              <Line
                key={key}
                type="monotone"
                dataKey={key}
                name={key}
                dot={false}
                isAnimationActive={false}
                connectNulls={false}
                stroke={palette.colors[i % palette.colors.length] ?? '#2563eb'}
                strokeWidth={2}
              />
            ))}
            {chart.yKeys.flatMap((key) =>
              (chart.thresholds[key] ?? []).map((t, j) => {
                const mappedVar = THRESHOLD_COLOR_VARS[t.color.trim().toLowerCase()];
                const color =
                  mappedVar === '--chart-threshold-danger'
                    ? palette.danger
                    : mappedVar === '--chart-threshold-warning'
                      ? palette.warning
                      : t.color !== ''
                        ? t.color
                        : palette.warning;
                return (
                  <ReferenceLine
                    key={`${key}-threshold-${j}`}
                    y={t.value}
                    stroke={color}
                    strokeDasharray="4 4"
                    ifOverflow="extendDomain"
                    label={{
                      value: t.label,
                      fill: color,
                      fontSize: 10,
                      position: 'insideTopRight',
                    }}
                  />
                );
              }),
            )}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {highlightEntries.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
          <span>最大值：</span>
          {highlightEntries.map(([key, value]) => {
            const unit = chart.units[key];
            return (
              <StatusBadge key={key} tone="slate">
                {key} = {String(value)}
                {unit !== undefined ? ` ${unit}` : ''}
              </StatusBadge>
            );
          })}
        </div>
      )}
    </div>
  );
}
