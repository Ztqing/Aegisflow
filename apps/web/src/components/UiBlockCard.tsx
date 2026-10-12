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

export interface UiBlockCardProps {
  block: UiBlockRecord;
}

const PALETTE: readonly string[] = [
  '#38bdf8',
  '#f59e0b',
  '#34d399',
  '#a78bfa',
  '#fb7185',
  '#22d3ee',
];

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

function ChartTooltip({ active, payload, label, units }: ChartTooltipProps) {
  if (active !== true || payload === undefined || payload.length === 0) return null;
  return (
    <div className="rounded-lg border border-slate-700 bg-slate-900/95 px-3 py-2 text-xs shadow-xl">
      <div className="mb-1 text-slate-400">{formatAxisTime(label)}</div>
      {payload.map((entry, i) => {
        const key = String(entry.dataKey ?? entry.name ?? i);
        const unit = units[key];
        const color = entry.color ?? PALETTE[i % PALETTE.length] ?? '#38bdf8';
        return (
          <div key={key} className="flex items-center gap-2">
            <span
              className="inline-block h-2 w-2 rounded-full"
              style={{ backgroundColor: color }}
            />
            <span className="text-slate-300">{key}</span>
            <span className="ml-auto pl-3 font-mono text-slate-100">
              {formatTooltipValue(entry.value)}
              {unit !== undefined ? ` ${unit}` : ''}
            </span>
          </div>
        );
      })}
    </div>
  );
}

function MetricChart({ chart }: { chart: ParsedChart }) {
  if (chart.series.length === 0 || chart.yKeys.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-slate-800 px-3 py-6 text-center text-xs text-slate-500">
        暂无可视化数据（series 为空）
      </div>
    );
  }
  const highlightEntries = Object.entries(chart.highlight);
  return (
    <div className="space-y-2">
      <div className="w-full" style={{ height: 220 }}>
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={chart.series} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
            <XAxis
              dataKey={chart.xKey}
              tickFormatter={formatAxisTime}
              tick={{ fill: '#94a3b8', fontSize: 11 }}
              stroke="#334155"
              minTickGap={24}
            />
            <YAxis tick={{ fill: '#94a3b8', fontSize: 11 }} stroke="#334155" width={48} />
            <Tooltip content={<ChartTooltip units={chart.units} />} />
            <Legend wrapperStyle={{ fontSize: 12, color: '#cbd5e1' }} />
            {chart.yKeys.map((key, i) => (
              <Line
                key={key}
                type="monotone"
                dataKey={key}
                name={key}
                dot={false}
                isAnimationActive={false}
                connectNulls={false}
                stroke={PALETTE[i % PALETTE.length] ?? '#38bdf8'}
                strokeWidth={2}
              />
            ))}
            {chart.yKeys.flatMap((key) =>
              (chart.thresholds[key] ?? []).map((t, j) => (
                <ReferenceLine
                  key={`${key}-threshold-${j}`}
                  y={t.value}
                  stroke={t.color !== '' ? t.color : '#f59e0b'}
                  strokeDasharray="4 4"
                  ifOverflow="extendDomain"
                  label={{
                    value: t.label,
                    fill: t.color !== '' ? t.color : '#f59e0b',
                    fontSize: 10,
                    position: 'insideTopRight',
                  }}
                />
              )),
            )}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {highlightEntries.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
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
      <pre className="scrollbar-thin max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-slate-950/70 p-2 font-mono text-[11px] text-slate-200">
        {prettyJson(payload)}
      </pre>
    );
  }
  let tone: Tone = 'sky';
  let border = 'border-sky-500/40 bg-sky-950/30 text-sky-100';
  if (severity !== null && /critical|high|major|fatal|danger/i.test(severity)) {
    tone = 'rose';
    border = 'border-rose-500/50 bg-rose-950/40 text-rose-100';
  } else if (severity !== null && /warn|medium/i.test(severity)) {
    tone = 'amber';
    border = 'border-amber-500/50 bg-amber-950/30 text-amber-100';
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
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-sm"
    >
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="font-medium text-slate-100">{block.title}</span>
        <StatusBadge tone="slate">{block.blockType}</StatusBadge>
        <span className="ml-auto text-[11px] text-slate-500" title={block.receivedAt}>
          {formatTime(block.receivedAt)}
        </span>
      </div>
      {chart !== null && <MetricChart chart={chart} />}
      {block.blockType === 'alert_card' && <AlertCardBody payload={block.payload} />}
      {block.blockType !== 'metric_chart' && block.blockType !== 'alert_card' && (
        <pre className="scrollbar-thin max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-slate-950/70 p-2 font-mono text-[11px] text-slate-200">
          {prettyJson(block.payload)}
        </pre>
      )}
    </div>
  );
}
