import { useState } from 'react';
import { Check, GitFork, Loader2, RefreshCw, RotateCcw, X } from 'lucide-react';
import { useStore } from 'zustand';
import type { TraceNode } from '@aegisflow/agent-sdk';
import { agentStore } from '../agentStore';
import { ForkComparePanel } from './ForkComparePanel';
import { StatusBadge } from './StatusBadge';
import { compactJson, formatMs, prettyJson, shortId } from '../lib/format';
import {
  domainLabel,
  nodeLabel,
  runStatusLabel,
  runStatusTone,
  sagaStatusLabel,
  sagaStatusTone,
  sagaStepLabel,
  sagaStepTone,
  toolLabel,
} from '../lib/labels';

/**
 * 右侧“轨迹与回滚”面板：
 * - LangGraph 节点时间线（每个节点 running/done 同一卡片、耗时、checkpoint 锚点、Fork）
 * - Saga 事务栈独立区块（step_order 降序 = 栈顶在上）与回滚高亮/逆序补偿链路
 */
export function TraceSagaPanel() {
  const threadId = useStore(agentStore, (s) => s.threadId);
  const traceNodes = useStore(agentStore, (s) => s.traceNodes);
  const sagaTx = useStore(agentStore, (s) => s.sagaTx);
  const sagaSteps = useStore(agentStore, (s) => s.sagaSteps);
  const rollbackEvent = useStore(agentStore, (s) => s.rollbackEvent);
  const traceRecords = useStore(agentStore, (s) => s.traceRecords);
  const activeTxId = useStore(agentStore, (s) => s.activeTxId);
  const isStreaming = useStore(agentStore, (s) => s.isStreaming);
  const isSubmittingHitl = useStore(agentStore, (s) => s.isSubmittingHitl);
  const isForking = useStore(agentStore, (s) => s.isForking);
  const isRefreshingTrace = useStore(agentStore, (s) => s.isRefreshingTrace);
  const runStatus = useStore(agentStore, (s) => s.runStatus);
  const refreshTrace = useStore(agentStore, (s) => s.refreshTrace);
  const forkFromCheckpoint = useStore(agentStore, (s) => s.forkFromCheckpoint);

  const [forkNodeId, setForkNodeId] = useState<string | null>(null);
  const [overrideText, setOverrideText] = useState<string>('');

  const sortedNodes = [...traceNodes].sort((a, b) => a.seq - b.seq);
  const forkDisabledBase = isStreaming || isSubmittingHitl || isForking;

  const failedRecord = traceRecords.find(
    (t) =>
      t.event_type === 'run_failed' &&
      (activeTxId === null || t.payload.tx_id === activeTxId),
  );
  let failedMessage: string | null = null;
  if (failedRecord !== undefined) {
    failedMessage =
      typeof failedRecord.payload.error === 'string'
        ? failedRecord.payload.error
        : prettyJson(failedRecord.payload);
  }

  const rollbackActive =
    rollbackEvent !== null ||
    sagaTx?.status === 'ROLLED_BACK' ||
    sagaTx?.status === 'FAILED' ||
    sagaTx?.status === 'COMPENSATING';
  const rollbackReason = rollbackEvent?.reason ?? sagaTx?.error_message ?? null;

  // sagaSteps 来自 /trace（step_order ASC）→ 栈展示按 step_order 降序（LIFO，最先补偿在最上）
  const sortedSteps = [...sagaSteps].sort(
    (a, b) => b.step_order - a.step_order || b.step_id - a.step_id,
  );

  const handleFork = async (node: TraceNode): Promise<void> => {
    const message = overrideText.trim();
    const newId = await forkFromCheckpoint(
      node.checkpointId,
      message === '' ? undefined : message,
    );
    if (newId !== null) {
      setForkNodeId(null);
      setOverrideText('');
    }
  };

  return (
    <div className="space-y-3">
      {/* Fork 父子轨迹对比（方案 A：Fork 后保留父快照，与当前子线程并排对比） */}
      <ForkComparePanel />

      {/* 头部 */}
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold text-slate-100">轨迹与回滚</h2>
        <StatusBadge tone={runStatusTone(runStatus)}>{runStatusLabel(runStatus)}</StatusBadge>
        <code
          className="truncate font-mono text-[11px] text-slate-500"
          title={threadId ?? undefined}
        >
          {threadId !== null ? shortId(threadId, 12) : '未创建线程'}
        </code>
        <button
          type="button"
          onClick={() => void refreshTrace()}
          disabled={isRefreshingTrace || threadId === null}
          className="ml-auto inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {isRefreshingTrace ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          )}
          {isRefreshingTrace ? '刷新中…' : '刷新'}
        </button>
      </div>

      {failedMessage !== null && (
        <div
          role="alert"
          data-testid="run-failed-banner"
          className="rounded-xl border border-rose-500/50 bg-rose-950/40 px-3 py-2 text-xs text-rose-100"
        >
          <div className="mb-0.5 font-semibold text-rose-200">本轮运行失败 run_failed</div>
          <div className="whitespace-pre-wrap break-words">{failedMessage}</div>
        </div>
      )}

      {/* 节点轨迹 */}
      <div>
        <div className="mb-1.5 flex items-center gap-2 text-xs text-slate-500">
          <span className="font-medium text-slate-400">节点轨迹</span>
          <span>（按时间顺序 · 共 {sortedNodes.length} 条）</span>
        </div>
        {threadId === null && sortedNodes.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 px-3 py-6 text-center text-xs text-slate-500">
            发送一条消息后，这里会实时显示 LangGraph 节点轨迹。
          </div>
        ) : sortedNodes.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 px-3 py-6 text-center text-xs text-slate-500">
            当前线程暂无节点轨迹，可点击右上角刷新，或发送消息开始一轮运行。
          </div>
        ) : (
          <div className="space-y-2">
            {sortedNodes.map((node, index) => {
              const running = node.status === 'running';
              const forkDisabled = node.checkpointId === '' || forkDisabledBase;
              const forkOpen = forkNodeId === node.id;
              return (
                <div
                  key={node.id}
                  data-testid="trace-node-card"
                  data-status={node.status}
                  data-node={node.node}
                  className="rounded-xl border border-slate-800 bg-slate-900/60 p-3"
                >
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span className="w-5 text-right font-mono text-[11px] text-slate-600">
                      {index + 1}
                    </span>
                    <span className="font-medium text-slate-100">{nodeLabel(node.node)}</span>
                    <code className="font-mono text-[11px] text-slate-500">{node.node}</code>
                    {running ? (
                      <StatusBadge tone="sky">
                        <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                        运行中
                      </StatusBadge>
                    ) : (
                      <StatusBadge tone="emerald">
                        <Check className="h-3 w-3" aria-hidden="true" />
                        完成
                      </StatusBadge>
                    )}
                    <span
                      className="ml-auto font-mono text-[11px] text-slate-400"
                      title={`${node.latencyMs} ms`}
                    >
                      {formatMs(node.latencyMs)}
                    </span>
                  </div>

                  <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                    <span>checkpoint</span>
                    <code
                      className="font-mono text-slate-400"
                      title={node.checkpointId === '' ? '无 checkpoint 锚点' : node.checkpointId}
                    >
                      {node.checkpointId === '' ? '—' : shortId(node.checkpointId, 12)}
                    </code>
                    {node.checkpointId === '' && (
                      <span className="text-amber-400/80">无锚点，不可 Fork</span>
                    )}
                    <button
                      type="button"
                      data-testid="fork-button"
                      disabled={forkDisabled}
                      title={
                        node.checkpointId === ''
                          ? '该节点没有 checkpoint_id，无法 Fork'
                          : '从此节点的检查点分叉出一个新线程'
                      }
                      onClick={() => {
                        if (forkOpen) {
                          setForkNodeId(null);
                          setOverrideText('');
                        } else {
                          setForkNodeId(node.id);
                          setOverrideText('');
                        }
                      }}
                      className="ml-auto inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2 py-1 text-[11px] text-slate-300 transition hover:border-sky-500/60 hover:text-sky-200 disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      <GitFork className="h-3.5 w-3.5" aria-hidden="true" />
                      Fork
                    </button>
                  </div>

                  {forkOpen && (
                    <div className="mt-2 space-y-1.5 rounded-lg border border-sky-500/30 bg-sky-950/20 p-2">
                      <div className="text-[11px] text-slate-400">
                        方案 A：仅克隆检查点快照并切换到新线程，不自动重放；切换后请在新线程输入框继续发送。
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="text"
                          value={overrideText}
                          onChange={(ev) => setOverrideText(ev.target.value)}
                          placeholder="可选：覆盖最后一条用户消息"
                          aria-label="覆盖最后一条用户消息"
                          className="min-w-[180px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500 focus:outline-none"
                        />
                        <button
                          type="button"
                          data-testid="fork-confirm-button"
                          onClick={() => void handleFork(node)}
                          disabled={isForking}
                          className="inline-flex items-center gap-1 rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          {isForking ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                          ) : (
                            <GitFork className="h-3.5 w-3.5" aria-hidden="true" />
                          )}
                          {isForking ? '分叉中…' : '确认分叉'}
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setForkNodeId(null);
                            setOverrideText('');
                          }}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300 transition hover:bg-slate-800"
                        >
                          <X className="h-3.5 w-3.5" aria-hidden="true" />
                          取消
                        </button>
                      </div>
                      {isRefreshingTrace && (
                        <div className="flex items-center gap-1 text-[11px] text-slate-500">
                          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                          正在同步轨迹…
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Saga 事务栈独立区块 */}
      <div
        data-testid="saga-stack"
        data-rollback={rollbackActive ? 'true' : 'false'}
        className={`mt-4 rounded-xl border p-3 ${
          rollbackActive
            ? 'border-rose-500/60 bg-rose-950/30'
            : 'border-slate-800 bg-slate-900/50'
        }`}
      >
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-slate-100">Saga 事务栈</h3>
          {rollbackActive && (
            <StatusBadge tone="rose">逆序补偿链路（LIFO）</StatusBadge>
          )}
        </div>

        {sagaTx === null && rollbackEvent === null ? (
          <p className="text-xs text-slate-500">
            暂无 Saga 事务记录。写操作执行后会在此压栈。
          </p>
        ) : (
          <div className="space-y-2">
            {sagaTx !== null && (
              <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
                <span className="text-slate-500">tx</span>
                <code className="font-mono text-[11px] text-slate-400" title={sagaTx.tx_id}>
                  {shortId(sagaTx.tx_id, 12)}
                </code>
                <StatusBadge tone={sagaStatusTone(sagaTx.status)}>
                  {sagaStatusLabel(sagaTx.status)}
                </StatusBadge>
                <span className="text-slate-500">{domainLabel(sagaTx.domain_id)}</span>
                {sagaTx.error_message !== null && (
                  <span className="basis-full whitespace-pre-wrap break-words text-[11px] text-rose-300">
                    事务错误：{sagaTx.error_message}
                  </span>
                )}
              </div>
            )}

            {rollbackReason !== null && (
              <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-xs text-amber-200">
                <span className="font-medium">回滚原因：</span>
                <span className="whitespace-pre-wrap break-words">{rollbackReason}</span>
              </div>
            )}

            {sortedSteps.length > 0 ? (
              <ol className="space-y-1.5">
                {sortedSteps.map((step) => {
                  const stepError =
                    step.result !== null && typeof step.result.error === 'string'
                      ? step.result.error
                      : null;
                  const rowClass = rollbackActive
                    ? step.status === 'COMPENSATED'
                      ? 'border-emerald-500/30 bg-emerald-950/30'
                      : step.status === 'COMPENSATE_FAILED'
                        ? 'border-rose-500/40 bg-rose-950/40'
                        : 'border-slate-800 bg-slate-900/40'
                    : 'border-slate-800 bg-slate-900/40';
                  return (
                    <li
                      key={step.step_id}
                      data-testid="saga-step-row"
                      data-status={step.status}
                      className={`rounded-lg border px-2.5 py-2 text-xs ${rowClass}`}
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-[10px] text-slate-500">
                          step #{step.step_order}
                        </span>
                        <span className="font-medium text-slate-100">
                          {toolLabel(step.tool_name)}
                        </span>
                        <code className="font-mono text-[10px] text-slate-500">
                          {step.tool_name}
                        </code>
                        <StatusBadge tone={sagaStepTone(step.status)} className="ml-auto">
                          {sagaStepLabel(step.status)}
                        </StatusBadge>
                      </div>
                      <div
                        className="mt-1 truncate font-mono text-[11px] text-slate-400"
                        title={prettyJson(step.args)}
                      >
                        args: {compactJson(step.args, 90)}
                      </div>
                      {step.compensate_tool !== null && (
                        <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[11px] text-slate-300">
                          <RotateCcw
                            className="h-3 w-3 text-amber-300"
                            aria-hidden="true"
                          />
                          <span>↩ {toolLabel(step.compensate_tool)}</span>
                          <code className="font-mono text-[10px] text-slate-500">
                            {step.compensate_tool}
                          </code>
                        </div>
                      )}
                      {stepError !== null && (
                        <div className="mt-0.5 whitespace-pre-wrap break-words text-[11px] text-rose-300">
                          error: {stepError}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ol>
            ) : rollbackEvent !== null ? (
              <ol className="space-y-1.5">
                {rollbackEvent.steps.map((step, index) => (
                  <li
                    key={`${step.tool}-${step.compensate_tool}-${index}`}
                    data-testid="saga-step-row"
                    data-status={step.status}
                    className={`rounded-lg border px-2.5 py-2 text-xs ${
                      step.status === 'COMPENSATED'
                        ? 'border-emerald-500/30 bg-emerald-950/30'
                        : 'border-rose-500/40 bg-rose-950/40'
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[10px] text-slate-500">
                        补偿 #{index + 1}
                      </span>
                      <span className="font-medium text-slate-100">
                        {toolLabel(step.tool)}
                      </span>
                      <code className="font-mono text-[10px] text-slate-500">{step.tool}</code>
                      <span className="text-slate-500">↩</span>
                      <span className="text-slate-300">{toolLabel(step.compensate_tool)}</span>
                      <code className="font-mono text-[10px] text-slate-500">
                        {step.compensate_tool}
                      </code>
                      <StatusBadge
                        tone={step.status === 'COMPENSATED' ? 'emerald' : 'rose'}
                        className="ml-auto"
                      >
                        {sagaStepLabel(step.status)}
                      </StatusBadge>
                    </div>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="text-xs text-slate-500">
                该事务暂无 Saga 步骤记录（纯读操作或尚未写入 saga_steps）。
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
