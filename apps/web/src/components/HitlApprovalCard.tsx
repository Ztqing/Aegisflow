import { useEffect, useState } from 'react';
import { AlertTriangle, Loader2, ShieldAlert, ThumbsDown, ThumbsUp } from 'lucide-react';
import { useStore } from 'zustand';
import { agentStore } from '../agentStore';
import { StatusBadge } from './StatusBadge';
import { displayImpactValue, formatTime, prettyJson } from '../lib/format';
import { riskLabel, toolLabel } from '../lib/labels';

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 深比较（对象/数组/原始值），用于判断草稿 JSON 是否与 editable_args 不同。 */
function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (typeof a !== typeof b) return false;
  if (a === null || b === null) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, index) => deepEqual(item, b[index]));
  }
  if (typeof a === 'object' && typeof b === 'object') {
    const ao = a as Record<string, unknown>;
    const bo = b as Record<string, unknown>;
    const aKeys = Object.keys(ao);
    const bKeys = Object.keys(bo);
    if (aKeys.length !== bKeys.length) return false;
    return aKeys.every(
      (key) => Object.prototype.hasOwnProperty.call(bo, key) && deepEqual(ao[key], bo[key]),
    );
  }
  return false;
}

/**
 * 不可逆高危操作人工审批卡：
 * - 展示影响面 Diff（current_value / proposed_value / risk_description）
 * - JSON 参数编辑器（完整 editable_args）
 * - “批准执行”自动判定：草稿与 editable_args 深比较相同 → approve，不同 → edit（提交完整编辑后对象）
 * - “拒绝并回滚”可附原因
 */
