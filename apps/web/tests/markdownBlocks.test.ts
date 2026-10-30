import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  parseDelimiterRow,
  parseMarkdownBlocks,
  splitTableRow,
} from '../src/lib/markdownBlocks.ts';
import type { MarkdownBlock, TableAlign } from '../src/lib/markdownBlocks.ts';

test('splitTableRow: 标准行、无首尾管道、空单元格与裁剪', () => {
  assert.deepEqual(splitTableRow('| 步骤 | 工具 | 结果 |'), ['步骤', '工具', '结果']);
  assert.deepEqual(splitTableRow('a | b'), ['a', 'b']);
  assert.deepEqual(splitTableRow('| a |  | c |'), ['a', '', 'c']);
  assert.deepEqual(splitTableRow('| a | b |'), ['a', 'b']);
  assert.deepEqual(splitTableRow('  |  a  |  b  |  '), ['a', 'b']);
  assert.equal(splitTableRow('普通文本'), null);
  assert.equal(splitTableRow(''), null);
  assert.equal(splitTableRow('   '), null);
  assert.equal(splitTableRow('|'), null);
});

test('splitTableRow: 转义竖线与反引号代码跨度', () => {
  assert.deepEqual(splitTableRow('a \\| b | c'), ['a | b', 'c']);
  assert.deepEqual(splitTableRow('| `a|b` | c |'), ['`a|b`', 'c']);
  assert.deepEqual(splitTableRow('| `a\\|b` | c |'), ['`a|b`', 'c']);
  assert.deepEqual(splitTableRow('| `a|b` | `c|d` | e |'), ['`a|b`', '`c|d`', 'e']);
  assert.deepEqual(splitTableRow('a \\| b'), null);
  assert.deepEqual(splitTableRow('| `**x**` | a \\| b |'), ['`**x**`', 'a | b']);
  assert.deepEqual(splitTableRow('| a \\\\| b |'), ['a \\\\', 'b']);
});

test('parseDelimiterRow: 四种对齐、可选首尾管道与非法输入', () => {
  assert.deepEqual(parseDelimiterRow('|---|---|---|'), [null, null, null]);
  assert.deepEqual(parseDelimiterRow('|:---|:---:|---:|'), ['left', 'center', 'right']);
  assert.deepEqual(parseDelimiterRow('--- | :-- | --: | :-:'), [null, 'left', 'right', 'center']);
  assert.deepEqual(parseDelimiterRow('---'), [null]);
  assert.deepEqual(parseDelimiterRow('| --- |'), [null]);
  assert.deepEqual(parseDelimiterRow('| - | - |'), [null, null]);
  assert.equal(parseDelimiterRow('| --- | abc |'), null);
  assert.equal(parseDelimiterRow('| --- | |'), null);
  assert.equal(parseDelimiterRow('---x'), null);
  assert.equal(parseDelimiterRow(''), null);
  assert.equal(parseDelimiterRow('|'), null);
  assert.equal(parseDelimiterRow(':---:\\---'), null);
});

function tableBlock(content: string): Extract<MarkdownBlock, { type: 'table' }> {
  const blocks = parseMarkdownBlocks(content);
  assert.equal(blocks.length, 1);
  const block = blocks[0];
  assert.ok(block !== undefined && block.type === 'table');
  return block;
}

test('parseMarkdownBlocks: 标准 3 列表格与对齐', () => {
  const md = [
    '| 步骤 | 工具 | 结果 |',
    '|:-----|:----:|-----:|',
    '| 1 | `get_service_metrics` | 成功 |',
    '| 2 | **apply_config_patch** | 失败并回滚 |',
    '| 3 | rollback_config_patch | 补偿完成 |',
  ].join('\n');
  const block = tableBlock(md);
  assert.deepEqual(block.header, ['步骤', '工具', '结果']);
  assert.deepEqual(block.align, ['left', 'center', 'right'] as TableAlign[]);
  assert.deepEqual(block.rows, [
    ['1', '`get_service_metrics`', '成功'],
    ['2', '**apply_config_patch**', '失败并回滚'],
    ['3', 'rollback_config_patch', '补偿完成'],
  ]);
});

