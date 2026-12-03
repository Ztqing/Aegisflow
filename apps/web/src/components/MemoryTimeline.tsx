import { useMemo, useState } from 'react';
import { ArrowRight, History, Loader2, RefreshCw } from 'lucide-react';
import { useStore } from 'zustand';
import type { MemoryRecord } from '@aegisflow/agent-sdk';
import { agentStore } from '../agentStore';
import { StatusBadge } from './StatusBadge';
import { activeVersionAt, buildVersionPairs } from '../lib/diff';
import { formatTime, shortId } from '../lib/format';
import { domainLabel } from '../lib/labels';

interface EntityGroup {
  entityKey: string;
  versions: MemoryRecord[];
  authoritative: boolean;
}

function timeOf(iso: string): number {
  const t = Date.parse(iso);
  return Number.isNaN(t) ? 0 : t;
}

/**
 * 双时态记忆时间轴：
 * - 按 entity_key 分组、组内按 valid_from 升序展示版本链
 * - Active（绿）/ Superseded（灰 + 删除线）/ Persistent（蓝）徽章
 * - 版本链相邻 Diff（旧 → 新）
 * - 客户端时间点查询（与左侧聊天 as_of 相互独立）
 */
export function MemoryTimeline() {
  const activeDomain = useStore(agentStore, (s) => s.activeDomain);
  const memories = useStore(agentStore, (s) => s.memories);
  const isLoadingMemory = useStore(agentStore, (s) => s.isLoadingMemory);
  const memoryTimeline = useStore(agentStore, (s) => s.memoryTimeline);
  const selectedMemoryEntity = useStore(agentStore, (s) => s.selectedMemoryEntity);
  const timelineLoadingEntity = useStore(agentStore, (s) => s.timelineLoadingEntity);
  const loadMemories = useStore(agentStore, (s) => s.loadMemories);
  const fetchMemoryTimeline = useStore(agentStore, (s) => s.fetchMemoryTimeline);

  const [pointInTime, setPointInTime] = useState<string>('');

  const groups = useMemo<EntityGroup[]>(() => {
    const map = new Map<string, MemoryRecord[]>();
    for (const m of memories) {
      const arr = map.get(m.entity_key);
      if (arr !== undefined) arr.push(m);
      else map.set(m.entity_key, [m]);
    }
    const keys = [...map.keys()].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    return keys.map((entityKey) => {
      const authoritative =
        selectedMemoryEntity === entityKey &&
        memoryTimeline !== null &&
        memoryTimeline.entity_key === entityKey;
      const source =
        authoritative && memoryTimeline !== null
          ? memoryTimeline.versions
          : (map.get(entityKey) ?? []);
      const versions = [...source].sort((a, b) => {
        const diff = timeOf(a.valid_from) - timeOf(b.valid_from);
        if (diff !== 0) return diff;
        return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
      });
      return { entityKey, versions, authoritative };
    });
  }, [memories, memoryTimeline, selectedMemoryEntity]);

  const pointMs = useMemo<number | null>(() => {
    if (pointInTime.trim() === '') return null;
    const t = new Date(pointInTime).getTime();
    return Number.isNaN(t) ? null : t;
  }, [pointInTime]);
  const pointInputInvalid = pointInTime.trim() !== '' && pointMs === null;

  return (
    <div className="space-y-3">
      {/* 头部 */}
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold text-primary">双时态记忆</h2>
        <StatusBadge tone="sky">{domainLabel(activeDomain)}</StatusBadge>
        <code className="text-[11px] text-muted">domain_id: {activeDomain}</code>
        <button
          type="button"
          onClick={() => void loadMemories()}
          disabled={isLoadingMemory}
          className="ml-auto inline-flex items-center gap-1 rounded-lg border border-subtle px-2.5 py-1 text-xs text-secondary transition hover:bg-elevated disabled:cursor-not-allowed disabled:opacity-40"
        >
          {isLoadingMemory ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          )}
          {isLoadingMemory ? '加载中…' : '刷新'}
        </button>
      </div>

      {/* 客户端时间点查询器 */}
      <div className="rounded-xl border border-subtle bg-surface p-3 text-xs">
        <div className="mb-1.5 flex flex-wrap items-center gap-2">
          <History className="h-3.5 w-3.5 text-tone-violet-text" aria-hidden="true" />
          <span className="font-medium text-primary">
            记忆时间点回溯（纯客户端筛选已加载版本链）
          </span>
          {pointMs !== null && (
            <StatusBadge tone="violet">
              该时间点：{formatTime(new Date(pointMs).toISOString())}
            </StatusBadge>
          )}
          {pointInTime !== '' && (
            <button
              type="button"
              onClick={() => setPointInTime('')}
              className="ml-auto rounded-md border border-subtle px-2 py-0.5 text-[11px] text-secondary transition hover:bg-elevated"
            >
              清除
            </button>
          )}
        </div>
        <input
          type="datetime-local"
          aria-label="记忆时间点回溯"
          data-testid="memory-point-in-time"
          value={pointInTime}
          onChange={(ev) => setPointInTime(ev.target.value)}
          className="rounded-md border border-strong/70 bg-surface px-2 py-1 text-xs tabular-nums text-primary focus:border-accent focus:outline-none"
        />
        {pointInputInvalid && <span className="ml-2 text-tone-danger-text">时间格式无效</span>}
        <p className="mt-1.5 text-[11px] text-muted">
          按本地时间解释，闭开区间 [valid_from, valid_to)；与左侧对话的 as_of（后端检索参数）相互独立。
        </p>
      </div>

      {/* 空态 / 加载态 */}
      {isLoadingMemory && memories.length === 0 && (
        <div className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-subtle px-3 py-8 text-xs text-muted">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          加载中…
        </div>
      )}
      {!isLoadingMemory && groups.length === 0 && (
        <div className="rounded-xl border border-dashed border-subtle px-3 py-8 text-center text-xs text-muted">
          当前场景暂无记忆条目。
        </div>
      )}

      {/* 实体分组 */}
      {groups.map((group) => {
        const loading = timelineLoadingEntity === group.entityKey;
        const latest = group.versions[group.versions.length - 1] ?? null;
        const activeAt = pointMs !== null ? activeVersionAt(group.versions, pointMs) : null;
        const activeAtIdx =
          activeAt !== null ? group.versions.findIndex((v) => v.id === activeAt.id) : -1;
        const changedPairs = buildVersionPairs(group.versions).filter(
          (pair) => pair.older.content !== pair.newer.content,
        );
        return (
          <div
            key={group.entityKey}
            data-testid="memory-entity-group"
            data-entity={group.entityKey}
            className="rounded-xl border border-subtle bg-surface p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <code className="rounded bg-elevated px-1.5 py-0.5 font-mono text-xs text-tone-warning-text">
                {group.entityKey}
              </code>
              <span className="text-[11px] tabular-nums text-muted">
                {group.versions.length} 个版本
              </span>
              {group.authoritative && <StatusBadge tone="violet">权威版本链</StatusBadge>}
              <button
                type="button"
                data-testid="view-versions-button"
                onClick={() => void fetchMemoryTimeline(group.entityKey)}
                disabled={loading}
                className="ml-auto inline-flex items-center gap-1 rounded-lg border border-subtle px-2.5 py-1 text-[11px] text-secondary transition hover:border-accent/50 hover:text-accent-text disabled:cursor-not-allowed disabled:opacity-40"
              >
                {loading ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <History className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                {loading ? '查询中…' : '查看版本链'}
              </button>
            </div>
            {latest !== null && (
              <div className="mt-1.5 text-[11px] text-muted">
                当前版本摘要：
                <span className="ml-1 text-secondary">{latest.content}</span>
              </div>
            )}

            {/* 版本垂直时间轴 */}
            <ol className="relative mt-3 space-y-1.5 border-l border-subtle pl-4">
              {group.versions.map((v, idx) => {
                const isActive = v.valid_to === null;
                const superseded = v.valid_to !== null || v.superseded_by !== null;
                const persistent = v.volatility === 'PERSISTENT';
                const isPointActive = activeAt !== null && activeAt.id === v.id;
                return (
                  <li
                    key={v.id}
                    data-testid="memory-version"
                    data-status={superseded ? 'superseded' : 'active'}
                    data-volatility={v.volatility}
                    className={`relative rounded-lg border px-2.5 py-2 text-xs ${
                      isPointActive
                        ? 'border-tone-violet-border/70 bg-tone-violet-bg'
                        : superseded
                          ? 'border-subtle bg-inset'
                          : 'border-tone-success-border/60 bg-tone-success-bg'
                    }`}
                  >
                    <span
                      className={`absolute -left-[21px] top-3 h-2.5 w-2.5 rounded-full border-2 border-canvas ${
                        superseded ? 'bg-strong' : 'bg-tone-success-solid'
                      }`}
                      aria-hidden="true"
                    />
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-[11px] tabular-nums text-muted">v{idx + 1}</span>
                      {persistent && <StatusBadge tone="sky">Persistent</StatusBadge>}
                      {isActive && <StatusBadge tone="emerald">Active</StatusBadge>}
                      {superseded && <StatusBadge tone="slate">Superseded</StatusBadge>}
                      {isPointActive && <StatusBadge tone="violet">该时间点生效</StatusBadge>}
                      <span
                        className="ml-auto font-mono text-[10px] tabular-nums text-muted"
                        title={v.id}
                      >
                        {shortId(v.id, 8)}
                      </span>
                    </div>
                    <div
                      className={`mt-1.5 whitespace-pre-wrap break-words text-[13px] leading-relaxed ${
                        superseded ? 'text-muted line-through' : 'text-primary'
                      }`}
                    >
                      {v.content}
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] tabular-nums text-muted">
                      <span title={v.valid_from}>{formatTime(v.valid_from)}</span>
                      <span>→</span>
                      <span title={v.valid_to ?? '至今'}>
                        {v.valid_to !== null ? formatTime(v.valid_to) : '至今'}
                      </span>
                      {v.superseded_by !== null && (
                        <span className="text-tone-warning-text" title={v.superseded_by}>
                          被版本 {shortId(v.superseded_by, 8)} 替代
                        </span>
                      )}
                      {v.source_thread !== null && (
                        <span>
                          来源线程{' '}
                          <code className="font-mono" title={v.source_thread}>
                            {shortId(v.source_thread, 8)}
                          </code>
                        </span>
                      )}
                    </div>
                    <details className="mt-1 text-[10px] tabular-nums text-muted">
                      <summary className="cursor-pointer select-none">摄入时间</summary>
                      <span title={v.ingested_at}>{formatTime(v.ingested_at)}</span>
                    </details>
                  </li>
                );
              })}
            </ol>

            {pointMs !== null && (
              <div
                data-testid="memory-point-result"
                className={`mt-2 rounded-lg border px-2.5 py-1.5 text-xs tabular-nums ${
                  activeAt !== null
                    ? 'border-tone-violet-border/60 bg-tone-violet-bg text-tone-violet-text'
                    : 'border-subtle bg-elevated text-muted'
                }`}
              >
                {activeAt !== null
                  ? `时间点有效版本：v${activeAtIdx + 1} · ${activeAt.content}`
                  : '该时间点无生效版本'}
              </div>
            )}

            {/* 版本链 Diff */}
            {changedPairs.length > 0 && (
              <details
                key={`${group.entityKey}-diff-${group.authoritative ? 'auth' : 'local'}`}
                open={group.authoritative ? true : undefined}
                data-testid="memory-diff-section"
                className="mt-2 rounded-lg border border-subtle bg-inset px-2.5 py-2 text-xs"
              >
                <summary className="cursor-pointer select-none text-secondary">
                  版本链变更（{changedPairs.length} 处内容差异）
                </summary>
                <div className="mt-2 space-y-2">
                  {changedPairs.map(({ older, newer }) => (
                    <div
                      key={`${older.id}-${newer.id}`}
                      data-testid="memory-diff-row"
                      className="grid gap-2 md:grid-cols-[1fr_auto_1fr] md:items-stretch"
                    >
                      <div className="rounded-lg border border-tone-danger-border/50 bg-tone-danger-bg p-2">
                        <div className="mb-1 text-[10px] text-tone-danger-text">
                          旧版本 · 至{' '}
                          {older.valid_to !== null ? formatTime(older.valid_to) : '至今'}
                        </div>
                        <div className="whitespace-pre-wrap break-words text-tone-danger-text line-through">
                          {older.content}
                        </div>
                      </div>
                      <div className="flex items-center justify-center text-muted">
                        <ArrowRight className="h-4 w-4" aria-hidden="true" />
                      </div>
                      <div className="rounded-lg border border-tone-success-border/50 bg-tone-success-bg p-2">
                        <div className="mb-1 text-[10px] text-tone-success-text">
                          新版本 · 自 {formatTime(newer.valid_from)}
                        </div>
                        <div className="whitespace-pre-wrap break-words text-primary">
                          {newer.content}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </details>
            )}
          </div>
        );
      })}
    </div>
  );
}