export function HitlApprovalCard() {
  const pendingHitl = useStore(agentStore, (s) => s.pendingHitl);
  const isSubmittingHitl = useStore(agentStore, (s) => s.isSubmittingHitl);
  const isStreaming = useStore(agentStore, (s) => s.isStreaming);
  const submitHitlDecision = useStore(agentStore, (s) => s.submitHitlDecision);

  const [draft, setDraft] = useState<string>('');
  const [reason, setReason] = useState<string>('');
  const [jsonError, setJsonError] = useState<string | null>(null);

  const receivedAt = pendingHitl?.receivedAt ?? null;
  useEffect(() => {
    if (pendingHitl !== null) {
      setDraft(JSON.stringify(pendingHitl.editable_args, null, 2));
      setReason('');
      setJsonError(null);
    }
    // 仅在新的审批请求到达时重置草稿（pendingHitl.receivedAt 变化）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [receivedAt]);

  if (pendingHitl === null) return null;

  const busy = isSubmittingHitl || isStreaming;
  const diff = pendingHitl.impact_diff;

  let draftParsed: unknown = null;
  let draftParseOk = true;
  try {
    draftParsed = JSON.parse(draft);
  } catch {
    draftParseOk = false;
  }
  const hasChanges =
    draftParseOk &&
    isPlainObject(draftParsed) &&
    !deepEqual(draftParsed, pendingHitl.editable_args);

  const handleApprove = async (): Promise<void> => {
    if (busy) return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(draft);
    } catch {
      setJsonError('参数必须是合法的 JSON 对象');
      return;
    }
    if (!isPlainObject(parsed)) {
      setJsonError('参数必须是合法的 JSON 对象');
      return;
    }
    setJsonError(null);
    if (deepEqual(parsed, pendingHitl.editable_args)) {
      await submitHitlDecision('approve');
    } else {
      // edit：提交完整的编辑后参数对象（后端对原始 args 做浅合并，全量覆盖同名键）
      await submitHitlDecision('edit', parsed);
    }
  };

  const handleReject = async (): Promise<void> => {
    if (busy) return;
    const trimmedReason = reason.trim();
    await submitHitlDecision('reject', undefined, trimmedReason.length > 0 ? trimmedReason : undefined);
  };

  return (
    <section
      data-testid="hitl-approval-card"
      className="space-y-3 rounded-2xl border border-tone-danger-border/70 bg-tone-danger-bg p-4 text-sm shadow-lg"
    >
      <div className="flex flex-wrap items-center gap-2">
        <ShieldAlert className="h-5 w-5 text-tone-danger-solid" aria-hidden="true" />
        <h3 className="text-base font-semibold text-tone-danger-text">高危操作人工审批</h3>
        <StatusBadge tone="rose">{pendingHitl.risk_level}</StatusBadge>
        <StatusBadge tone="slate">不可逆高危</StatusBadge>
        <span
          className="ml-auto text-[11px] tabular-nums text-tone-danger-text"
          title={pendingHitl.receivedAt}
        >
          {formatTime(pendingHitl.receivedAt)}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-secondary">
        <span>
          工具：<span className="font-medium text-primary">{toolLabel(pendingHitl.tool)}</span>{' '}
          <code className="font-mono text-[11px] text-muted">{pendingHitl.tool}</code>
        </span>
        <span>
          风险：<span className="text-tone-danger-text">{riskLabel(pendingHitl.risk_level)}</span>
        </span>
        <span>
          事务：<code className="font-mono text-[11px] text-muted" title={pendingHitl.tx_id}>{pendingHitl.tx_id}</code>
        </span>
        <span>
          目标实体：<code className="rounded bg-elevated px-1.5 py-0.5 font-mono text-[11px] text-tone-warning-text">{diff.target_entity}</code>
        </span>
      </div>

      <div className="grid gap-3 md:grid-cols-3">
        <div className="rounded-xl border border-subtle bg-surface p-3">
          <div className="mb-1 text-[11px] font-medium text-muted">当前值 current_value</div>
          <pre className="scrollbar-thin max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-xs text-primary">
            {displayImpactValue(diff.current_value)}
          </pre>
        </div>
        <div className="rounded-xl border border-tone-warning-border/70 bg-tone-warning-bg p-3">
          <div className="mb-1 text-[11px] font-medium text-tone-warning-text">拟执行值 proposed_value</div>
          <pre className="scrollbar-thin max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-xs text-primary">
            {prettyJson(diff.proposed_value)}
          </pre>
        </div>
        <div className="rounded-xl border border-tone-danger-border/50 bg-surface p-3">
          <div className="mb-1 flex items-center gap-1 text-[11px] font-medium text-tone-danger-text">
            <AlertTriangle className="h-3 w-3" aria-hidden="true" />
            风险说明 risk_description
          </div>
          <p className="whitespace-pre-wrap break-words text-xs text-primary">
            {diff.risk_description}
          </p>
        </div>
      </div>

      <div className="space-y-1.5">
        <label htmlFor="hitl-args-editor" className="block text-xs font-medium text-secondary">
          可编辑参数 editable_args（完整 JSON 对象；修改后批准将按修改后参数执行）
        </label>
        <textarea
          id="hitl-args-editor"
          data-testid="hitl-args-editor"
          aria-label="审批参数 JSON"
          rows={Math.min(14, Math.max(5, draft.split('\n').length + 1))}
          value={draft}
          spellCheck={false}
          onChange={(ev) => {
            setDraft(ev.target.value);
            setJsonError(null);
          }}
          className="scrollbar-thin w-full resize-y rounded-xl border border-strong/70 bg-surface px-3 py-2 font-mono text-xs leading-relaxed text-primary focus:border-accent focus:outline-none"
        />
        {jsonError !== null && (
          <p role="alert" className="text-xs text-tone-danger-text" data-testid="hitl-json-error">
            {jsonError}
          </p>
        )}
        {hasChanges && jsonError === null && (
          <p className="text-[11px] text-tone-warning-text">将按修改后参数执行（edit）</p>
        )}
      </div>

      <div className="space-y-1.5">
        <label htmlFor="hitl-reject-reason" className="block text-xs font-medium text-secondary">
          拒绝原因（可选）
        </label>
        <input
          id="hitl-reject-reason"
          type="text"
          value={reason}
          onChange={(ev) => setReason(ev.target.value)}
          placeholder="例如：参数超出安全阈值，需重新评估"
          className="w-full rounded-xl border border-strong/70 bg-surface px-3 py-2 text-xs text-primary placeholder:text-muted focus:border-tone-danger-solid focus:outline-none"
        />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="hitl-approve"
          onClick={() => void handleApprove()}
          disabled={busy}
          className="inline-flex items-center gap-1.5 rounded-xl bg-tone-success-solid px-4 py-2 text-sm font-semibold text-tone-success-on-solid transition hover:bg-tone-success-solid-hover disabled:cursor-not-allowed disabled:opacity-40"
        >
          {isSubmittingHitl ? (
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          ) : (
            <ThumbsUp className="h-4 w-4" aria-hidden="true" />
          )}
          {isSubmittingHitl ? '提交中…' : '批准执行'}
          {hasChanges && !busy && (
            <span className="rounded bg-surface px-1.5 py-0.5 text-[10px] font-medium text-tone-warning-text">
              edit
            </span>
          )}
        </button>
        <button
          type="button"
          data-testid="hitl-reject"
          onClick={() => void handleReject()}
          disabled={busy}
          className="inline-flex items-center gap-1.5 rounded-xl border border-tone-danger-border/70 bg-surface px-4 py-2 text-sm font-semibold text-tone-danger-text transition hover:bg-tone-danger-border/20 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {isSubmittingHitl ? (
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          ) : (
            <ThumbsDown className="h-4 w-4" aria-hidden="true" />
          )}
          拒绝并回滚
        </button>
        {busy && (
          <span className="text-xs text-muted">
            {isSubmittingHitl ? '正在提交审批决策，等待后端恢复执行…' : '当前正在生成，请稍候…'}
          </span>
        )}
      </div>
    </section>
  );
}
