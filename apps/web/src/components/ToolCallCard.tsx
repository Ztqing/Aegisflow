import { useState } from 'react';
import { CheckCircle2, ChevronDown, ChevronRight, Loader2, Wrench, XCircle } from 'lucide-react';
import type { ToolCallRecord } from '@aegisflow/agent-sdk';
import { prettyJson } from '../lib/format';
import { riskLabel, riskTone, toolLabel } from '../lib/labels';
import { StatusBadge } from './StatusBadge';

export interface ToolCallCardProps {
  record: ToolCallRecord;
  defaultOpen?: boolean;
}

/** 折叠式工具调用卡片：工具名、风险徽章、状态、参数与结果预览。 */
export function ToolCallCard({ record, defaultOpen = false }: ToolCallCardProps) {
  const [open, setOpen] = useState<boolean>(defaultOpen);
  const running = record.status === 'started';
  const succeeded = record.status === 'succeeded';

  return (
    <div
      data-testid="tool-call-card"
      className="rounded-xl border border-subtle bg-surface text-sm"
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-elevated/60"
      >
        {open ? (
          <ChevronDown className="h-4 w-4 shrink-0 text-muted" aria-hidden="true" />
        ) : (
          <ChevronRight className="h-4 w-4 shrink-0 text-muted" aria-hidden="true" />
        )}
        <Wrench className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden="true" />
        <span className="font-medium text-primary">{toolLabel(record.tool)}</span>
        <code className="truncate font-mono text-[11px] text-muted">{record.tool}</code>
        <StatusBadge tone={riskTone(record.riskLevel)}>{riskLabel(record.riskLevel)}</StatusBadge>
        <span className="ml-auto flex shrink-0 items-center gap-1.5 text-[11px]">
          {running && (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin text-accent-text" aria-hidden="true" />
              <span className="text-accent-text">执行中</span>
            </>
          )}
          {succeeded && (
            <>
              <CheckCircle2 className="h-3.5 w-3.5 text-tone-success-solid" aria-hidden="true" />
              <span className="text-tone-success-text">成功</span>
            </>
          )}
          {!running && !succeeded && (
            <>
              <XCircle className="h-3.5 w-3.5 text-tone-danger-solid" aria-hidden="true" />
              <span className="text-tone-danger-text">失败</span>
            </>
          )}
        </span>
      </button>

      {open && (
        <div className="space-y-2 border-t border-subtle px-3 py-2 text-xs">
          <div>
            <div className="mb-1 flex items-center gap-2 text-muted">
              <span>调用参数 args</span>
              <span className="text-muted">
                risk_level: {record.riskLevel}
              </span>
            </div>
            <pre className="scrollbar-thin max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-inset p-2 font-mono text-[11px] text-primary">
              {prettyJson(record.args)}
            </pre>
          </div>
          <div>
            <div className="mb-1 text-muted">
              {running ? '等待执行结果…' : '结果预览 result_preview'}
            </div>
            {running ? (
              <div className="rounded-lg border border-dashed border-strong/60 px-2 py-1.5 text-muted">
                工具正在执行，暂无结果预览。
              </div>
            ) : (
              <pre className="scrollbar-thin max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-inset p-2 font-mono text-[11px] text-primary">
                {record.resultPreview === '' ? '（无结果预览）' : record.resultPreview}
              </pre>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