test('parseMarkdownBlocks: 2–4 列、无首尾管道、空单元格、列数规范化', () => {
  const two = tableBlock('a | b\n---|---:\nx | y');
  assert.deepEqual(two.header, ['a', 'b']);
  assert.deepEqual(two.align, [null, 'right']);
  assert.deepEqual(two.rows, [['x', 'y']]);

  const four = tableBlock('| a | b | c | d |\n|---|---|---|---|\n| 1 | 2 | 3 | 4 |');
  assert.deepEqual(four.header, ['a', 'b', 'c', 'd']);
  assert.deepEqual(four.rows, [['1', '2', '3', '4']]);

  const empty = tableBlock('| a |  | c |\n|---|---|---|\n|  | b |  |');
  assert.deepEqual(empty.header, ['a', '', 'c']);
  assert.deepEqual(empty.rows, [['', 'b', '']]);

  const normalized = tableBlock('| a | b |\n|---|---|\n| only |\n| 1 | 2 | 3 |\n| x | y |');
  assert.deepEqual(normalized.rows, [
    ['only', ''],
    ['1', '2'],
    ['x', 'y'],
  ]);

  const delimiterLikeRow = tableBlock('| a | b |\n|---|---|\n|---|---|\n| x | y |');
  assert.deepEqual(delimiterLikeRow.rows, [
    ['---', '---'],
    ['x', 'y'],
  ]);
});

test('parseMarkdownBlocks: 单元格内转义管道/代码跨度/行内标记与原始 HTML 原样保留', () => {
  const md = [
    '| 表达式 | 说明 | 原始 HTML |',
    '|---|---|---|',
    '| `a|b` | 管道转义 a \\| b | <img src=x onerror="alert(1)"> |',
    '| **粗体** 与 `code` | <script>alert(1)</script> | <b>raw</b> |',
  ].join('\n');
  const block = tableBlock(md);
  assert.deepEqual(block.rows, [
    ['`a|b`', '管道转义 a | b', '<img src=x onerror="alert(1)">'],
    ['**粗体** 与 `code`', '<script>alert(1)</script>', '<b>raw</b>'],
  ]);
});

test('parseMarkdownBlocks: 残缺表格降级为段落，不吞后续块', () => {
  const noDelimiter = parseMarkdownBlocks('| a | b |\n| c | d |');
  assert.deepEqual(noDelimiter, [{ type: 'paragraph', text: '| a | b |\n| c | d |' }]);

  const mismatch = parseMarkdownBlocks('| a | b |\n|---|\n| 1 | 2 |');
  assert.deepEqual(mismatch, [{ type: 'paragraph', text: '| a | b |\n|---|\n| 1 | 2 |' }]);

  const headerOnly = parseMarkdownBlocks('| a | b |');
  assert.deepEqual(headerOnly, [{ type: 'paragraph', text: '| a | b |' }]);

  const headerThenHeading = parseMarkdownBlocks('| a | b |\n## 后续标题');
  assert.deepEqual(headerThenHeading, [
    { type: 'paragraph', text: '| a | b |' },
    { type: 'heading', level: 2, text: '后续标题' },
  ]);

  const badDelimiterThenList = parseMarkdownBlocks('| a | b |\n|--x--|---|\n- item');
  assert.deepEqual(badDelimiterThenList, [
    { type: 'paragraph', text: '| a | b |\n|--x--|---|' },
    { type: 'ul', items: ['item'] },
  ]);
});

