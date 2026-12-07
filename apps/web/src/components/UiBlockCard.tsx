import { Suspense, lazy } from 'react';
import type { JsonObject, UiBlockRecord } from '@aegisflow/agent-sdk';
import { StatusBadge } from './StatusBadge';
import { formatTime, prettyJson } from '../lib/format';
import type { Tone } from '../lib/labels';
import { parseChartPayload } from '../lib/metricChart';

export interface UiBlockCardProps {
  block: UiBlockRecord;
}

/**
 * 真正依赖 Recharts 的折线图被拆到独立异步模块：UiBlockCard 本身不再静态 import Recharts，
 * 只有渲染 metric_chart 时才会加载图表 chunk；alert_card / 未知类型 / 纯 JSON 降级完全不加载 Recharts。
 */
const MetricChart = lazy(() =>
  import('./MetricChart').then((m) => ({ default: m.MetricChart })),
);

/** 图表 chunk 加载期间的轻量占位：保留 220px 高度避免布局跳动；新 id 不冒充 ui-block-card。 */
function ChartLoading() {
  return (
    <div
      role="status"
      aria-busy="true"
      data-testid="chart-loading"
      className="w-full animate-pulse rounded-lg bg-elevated motion-reduce:animate-none"
      style={{ height: 220 }}
    >
      <span className="sr-only">图表加载中…</span>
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

/** 动态 UI 卡片：metric_chart 按需懒加载 Recharts 折线图；alert_card / 未知类型结构化降级无需图表代码。 */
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
      {chart !== null && (
        <Suspense fallback={<ChartLoading />}>
          <MetricChart chart={chart} />
        </Suspense>
      )}
      {block.blockType === 'alert_card' && <AlertCardBody payload={block.payload} />}
      {block.blockType !== 'metric_chart' && block.blockType !== 'alert_card' && (
        <pre className="scrollbar-thin max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-inset p-2 font-mono text-[11px] text-primary">
          {prettyJson(block.payload)}
        </pre>
      )}
    </div>
  );
}
