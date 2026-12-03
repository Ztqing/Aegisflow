import { useMemo, useState } from 'react';
import type { ReactElement } from 'react';
import { ChevronDown, ChevronUp, GitCompare, Loader2, RefreshCw } from 'lucide-react';
import { useStore } from 'zustand';
import { agentStore } from '../agentStore';
import { StatusBadge } from './StatusBadge';
import { formatMs, formatTime, shortId } from '../lib/format';
import { nodeLabel, runStatusLabel, runStatusTone, sagaStatusLabel, toolLabel } from '../lib/labels';
import { buildTrajectory, computeForkComparison } from '../lib/forkCompare';
import type {
  ForkCompareRow,
  ForkRowDiff,
  ForkSideSummary,
  NameDiff,
  TrajectoryStep,
  TrajectoryTool,
} from '../lib/forkCompare';

const ROW_DIFF_LABEL: Record<ForkRowDiff, string> = {
  same: '节点一致',
  different: '节点/状态不同',
  parent_only: '仅父线程',
  child_only: '仅子线程',
};

const ROW_DIFF_TONE: Record<ForkRowDiff, 'slate' | 'amber' | 'violet' | 'sky'> = {
  same: 'slate',
  different: 'amber',
  parent_only: 'violet',
  child_only: 'sky',
};

function DiffLine({ label, diff, prefix }: { label: string; diff: NameDiff; prefix: string }) {
  const renderNames = (kind: string, names: readonly string[], tone: string): ReactElement => (
    <span data-testid={`${prefix}-${kind}`} className="inline-flex flex-wrap items-center gap-1">
      <span className="shrink-0 text-muted">
        {kind === 'parent-only' ? '仅父线程' : kind === 'child-only' ? '仅子线程' : '共有'}：
      </span>
      {names.length === 0 ? (
        <span className="text-muted">无</span>
      ) : (
        names.map((name, index) => (
          <code
            key={`${kind}-${name}-${index}`}
            title={name}
            className={`rounded px-1 py-0.5 font-mono text-[10px] ${tone}`}
          >
            {name}
          </code>
        ))
      )}
    </span>
  );
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
      <span className="shrink-0 font-medium text-secondary">{label}：</span>
      {renderNames('parent-only', diff.parentOnly, 'bg-tone-violet-bg text-tone-violet-text')}
      {renderNames('child-only', diff.childOnly, 'bg-tone-info-bg text-tone-info-text')}
      {renderNames('common', diff.common, 'bg-elevated text-secondary')}
    </div>
  );
}

function SideSummary({ testId, summary }: { testId: string; summary: ForkSideSummary }) {
  const tokens = summary.tokenStats;
  return (
    <div
      data-testid={testId}
      data-run-status={summary.runStatus}
      data-node-count={summary.nodeCount}
      data-tool-count={summary.toolCount}
      className="space-y-1 rounded-lg border border-subtle bg-inset p-2 text-[11px] text-muted"
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <StatusBadge tone={runStatusTone(summary.runStatus)}>
          {runStatusLabel(summary.runStatus)}
        </StatusBadge>
      </div>
      <div className="flex flex-wrap gap-x-2 gap-y-0.5">
        <span className="tabular-nums">节点 {summary.nodeCount}</span>
        <span className="tabular-nums">工具 {summary.toolCount}</span>
        <span className="tabular-nums">总耗时 {formatMs(summary.totalLatencyMs)}</span>
      </div>
      <div className="font-mono text-[10px] tabular-nums text-muted" title="最近一轮 token：prompt / cached / completion">
        tokens {tokens.prompt_tokens}/{tokens.cached_tokens}/{tokens.completion_tokens}
      </div>
      <div className="text-[10px] tabular-nums">
        Saga：
        {summary.sagaTx === null
          ? '无'
          : `${sagaStatusLabel(summary.sagaTx.status)}（${summary.sagaSteps.length} 步）`}
      </div>
    </div>
  );
}

