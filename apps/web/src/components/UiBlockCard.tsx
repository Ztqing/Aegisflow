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
} from 'recharts';
import type {
  JsonObject,
  MetricChartThreshold,
  MetricSample,
  UiBlockRecord,
} from '@aegisflow/agent-sdk';
import { StatusBadge } from './StatusBadge';
import { formatAxisTime, formatTime, prettyJson } from '../lib/format';
import type { Tone } from '../lib/labels';
import { readThemeColor, useThemeRevision } from '../lib/useTheme';

export interface UiBlockCardProps {
  block: UiBlockRecord;
}

/**
 * 图表系列色板：全部来自 index.css 的 --chart-series-{1..6}（Light / Dark 各自取过 AA 的明暗变体）。
 * Recharts 的 stroke / fill 是 SVG 表现属性，不能直接写 var(...)，由 readThemeColor() 在渲染时
 * 读取当前主题下 CSS 变量的计算值；主题版本变化会触发重渲染从而重新取色。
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

/** 当前主题下的图表配色（随明暗模式返回不同具体色值）。 */
interface ChartPalette {
  colors: string[];
  warning: string;
  danger: string;
  grid: string;
  axis: string;
  axisText: string;
  cursor: string;
}

/**
 * 读取当前主题的图表色板：CSS 变量 → 计算后的具体颜色字符串。
 * 背景是 Recharts 的 SVG 表现属性（stroke / fill / tick.fill），直接写 var(...) 兼容性不稳，
 * 统一在渲染时读取 getComputedStyle 的计算值，并在主题（模式 / accent）变化时重渲染刷新。
 */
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

interface ParsedChart {
  xKey: string;
  series: MetricSample[];
  yKeys: string[];
  units: Record<string, string>;
  highlight: Record<string, number>;
  thresholds: Record<string, MetricChartThreshold[]>;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseChartPayload(payload: JsonObject): ParsedChart {
  const xKey = typeof payload.x_key === 'string' && payload.x_key !== '' ? payload.x_key : 'ts';

  const series: MetricSample[] = [];
  if (Array.isArray(payload.series)) {
    for (const item of payload.series) {
      if (!isPlainRecord(item)) continue;
      const sample: MetricSample = {};
      for (const [k, v] of Object.entries(item)) {
        if (typeof v === 'string' || typeof v === 'number' || v === null) sample[k] = v;
      }
      series.push(sample);
    }
  }

  const yKeys: string[] = [];
  if (Array.isArray(payload.y_keys)) {
    for (const key of payload.y_keys) {
      if (typeof key === 'string') yKeys.push(key);
    }
  }

  const units: Record<string, string> = {};
  if (isPlainRecord(payload.units)) {
    for (const [k, v] of Object.entries(payload.units)) {
      if (typeof v === 'string') units[k] = v;
    }
  }

  const highlight: Record<string, number> = {};
  if (isPlainRecord(payload.highlight)) {
    for (const [k, v] of Object.entries(payload.highlight)) {
      if (typeof v === 'number') highlight[k] = v;
    }
  }

  const thresholds: Record<string, MetricChartThreshold[]> = {};
  if (isPlainRecord(payload.thresholds)) {
    for (const [k, v] of Object.entries(payload.thresholds)) {
      if (!Array.isArray(v)) continue;
      const list: MetricChartThreshold[] = [];
      for (const item of v) {
        if (
          isPlainRecord(item) &&
          typeof item.value === 'number' &&
          typeof item.label === 'string' &&
          typeof item.color === 'string'
        ) {
          list.push({ value: item.value, label: item.label, color: item.color });
        }
      }
      thresholds[k] = list;
    }
  }

  return { xKey, series, yKeys, units, highlight, thresholds };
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
function MetricChart({ chart }: { chart: ParsedChart }) {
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

function firstString(payload: JsonObject, keys: readonly string[]): string | null {
  for (const key of keys) {
    const v = payload[key];
    if (typeof v === 'string' && v !== '') return v;
  }
  return null;
}

function AlertCardBody({ payload }: { payload: JsonObject }) {
  const severity = firstString(payload, ['severity', 'level']);
  const message = firstString(payload, ['message', 'summary', 'description']);
  if (message === null) {
    return (
      <pre className="scrollbar-thin max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-inset p-2 font-mono text-[11px] text-primary">
        {prettyJson(payload)}
      </pre>
    );
  }
  let tone: Tone = 'sky';
  let border = 'border-tone-info-border/70 bg-tone-info-bg text-tone-info-text';
  if (severity !== null && /critical|high|major|fatal|danger/i.test(severity)) {
    tone = 'rose';
    border = 'border-tone-danger-border/70 bg-tone-danger-bg text-tone-danger-text';
  } else if (severity !== null && /warn|medium/i.test(severity)) {
    tone = 'amber';
    border = 'border-tone-warning-border/70 bg-tone-warning-bg text-tone-warning-text';
  }
  return (
    <div className={`rounded-lg border px-3 py-2 text-sm ${border}`}>
      <div className="flex flex-wrap items-center gap-2">
        {severity !== null && <StatusBadge tone={tone}>{severity}</StatusBadge>}
        <span className="whitespace-pre-wrap break-words">{message}</span>
      </div>
    </div>
  );
}

/** 动态 UI 卡片：metric_chart 用 Recharts 折线图；alert_card / 未知类型结构化降级。 */
export function UiBlockCard({ block }: UiBlockCardProps) {
  const chart =
    block.blockType === 'metric_chart' ? parseChartPayload(block.payload) : null;
  return (
    <div
      data-testid="ui-block-card"
      data-block-type={block.blockType}
      className="rounded-xl border border-subtle bg-surface p-3 text-sm"
    >
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="font-medium text-primary">{block.title}</span>
        <StatusBadge tone="slate">{block.blockType}</StatusBadge>
        <span className="ml-auto text-[11px] tabular-nums text-muted" title={block.receivedAt}>
          {formatTime(block.receivedAt)}
        </span>
      </div>
      {chart !== null && <MetricChart chart={chart} />}
      {block.blockType === 'alert_card' && <AlertCardBody payload={block.payload} />}
      {block.blockType !== 'metric_chart' && block.blockType !== 'alert_card' && (
        <pre className="scrollbar-thin max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-inset p-2 font-mono text-[11px] text-primary">
          {prettyJson(block.payload)}
        </pre>
      )}
    </div>
  );
}
