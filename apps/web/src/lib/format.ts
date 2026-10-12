/** 展示层格式化工具：只做格式化，不改变业务语义。 */

export function parseTimeMs(iso: string | null | undefined): number | null {
  if (iso === null || iso === undefined || iso === '') return null;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? null : t;
}

/** ISO 时间 → 本地时区完整日期时间（zh-CN，24 小时制）。 */
export function formatTime(iso: string | null | undefined): string {
  if (iso === null || iso === undefined || iso === '') return '—';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(new Date(t));
}

/** ISO 时间 → 本地 HH:mm:ss。 */
export function formatTimeShort(iso: string | null | undefined): string {
  if (iso === null || iso === undefined || iso === '') return '—';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(new Date(t));
}

/** 图表 X 轴刻度：ISO 时间显示为 HH:mm，否则原样。 */
export function formatAxisTime(value: unknown): string {
  if (typeof value === 'number' || typeof value === 'string') {
    const text = String(value);
    const t = Date.parse(text);
    if (!Number.isNaN(t)) {
      return new Intl.DateTimeFormat('zh-CN', {
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).format(new Date(t));
    }
    return text;
  }
  return String(value ?? '');
}

export function formatMs(ms: number): string {
  if (!Number.isFinite(ms)) return '—';
  if (Math.abs(ms) < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

/** ratio 取值范围 0..1；null → '—'。 */
export function formatPercent(ratio: number | null | undefined, digits: number = 1): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return '—';
  return `${(ratio * 100).toFixed(digits)}%`;
}

export function formatTokens(n: number): string {
  if (!Number.isFinite(n)) return '—';
  return n.toLocaleString('en-US');
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function shortId(id: string | null | undefined, len: number = 8): string {
  if (id === null || id === undefined || id === '') return '—';
  return id.length > len ? id.slice(0, len) : id;
}

export function prettyJson(value: unknown): string {
  try {
    const text = JSON.stringify(value, null, 2);
    return text ?? String(value);
  } catch {
    return String(value);
  }
}

/** 单行 JSON 摘要（用于表格/卡片的紧凑预览与 title）。 */
export function compactJson(value: unknown, maxLen: number = 100): string {
  let text: string;
  try {
    text = JSON.stringify(value) ?? String(value);
  } catch {
    text = String(value);
  }
  return text.length > maxLen ? `${text.slice(0, maxLen)}…` : text;
}

/**
 * 日期选择器 YYYY-MM-DD → ISO 字符串（按 UTC 00:00:00 解释）。
 * 非法日期（含 2026-02-31 这类会被 Date 自动进位的值）返回 null。
 */
export function toIsoFromDateInput(date: string): string | null {
  const trimmed = date.trim();
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(trimmed);
  if (match === null) return null;
  const parsed = new Date(`${trimmed}T00:00:00.000Z`);
  if (Number.isNaN(parsed.getTime())) return null;
  if (parsed.toISOString().slice(0, 10) !== trimmed) return null;
  return parsed.toISOString();
}

/** 影响面 current_value 的展示文本：null / undefined → 未能从上下文推断。 */
export function displayImpactValue(value: unknown): string {
  if (value === null || value === undefined) return '未能从上下文推断';
  if (typeof value === 'string') return value;
  return prettyJson(value);
}
