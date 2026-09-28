/**
 * 基于 fetch ReadableStream 的 SSE 增量解析器与连接器。
 * 不依赖任何浏览器全局对象或第三方库；仅使用标准 Fetch / TextDecoder / AbortController API。
 */

export interface ParsedSseEvent {
  id: string | null; // 最近一次合法 id 字段（Redis Stream entry id），随事件快照带出
  event: string; // 缺省 "message"
  data: string; // 多行 data: 以 "\n" 拼接后的原始字符串
}
export type SseEventHandler = (event: ParsedSseEvent) => void | 'stop';

/** 判断未知异常是否为 AbortError（DOMException 或手工构造的 Error）。 */
export function isAbortError(err: unknown): boolean {
  return (
    typeof err === 'object' &&
    err !== null &&
    'name' in err &&
    (err as { name?: unknown }).name === 'AbortError'
  );
}

/**
 * 增量 SSE 解析器：按 SSE 规范处理任意切分的文本块、CRLF / CR / LF 行结束符、
 * 多行 data 拼接、event / id 字段、注释行，以及末尾缺少空行时的防御性派发。
 */
export class SseParser {
  private buffer = '';
  private eventName = '';
  private dataLines: string[] = [];
  private lastEventId: string | null = null;
  private stopped = false;
  private readonly onEvent: SseEventHandler;

  constructor(onEvent: SseEventHandler) {
    this.onEvent = onEvent;
  }

  /** 最近一次合法 id 字段的值。 */
  get lastId(): string | null {
    return this.lastEventId;
  }

  /** 回调返回 'stop' 后为 true，此后 push / finish 不再派发任何事件。 */
  get isStopped(): boolean {
    return this.stopped;
  }

  /** 喂入任意切分的文本块；返回 'stop' 后内部停止派发并忽略后续。 */
  push(chunk: string): void {
    if (this.stopped || chunk.length === 0) return;
    this.buffer += chunk;
    this.drain(false);
  }

  /** 流结束：处理尾行，若有未派发的 data 则派发一次。 */
  finish(): void {
    if (this.stopped) {
      this.buffer = '';
      return;
    }
    this.drain(true);
    // 处理末尾没有行结束符的尾行（可能是孤立 \r 后被截断的行）
    if (!this.stopped && this.buffer.length > 0) {
      const tail = this.buffer.endsWith('\r') ? this.buffer.slice(0, -1) : this.buffer;
      this.buffer = '';
      this.processLine(tail);
    }
    // 防御代理吞掉末尾空行：仍有未派发的 dataLines 时派发一次
    if (!this.stopped && this.dataLines.length > 0) {
      this.dispatch();
    }
    this.buffer = '';
  }

  /** 从缓冲区切出完整行并逐行处理；atEnd=true 时把末尾孤立 \r 当作行结束符。 */
  private drain(atEnd: boolean): void {
    while (!this.stopped) {
      const idxLf = this.buffer.indexOf('\n');
      const idxCr = this.buffer.indexOf('\r');
      let idx: number;
      if (idxLf === -1) idx = idxCr;
      else if (idxCr === -1) idx = idxLf;
      else idx = Math.min(idxLf, idxCr);
      if (idx === -1) break;

      if (this.buffer.charAt(idx) === '\r') {
        if (idx === this.buffer.length - 1 && !atEnd) {
          // 末尾孤立 \r：可能下一块以 \n 开头，先保留
          break;
        }
        const step = this.buffer.charAt(idx + 1) === '\n' ? 2 : 1;
        const line = this.buffer.slice(0, idx);
        this.buffer = this.buffer.slice(idx + step);
        this.processLine(line);
      } else {
        const line = this.buffer.slice(0, idx);
        this.buffer = this.buffer.slice(idx + 1);
        this.processLine(line);
      }
    }
  }

  private processLine(line: string): void {
    if (this.stopped) return;
    if (line === '') {
      this.dispatch();
      return;
    }
    if (line.charAt(0) === ':') return; // 注释行

    const colon = line.indexOf(':');
    let field: string;
    let value: string;
    if (colon === -1) {
      field = line;
      value = '';
    } else {
      field = line.slice(0, colon);
      value = line.slice(colon + 1);
      if (value.charAt(0) === ' ') value = value.slice(1); // 仅去掉一个前导空格
    }

    switch (field) {
      case 'event':
        this.eventName = value;
        break;
      case 'data':
        this.dataLines.push(value);
        break;
      case 'id':
        if (!value.includes('\u0000')) this.lastEventId = value;
        break;
      default:
        // retry 与未知字段忽略
        break;
    }
  }

  private dispatch(): void {
    if (this.stopped) {
      this.eventName = '';
      this.dataLines = [];
      return;
    }
    if (this.dataLines.length === 0) {
      this.eventName = '';
      return;
    }
    const data = this.dataLines.join('\n');
    const event = this.eventName.length > 0 ? this.eventName : 'message';
    this.eventName = '';
    this.dataLines = [];
    const result = this.onEvent({ id: this.lastEventId, event, data });
    if (result === 'stop') this.stopped = true;
  }
}

export interface SseHttpErrorInfo {
  status: number;
  contentType: string;
  bodyText: string;
  retryAfter: string | null;
}
export class SseHttpError extends Error {
  readonly info: SseHttpErrorInfo;
  constructor(info: SseHttpErrorInfo) {
    super(`SSE 请求失败：HTTP ${info.status}${info.contentType ? ` (${info.contentType})` : ''}`);
    this.name = 'SseHttpError';
    this.info = info;
  }
}

