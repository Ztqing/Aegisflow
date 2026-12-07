import type { JsonObject, MetricChartThreshold, MetricSample } from '@aegisflow/agent-sdk';

/**
 * metric_chart 载荷的纯解析层（零 React / Recharts 依赖）：
 * 把后端 ui_block.payload 规整为图表组件消费的确定结构；非图表分支不必加载它。
 */
export interface ParsedChart {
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

export function parseChartPayload(payload: JsonObject): ParsedChart {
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
