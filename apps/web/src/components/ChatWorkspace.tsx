import { useEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import {
  AlertTriangle,
  CalendarDays,
  Database,
  Loader2,
  Send,
  Sparkles,
  Square,
  X,
  XCircle,
} from 'lucide-react';
import { useStore } from 'zustand';
import type {
  ChatMessage,
  CompactedBlob,
  RollbackEventRecord,
  ToolCallRecord,
  UiBlockRecord,
} from '@aegisflow/agent-sdk';
import { agentStore } from '../agentStore';
import { ArtifactBlobModal } from './ArtifactBlobModal';
import { HitlApprovalCard } from './HitlApprovalCard';
import { MarkdownMessage } from './MarkdownMessage';
import { StatusBadge } from './StatusBadge';
import { ToolCallCard } from './ToolCallCard';
import { UiBlockCard } from './UiBlockCard';
import {
  formatPercent,
  formatTime,
  formatTimeShort,
  shortId,
  toIsoFromDateInput,
} from '../lib/format';
import {
  domainLabel,
  sagaStepLabel,
  toolLabel,
} from '../lib/labels';
import { getDemoScenarios, resolveQuickStartAsOfDate } from '../lib/demoScenarios';
import type { DemoScenarioCard } from '../lib/demoScenarios';

type FeedItem =
  | { kind: 'message'; seq: number; message: ChatMessage }
  | { kind: 'tool'; seq: number; record: ToolCallRecord }
  | { kind: 'ui'; seq: number; block: UiBlockRecord }
  | { kind: 'rollback'; seq: number; rollback: RollbackEventRecord }
  | { kind: 'blob'; seq: number; blob: CompactedBlob };

function feedKey(item: FeedItem): string {
  switch (item.kind) {
    case 'message':
      return `m-${item.message.id}`;
    case 'tool':
      return `t-${item.record.id}`;
    case 'ui':
      return `u-${item.block.id}`;
    case 'rollback':
      return `r-${item.seq}`;
    case 'blob':
      return `b-${item.blob.blobId}`;
    default:
      return 'unknown-feed-item';
  }
}

function RollbackFeedCard({ rollback }: { rollback: RollbackEventRecord }) {
  return (
    <div
      data-testid="rollback-feed-card"
      className="rounded-xl border border-tone-danger-border/70 bg-tone-danger-bg p-3 text-sm"
    >
      <div className="mb-1.5 flex items-center gap-2">
        <AlertTriangle className="h-4 w-4 text-tone-danger-solid" aria-hidden="true" />
        <span className="font-semibold text-tone-danger-text">Saga 逆序回滚</span>
        <StatusBadge tone="rose">LIFO</StatusBadge>
        <span
          className="ml-auto text-[11px] tabular-nums text-tone-danger-text"
          title={rollback.receivedAt}
        >
          {formatTime(rollback.receivedAt)}
        </span>
      </div>
      <p className="mb-2 whitespace-pre-wrap break-words text-xs text-primary">
        回滚原因：{rollback.reason}
      </p>
      {rollback.steps.length === 0 ? (
        <p className="text-xs text-tone-danger-text">无补偿步骤。</p>
      ) : (
        <ol className="space-y-1">
          {rollback.steps.map((step, index) => (
            <li
              key={`${step.tool}-${step.compensate_tool}-${index}`}
              className="flex flex-wrap items-center gap-2 rounded-lg bg-surface/70 px-2 py-1 text-xs"
            >
              <span className="tabular-nums text-muted">#{index + 1}</span>
              <span className="font-medium text-primary">{toolLabel(step.tool)}</span>
              <code className="font-mono text-[10px] text-muted">{step.tool}</code>
              <span className="text-tone-danger-text">→</span>
              <span className="text-secondary">{toolLabel(step.compensate_tool)}</span>
              <code className="font-mono text-[10px] text-muted">{step.compensate_tool}</code>
              <StatusBadge
                tone={step.status === 'COMPENSATED' ? 'emerald' : 'rose'}
                className="ml-auto"
              >
                {sagaStepLabel(step.status)}
              </StatusBadge>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function BlobPointerBadge({
  blob,
  loading,
  onOpen,
}: {
  blob: CompactedBlob;
  loading: boolean;
  onOpen: () => void;
}) {
  const ratio = blob.rawTokens > 0 ? blob.compressedTokens / blob.rawTokens : null;
  return (
    <button
      type="button"
      data-testid="blob-badge"
      onClick={onOpen}
      title="点击查看压缩原文"
      className="flex w-full flex-wrap items-center gap-2 rounded-lg border border-accent/35 bg-accent-soft px-3 py-2 text-left text-xs transition hover:border-accent/60"
    >
      {loading ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin text-accent-text" aria-hidden="true" />
      ) : (
        <Database className="h-3.5 w-3.5 text-accent-text" aria-hidden="true" />
      )}
      <span className="font-medium text-accent-text">
        上下文已压缩 · {toolLabel(blob.tool)}
      </span>
      <code className="font-mono text-[10px] text-muted">{blob.blobId}</code>
      <span className="ml-auto font-mono text-[11px] tabular-nums text-accent-text">
        {blob.rawTokens} → {blob.compressedTokens} tokens（压缩比 {formatPercent(ratio)}）
      </span>
    </button>
  );
}

/**
 * 左侧对话工作区：
 * 流式消息 Markdown、折叠工具卡、动态 UI 卡片、压缩徽章、回滚卡、HITL 审批卡与底部输入区（含 as_of）。
 * 空会话（无任何消息 / 工具 / UI 块且无待审批）时额外展示按 activeDomain 匹配的「一键试玩剧本」卡片，
 * 点击卡片与普通发送共用同一提交逻辑（尊重 as_of、待审批、流式状态与场景）。
 */
export function ChatWorkspace() {
  const messages = useStore(agentStore, (s) => s.messages);
  const toolCalls = useStore(agentStore, (s) => s.toolCalls);
  const uiBlocks = useStore(agentStore, (s) => s.uiBlocks);
  const rollbackEvent = useStore(agentStore, (s) => s.rollbackEvent);
  const compactedBlobs = useStore(agentStore, (s) => s.compactedBlobs);
  const pendingHitl = useStore(agentStore, (s) => s.pendingHitl);
  const isStreaming = useStore(agentStore, (s) => s.isStreaming);
  const isSubmittingHitl = useStore(agentStore, (s) => s.isSubmittingHitl);
  const activeDomain = useStore(agentStore, (s) => s.activeDomain);
  const forkOrigin = useStore(agentStore, (s) => s.forkOrigin);
  const lastAsOf = useStore(agentStore, (s) => s.lastAsOf);
  const runStatus = useStore(agentStore, (s) => s.runStatus);
  const blobs = useStore(agentStore, (s) => s.blobs);
  const sendMessage = useStore(agentStore, (s) => s.sendMessage);
  const abortStream = useStore(agentStore, (s) => s.abortStream);
  const fetchArtifactBlob = useStore(agentStore, (s) => s.fetchArtifactBlob);

  const [text, setText] = useState<string>('');
  const [asOfDate, setAsOfDate] = useState<string>('');
  const [asOfExpanded, setAsOfExpanded] = useState<boolean>(false);
  const [activeBlobId, setActiveBlobId] = useState<string | null>(null);
  const [blobLoadingId, setBlobLoadingId] = useState<string | null>(null);
  // 本轮每条用户消息实际携带的 as_of（用于气泡展示；消息记录本身不含 as_of 字段）
  const asOfByMessageId = useRef<Record<string, string>>({});
  const scrollRef = useRef<HTMLDivElement | null>(null);
  // 试玩卡片防超快重复点击：同步锁（store.isStreaming 也在 sendMessage 同步段立刻置位，双保险）
  const quickStartInFlight = useRef(false);
  // as_of 输入框的同步镜像：点击卡片的瞬间读取最新值，避免 React 批处理下 useState 闭包过期
  const asOfDateRef = useRef<string>('');

  const feed = useMemo<FeedItem[]>(() => {
    const items: FeedItem[] = [];
    for (const message of messages) items.push({ kind: 'message', seq: message.seq, message });
    for (const record of toolCalls) items.push({ kind: 'tool', seq: record.seq, record });
    for (const block of uiBlocks) items.push({ kind: 'ui', seq: block.seq, block });
    for (const blob of compactedBlobs) items.push({ kind: 'blob', seq: blob.seq, blob });
    if (rollbackEvent !== null) {
      items.push({ kind: 'rollback', seq: rollbackEvent.seq, rollback: rollbackEvent });
    }
    items.sort((a, b) => a.seq - b.seq);
    return items;
  }, [messages, toolCalls, uiBlocks, compactedBlobs, rollbackEvent]);

  const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant');
  const feedSignature = `${feed.length}|${messages.length}|${lastAssistant?.content.length ?? 0}|${pendingHitl?.receivedAt ?? ''}|${isStreaming ? '1' : '0'}`;

  useEffect(() => {
    const el = scrollRef.current;
    if (el !== null) el.scrollTop = el.scrollHeight;
  }, [feedSignature]);

  const asOfInvalid = asOfDate.trim() !== '' && toIsoFromDateInput(asOfDate.trim()) === null;
  const asOfPreview = asOfDate.trim() !== '' && !asOfInvalid ? toIsoFromDateInput(asOfDate.trim()) : null;
  const showAsOfControls = asOfExpanded || asOfDate.trim() !== '';
  const sendDisabled =
    text.trim() === '' || isStreaming || isSubmittingHitl || pendingHitl !== null || activeDomain === '' || asOfInvalid;

  /**
   * 统一提交入口：输入框发送与试玩卡片发送共用（尊重流式 / 审批 / as_of / 场景等全部约束）。
   * @param raw           要发送的文本
   * @param overrideAsOf  可选：本次要带入的 as_of 日期输入值（YYYY-MM-DD）。试玩卡片自动带入的
   *                      「N 天前」日期经此传入同一次提交，避免 setAsOfDate 之后的 stale closure；
   *                      不传则使用当前输入框 as_of（普通发送原行为）。
   */
  const submitPrompt = async (raw: string, overrideAsOf?: string): Promise<void> => {
    const trimmed = raw.trim();
    if (trimmed === '') return;
    const state = agentStore.getState();
    if (state.isStreaming || state.isSubmittingHitl) return;
    if (state.pendingHitl !== null) {
      // 由 store.sendMessage 记 HITL_PENDING 错误并拒绝发送（保持原有行为）
      await sendMessage(trimmed);
      return;
    }
    // 本次有效的 as_of 输入值：显式带入的优先（卡片自动日期 / 用户手填），否则为输入框最新值（同步 ref，避免过期闭包）
    const effectiveAsOfInput = overrideAsOf ?? asOfDateRef.current;
    const effectiveAsOfIso = toIsoFromDateInput(effectiveAsOfInput.trim());
    // 非法日期时与输入框发送一样拒绝提交（保留输入）
    if (effectiveAsOfInput.trim() !== '' && effectiveAsOfIso === null) return;
    const asOfIso = effectiveAsOfIso ?? undefined;
    setText('');
    const pending = sendMessage(trimmed, asOfIso);
    // sendMessage 同步段已乐观追加用户消息：记录该消息携带的 as_of
    const after = agentStore.getState().messages;
    const lastUser = [...after].reverse().find((m) => m.role === 'user');
    if (lastUser !== undefined && asOfIso !== undefined) {
      asOfByMessageId.current[lastUser.id] = asOfIso;
    }
    await pending;
    // 失败后若用户输入已被清空且流未开始，保留错误由 ErrorBanner 展示；输入允许重新输入
  };

  const handleSend = async (): Promise<void> => {
    await submitPrompt(text);
  };

  /**
   * 一键试玩卡片：直接发送卡片自带 prompt。
   * - 卡片声明了 asOfDaysAgo 且用户尚未填 as_of → 自动把日期框设为 N 天前（UTC 日期），
   *   并把同一日期对应的 ISO 传给同一次 sendMessage（一次提交生效，无 stale closure）；
   * - 用户已填有效 as_of → 尊重用户值，不改写日期框；
   * - 其它卡片 → 原行为（使用输入框当前 as_of，未填则不携带）。
   */
  const handleQuickStart = async (scenario: DemoScenarioCard): Promise<void> => {
    if (quickStartInFlight.current) return;
    const state = agentStore.getState();
    if (state.isStreaming || state.isSubmittingHitl) return;
    if (state.pendingHitl !== null) return;
    quickStartInFlight.current = true;
    try {
      // 用最新输入框值判断「是否已手填」，避免依赖可能过期的闭包
      const currentInput = asOfDateRef.current;
      const effectiveAsOf = resolveQuickStartAsOfDate({
        currentInput,
        asOfDaysAgo: scenario.asOfDaysAgo,
        nowMs: Date.now(),
      });
      if (effectiveAsOf.trim() !== currentInput.trim() && toIsoFromDateInput(effectiveAsOf.trim()) !== null) {
        // 仅在「自动带入且计算出了合法日期」时更新可见日期控件；用户手填值永不覆盖
        asOfDateRef.current = effectiveAsOf;
        setAsOfDate(effectiveAsOf);
      }
      await submitPrompt(scenario.prompt, effectiveAsOf);
    } finally {
      quickStartInFlight.current = false;
    }
  };

  const handleKeyDown = (ev: KeyboardEvent<HTMLTextAreaElement>): void => {
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.nativeEvent.isComposing) {
      ev.preventDefault();
      void handleSend();
    }
  };

  // 空会话试玩卡片：按当前 activeDomain 匹配（未知场景为空数组，不展示）
  const demoScenarios = getDemoScenarios(activeDomain);
  const showQuickStart =
    demoScenarios.length > 0 && messages.length === 0 && feed.length === 0 && pendingHitl === null;
  const quickStartDisabled =
    isStreaming || isSubmittingHitl || pendingHitl !== null || activeDomain === '' || asOfInvalid;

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
    <section className="flex h-full min-h-0 flex-col">
      {/* 消息滚动区：按 seq 合并渲染对话消息 / 工具卡 / UI 卡 / 压缩徽章 / 回滚卡 / 审批卡 */}
      <div
        ref={scrollRef}
        className="scrollbar-thin flex-1 space-y-3 overflow-y-auto px-4 py-3"
      >
        {(forkOrigin !== null || lastAsOf !== null) && (
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            {forkOrigin !== null && (
              <span
                data-testid="fork-parent-indicator"
                title={`父线程：${forkOrigin.parentThreadId}`}
                className="shrink-0 rounded-full border border-tone-violet-border/60 bg-tone-violet-bg px-2 py-0.5 text-tone-violet-text"
              >
                分叉自 {shortId(forkOrigin.parentThreadId, 12)}
              </span>
            )}
            {lastAsOf !== null && (
              <span
                className="min-w-0 truncate rounded-full border border-subtle bg-elevated px-2 py-0.5 tabular-nums text-secondary"
                title={lastAsOf}
              >
                本轮 as_of: {formatTime(lastAsOf)}（UTC ISO: {lastAsOf}）
              </span>
            )}
          </div>
        )}

        {feed.length === 0 && pendingHitl === null && (
          <div className="flex min-h-full flex-col items-center justify-center gap-2 px-6 text-center text-sm text-muted max-lg:px-3">
            <div className="text-base font-medium text-secondary">
              开始与「{domainLabel(activeDomain)}」场景对话
            </div>
            <p>
              发送一条消息后，左侧会流式展示回复、工具调用与动态图表，右侧实时显示 LangGraph
              节点轨迹与 Saga 事务栈。
            </p>

            {/* 一键试玩剧本：仅空会话显示；点击直接发送对应提示词（非仅填入输入框） */}
            {showQuickStart && (
              <section
                aria-label="一键试玩剧本"
                data-testid="quick-start-panel"
                className="mt-1 w-full max-w-2xl text-left"
              >
                <div className="mb-2 flex items-center justify-center gap-1.5 text-xs font-medium text-secondary">
                  <Sparkles className="h-3.5 w-3.5 text-accent-text" aria-hidden="true" />
                  <span>一键试玩 · 点击卡片直接发送</span>
                </div>
                <div
                  className={`grid gap-3 ${
                    demoScenarios.length === 3
                      ? 'grid-cols-1 md:grid-cols-3'
                      : 'grid-cols-1 md:grid-cols-2'
                  }`}
                >
                  {demoScenarios.map((scenario, index) => (
                    <button
                      key={scenario.id}
                      type="button"
                      data-testid="quick-start-card"
                      data-scenario-id={scenario.id}
                      data-domain={activeDomain}
                      disabled={quickStartDisabled}
                      onClick={() => void handleQuickStart(scenario)}
                      title={`发送试玩提示词：${scenario.title}`}
                      className="flex h-full w-full min-w-0 flex-col items-start gap-1.5 rounded-xl border border-subtle bg-surface p-3.5 text-left transition enabled:hover:border-strong disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <span className="flex w-full min-w-0 items-start gap-2 text-[13px] font-medium leading-5 text-primary">
                        <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-md bg-elevated font-mono text-[10px] tabular-nums text-muted">
                          {String(index + 1).padStart(2, '0')}
                        </span>
                        <span className="min-w-0">{scenario.title}</span>
                      </span>
                      <span className="text-xs font-normal leading-relaxed text-muted">
                        {scenario.description}
                      </span>
                    </button>
                  ))}
                </div>
              </section>
            )}
          </div>
        )}

        {feed.map((item) => {
          const key = feedKey(item);
          switch (item.kind) {
            case 'message': {
              const m = item.message;
              if (m.role === 'user') {
                const asOfText = asOfByMessageId.current[m.id];
                return (
                  <div key={key} className="flex justify-end">
                    <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-elevated px-4 py-2 text-sm text-primary">
                      <div className="whitespace-pre-wrap break-words">{m.content}</div>
                      <div className="mt-1 flex items-center justify-end gap-2 text-[10px] tabular-nums text-muted">
                        {asOfText !== undefined && (
                          <span className="text-accent-text">as_of: {asOfText}</span>
                        )}
                        <span title={m.createdAt}>{formatTimeShort(m.createdAt)}</span>
                      </div>
                    </div>
                  </div>
                );
              }
              if (m.role === 'system') {
                return (
                  <div
                    key={key}
                    className="mx-auto max-w-[92%] whitespace-pre-wrap break-words rounded-lg border border-tone-warning-border/60 bg-tone-warning-bg px-3 py-2 text-center text-xs text-tone-warning-text"
                  >
                    {m.content}
                  </div>
                );
              }
              return (
                <div key={key} className="flex justify-start">
                  <div className="max-w-[92%] rounded-2xl rounded-bl-sm border border-subtle bg-surface px-4 py-3 text-sm text-primary">
                    {m.content === '' && m.streaming ? (
                      <div className="flex items-center gap-2 text-xs text-muted">
                        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                        思考中…
                      </div>
                    ) : (
                      <>
                        <MarkdownMessage content={m.content} />
                        {m.streaming && (
                          <span className="streaming-caret align-baseline" aria-hidden="true" />
                        )}
                      </>
                    )}
                  </div>
                </div>
              );
            }
            case 'tool':
              return <ToolCallCard key={key} record={item.record} />;
            case 'ui':
              return <UiBlockCard key={key} block={item.block} />;
            case 'blob':
              return (
                <BlobPointerBadge
                  key={key}
                  blob={item.blob}
                  loading={blobLoadingId === item.blob.blobId}
                  onOpen={() => {
                    void handleOpenBlob(item.blob.blobId);
                  }}
                />
              );
            case 'rollback':
              return <RollbackFeedCard key={key} rollback={item.rollback} />;
            default:
              return null;
          }
        })}

        {pendingHitl !== null && <HitlApprovalCard />}
      </div>

      {/* 底部一体化 Composer：输入框 + as_of 折叠时间栏 + 内嵌发送 / 停止按钮 */}
      <div className="shrink-0 border-t border-subtle bg-canvas px-4 py-3">
        <div className="mx-auto max-w-3xl space-y-2">
          {isStreaming && (
            <div className="flex items-center gap-2 text-xs text-secondary">
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              正在生成…
            </div>
          )}
          {pendingHitl !== null && (
            <div className="flex items-center gap-2 rounded-lg border border-tone-warning-border/60 bg-tone-warning-bg px-3 py-1.5 text-xs text-tone-warning-text">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              请先在下方完成人工审批，审批期间不能发送新消息。
            </div>
          )}

          <div
            data-testid="chat-composer"
            className="mx-auto max-w-3xl rounded-xl border border-subtle bg-surface shadow-sm transition focus-within:border-strong"
          >
            <textarea
              aria-label="对话输入"
              data-testid="chat-input"
              rows={2}
              value={text}
              onChange={(ev) => setText(ev.target.value)}
              onKeyDown={handleKeyDown}
              placeholder="输入运维指令或问题…（Enter 发送，Shift+Enter 换行）"
              className="scrollbar-thin block w-full resize-none border-0 bg-transparent px-4 pb-2 pt-3 text-sm text-primary placeholder:text-muted focus:outline-none"
            />

            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-subtle px-3 py-2">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <button
                  type="button"
                  data-testid="as-of-toggle"
                  aria-expanded={showAsOfControls}
                  aria-controls="as-of-controls"
                  onClick={() => {
                    if (asOfDate.trim() !== '') {
                      document.getElementById('as-of-input')?.focus();
                      return;
                    }
                    setAsOfExpanded((value) => !value);
                  }}
                  className={`inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-xs transition ${
                    showAsOfControls
                      ? 'border-strong bg-elevated text-primary'
                      : 'border-subtle bg-surface text-secondary hover:bg-elevated hover:text-primary'
                  }`}
                >
                  <CalendarDays className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  历史时间点
                </button>

                {showAsOfControls && (
                  <div
                    id="as-of-controls"
                    className="flex min-w-0 flex-wrap items-center gap-1.5"
                  >
                    <label htmlFor="as-of-input" className="sr-only">
                      历史时间点查询 as_of（按 UTC 00:00 解释）
                    </label>
                    <input
                      id="as-of-input"
                      type="date"
                      aria-label="历史时间点查询 as_of"
                      data-testid="as-of-input"
                      value={asOfDate}
                      onChange={(ev) => {
                        asOfDateRef.current = ev.target.value;
                        setAsOfDate(ev.target.value);
                      }}
                      disabled={isStreaming}
                      className="h-8 w-[8.5rem] rounded-lg border border-subtle bg-elevated px-2 text-xs tabular-nums text-primary focus:border-strong focus:outline-none disabled:opacity-50"
                    />
                    {asOfDate !== '' && (
                      <button
                        type="button"
                        data-testid="as-of-clear"
                        aria-label="清除历史时间点"
                        onClick={() => {
                          asOfDateRef.current = '';
                          setAsOfDate('');
                          setAsOfExpanded(false);
                        }}
                        className="inline-flex h-8 items-center gap-1 rounded-lg border border-subtle px-2 text-xs text-secondary transition hover:bg-elevated hover:text-primary"
                      >
                        <X className="h-3.5 w-3.5" aria-hidden="true" />
                        清除
                      </button>
                    )}
                  </div>
                )}
              </div>

              <div className="ml-auto flex shrink-0 items-center gap-2">
                {isStreaming ? (
                  <button
                    type="button"
                    data-testid="stop-button"
                    onClick={() => abortStream()}
                    className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-tone-danger-border/70 bg-surface px-3 text-xs font-medium text-tone-danger-text transition hover:bg-tone-danger-bg"
                  >
                    <Square className="h-3.5 w-3.5" aria-hidden="true" />
                    停止
                  </button>
                ) : (
                  <button
                    type="button"
                    data-testid="send-button"
                    onClick={() => void handleSend()}
                    disabled={sendDisabled}
                    className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-accent px-3 text-xs font-medium text-accent-fg transition hover:bg-accent-strong disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    {isSubmittingHitl ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    ) : (
                      <Send className="h-3.5 w-3.5" aria-hidden="true" />
                    )}
                    {isSubmittingHitl ? '提交中…' : '发送'}
                  </button>
                )}
              </div>
            </div>

            {(asOfInvalid || asOfPreview !== null) && (
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-subtle px-3 py-1.5 text-[11px] text-muted">
                {asOfInvalid && (
                  <span className="text-tone-danger-text">
                    日期无效，请使用日期选择器（YYYY-MM-DD）
                  </span>
                )}
                {asOfPreview !== null && (
                  <span className="truncate">将发送 {asOfPreview}</span>
                )}
              </div>
            )}
          </div>

          {runStatus === 'awaiting_hitl' && pendingHitl === null && (
            <div className="flex items-center gap-2 text-xs text-tone-warning-text">
              <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
              会话正在等待人工审批，审批卡尚未同步，可稍候或刷新轨迹。
            </div>
          )}
        </div>
      </div>

      {activeBlobId !== null && (
        <ArtifactBlobModal
          blobId={activeBlobId}
          blobs={blobs}
          loading={blobLoadingId === activeBlobId}
          onClose={() => setActiveBlobId(null)}
        />
      )}
    </section>
  );
}
