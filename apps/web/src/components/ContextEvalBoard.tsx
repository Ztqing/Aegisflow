import { useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Database, Info, Loader2, Play, RefreshCw } from 'lucide-react';
import { useStore } from 'zustand';
import type { EvalDomainId } from '@aegisflow/agent-sdk';
import { agentStore } from '../agentStore';
import { ArtifactBlobModal } from './ArtifactBlobModal';
import { StatusBadge } from './StatusBadge';
import { formatMs, formatPercent, formatTime, formatTokens, shortId } from '../lib/format';
import { domainLabel } from '../lib/labels';
import { formatMetricValue, metricEntries, metricLabel } from '../lib/metrics';

const EVAL_DOMAIN_OPTIONS: ReadonlyArray<{ value: EvalDomainId; label: string }> = [
  { value: 'all', label: 'all · 全部场景' },
  { value: 'it_ops', label: 'it_ops · IT 运维' },
  { value: 'industrial_scada', label: 'industrial_scada · 矿场与石油' },
];

/**
 * 上下文与评测看板：
 * 1) 上下文压缩（raw_tokens vs compressed_tokens 柱状图、节省率、原文回读）
 * 2) KV-Cache 估算命中率与 token 统计（最近一次 run_complete）
 * 3) 离线评测（503 EVAL_RUNNER_UNAVAILABLE → “评测尚未接入”，不伪造指标）与历史记录
 */
