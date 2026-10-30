/**
 * 受限 GFM 块级解析器（零依赖纯函数，无 DOM/React 访问）。
 * 供 MarkdownMessage.tsx 消费：围栏代码块 / 标题 / 列表 / 管道表格 / 段落。
 * 不支持 colspan/rowspan、嵌套表格、单元格内原始 HTML；残缺表格降级为段落文本。
 */

export type TableAlign = 'left' | 'center' | 'right' | null;

export type MarkdownBlock =
  | { type: 'code'; lang: string; lines: string[] }
  | { type: 'heading'; level: number; text: string }
  | { type: 'ul'; items: string[] }
  | { type: 'ol'; items: string[] }
  | { type: 'paragraph'; text: string }
  | { type: 'table'; header: string[]; align: TableAlign[]; rows: string[][] };

/**
 * 把一行表格文本切成单元格：处理 `\|` 转义、反引号代码跨度内的竖线、可选首尾管道。
 * 无法切分（不含未转义管道或没有单元格）时返回 null。
 */
export function splitTableRow(line: string): string[] | null {
  const s = line.trim();
  if (s === '') return null;
  const cells: string[] = [];
  let current = '';
  let sawPipe = false;
  let endedWithPipe = false;
  let i = 0;
  while (i < s.length) {
    const ch = s[i] ?? '';
    if (ch === '`') {
      let run = 1;
      while (i + run < s.length && s[i + run] === '`') run += 1;
      const ticks = '`'.repeat(run);
      const closing = s.indexOf(ticks, i + run);
      if (closing !== -1) {
        // 代码跨度原样保留；跨度内的 \| 按 GFM 解为字面 |，其余字符不参与分隔
        current += s.slice(i, closing + run).replace(/\\\|/g, '|');
        i = closing + run;
      } else {
        current += ticks;
        i += run;
      }
      continue;
    }
    if (ch === '\\' && i + 1 < s.length) {
      const next = s[i + 1] ?? '';
      if (next === '|') {
        current += '|';
        i += 2;
        continue;
      }
      // 其他 \x 原样保留
      current += ch + next;
      i += 2;
      continue;
    }
    if (ch === '|') {
      sawPipe = true;
      cells.push(current);
      current = '';
      if (i === s.length - 1) endedWithPipe = true;
      i += 1;
      continue;
    }
    current += ch;
    i += 1;
  }
  cells.push(current);
  if (!sawPipe) return null;
  if (s.startsWith('|')) cells.shift();
  if (endedWithPipe) cells.pop();
  if (cells.length === 0) return null;
  return cells.map((cell) => cell.trim());
}

/**
 * 判断一行是否为合法分隔行；返回对齐数组（列数不符或存在非法字符时返回 null）。
 * 对齐：`:---:` → center；`---:` → right；`:---` → left；`---` → null。
 */
export function parseDelimiterRow(line: string): TableAlign[] | null {
  let s = line.trim();
  if (s === '' || !s.includes('-') || !/^[\s|:\-]+$/.test(s)) return null;
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  const rawCells = s.split('|');
  const align: TableAlign[] = [];
  for (const raw of rawCells) {
    const cell = raw.trim();
    if (!/^:?-+:?$/.test(cell)) return null;
    if (cell.startsWith(':') && cell.endsWith(':')) align.push('center');
    else if (cell.endsWith(':')) align.push('right');
    else if (cell.startsWith(':')) align.push('left');
    else align.push(null);
  }
  return align.length > 0 ? align : null;
}

const HEADING_RE = /^(#{1,6})\s+(.*)$/;
const UL_RE = /^\s*[-*+]\s+/;
const OL_RE = /^\s*\d+[.)]\s+/;

function isTableStart(lines: readonly string[], index: number): boolean {
  const headerLine = lines[index];
  const delimiterLine = lines[index + 1];
  if (headerLine === undefined || delimiterLine === undefined) return false;
  const header = splitTableRow(headerLine);
  if (header === null) return false;
  const align = parseDelimiterRow(delimiterLine);
  return align !== null && align.length === header.length;
}

/** 把 Markdown 文本解析为块级 AST（单次线性扫描，无正则回溯风险）。 */
export function parseMarkdownBlocks(content: string): MarkdownBlock[] {
  const lines = content.replace(/\r\n?/g, '\n').split('\n');
  const blocks: MarkdownBlock[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? '';
    if (line.trim() === '') {
      i += 1;
      continue;
    }

    // 1) 围栏代码块（最高优先级；围栏内文本永不参与表格识别）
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
      blocks.push({ type: 'code', lang, lines: codeLines });
      continue;
    }

    // 2) 标题
    const heading = HEADING_RE.exec(line);
    if (heading !== null) {
      blocks.push({
        type: 'heading',
        level: (heading[1] ?? '#').length,
        text: heading[2] ?? '',
      });
      i += 1;
      continue;
    }

    // 3) 无序列表
    if (UL_RE.test(line)) {
      const items: string[] = [];
      while (i < lines.length && UL_RE.test(lines[i] ?? '')) {
        items.push((lines[i] ?? '').replace(UL_RE, ''));
        i += 1;
      }
      blocks.push({ type: 'ul', items });
      continue;
    }

    // 4) 有序列表
    if (OL_RE.test(line)) {
      const items: string[] = [];
      while (i < lines.length && OL_RE.test(lines[i] ?? '')) {
        items.push((lines[i] ?? '').replace(OL_RE, ''));
        i += 1;
      }
      blocks.push({ type: 'ol', items });
      continue;
    }

    // 5) 管道表格（表头行 + 合法分隔行且列数一致）
    if (isTableStart(lines, i)) {
      const header = splitTableRow(line) ?? [];
      const align = parseDelimiterRow(lines[i + 1] ?? '') ?? header.map(() => null);
      const rows: string[][] = [];
      let j = i + 2;
      while (j < lines.length) {
        const cur = lines[j] ?? '';
        if (cur.trim() === '') break;
        if (cur.trimStart().startsWith('```')) break;
        if (HEADING_RE.test(cur)) break;
        if (UL_RE.test(cur) || OL_RE.test(cur)) break;
        const cells = splitTableRow(cur);
        if (cells === null) break;
        rows.push(header.map((_, col) => cells[col] ?? ''));
        j += 1;
      }
      blocks.push({ type: 'table', header, align, rows });
      i = j;
      continue;
    }

    // 6) 段落：合并连续普通行；遇到空行/围栏/标题/列表/表格起点即停
    const paraLines: string[] = [];
    while (i < lines.length) {
      const cur = lines[i] ?? '';
      if (cur.trim() === '') break;
      if (cur.trimStart().startsWith('```')) break;
      if (HEADING_RE.test(cur)) break;
      if (UL_RE.test(cur) || OL_RE.test(cur)) break;
      if (isTableStart(lines, i)) break;
      paraLines.push(cur);
      i += 1;
    }
    blocks.push({ type: 'paragraph', text: paraLines.join('\n') });
  }
  return blocks;
}