function ToolList({
  testId,
  tools,
  emptyText,
}: {
  testId: string;
  tools: readonly TrajectoryTool[];
  emptyText: string;
}) {
  if (tools.length === 0) {
    return (
      <div data-testid={testId} data-empty="true" className="mt-1 text-[10px] text-muted">
        {emptyText}
      </div>
    );
  }
  return (
    <ul data-testid={testId} className="mt-1 space-y-1">
      {tools.map((tool, index) => (
        <li
          key={`${tool.tool}-${index}`}
          data-testid="fork-tool-item"
          data-tool={tool.tool}
          data-status={tool.status}
          className="rounded-md border border-subtle bg-inset px-1.5 py-1 text-[10px]"
          title={`args: ${tool.argsText}${tool.resultPreview !== '' ? `\nresult: ${tool.resultPreview}` : ''}`}
        >
          <div className="flex flex-wrap items-center gap-1">
            <span className="text-secondary">{toolLabel(tool.tool)}</span>
            <code className="font-mono text-muted">{tool.tool}</code>
            <span
              className={
                tool.status === 'failed'
                  ? 'ml-auto text-tone-danger-text'
                  : tool.status === 'succeeded'
                    ? 'ml-auto text-tone-success-text'
                    : 'ml-auto text-tone-info-text'
              }
            >
              {tool.status === 'started' ? '执行中' : tool.status}
            </span>
          </div>
        </li>
      ))}
    </ul>
  );
}

function StepCell({ step, testId }: { step: TrajectoryStep | null; testId: string }) {
  if (step === null) {
    return (
      <div
        data-testid={testId}
        data-empty="true"
        className="rounded-lg border border-dashed border-subtle px-2 py-1.5 text-[10px] text-muted"
      >
        —（无对应节点）
      </div>
    );
  }
  return (
    <div
      data-testid={testId}
      data-node={step.node}
      data-status={step.status}
      className="rounded-lg border border-subtle bg-surface px-2 py-1.5"
    >
      <div className="flex flex-wrap items-center gap-1 text-[11px]">
        <span className="font-mono text-[10px] tabular-nums text-muted">#{step.index}</span>
        <span className="font-medium text-primary">{nodeLabel(step.node)}</span>
        <code className="font-mono text-[10px] text-muted">{step.node}</code>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px]">
        <span className={step.status === 'running' ? 'text-tone-info-text' : 'text-tone-success-text'}>
          {step.status === 'running' ? '运行中' : '完成'}
        </span>
        <span className="tabular-nums text-muted">{formatMs(step.latencyMs)}</span>
        {step.derived && <span className="text-muted">来自 /trace 推导</span>}
      </div>
    </div>
  );
}

function DiffRow({ row }: { row: ForkCompareRow }) {
  const tone = ROW_DIFF_TONE[row.kind];
  return (
    <div
      data-testid="fork-diff-row"
      data-diff={row.kind}
      className="rounded-lg border border-subtle bg-inset p-1.5"
    >
      <div className="mb-1 flex items-center gap-2 text-[10px] text-muted">
        <span className="tabular-nums">分叉后 #{row.index}</span>
        <StatusBadge tone={tone} className="ml-auto">
          {ROW_DIFF_LABEL[row.kind]}
        </StatusBadge>
      </div>
      <div className="grid grid-cols-2 gap-1.5">
        <StepCell step={row.parent} testId="fork-parent-step" />
        <StepCell step={row.child} testId="fork-child-step" />
      </div>
    </div>
  );
}

/**
 * Fork 父子轨迹对比面板（方案 A）：
 * - 展示父/子线程完整 id、分叉锚点 checkpoint 与 Fork 时间；
 * - 同源前缀 = Fork 前父线程已克隆的节点/工具摘要；
 * - 分叉后差异 = 父线程锚点后轨迹 vs 子线程继续发送消息后新产生的轨迹（节点/工具/状态/耗时/tokens 并排）。
 * 仅当存在 forkOrigin 时渲染；只读 store，不发起除 refreshForkParentTrace 外的任何请求。
 */
