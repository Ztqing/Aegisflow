import type { ReactNode } from 'react';

/** 行内渲染：`code` 与 **bold**（可嵌套），全部输出 React 文本节点，不使用 innerHTML。 */
function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /(`[^`]+`|\*\*[^*]+\*\*)/g;
  let last = 0;
  let match: RegExpExecArray | null;
  let idx = 0;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) nodes.push(text.slice(last, match.index));
    const token = match[0];
    if (token.startsWith('`')) {
      nodes.push(
        <code
          key={`${keyPrefix}-c${idx}`}
          className="rounded bg-slate-800 px-1 py-0.5 font-mono text-[0.85em] text-sky-200"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else {
      nodes.push(
        <strong key={`${keyPrefix}-b${idx}`} className="font-semibold text-slate-50">
          {renderInline(token.slice(2, -2), `${keyPrefix}-b${idx}`)}
        </strong>,
      );
    }
    idx += 1;
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(text.slice(last));
  return nodes;
}

/** 最小安全 Markdown 块级解析：围栏代码块 / 标题 / 无序与有序列表 / 段落。 */
function renderMarkdown(content: string): ReactNode[] {
  const lines = content.replace(/\r\n?/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const line = lines[i] ?? '';
    if (line.trim() === '') {
      i += 1;
      continue;
    }

    // 围栏代码块
    if (line.trimStart().startsWith('```')) {
      const lang = line.trimStart().slice(3).trim();
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length) {
        const cur = lines[i] ?? '';
        if (cur.trimStart().startsWith('```')) {
          i += 1;
          break;
        }
        codeLines.push(cur);
        i += 1;
      }
      blocks.push(
        <div
          key={`code-${key}`}
          className="overflow-hidden rounded-lg border border-slate-800 bg-slate-950/80"
        >
          {lang !== '' && (
            <div className="border-b border-slate-800 px-3 py-1 font-mono text-[11px] text-slate-400">
              {lang}
            </div>
          )}
          <pre className="scrollbar-thin overflow-x-auto p-3 font-mono text-xs leading-relaxed text-slate-200">
            <code>{codeLines.join('\n')}</code>
          </pre>
        </div>,
      );
      key += 1;
      continue;
    }

    // 标题
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading !== null) {
      const level = (heading[1] ?? '#').length;
      const text = heading[2] ?? '';
      const cls =
        level === 1
          ? 'text-lg font-semibold'
          : level === 2
            ? 'text-base font-semibold'
            : 'text-sm font-semibold';
      blocks.push(
        <div key={`h-${key}`} className={`${cls} text-slate-50`}>
          {renderInline(text, `h-${key}`)}
        </div>,
      );
      key += 1;
      i += 1;
      continue;
    }

    // 无序列表
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i] ?? '')) {
        items.push((lines[i] ?? '').replace(/^\s*[-*+]\s+/, ''));
        i += 1;
      }
      blocks.push(
        <ul key={`ul-${key}`} className="list-disc space-y-1 pl-5 marker:text-slate-500">
          {items.map((it, n) => (
            <li key={n}>{renderInline(it, `ul-${key}-${n}`)}</li>
          ))}
        </ul>,
      );
      key += 1;
      continue;
    }

    // 有序列表
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i] ?? '')) {
        items.push((lines[i] ?? '').replace(/^\s*\d+[.)]\s+/, ''));
        i += 1;
      }
      blocks.push(
        <ol key={`ol-${key}`} className="list-decimal space-y-1 pl-5 marker:text-slate-500">
          {items.map((it, n) => (
            <li key={n}>{renderInline(it, `ol-${key}-${n}`)}</li>
          ))}
        </ol>,
      );
      key += 1;
      continue;
    }

    // 段落：合并连续普通行
    const paraLines: string[] = [];
    while (i < lines.length) {
      const cur = lines[i] ?? '';
      if (
        cur.trim() === '' ||
        cur.trimStart().startsWith('```') ||
        /^(#{1,6})\s+/.test(cur) ||
        /^\s*[-*+]\s+/.test(cur) ||
        /^\s*\d+[.)]\s+/.test(cur)
      ) {
        break;
      }
      paraLines.push(cur);
      i += 1;
    }
    blocks.push(
      <p key={`p-${key}`} className="whitespace-pre-wrap break-words leading-relaxed">
        {renderInline(paraLines.join('\n'), `p-${key}`)}
      </p>,
    );
    key += 1;
  }

  return blocks;
}

export interface MarkdownMessageProps {
  content: string;
}

/** 对话气泡内 Markdown 渲染（纯 React 节点，无 dangerouslySetInnerHTML）。 */
export function MarkdownMessage({ content }: MarkdownMessageProps) {
  return <div className="space-y-2 text-sm">{renderMarkdown(content)}</div>;
}