export function ContextEvalBoard() {
  const compactedBlobs = useStore(agentStore, (s) => s.compactedBlobs);
  const tokenStats = useStore(agentStore, (s) => s.tokenStats);
  const evalRuns = useStore(agentStore, (s) => s.evalRuns);
  const evalResult = useStore(agentStore, (s) => s.evalResult);
  const evalUnavailable = useStore(agentStore, (s) => s.evalUnavailable);
  const isLoadingEvalHistory = useStore(agentStore, (s) => s.isLoadingEvalHistory);
  const isRunningEvaluation = useStore(agentStore, (s) => s.isRunningEvaluation);
  const blobs = useStore(agentStore, (s) => s.blobs);
  const error = useStore(agentStore, (s) => s.error);
  const runEvaluation = useStore(agentStore, (s) => s.runEvaluation);
  const loadEvalLatest = useStore(agentStore, (s) => s.loadEvalLatest);
  const fetchArtifactBlob = useStore(agentStore, (s) => s.fetchArtifactBlob);

  const [evalDomain, setEvalDomain] = useState<EvalDomainId>('all');
  const [activeBlobId, setActiveBlobId] = useState<string | null>(null);
  const [blobLoadingId, setBlobLoadingId] = useState<string | null>(null);

  // ---- 1. 上下文压缩汇总
  const totalRaw = compactedBlobs.reduce((sum, b) => sum + b.rawTokens, 0);
  const totalCompressed = compactedBlobs.reduce((sum, b) => sum + b.compressedTokens, 0);
  const savingsRate = totalRaw > 0 ? 1 - totalCompressed / totalRaw : null;
  const ratio = totalRaw > 0 ? totalCompressed / totalRaw : null;
  const chartData = compactedBlobs.map((b) => ({
    name: `${b.tool}#${b.blobId.slice(-4)}`,
    raw: b.rawTokens,
    compressed: b.compressedTokens,
    blobId: b.blobId,
  }));

  // ---- 2. KV-Cache 估算
  const hasRunComplete = !(
    tokenStats.prompt_tokens === 0 &&
    tokenStats.total_latency_ms === 0 &&
    tokenStats.completion_tokens === 0
  );
  const hitRate = tokenStats.prompt_tokens > 0 ? tokenStats.cached_tokens / tokenStats.prompt_tokens : null;

  // ---- 3. 离线评测
  const metricRows = evalResult !== null ? metricEntries(evalResult.metrics) : [];
  const lastEvalFailed = error !== null && error.action === 'runEvaluation';

  const handleRunEvaluation = async (): Promise<void> => {
    await runEvaluation(evalDomain);
  };

  const handleOpenBlob = async (blobId: string): Promise<void> => {
    setActiveBlobId(blobId);
    const already = agentStore.getState().blobs.some((b) => b.blob_id === blobId);
    if (already) return;
    setBlobLoadingId(blobId);
    try {
      await fetchArtifactBlob(blobId);
    } finally {
      setBlobLoadingId((cur) => (cur === blobId ? null : cur));
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold text-slate-100">上下文与评测</h2>
        <StatusBadge tone="slate">最近一次运行口径</StatusBadge>
      </div>

      {/* ============ 1. 上下文压缩 ============ */}
      <section
        data-testid="context-compaction-section"
        className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/50 p-3"
      >
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-slate-100">上下文压缩</h3>
          <span className="text-[11px] text-slate-500">
            按 context_compact 事件上报值汇总
          </span>
        </div>

        {compactedBlobs.length === 0 ? (
          <p className="rounded-lg border border-dashed border-slate-800 px-3 py-4 text-xs text-slate-500">
            本轮尚未触发上下文压缩（工具输出超过 800 tokens 时，后端会落盘原文并发布压缩事件）。
          </p>
        ) : (
          <>
            <div className="grid grid-cols-3 gap-2">
              <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5">
                <div className="text-[10px] uppercase tracking-wide text-slate-500">
                  raw_tokens
                </div>
                <div className="mt-0.5 font-mono text-sm text-amber-300">
                  {formatTokens(totalRaw)}
                </div>
                <div className="text-[10px] text-slate-500">原始 tokens</div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5">
                <div className="text-[10px] uppercase tracking-wide text-slate-500">
                  compressed_tokens
                </div>
                <div className="mt-0.5 font-mono text-sm text-emerald-300">
                  {formatTokens(totalCompressed)}
                </div>
                <div className="text-[10px] text-slate-500">压缩后 tokens</div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5">
                <div className="text-[10px] uppercase tracking-wide text-slate-500">
                  savings
                </div>
                <div className="mt-0.5 font-mono text-sm text-sky-300">
                  {formatPercent(savingsRate)}
                </div>
                <div className="text-[10px] text-slate-500">
                  节省率（压缩比 {formatPercent(ratio)}）
                </div>
              </div>
            </div>

            <div className="w-full" style={{ height: 240 }}>
              <ResponsiveContainer width="100%" height={240}>
                <BarChart data={chartData} margin={{ top: 8, right: 12, left: 0, bottom: 8 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                  <XAxis
                    dataKey="name"
                    tick={{ fill: '#94a3b8', fontSize: 10 }}
                    stroke="#334155"
                    interval={0}
                    angle={-12}
                    textAnchor="end"
                    height={48}
                  />
                  <YAxis
                    allowDecimals={false}
                    tick={{ fill: '#94a3b8', fontSize: 11 }}
                    stroke="#334155"
                    width={48}
                  />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: '#0f172a',
                      border: '1px solid #334155',
                      borderRadius: 8,
                      fontSize: 12,
                    }}
                    labelStyle={{ color: '#94a3b8' }}
                    itemStyle={{ color: '#e2e8f0' }}
                  />
                  <Legend wrapperStyle={{ fontSize: 12, color: '#cbd5e1' }} />
                  <Bar
                    dataKey="raw"
                    name="raw_tokens"
                    fill="#f59e0b"
                    isAnimationActive={false}
                  />
                  <Bar
                    dataKey="compressed"
                    name="compressed_tokens"
                    fill="#34d399"
                    isAnimationActive={false}
                  />
                </BarChart>
              </ResponsiveContainer>
            </div>

            <ol className="space-y-1.5">
              {compactedBlobs.map((blob) => {
                const loading = blobLoadingId === blob.blobId;
                return (
                  <li
                    key={blob.blobId}
                    data-testid="compaction-badge-row"
                    className="rounded-lg border border-slate-800 bg-slate-950/40 px-2.5 py-2 text-xs"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <Database className="h-3.5 w-3.5 text-amber-300" aria-hidden="true" />
                      <span className="font-medium text-slate-100">{blob.tool}</span>
                      <code className="font-mono text-[10px] text-slate-500">
                        {blob.blobId}
                      </code>
                      <span className="font-mono text-[11px] text-amber-200/90">
                        {blob.rawTokens} → {blob.compressedTokens} tokens
                      </span>
                      <button
                        type="button"
                        data-testid="view-blob-raw-button"
                        onClick={() => void handleOpenBlob(blob.blobId)}
                        className="ml-auto inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2 py-1 text-[11px] text-slate-300 transition hover:border-amber-400/60 hover:text-amber-200"
                      >
                        {loading ? (
                          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                        ) : (
                          <Database className="h-3 w-3" aria-hidden="true" />
                        )}
                        {loading ? '加载原文…' : '查看原文'}
                      </button>
                    </div>
                    <div className="mt-1 whitespace-pre-wrap break-words text-[11px] text-slate-400">
                      {blob.summary}
                    </div>
                  </li>
                );
              })}
            </ol>
          </>
        )}
      </section>

      {/* ============ 2. KV-Cache 估算 ============ */}
      <section
        data-testid="kv-cache-section"
        className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/50 p-3"
      >
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-slate-100">Token 与 KV-Cache（估算）</h3>
          <span className="text-[11px] text-slate-500">最近一次 run_complete</span>
        </div>

        {!hasRunComplete ? (
          <div className="flex items-center gap-2 rounded-lg border border-dashed border-slate-800 px-3 py-4 text-xs text-slate-500">
            <Info className="h-3.5 w-3.5" aria-hidden="true" />
            等待本轮运行完成（run_complete）…
          </div>
        ) : (
          <>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5">
                <div className="text-[10px] text-slate-500">prompt_tokens</div>
                <div className="mt-0.5 font-mono text-sm text-slate-100">
                  {formatTokens(tokenStats.prompt_tokens)}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5">
                <div className="text-[10px] text-slate-500">cached_tokens</div>
                <div className="mt-0.5 font-mono text-sm text-emerald-300">
                  {formatTokens(tokenStats.cached_tokens)}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5">
                <div className="text-[10px] text-slate-500">completion_tokens</div>
                <div className="mt-0.5 font-mono text-sm text-sky-300">
                  {formatTokens(tokenStats.completion_tokens)}
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5">
                <div className="text-[10px] text-slate-500">total_latency_ms</div>
                <div className="mt-0.5 font-mono text-sm text-slate-100">
                  {formatMs(tokenStats.total_latency_ms)}
                </div>
                <div className="text-[10px] text-slate-500">
                  {tokenStats.total_latency_ms} ms
                </div>
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-slate-300">估算 KV-Cache 命中率</span>
                <span
                  data-testid="kv-cache-hit-rate"
                  className="ml-auto font-mono text-sm font-semibold text-emerald-300"
                >
                  {formatPercent(hitRate)}
                </span>
              </div>
              <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-slate-800">
                <div
                  className="h-full rounded-full bg-emerald-400"
                  style={{
                    width: `${hitRate === null ? 0 : Math.min(100, Math.max(0, hitRate * 100))}%`,
                  }}
                />
              </div>
              <p className="mt-1.5 text-[11px] text-slate-500">
                估算 KV-Cache 命中率 = cached_tokens / prompt_tokens（最近一次 run_complete，后端按
                tx 聚合 run_traces）
              </p>
            </div>
          </>
        )}
      </section>

      {/* ============ 3. 离线评测 ============ */}
      <section
        data-testid="eval-section"
        className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/50 p-3"
      >
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-slate-100">离线评测</h3>
          <select
            aria-label="评测范围"
            data-testid="eval-domain-select"
            value={evalDomain}
            onChange={(ev) => {
              const value = ev.target.value;
              if (value === 'all' || value === 'it_ops' || value === 'industrial_scada') {
                setEvalDomain(value);
              }
            }}
            disabled={isRunningEvaluation}
            className="rounded-lg border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-200 focus:border-sky-500 focus:outline-none disabled:opacity-50"
          >
            {EVAL_DOMAIN_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            data-testid="run-eval-button"
            onClick={() => void handleRunEvaluation()}
            disabled={isRunningEvaluation}
            className="inline-flex items-center gap-1.5 rounded-lg bg-violet-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-violet-400 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isRunningEvaluation ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            {isRunningEvaluation ? '评测运行中…' : '运行离线评测'}
          </button>
          <button
            type="button"
            data-testid="refresh-eval-history-button"
            onClick={() => void loadEvalLatest()}
            disabled={isLoadingEvalHistory}
            className="ml-auto inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {isLoadingEvalHistory ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            {isLoadingEvalHistory ? '刷新中…' : '刷新历史'}
          </button>
        </div>

        {evalUnavailable && (
          <div
            data-testid="eval-unavailable"
            className="rounded-xl border border-amber-500/50 bg-amber-950/25 px-3 py-3 text-xs text-amber-100"
          >
            <div className="mb-1 flex items-center gap-2 text-sm font-semibold text-amber-200">
              <Info className="h-4 w-4" aria-hidden="true" />
              评测尚未接入
            </div>
            <p className="leading-relaxed">
              离线评测执行器（evals.runner）将在 Stage 6 接入；当前后端未产出任何指标，本看板不展示任何模拟、估算或占位分数。
            </p>
            <p className="mt-1 text-[11px] text-amber-300/70">
              后端返回 EVAL_RUNNER_UNAVAILABLE（Stage 6）。
            </p>
          </div>
        )}

        {!evalUnavailable && evalResult !== null && (
          <div data-testid="eval-result" className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
              <span>
                run_id:{' '}
                <code className="font-mono text-slate-400" title={evalResult.run_id}>
                  {shortId(evalResult.run_id, 12)}
                </code>
              </span>
              <span>指标由后端 evals.runner 产出，原样展示</span>
              {lastEvalFailed && (
                <StatusBadge tone="amber">上次成功结果（最近一次运行失败）</StatusBadge>
              )}
            </div>
            {metricRows.length === 0 ? (
              <p className="rounded-lg border border-dashed border-slate-800 px-3 py-3 text-xs text-slate-500">
                后端返回的 metrics 为空。
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs" data-testid="eval-metrics-table">
                  <thead className="border-b border-slate-800 text-[11px] text-slate-500">
                    <tr>
                      <th className="py-1.5 pr-2 font-medium">指标名称</th>
                      <th className="py-1.5 pr-2 font-medium">指标键</th>
                      <th className="py-1.5 font-medium">原始值</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {metricRows.map(([key, value]) => (
                      <tr key={key}>
                        <td className="py-1.5 pr-2 text-slate-200">{metricLabel(key)}</td>
                        <td className="py-1.5 pr-2 font-mono text-[11px] text-slate-400">
                          {key}
                        </td>
                        <td className="py-1.5 break-all font-mono text-[11px] text-slate-200">
                          {formatMetricValue(key, value)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>

      {/* ============ 4. 历史评测记录 ============ */}
      <section
        data-testid="eval-history-section"
        className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/50 p-3"
      >
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-slate-100">历史评测记录</h3>
          <span className="text-[11px] text-slate-500">共 {evalRuns.length} 条</span>
        </div>
        {evalRuns.length === 0 ? (
          <p className="rounded-lg border border-dashed border-slate-800 px-3 py-4 text-xs text-slate-500">
            {isLoadingEvalHistory ? '正在加载评测历史…' : '暂无离线评测记录。'}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs" data-testid="eval-history-table">
              <thead className="border-b border-slate-800 text-[11px] text-slate-500">
                <tr>
                  <th className="py-1.5 pr-2 font-medium">时间（本地）</th>
                  <th className="py-1.5 pr-2 font-medium">场景</th>
                  <th className="py-1.5 pr-2 font-medium">用例数</th>
                  <th className="py-1.5 pr-2 font-medium">run_id</th>
                  <th className="py-1.5 font-medium">指标摘要</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {evalRuns.map((run) => {
                  const entries = metricEntries(run.metrics);
                  return (
                    <tr key={run.run_id}>
                      <td
                        className="whitespace-nowrap py-1.5 pr-2 text-slate-400"
                        title={run.created_at}
                      >
                        {formatTime(run.created_at)}
                      </td>
                      <td className="whitespace-nowrap py-1.5 pr-2 text-slate-300">
                        {domainLabel(run.domain_id)}
                      </td>
                      <td className="py-1.5 pr-2 font-mono text-slate-300">
                        {run.total_cases}
                      </td>
                      <td
                        className="py-1.5 pr-2 font-mono text-[11px] text-slate-400"
                        title={run.run_id}
                      >
                        {shortId(run.run_id, 8)}
                      </td>
                      <td className="py-1.5">
                        {entries.length === 0 ? (
                          <span className="text-slate-600">—</span>
                        ) : (
                          <div className="flex flex-wrap gap-1">
                            {entries.map(([key, value]) => (
                              <StatusBadge key={key} tone="slate">
                                {metricLabel(key)}: {formatMetricValue(key, value)}
                              </StatusBadge>
                            ))}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {activeBlobId !== null && (
        <ArtifactBlobModal
          blobId={activeBlobId}
          blobs={blobs}
          loading={blobLoadingId === activeBlobId}
          onClose={() => setActiveBlobId(null)}
        />
      )}
    </div>
  );
}