export function ForkComparePanel() {
  const forkOrigin = useStore(agentStore, (s) => s.forkOrigin);
  const traceNodes = useStore(agentStore, (s) => s.traceNodes);
  const traceRecords = useStore(agentStore, (s) => s.traceRecords);
  const toolCalls = useStore(agentStore, (s) => s.toolCalls);
  const runStatus = useStore(agentStore, (s) => s.runStatus);
  const tokenStats = useStore(agentStore, (s) => s.tokenStats);
  const sagaTx = useStore(agentStore, (s) => s.sagaTx);
  const sagaSteps = useStore(agentStore, (s) => s.sagaSteps);
  const refreshForkParentTrace = useStore(agentStore, (s) => s.refreshForkParentTrace);
  const [collapsed, setCollapsed] = useState<boolean>(false);

  const comparison = useMemo(() => {
    if (forkOrigin === null) return null;
    const parent = buildTrajectory({
      traceNodes: forkOrigin.parentSnapshot.traceNodes,
      traceRecords: forkOrigin.parentSnapshot.traceRecords,
      toolCalls: forkOrigin.parentSnapshot.toolCalls,
      runStatus: forkOrigin.parentSnapshot.runStatus,
      tokenStats: forkOrigin.parentSnapshot.tokenStats,
      sagaTx: forkOrigin.parentSnapshot.sagaTx,
      sagaSteps: forkOrigin.parentSnapshot.sagaSteps,
    });
    const child = buildTrajectory({
      traceNodes,
      traceRecords,
      toolCalls,
      runStatus,
      tokenStats,
      sagaTx,
      sagaSteps,
    });
    return computeForkComparison(
      parent,
      {
        runStatus: forkOrigin.parentSnapshot.runStatus,
        tokenStats: forkOrigin.parentSnapshot.tokenStats,
        sagaTx: forkOrigin.parentSnapshot.sagaTx,
        sagaSteps: forkOrigin.parentSnapshot.sagaSteps,
      },
      child,
      { runStatus, tokenStats, sagaTx, sagaSteps },
      forkOrigin.checkpointId,
    );
  }, [forkOrigin, traceNodes, traceRecords, toolCalls, runStatus, tokenStats, sagaTx, sagaSteps]);

  if (forkOrigin === null || comparison === null) return null;

  return (
    <section
      data-testid="fork-compare-panel"
      data-parent-thread={forkOrigin.parentThreadId}
      data-child-thread={forkOrigin.childThreadId}
      data-has-child-steps={comparison.childSteps.length > 0 ? 'true' : 'false'}
      className="rounded-xl border border-tone-info-border/60 bg-tone-info-bg p-3"
    >
      <div className="flex flex-wrap items-center gap-2">
        <GitCompare className="h-4 w-4 text-tone-info-text" aria-hidden="true" />
        <h3 className="text-sm font-semibold text-primary">Fork 父子轨迹对比</h3>
        <StatusBadge tone="sky">方案 A · 克隆后继续</StatusBadge>
        <button
          type="button"
          data-testid="fork-refresh-parent"
          onClick={() => void refreshForkParentTrace()}
          disabled={forkOrigin.isRefreshingParent}
          title="通过 GET /threads/{父线程}/trace 回取父线程权威轨迹"
          className="ml-auto inline-flex items-center gap-1 rounded-lg border border-strong/50 px-2 py-1 text-[11px] text-secondary transition hover:bg-elevated disabled:cursor-not-allowed disabled:opacity-40"
        >
          {forkOrigin.isRefreshingParent ? (
            <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw className="h-3 w-3" aria-hidden="true" />
          )}
          {forkOrigin.isRefreshingParent ? '刷新中…' : '刷新父轨迹'}
        </button>
        <button
          type="button"
          data-testid="fork-compare-toggle"
          onClick={() => setCollapsed((v) => !v)}
          className="inline-flex items-center gap-1 rounded-lg border border-strong/50 px-2 py-1 text-[11px] text-secondary transition hover:bg-elevated"
        >
          {collapsed ? (
            <ChevronDown className="h-3 w-3" aria-hidden="true" />
          ) : (
            <ChevronUp className="h-3 w-3" aria-hidden="true" />
          )}
          {collapsed ? '展开' : '收起'}
        </button>
      </div>

      {!collapsed && (
        <div className="mt-2 space-y-2">
          <div className="space-y-1 rounded-lg border border-subtle bg-inset p-2 text-[11px] text-muted">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="shrink-0 text-muted">父线程</span>
              <code
                data-testid="fork-parent-thread"
                title={forkOrigin.parentThreadId}
                className="break-all font-mono text-[11px] text-tone-violet-text"
              >
                {forkOrigin.parentThreadId}
              </code>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="shrink-0 text-muted">子线程</span>
              <code
                data-testid="fork-child-thread"
                title={forkOrigin.childThreadId}
                className="break-all font-mono text-[11px] text-tone-info-text"
              >
                {forkOrigin.childThreadId}
              </code>
            </div>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="shrink-0 text-muted">分叉锚点 checkpoint</span>
              <code
                data-testid="fork-checkpoint"
                title={forkOrigin.checkpointId}
                className="font-mono text-[10px] text-secondary"
              >
                {shortId(forkOrigin.checkpointId, 16)}
              </code>
              <span className="tabular-nums text-muted">Fork 时间 {formatTime(forkOrigin.forkedAt)}</span>
            </div>
            {forkOrigin.parentSyncedAt !== null && (
              <div data-testid="fork-parent-synced" className="text-[10px] tabular-nums text-muted">
                父轨迹已于 {formatTime(forkOrigin.parentSyncedAt)} 从 /trace 回取
              </div>
            )}
            {forkOrigin.parentTraceError !== null && (
              <div data-testid="fork-parent-error" role="alert" className="text-[11px] text-tone-danger-text">
                刷新父轨迹失败：{forkOrigin.parentTraceError}
              </div>
            )}
          </div>

          <div
            data-testid="fork-same-prefix"
            data-prefix-count={comparison.prefixSteps.length}
            className="rounded-lg border border-tone-violet-border/60 bg-tone-violet-bg p-2 text-[11px] text-secondary"
          >
            <div className="font-medium tabular-nums text-tone-violet-text">
              同源前缀：父线程分叉前 {comparison.prefixSteps.length} 个节点 ·{' '}
              {comparison.prefixTools.length} 次工具调用
            </div>
            <div className="mt-1 text-[10px] text-muted">
              子线程从该 checkpoint 克隆状态；后端不复制 run_traces，子线程轨迹只记录分叉后的新运行。
            </div>
            {!comparison.anchorFound && (
              <div className="mt-1 text-[11px] text-tone-warning-text">
                未在父轨迹快照中定位到分叉锚点对应的节点 checkpoint，同源前缀按空处理，父线程全部节点计入分叉后。
              </div>
            )}
            {comparison.prefixSteps.length > 0 && (
              <div className="mt-1.5 flex flex-wrap gap-1">
                {comparison.prefixSteps.map((step) => (
                  <span
                    key={`prefix-${step.index}`}
                    data-testid="fork-prefix-step"
                    data-node={step.node}
                    className="rounded border border-tone-violet-border/60 bg-tone-violet-bg px-1.5 py-0.5 text-[10px] tabular-nums text-tone-violet-text"
                    title={`#${step.index} ${step.node} · checkpoint ${step.checkpointId}`}
                  >
                    #{step.index} {nodeLabel(step.node)}{' '}
                    <code className="font-mono text-muted">{step.node}</code>
                  </span>
                ))}
              </div>
            )}
          </div>

          <div
            data-testid="fork-diff-summary"
            className="space-y-1.5 rounded-lg border border-subtle bg-inset p-2"
          >
            <div className="text-[11px] font-medium text-secondary">
              分叉后差异（父线程锚点后 vs 子线程新增）
            </div>
            <DiffLine label="节点" diff={comparison.nodeDiff} prefix="fork-node-diff" />
            <DiffLine label="工具" diff={comparison.toolDiff} prefix="fork-tool-diff" />
            {comparison.childSteps.length === 0 && (
              <div
                data-testid="fork-child-empty"
                className="rounded-md border border-dashed border-strong/50 px-2 py-1.5 text-[11px] text-muted"
              >
                子线程尚未推进：请在新线程输入框发送消息，分叉后轨迹会显示在这里。
              </div>
            )}
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div data-testid="fork-parent-column" className="min-w-0">
              <div className="mb-1 text-[11px] font-medium text-tone-violet-text">父线程（分叉后）</div>
              <SideSummary testId="fork-parent-summary" summary={comparison.parentSummary} />
              <ToolList
                testId="fork-parent-tools"
                tools={comparison.parentAfterTools}
                emptyText="分叉后无父线程工具调用"
              />
            </div>
            <div data-testid="fork-child-column" className="min-w-0">
              <div className="mb-1 text-[11px] font-medium text-tone-info-text">子线程（分叉后）</div>
              <SideSummary testId="fork-child-summary" summary={comparison.childSummary} />
              <ToolList
                testId="fork-child-tools"
                tools={comparison.childTools}
                emptyText="子线程暂无工具调用"
              />
            </div>
          </div>

          <div>
            <div className="mb-1 text-[11px] text-muted">分叉后节点并排对比</div>
            {comparison.rows.length === 0 ? (
              <div
                data-testid="fork-rows-empty"
                className="rounded-lg border border-dashed border-subtle px-2 py-3 text-center text-[11px] text-muted"
              >
                分叉后两侧均无新节点。
              </div>
            ) : (
              <div className="space-y-1.5">
                {comparison.rows.map((row) => (
                  <DiffRow key={row.index} row={row} />
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
