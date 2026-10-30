/**
 * Fork 父子轨迹对比的纯函数（展示层）：把父线程快照与当前子线程状态归一成
 * 可并排展示的轨迹步骤/工具调用，并计算同源前缀与分叉后差异。
 * 不依赖 React / DOM，也不改动后端 API/SSE 字段语义。
 */
import type {
  RunStatus,
  SagaStep,
  SagaTransaction,
  TokenStats,
  ToolCallRecord,
  TraceNode,
  TraceRecord,
} from '@aegisflow/agent-sdk';

/** 构造一侧轨迹所需的原始状态切片（父快照或当前子线程均可满足）。 */
export interface TrajectoryInput {
  traceNodes: readonly TraceNode[];
  traceRecords: readonly TraceRecord[];
  toolCalls: readonly ToolCallRecord[];
  runStatus: RunStatus;
  tokenStats: TokenStats;
  sagaTx: SagaTransaction | null;
  sagaSteps: readonly SagaStep[];
}

/** 归一后的一个轨迹节点步骤（1-based 序号按时间顺序）。 */
export interface TrajectoryStep {
  index: number;
  node: string;
  status: 'running' | 'done';
  latencyMs: number;
  checkpointId: string;
  txId: string | null;
  derived: boolean; // true = 无实时 traceNodes，由 traceRecords 推导
}

/** 归一后的工具调用条目。 */
export interface TrajectoryTool {
  tool: string;
  status: string;
  riskLevel: string;
  argsText: string;
  resultPreview: string;
  txId: string | null;
}

export interface TrajectoryData {
  steps: TrajectoryStep[];
  tools: TrajectoryTool[];
}

export type ForkRowDiff = 'same' | 'different' | 'parent_only' | 'child_only';

export interface ForkCompareRow {
  index: number;
  parent: TrajectoryStep | null;
  child: TrajectoryStep | null;
  kind: ForkRowDiff;
}

export interface NameDiff {
  parentOnly: string[];
  childOnly: string[];
  common: string[];
}

export interface ForkSideSummary {
  nodeCount: number;
  toolCount: number;
  totalLatencyMs: number;
  tokenStats: TokenStats;
  runStatus: RunStatus;
  sagaTx: SagaTransaction | null;
  sagaSteps: SagaStep[];
}

export interface ForkDiffResult {
  anchorFound: boolean;
  prefixSteps: TrajectoryStep[];
  prefixTools: TrajectoryTool[];
  parentAfterSteps: TrajectoryStep[];
  parentAfterTools: TrajectoryTool[];
  childSteps: TrajectoryStep[];
  childTools: TrajectoryTool[];
  rows: ForkCompareRow[];
  nodeDiff: NameDiff;
  toolDiff: NameDiff;
  parentSummary: ForkSideSummary;
  childSummary: ForkSideSummary;
}

function payloadString(payload: Record<string, unknown>, key: string): string {
  const value = payload[key];
  return typeof value === 'string' ? value : '';
}

