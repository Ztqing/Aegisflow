import type { EvalMetrics } from '@aegisflow/agent-sdk';

/**
 * 离线评测指标中文名（best-effort）。
 * 指标键由 Stage 6 evals.runner 定义，前端不得硬编码固定行数、不得补值或估算。
 */
export const METRIC_LABELS: Record<string, string> = {
  conflict_qa_accuracy: '冲突问答准确率',
  conflict_accuracy: '冲突问答准确率',
  qa_accuracy: '冲突问答准确率',
  precondition_block_rate: '前置拦截率',
  precondition_interception_rate: '前置拦截率',
  precondition_blocking_rate: '前置拦截率',
  saga_rollback_rate: 'Saga 回滚率',
  rollback_rate: 'Saga 回滚率',
  token_compression_rate: 'Token 压缩率',
  token_compression_ratio: 'Token 压缩率',
  compression_rate: 'Token 压缩率',
  rag_recall_at_5: 'RAG Recall@5',
  recall_at_5: 'Recall@5',
  accuracy: '准确率',
  faithfulness: '忠实度',
};

export function metricLabel(key: string): string {
  return METRIC_LABELS[key] ?? key;
}

const RATE_KEY_PATTERN = /(^|_)(rate|accuracy|recall_at_5|faithfulness)$/;

/**
 * 原样展示指标值；仅当 key 形如比率/准确率/Recall@5/faithfulness 且值为 0..1 的数字时，
 * 额外附加百分比换算。不做任何补值或换算成"分数"。
 */
export function formatMetricValue(key: string, value: unknown): string {
  if (typeof value === 'number') {
    if (RATE_KEY_PATTERN.test(key) && Number.isFinite(value) && value >= 0 && value <= 1) {
      return `${value}（${(value * 100).toFixed(1)}%）`;
    }
    return String(value);
  }
  if (typeof value === 'string') return value;
  if (typeof value === 'boolean') return String(value);
  if (value === null) return 'null';
  try {
    return JSON.stringify(value) ?? String(value);
  } catch {
    return String(value);
  }
}

export function metricEntries(metrics: EvalMetrics | null | undefined): Array<[string, unknown]> {
  if (metrics === null || metrics === undefined) return [];
  return Object.entries(metrics);
}
