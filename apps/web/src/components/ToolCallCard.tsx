import { useState } from 'react';
import { CheckCircle2, ChevronDown, ChevronRight, Loader2, Wrench, XCircle } from 'lucide-react';
import type { ToolCallRecord } from '@aegisflow/agent-sdk';
import { StatusBadge } from './StatusBadge';
import { prettyJson } from '../lib/format';
import { riskLabel, riskTone, toolLabel } from '../lib/labels';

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
      className="rounded-xl border border-slate-800 bg-slate-900/60 text-sm"
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full items-center gap-2 px-3 py-2 text-left"
      >
        {open ? (
          <ChevronDown className="h-4 w-4 shrink-0 text-slate-500" aria-hidden="true" />
        ) : (
          <ChevronRight className="h-4 w-4 shrink-0 text-slate-500" aria-hidden="true" />
        )}
        <Wrench className="h-3.5 w-3.5 shrink-0 text-slate-400" aria-hidden="true" />
        <span className="font-medium text-slate-200">{toolLabel(record.tool)}</span>
        <code className="truncate font-mono text-[11px] text-slate-500">{record.tool}</code>
        <StatusBadge tone={riskTone(record.riskLevel)}>{riskLabel(record.riskLevel)}</StatusBadge>
        <span className="ml-auto flex shrink-0 items-center gap-1.5 text-[11px]">
          {running && (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-300" aria-hidden="true" />
              <span className="text-sky-300">执行中</span>
            </>
          )}
          {succeeded && (
            <>
              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
              <span className="text-emerald-300">成功</span>
            </>
          )}
          {!running && !succeeded && (
            <>
              <XCircle className="h-3.5 w-3.5 text-rose-400" aria-hidden="true" />
              <span className="text-rose-300">失败</span>
            </>
          )}
        </span>
      </button>

      {open && (
        <div className="space-y-2 border-t border-slate-800 px-3 py-2 text-xs">
          <div>
            <div className="mb-1 flex items-center gap-2 text-slate-400">
              <span>调用参数 args</span>
              <span className="text-slate-600">risk_level: {record.riskLevel}</span>
            </div>
            <pre className="scrollbar-thin max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-slate-950/70 p-2 font-mono text-[11px] text-slate-200">
              {prettyJson(record.args)}
            </pre>
          </div>
          <div>
            <div className="mb-1 text-slate-400">
              {running ? '等待执行结果…' : '结果预览 result_preview'}
            </div>
            {running ? (
              <div className="rounded-lg border border-dashed border-slate-800 px-2 py-1.5 text-slate-500">
                工具正在执行，暂无结果预览。
              </div>
            ) : (
              <pre className="scrollbar-thin max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-950/70 p-2 font-mono text-[11px] text-slate-200">
                {record.resultPreview === '' ? '（无结果预览）' : record.resultPreview}
              </pre>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