function payloadTxId(payload: Record<string, unknown>): string | null {
  const value = payload.tx_id;
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function compactArgs(args: unknown, maxLen: number = 80): string {
  let text: string;
  try {
    text = JSON.stringify(args) ?? String(args);
  } catch {
    text = String(args);
  }
  return text.length > maxLen ? `${text.slice(0, maxLen)}…` : text;
}

/**
 * 由 traceRecords 推导节点步骤（仅在侧边没有实时 traceNodes 时兜底）：
 * 按 trace_id 升序配对同一 tx 下的 node_started 与 node_completed，
 * 未能配对的 running 节点保留展示。
 */
function stepsFromTraceRecords(records: readonly TraceRecord[]): TrajectoryStep[] {
  const ordered = [...records].sort((a, b) => a.trace_id - b.trace_id);
  const steps: TrajectoryStep[] = [];
  for (const record of ordered) {
    if (record.event_type !== 'node_started' && record.event_type !== 'node_completed') continue;
    const txId = payloadTxId(record.payload);
    if (record.event_type === 'node_started') {
      steps.push({
        index: 0,
        node: record.node_name,
        status: 'running',
        latencyMs: 0,
        checkpointId: record.checkpoint_id ?? '',
        txId,
        derived: true,
      });
      continue;
    }
    let matchIdx = -1;
    for (let i = steps.length - 1; i >= 0; i -= 1) {
      const candidate = steps[i];
      if (
        candidate !== undefined &&
        candidate.status === 'running' &&
        candidate.node === record.node_name &&
        candidate.txId === txId
      ) {
        matchIdx = i;
        break;
      }
    }
    if (matchIdx >= 0) {
      const prev = steps[matchIdx];
      if (prev !== undefined) {
        steps[matchIdx] = {
          ...prev,
          status: 'done',
          latencyMs: record.latency_ms,
          checkpointId:
            record.checkpoint_id !== null && record.checkpoint_id !== ''
              ? record.checkpoint_id
              : prev.checkpointId,
        };
      }
    } else {
      steps.push({
        index: 0,
        node: record.node_name,
        status: 'done',
        latencyMs: record.latency_ms,
        checkpointId: record.checkpoint_id ?? '',
        txId,
        derived: true,
      });
    }
  }
  return steps.map((step, i) => ({ ...step, index: i + 1 }));
}

function toolsFromTraceRecords(records: readonly TraceRecord[]): TrajectoryTool[] {
  const rows = records.filter((r) => r.event_type === 'tool_call');
  if (rows.length === 0) return [];
  const terminals = rows.filter((r) => {
    const status = payloadString(r.payload, 'status');
    return status === 'succeeded' || status === 'failed';
  });
  // 成对的 started + 终态只展示终态；只有 started（仍在执行）时回退展示 started 行
  const source = terminals.length > 0 ? terminals : rows;
  return source.map((r) => ({
    tool: payloadString(r.payload, 'tool') || r.node_name,
    status: payloadString(r.payload, 'status') || 'unknown',
    riskLevel: payloadString(r.payload, 'risk_level'),
    argsText: compactArgs(r.payload.args ?? {}),
    resultPreview: payloadString(r.payload, 'result_preview'),
    txId: payloadTxId(r.payload),
  }));
}

/** 把一侧原始状态归一为按时间顺序的节点步骤与工具调用（优先实时状态，缺失时用 /trace 记录兜底）。 */
export function buildTrajectory(input: TrajectoryInput): TrajectoryData {
  let steps: TrajectoryStep[];
  if (input.traceNodes.length > 0) {
    steps = [...input.traceNodes]
      .sort((a, b) => a.seq - b.seq)
      .map((node, i) => ({
        index: i + 1,
        node: node.node,
        status: node.status,
        latencyMs: node.latencyMs,
        checkpointId: node.checkpointId,
        txId: node.txId,
        derived: false,
      }));
  } else {
    steps = stepsFromTraceRecords(input.traceRecords);
  }

  let tools: TrajectoryTool[];
  if (input.toolCalls.length > 0) {
    tools = [...input.toolCalls]
      .sort((a, b) => a.seq - b.seq)
      .map((call) => ({
        tool: call.tool,
        status: call.status,
        riskLevel: call.riskLevel,
        argsText: compactArgs(call.args),
        resultPreview: call.resultPreview,
        txId: call.txId,
      }));
  } else {
    tools = toolsFromTraceRecords(input.traceRecords);
  }
  return { steps, tools };
}

/** 多重集差异：按出现次数比较两侧名称序列，顺序沿用原序列。 */
export function diffNames(parent: readonly string[], child: readonly string[]): NameDiff {
  const remaining = new Map<string, number>();
  for (const name of parent) remaining.set(name, (remaining.get(name) ?? 0) + 1);
  const childOnly: string[] = [];
  const common: string[] = [];
  for (const name of child) {
    const count = remaining.get(name) ?? 0;
    if (count > 0) {
      remaining.set(name, count - 1);
      common.push(name);
    } else {
      childOnly.push(name);
    }
  }
  const parentOnly: string[] = [];
  for (const name of parent) {
    const count = remaining.get(name) ?? 0;
    if (count > 0) {
      remaining.set(name, count - 1);
      parentOnly.push(name);
    }
  }
  return { parentOnly, childOnly, common };
}

function summarizeSide(
  steps: readonly TrajectoryStep[],
  tools: readonly TrajectoryTool[],
  input: { runStatus: RunStatus; tokenStats: TokenStats; sagaTx: SagaTransaction | null; sagaSteps: readonly SagaStep[] },
): ForkSideSummary {
  let totalLatencyMs = 0;
  for (const step of steps) totalLatencyMs += Number.isFinite(step.latencyMs) ? step.latencyMs : 0;
  return {
    nodeCount: steps.length,
    toolCount: tools.length,
    totalLatencyMs,
    tokenStats: { ...input.tokenStats },
    runStatus: input.runStatus,
    sagaTx: input.sagaTx,
    sagaSteps: [...input.sagaSteps],
  };
}

/**
 * 计算父/子轨迹对比：
 * - 同源前缀 = 父轨迹中从开头到分叉锚点 checkpoint 对应节点（含）的部分（Fork 克隆的 checkpoint 状态所覆盖的历史）；
 * - 分叉后 = 父快照中锚点之后的节点/工具（父线程后续推进）与子线程全部新增节点/工具并排按序号对齐。
 */
export function computeForkComparison(
  parent: TrajectoryData,
  parentMeta: { runStatus: RunStatus; tokenStats: TokenStats; sagaTx: SagaTransaction | null; sagaSteps: readonly SagaStep[] },
  child: TrajectoryData,
  childMeta: { runStatus: RunStatus; tokenStats: TokenStats; sagaTx: SagaTransaction | null; sagaSteps: readonly SagaStep[] },
  forkCheckpointId: string,
): ForkDiffResult {
  let anchorIdx = -1;
  if (forkCheckpointId.length > 0) {
    for (let i = parent.steps.length - 1; i >= 0; i -= 1) {
      const step = parent.steps[i];
      if (step !== undefined && step.checkpointId !== '' && step.checkpointId === forkCheckpointId) {
        anchorIdx = i;
        break;
      }
    }
  }
  const anchorFound = anchorIdx >= 0;
  const prefixSteps = anchorFound ? parent.steps.slice(0, anchorIdx + 1) : [];
  const parentAfterSteps = anchorFound ? parent.steps.slice(anchorIdx + 1) : [...parent.steps];

  // 同一事务可能横跨锚点（例如单轮内 agent_planner 循环）：该事务的工具归属到分叉后，
  // 同源前缀的工具计数只统计“完全落在锚点之前事务”的调用，避免把分叉后的工具算进前缀。
  const afterTxIds = new Set<string>();
  for (const step of parentAfterSteps) {
    if (step.txId !== null) afterTxIds.add(step.txId);
  }
  const prefixTxIds = new Set<string>();
  for (const step of prefixSteps) {
    if (step.txId !== null && !afterTxIds.has(step.txId)) prefixTxIds.add(step.txId);
  }
  const prefixTools = parent.tools.filter((t) => t.txId !== null && prefixTxIds.has(t.txId));
  const parentAfterTools = parent.tools.filter(
    (t) => !(t.txId !== null && prefixTxIds.has(t.txId)),
  );
  const childSteps = [...child.steps];
  const childTools = [...child.tools];

  const maxLen = Math.max(parentAfterSteps.length, childSteps.length);
  const rows: ForkCompareRow[] = [];
  for (let i = 0; i < maxLen; i += 1) {
    const p = parentAfterSteps[i] ?? null;
    const c = childSteps[i] ?? null;
    let kind: ForkRowDiff;
    if (p !== null && c !== null) {
      kind = p.node === c.node && p.status === c.status ? 'same' : 'different';
    } else if (p !== null) {
      kind = 'parent_only';
    } else {
      kind = 'child_only';
    }
    rows.push({ index: i + 1, parent: p, child: c, kind });
  }

  return {
    anchorFound,
    prefixSteps,
    prefixTools,
    parentAfterSteps,
    parentAfterTools,
    childSteps,
    childTools,
    rows,
    nodeDiff: diffNames(
      parentAfterSteps.map((s) => s.node),
      childSteps.map((s) => s.node),
    ),
    toolDiff: diffNames(
      parentAfterTools.map((t) => t.tool),
      childTools.map((t) => t.tool),
    ),
    parentSummary: summarizeSide(parentAfterSteps, parentAfterTools, parentMeta),
    childSummary: summarizeSide(childSteps, childTools, childMeta),
  };
}