export interface SseConnectOptions {
  method?: 'GET' | 'POST'; // chat/resume 固定 POST
  headers?: Record<string, string>;
  body?: string;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
  /** 仅在幂等 GET 流上 > 0；chat/resume 必须保持 0（默认 0），否则会重复发起对话/恢复 */
  maxReconnectAttempts?: number; // 默认 0
  reconnectDelayMs?: number; // 默认 500，指数退避 ×2
  onEvent: SseEventHandler;
  onReconnect?: (attempt: number, lastEventId: string | null) => void;
}
export interface SseStreamSummary {
  lastEventId: string | null;
  receivedEvents: number;
  stoppedByClient: boolean;
}

function makeAbortError(): Error {
  const err = new Error('The operation was aborted.');
  err.name = 'AbortError';
  return err;
}

function sleepWithSignal(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return Promise.reject(makeAbortError());
  return new Promise<void>((resolve, reject) => {
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(makeAbortError());
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

/**
 * POST/GET fetch 流式读取 text/event-stream；非 2xx 或非 SSE 响应抛 SseHttpError；
 * 网络错误原样抛出让调用方归一。回调返回 'stop' 时取消 reader 并返回摘要。
 */
export async function streamSse(
  url: string,
  options: SseConnectOptions,
): Promise<SseStreamSummary> {
  const fetchImpl = options.fetchImpl ?? fetch;
  const maxReconnectAttempts = Math.max(0, Math.floor(options.maxReconnectAttempts ?? 0));
  const reconnectDelayMs = Math.max(0, options.reconnectDelayMs ?? 500);
  const method = options.method ?? 'POST';

  let lastEventId: string | null = null;
  let receivedEvents = 0;
  let stoppedByClient = false;
  let attempt = 0;

  const buildHeaders = (resumeFrom: string | null): Record<string, string> => {
    const headers: Record<string, string> = { Accept: 'text/event-stream' };
    if (method === 'POST' && options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }
    if (options.headers) {
      for (const [key, value] of Object.entries(options.headers)) headers[key] = value;
    }
    if (resumeFrom !== null) {
      const hasLastEventId = Object.keys(headers).some((k) => k.toLowerCase() === 'last-event-id');
      if (!hasLastEventId) headers['Last-Event-ID'] = resumeFrom;
    }
    return headers;
  };

  for (;;) {
    const resumeFrom = attempt > 0 ? lastEventId : null;
    const headers = buildHeaders(resumeFrom);
    let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
    try {
      const response = await fetchImpl(url, {
        method,
        headers,
        body: method === 'POST' ? options.body : undefined,
        signal: options.signal,
      });
      const contentType = response.headers.get('content-type') ?? '';
      if (!response.ok || !contentType.toLowerCase().startsWith('text/event-stream')) {
        let bodyText = '';
        try {
          bodyText = await response.text();
        } catch {
          bodyText = '';
        }
        throw new SseHttpError({
          status: response.status,
          contentType,
          bodyText,
          retryAfter: response.headers.get('retry-after'),
        });
      }

      const decoder = new TextDecoder('utf-8');
      let clientStopped = false;
      // 重连后跳过已见 id 及更早的事件（Redis entry id 按 <ms>-<seq> 词法可比较）
      let skipUpTo: string | null = resumeFrom;
      const parser = new SseParser((ev) => {
        if (clientStopped) return 'stop';
        if (skipUpTo !== null && ev.id !== null) {
          if (ev.id <= skipUpTo) return;
          skipUpTo = null;
        } else if (skipUpTo !== null && ev.id === null) {
          skipUpTo = null;
        }
        receivedEvents += 1;
        if (ev.id !== null) lastEventId = ev.id;
        const result = options.onEvent(ev);
        if (result === 'stop') {
          clientStopped = true;
          stoppedByClient = true;
          return 'stop';
        }
        return undefined;
      });

      reader = response.body?.getReader() ?? null;
      if (reader === null) {
        parser.finish();
      } else {
        for (;;) {
          if (options.signal?.aborted) throw makeAbortError();
          const { done, value } = await reader.read();
          if (done) break;
          if (value) {
            parser.push(decoder.decode(value, { stream: true }));
          }
          if (clientStopped || parser.isStopped) break;
        }
        if (clientStopped || parser.isStopped) {
          try {
            await reader.cancel();
          } catch {
            // 取消失败不影响结果
          }
        } else {
          // 冲洗跨 chunk 的多字节字符，再处理尾行
          parser.push(decoder.decode());
          parser.finish();
        }
        reader = null;
      }

      if (stoppedByClient) {
        return { lastEventId, receivedEvents, stoppedByClient: true };
      }
      // 自然 EOF：非幂等 POST 不重连；幂等 GET 的续流按 Last-Event-ID 交给调用方决定
      return { lastEventId, receivedEvents, stoppedByClient: false };
    } catch (err) {
      if (reader !== null) {
        try {
          await reader.cancel();
        } catch {
          // ignore
        }
        reader = null;
      }
      if (isAbortError(err) || options.signal?.aborted) throw err;
      if (err instanceof SseHttpError) throw err; // HTTP 层拒绝不自动重试
      if (stoppedByClient) return { lastEventId, receivedEvents, stoppedByClient: true };
      if (attempt >= maxReconnectAttempts) throw err;
      attempt += 1;
      options.onReconnect?.(attempt, lastEventId);
      await sleepWithSignal(reconnectDelayMs * Math.pow(2, attempt - 1), options.signal);
    }
  }
}
