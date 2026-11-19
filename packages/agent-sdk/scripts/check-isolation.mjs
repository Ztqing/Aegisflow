#!/usr/bin/env node
// AegisFlow Agent SDK 隔离门禁（SPEC §1.10 / AGENTS.md 红线 4）：
// packages/agent-sdk 不得导入 react / react-dom / react-native，不得引用 window / document /
// localStorage / sessionStorage / indexedDB 等浏览器全局对象，不得依赖 react。
// 用法：node scripts/check-isolation.mjs（build 第一步执行；违规 exit 1）
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptDir = dirname(fileURLToPath(import.meta.url));
const pkgRoot = resolve(scriptDir, '..');
const srcRoot = join(pkgRoot, 'src');

const FORBIDDEN_MODULES = ['react', 'react-dom', 'react-native'];
const FORBIDDEN_IDENTIFIERS = ['window', 'document', 'localStorage', 'sessionStorage', 'indexedDB', 'React'];

/** 递归收集 src 下全部 .ts 文件。 */
function collectTsFiles(dir) {
  const out = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const st = statSync(full);
    if (st.isDirectory()) out.push(...collectTsFiles(full));
    else if (st.isFile() && full.endsWith('.ts')) out.push(full);
  }
  return out.sort();
}

/**
 * 词法扫描：把源码拆成两份等长文本（保留换行以维持行号）：
 *  - noComments：注释替换为空格，字符串保留（用于查 import 说明符）
 *  - noCommentsNoStrings：注释与字符串/模板字面量内容都替换为空格（用于查标识符）
 */
function stripSource(source) {
  let noComments = '';
  let noCommentsNoStrings = '';
  const n = source.length;
  let i = 0;
  let state = 'code'; // code | lineComment | blockComment | single | double | template
  const blank = (ch) => (ch === '\n' ? '\n' : ' ');
  while (i < n) {
    const ch = source[i];
    const next = i + 1 < n ? source[i + 1] : '';
    if (state === 'code') {
      if (ch === '/' && next === '/') {
        state = 'lineComment';
        noComments += '  ';
        noCommentsNoStrings += '  ';
        i += 2;
        continue;
      }
      if (ch === '/' && next === '*') {
        state = 'blockComment';
        noComments += '  ';
        noCommentsNoStrings += '  ';
        i += 2;
        continue;
      }
      if (ch === "'" || ch === '"' || ch === '`') {
        state = ch === "'" ? 'single' : ch === '"' ? 'double' : 'template';
        noComments += ch;
        noCommentsNoStrings += ch;
        i += 1;
        continue;
      }
      noComments += ch;
      noCommentsNoStrings += ch;
      i += 1;
      continue;
    }
    if (state === 'lineComment') {
      if (ch === '\n') {
        state = 'code';
        noComments += '\n';
        noCommentsNoStrings += '\n';
      } else {
        noComments += ' ';
        noCommentsNoStrings += ' ';
      }
      i += 1;
      continue;
    }
    if (state === 'blockComment') {
      if (ch === '*' && next === '/') {
        state = 'code';
        noComments += '  ';
        noCommentsNoStrings += '  ';
        i += 2;
        continue;
      }
      noComments += blank(ch);
      noCommentsNoStrings += blank(ch);
      i += 1;
      continue;
    }
    // 字符串 / 模板字面量
    const quote = state === 'single' ? "'" : state === 'double' ? '"' : '`';
    if (ch === '\\' && i + 1 < n) {
      noComments += ch + (next === '\n' ? '\n' : ' ');
      noCommentsNoStrings += quote === '`' ? ' ' + (next === '\n' ? '\n' : ' ') : '  ';
      i += 2;
      continue;
    }
    if (ch === quote) {
      state = 'code';
      noComments += ch;
      noCommentsNoStrings += ch;
      i += 1;
      continue;
    }
    noComments += ch;
    noCommentsNoStrings += blank(ch);
    i += 1;
  }
  return { noComments, noCommentsNoStrings };
}

function lineOf(text, index) {
  let line = 1;
  for (let i = 0; i < index && i < text.length; i += 1) if (text[i] === '\n') line += 1;
  return line;
}

const violations = [];
const files = collectTsFiles(srcRoot);

const importPattern = new RegExp(
  `(?:\\bfrom\\s+|\\bimport\\s+|\\brequire\\s*\\(\\s*|\\bimport\\s*\\(\\s*)['"](${FORBIDDEN_MODULES.join('|')})(?:\\/[^'"]*)?['"]`,
  'g',
);
const identifierPattern = new RegExp(`\\b(${FORBIDDEN_IDENTIFIERS.join('|')})\\b`, 'g');

for (const file of files) {
  const rel = relative(pkgRoot, file);
  const source = readFileSync(file, 'utf8');
  const { noComments, noCommentsNoStrings } = stripSource(source);

  for (const match of noComments.matchAll(importPattern)) {
    violations.push(`${rel}:${lineOf(noComments, match.index ?? 0)} 禁止导入 ${match[1]}: ${match[0]}`);
  }
  for (const match of noCommentsNoStrings.matchAll(identifierPattern)) {
    violations.push(
      `${rel}:${lineOf(noCommentsNoStrings, match.index ?? 0)} 禁止引用浏览器/DOM 标识符 ${match[1]}`,
    );
  }
}

// 依赖白名单：dependencies 仅允许 zustand
const pkg = JSON.parse(readFileSync(join(pkgRoot, 'package.json'), 'utf8'));
for (const dep of Object.keys(pkg.dependencies ?? {})) {
  if (dep !== 'zustand') violations.push(`package.json dependencies 只允许 zustand，发现 ${dep}`);
}
for (const dep of Object.keys(pkg.devDependencies ?? {})) {
  if (FORBIDDEN_MODULES.includes(dep)) violations.push(`package.json devDependencies 禁止 ${dep}`);
}

if (violations.length > 0) {
  console.error(`[check-isolation] FAIL：发现 ${violations.length} 处隔离违规：`);
  for (const v of violations) console.error(`  - ${v}`);
  process.exit(1);
}

console.log(`[check-isolation] PASS：扫描 ${files.length} 个 SDK 源文件，未发现 React/DOM 依赖。`);