test('parseMarkdownBlocks: 表格前后无空行、表格后段落、多表与围栏隔离', () => {
  const md = [
    '前置说明：',
    '| 名称 | 值 |',
    '|---|---|',
    '| a | 1 |',
    '| b | 2 |',
    '表格后的解释段落。',
    '',
    '第二张表：',
    '| x | y |',
    '|---|---|',
    '| 1 | 2 |',
  ].join('\n');
  const blocks = parseMarkdownBlocks(md);
  assert.deepEqual(
    blocks.map((block) => block.type),
    ['paragraph', 'table', 'paragraph', 'paragraph', 'table'],
  );
  assert.equal(blocks[0]?.type === 'paragraph' ? blocks[0].text : '', '前置说明：');
  assert.equal(
    blocks[2]?.type === 'paragraph' ? blocks[2].text : '',
    '表格后的解释段落。',
  );
  assert.equal(blocks[3]?.type === 'paragraph' ? blocks[3].text : '', '第二张表：');

  const fenced = ['```markdown', '| a | b |', '|---|---|', '| 1 | 2 |', '```'].join('\n');
  assert.deepEqual(parseMarkdownBlocks(fenced), [
    { type: 'code', lang: 'markdown', lines: ['| a | b |', '|---|---|', '| 1 | 2 |'] },
  ]);
});

test('parseMarkdownBlocks: 流式半表→成表→数据行增长（无重复表）', () => {
  const headerOnly = '| 步骤 | 状态 |';
  assert.deepEqual(parseMarkdownBlocks(headerOnly), [
    { type: 'paragraph', text: headerOnly },
  ]);
  const withDelimiter = '| 步骤 | 状态 |\n|---|---|';
  const table1 = tableBlock(withDelimiter);
  assert.deepEqual(table1.rows, []);
  const oneRow = `${withDelimiter}\n| 1 | 完成 |`;
  const table2 = tableBlock(oneRow);
  assert.deepEqual(table2.header, ['步骤', '状态']);
  assert.equal(table2.rows.length, 1);
  const twoRows = `${oneRow}\n| 2 | 运行中 |`;
  const table3 = tableBlock(twoRows);
  assert.deepEqual(table3.header, table2.header);
  assert.equal(table3.rows.length, 2);
  assert.deepEqual(table3.rows[1], ['2', '运行中']);
});

test('parseMarkdownBlocks: CRLF 与旧块级行为结构一致', () => {
  const md = [
    '# 一级标题',
    '## 二级标题 **加粗**',
    '- 无序一',
    '* 无序二',
    '1. 有序一',
    '2) 有序二',
    '段落第一行',
    '段落第二行',
    '',
    '```ts',
    'const a = 1;',
    '```',
    '未闭合围栏之前',
    '```',
    'tail-1',
    'tail-2',
  ].join('\r\n');
  const blocks = parseMarkdownBlocks(md);
  assert.deepEqual(blocks, [
    { type: 'heading', level: 1, text: '一级标题' },
    { type: 'heading', level: 2, text: '二级标题 **加粗**' },
    { type: 'ul', items: ['无序一', '无序二'] },
    { type: 'ol', items: ['有序一', '有序二'] },
    { type: 'paragraph', text: '段落第一行\n段落第二行' },
    { type: 'code', lang: 'ts', lines: ['const a = 1;'] },
    { type: 'paragraph', text: '未闭合围栏之前' },
    { type: 'code', lang: '', lines: ['tail-1', 'tail-2'] },
  ]);
  assert.deepEqual(parseMarkdownBlocks(''), []);
  assert.deepEqual(parseMarkdownBlocks('\n\n  \n'), []);
});

test('parseMarkdownBlocks: 非表格管道文本仍为段落，不误识别', () => {
  assert.deepEqual(parseMarkdownBlocks('命令 a | b 是管道'), [
    { type: 'paragraph', text: '命令 a | b 是管道' },
  ]);
  assert.deepEqual(parseMarkdownBlocks('说明\n---\n后续'), [
    { type: 'paragraph', text: '说明\n---\n后续' },
  ]);
});
