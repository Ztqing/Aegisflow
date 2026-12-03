import type { ReactNode } from 'react';
import { parseMarkdownBlocks } from '../lib/markdownBlocks';
import type { TableAlign } from '../lib/markdownBlocks';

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
          className="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em] text-accent-text"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else {
      nodes.push(
        <strong key={`${keyPrefix}-b${idx}`} className="font-semibold text-primary">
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

function alignClass(align: TableAlign | undefined): string {
  switch (align) {
    case 'center':
      return 'text-center';
    case 'right':
      return 'text-right';
    case 'left':
      return 'text-left';
    default:
      return '';
  }
}

/** 最小安全 Markdown 渲染：块级 AST 由 markdownBlocks 解析，本组件只做 AST → React 节点映射。 */
function renderMarkdown(content: string): ReactNode[] {
  const blocks = parseMarkdownBlocks(content);
  return blocks.map((block, key) => {
    switch (block.type) {
      case 'code':
        return (
          <div
            key={`code-${key}`}
            className="overflow-hidden rounded-lg border border-subtle bg-inset"
          >
            {block.lang !== '' && (
              <div className="border-b border-subtle bg-elevated px-3 py-1 font-mono text-[11px] text-muted">
                {block.lang}
              </div>
            )}
            <pre className="scrollbar-thin overflow-x-auto p-3 font-mono text-xs leading-relaxed text-primary">
              <code>{block.lines.join('\n')}</code>
            </pre>
          </div>
        );
      case 'heading': {
        const cls =
          block.level === 1
            ? 'text-lg font-semibold'
            : block.level === 2
              ? 'text-base font-semibold'
              : 'text-sm font-semibold';
        return (
          <div key={`h-${key}`} className={`${cls} text-primary`}>
            {renderInline(block.text, `h-${key}`)}
          </div>
        );
      }
      case 'ul':
        return (
          <ul key={`ul-${key}`} className="list-disc space-y-1 pl-5 marker:text-muted">
            {block.items.map((it, n) => (
              <li key={n}>{renderInline(it, `ul-${key}-${n}`)}</li>
            ))}
          </ul>
        );
      case 'ol':
        return (
          <ol key={`ol-${key}`} className="list-decimal space-y-1 pl-5 marker:text-muted">
            {block.items.map((it, n) => (
              <li key={n}>{renderInline(it, `ol-${key}-${n}`)}</li>
            ))}
          </ol>
        );
      case 'table':
        return (
          <div key={`table-${key}`} className="scrollbar-thin -mx-1 overflow-x-auto px-1">
            <table className="w-full border-collapse text-left text-xs tabular-nums">
              <thead>
                <tr className="bg-elevated">
                  {block.header.map((cell, i) => (
                    <th
                      key={i}
                      className={`border-b border-strong/60 px-2 py-1.5 font-semibold text-primary ${alignClass(block.align[i])}`}
                    >
                      {renderInline(cell, `th-${key}-${i}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {block.rows.map((row, r) => (
                  <tr key={r} className="even:bg-inset">
                    {row.map((cell, c) => (
                      <td
                        key={c}
                        className={`border-b border-subtle px-2 py-1.5 align-top text-secondary ${alignClass(block.align[c])}`}
                      >
                        {renderInline(cell, `td-${key}-${r}-${c}`)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
      case 'paragraph':
      default:
        return (
          <p key={`p-${key}`} className="whitespace-pre-wrap break-words leading-relaxed">
            {renderInline(block.text, `p-${key}`)}
          </p>
        );
    }
  });
}

export interface MarkdownMessageProps {
  content: string;
}

/** 对话气泡内 Markdown 渲染（纯 React 节点，无 dangerouslySetInnerHTML）。 */
export function MarkdownMessage({ content }: MarkdownMessageProps) {
  return <div className="space-y-2 text-sm">{renderMarkdown(content)}</div>;
}
