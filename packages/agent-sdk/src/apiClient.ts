import {
  SSE_EVENT_TYPES,
  isJsonObject,
  type ChatStreamRequest,
  type DomainsResponse,
  type EvalLatestResponse,
  type EvalRunRequest,
  type EvalRunResponse,
  type ForkRequest,
  type ForkResponse,
  type JsonObject,
  type KnowledgeUploadResponse,
  type MemoryListResponse,
  type MemoryTimelineResponse,
  type ResumeRequest,
  type RiskLevel,
  type ServerSseEvent,
  type SseEventMap,
  type SseEventType,
  type ToolCallStatus,
  type TraceResponse,
} from './types.js';
import {
  SseHttpError,
  isAbortError,
  streamSse,
  type ParsedSseEvent,
  type SseStreamSummary,
} from './sseClient.js';

export interface ApiClientOptions {
  fetchImpl?: typeof fetch;
}

/** 统一的 API 错误：非流式与流式错误均可归一为 {code, message, status, detail, retryAfterSec}。 */
export class AegisApiError extends Error {
  readonly code: string;
  readonly status: number | null;
  readonly detail: JsonObject | null;
  readonly retryAfterSec: number | null;
  constructor(
    code: string,
    message: string,
    status: number | null = null,
    detail: JsonObject | null = null,
    retryAfterSec: number | null = null,
  ) {
    super(message);
    this.name = 'AegisApiError';
    this.code = code;
    this.status = status;
    this.detail = detail;
    this.retryAfterSec = retryAfterSec;
  }
}

export interface StreamCallOptions {
  signal?: AbortSignal;
  onEvent: (event: ServerSseEvent) => void | 'stop';
}

export interface ApiClient {
  readonly baseUrl: string;
  listDomains(): Promise<DomainsResponse>;
  chatStream(body: ChatStreamRequest, options: StreamCallOptions): Promise<SseStreamSummary>;
  resume(threadId: string, body: ResumeRequest, options: StreamCallOptions): Promise<SseStreamSummary>;
  fork(threadId: string, body: ForkRequest): Promise<ForkResponse>;
  getTrace(threadId: string): Promise<TraceResponse>;
  listMemories(domainId: string, activeOnly?: boolean): Promise<MemoryListResponse>;
  getMemoryTimeline(entityKey: string, domainId: string): Promise<MemoryTimelineResponse>;
  uploadKnowledge(domainId: string, file: Blob, filename: string): Promise<KnowledgeUploadResponse>;
  runEval(body: EvalRunRequest): Promise<EvalRunResponse>;
  getEvalLatest(): Promise<EvalLatestResponse>;
}

function errorText(err: unknown): string {
  if (err instanceof Error) return err.message;
  if (typeof err === 'string') return err;
  return '未知错误';
}

function parseRetryHeader(value: string | null): number | null {
  if (value === null || value.trim() === '') return null;
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

/** 将非 2xx 响应体（{code,message,detail}）解析为 AegisApiError；解析失败回退 HTTP_<status>。 */
function buildHttpError(bodyText: string, status: number, retryAfterHeader: string | null): AegisApiError {
  let code = `HTTP_${status}`;
  let message = bodyText.slice(0, 300) || `HTTP ${status}`;
  let detail: JsonObject | null = null;
  let retryAfterSec: number | null = parseRetryHeader(retryAfterHeader);
  try {
    const parsed: unknown = JSON.parse(bodyText);
    if (isJsonObject(parsed)) {
      if (typeof parsed.code === 'string' && parsed.code.length > 0) code = parsed.code;
      if (typeof parsed.message === 'string' && parsed.message.length > 0) message = parsed.message;
      if (isJsonObject(parsed.detail)) detail = parsed.detail;
      const detailRetry = detail === null ? undefined : detail.retry_after_sec;
      if (retryAfterSec === null && typeof detailRetry === 'number' && Number.isFinite(detailRetry)) {
        retryAfterSec = detailRetry;
      }
    }
  } catch {
    // 非 JSON 响应体：使用回退值
  }
  return new AegisApiError(code, message, status, detail, retryAfterSec);
}

function isSseEventType(value: string): value is SseEventType {
  return (SSE_EVENT_TYPES as readonly string[]).includes(value);
}

function isRiskLevel(value: unknown): value is RiskLevel {
  return value === 'READ' || value === 'WRITE_REVERSIBLE' || value === 'IRREVERSIBLE';
}

function isToolCallStatus(value: unknown): value is ToolCallStatus {
  return value === 'started' || value === 'succeeded' || value === 'failed';
}

function protocolError(type: string, message: string, raw: string): AegisApiError {
  return new AegisApiError('STREAM_PROTOCOL_ERROR', message, null, {
    event: type,
    raw: raw.slice(0, 200),
  });
}

/**
 * 将一条已解析的 SSE 事件解码为 ServerSseEvent：
 * - 未知 event 类型忽略（返回 null，前向兼容）
 * - JSON.parse 失败或 data 非对象 / 缺少契约字段 → 抛 STREAM_PROTOCOL_ERROR
 */
function decodeKnownEvent(parsed: ParsedSseEvent): ServerSseEvent | null {
  if (!isSseEventType(parsed.event)) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(parsed.data);
  } catch {
    throw protocolError(parsed.event, `SSE 事件 ${parsed.event} 的 data 不是合法 JSON`, parsed.data);
  }
  if (!isJsonObject(raw)) {
    throw protocolError(parsed.event, `SSE 事件 ${parsed.event} 的 data 不是 JSON 对象`, parsed.data);
  }
  const id = parsed.id;
  switch (parsed.event) {
    case 'session_init': {
      if (
        typeof raw.thread_id !== 'string' ||
        typeof raw.tx_id !== 'string' ||
        typeof raw.domain_id !== 'string'
      ) {
        throw protocolError(parsed.event, 'SSE 事件 session_init 字段不完整', parsed.data);
      }
      return { id, type: 'session_init', data: raw as unknown as SseEventMap['session_init'] };
    }
    case 'node_update': {
      if (
        typeof raw.checkpoint_id !== 'string' ||
        typeof raw.node !== 'string' ||
        (raw.status !== 'running' && raw.status !== 'done') ||
        typeof raw.latency_ms !== 'number'
      ) {
        throw protocolError(parsed.event, 'SSE 事件 node_update 字段不完整', parsed.data);
      }
      return { id, type: 'node_update', data: raw as unknown as SseEventMap['node_update'] };
    }
    case 'token_delta': {
      if (typeof raw.delta !== 'string') {
        throw protocolError(parsed.event, 'SSE 事件 token_delta 缺少 delta 字符串', parsed.data);
      }
      return { id, type: 'token_delta', data: raw as unknown as SseEventMap['token_delta'] };
    }
    case 'tool_call': {
      if (
        typeof raw.tool !== 'string' ||
        !isRiskLevel(raw.risk_level) ||
        !isJsonObject(raw.args) ||
        !isToolCallStatus(raw.status) ||
        typeof raw.result_preview !== 'string'
      ) {
        throw protocolError(parsed.event, 'SSE 事件 tool_call 字段不完整', parsed.data);
      }
      return { id, type: 'tool_call', data: raw as unknown as SseEventMap['tool_call'] };
    }
    case 'context_compact': {
      if (
        typeof raw.blob_id !== 'string' ||
        typeof raw.tool !== 'string' ||
        typeof raw.raw_tokens !== 'number' ||
        typeof raw.compressed_tokens !== 'number' ||
        typeof raw.summary !== 'string'
      ) {
        throw protocolError(parsed.event, 'SSE 事件 context_compact 字段不完整', parsed.data);
      }
      return { id, type: 'context_compact', data: raw as unknown as SseEventMap['context_compact'] };
    }
    case 'hitl_interrupt': {
      if (
        typeof raw.tx_id !== 'string' ||
        typeof raw.tool !== 'string' ||
        raw.risk_level !== 'IRREVERSIBLE' ||
        !isJsonObject(raw.impact_diff) ||
        !isJsonObject(raw.editable_args)
      ) {
        throw protocolError(parsed.event, 'SSE 事件 hitl_interrupt 字段不完整', parsed.data);
      }
      const diff = raw.impact_diff;
      if (
        typeof diff.target_entity !== 'string' ||
        typeof diff.risk_description !== 'string' ||
        !isJsonObject(diff.proposed_value) ||
        !('current_value' in diff)
      ) {
        throw protocolError(parsed.event, 'SSE 事件 hitl_interrupt.impact_diff 字段不完整', parsed.data);
      }
      return { id, type: 'hitl_interrupt', data: raw as unknown as SseEventMap['hitl_interrupt'] };
    }
    case 'saga_rollback': {
      if (typeof raw.tx_id !== 'string' || typeof raw.reason !== 'string' || !Array.isArray(raw.steps)) {
        throw protocolError(parsed.event, 'SSE 事件 saga_rollback 字段不完整', parsed.data);
      }
      const stepsOk = raw.steps.every(
        (step) =>
          isJsonObject(step) &&
          typeof step.tool === 'string' &&
          typeof step.compensate_tool === 'string' &&
          (step.status === 'COMPENSATED' || step.status === 'COMPENSATE_FAILED'),
      );
      if (!stepsOk) {
        throw protocolError(parsed.event, 'SSE 事件 saga_rollback.steps 字段不完整', parsed.data);
      }
      return { id, type: 'saga_rollback', data: raw as unknown as SseEventMap['saga_rollback'] };
    }
    case 'ui_block': {
      if (
        typeof raw.block_type !== 'string' ||
        typeof raw.title !== 'string' ||
        !isJsonObject(raw.payload)
      ) {
        throw protocolError(parsed.event, 'SSE 事件 ui_block 字段不完整', parsed.data);
      }
      return { id, type: 'ui_block', data: raw as unknown as SseEventMap['ui_block'] };
    }
    case 'run_complete': {
      if (
        typeof raw.prompt_tokens !== 'number' ||
        typeof raw.cached_tokens !== 'number' ||
        typeof raw.completion_tokens !== 'number' ||
        typeof raw.total_latency_ms !== 'number'
      ) {
        throw protocolError(parsed.event, 'SSE 事件 run_complete 字段不完整', parsed.data);
      }
      return { id, type: 'run_complete', data: raw as unknown as SseEventMap['run_complete'] };
    }
    default:
      return null;
  }
}

/**
 * 创建 REST / SSE 客户端。baseUrl 默认 '/api/v1'（浏览器走同源 Vite/Nginx 代理）；
 * Node/Tauri 可直接传绝对地址。
 */
export function createApiClient(baseUrl: string = '/api/v1', options: ApiClientOptions = {}): ApiClient {
  const normalizedBase = baseUrl.replace(/\/+$/, '') || '/api/v1';
  const fetchImpl = options.fetchImpl ?? fetch;

  async function doFetch(url: string, init: RequestInit): Promise<Response> {
    try {
      return await fetchImpl(url, init);
    } catch (err) {
      if (isAbortError(err)) throw err;
      throw new AegisApiError('NETWORK_ERROR', `网络请求失败：${errorText(err)}`, null, null, null);
    }
  }

  async function readText(response: Response): Promise<string> {
    try {
      return await response.text();
    } catch (err) {
      if (isAbortError(err)) throw err;
      throw new AegisApiError('NETWORK_ERROR', `读取响应失败：${errorText(err)}`, null, null, null);
    }
  }

  async function parseJsonBody<T>(text: string, status: number): Promise<T> {
    try {
      const parsed: unknown = JSON.parse(text);
      return parsed as T;
    } catch {
      throw new AegisApiError(
        'INVALID_RESPONSE',
        `后端响应不是合法 JSON（HTTP ${status}）`,
        status,
        null,
        null,
      );
    }
  }

  async function requestJson<T>(method: 'GET' | 'POST', path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = { Accept: 'application/json' };
    const init: RequestInit = { method, headers };
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    const response = await doFetch(`${normalizedBase}${path}`, init);
    const text = await readText(response);
    if (!response.ok) throw buildHttpError(text, response.status, response.headers.get('retry-after'));
    return parseJsonBody<T>(text, response.status);
  }

  async function postSse(
    path: string,
    body: unknown,
    callOptions: StreamCallOptions,
  ): Promise<SseStreamSummary> {
    try {
      return await streamSse(`${normalizedBase}${path}`, {
        method: 'POST',
        headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: callOptions.signal,
        fetchImpl,
        // 非幂等 POST：断线后绝不自动重发（否则会重复发起一轮对话 / 重复 resume）
        maxReconnectAttempts: 0,
        onEvent: (ev: ParsedSseEvent) => {
          const typed = decodeKnownEvent(ev);
          if (typed === null) return undefined;
          return callOptions.onEvent(typed);
        },
      });
    } catch (err) {
      if (isAbortError(err) || err instanceof AegisApiError) throw err;
      if (err instanceof SseHttpError) {
        throw buildHttpError(err.info.bodyText, err.info.status, err.info.retryAfter);
      }
      throw new AegisApiError('NETWORK_ERROR', `SSE 连接失败：${errorText(err)}`, null, null, null);
    }
  }

  return {
    baseUrl: normalizedBase,

    listDomains(): Promise<DomainsResponse> {
      return requestJson<DomainsResponse>('GET', '/domains');
    },

    chatStream(body: ChatStreamRequest, callOptions: StreamCallOptions): Promise<SseStreamSummary> {
      return postSse('/chat/stream', body, callOptions);
    },

    resume(
      threadId: string,
      body: ResumeRequest,
      callOptions: StreamCallOptions,
    ): Promise<SseStreamSummary> {
      return postSse(`/chat/${encodeURIComponent(threadId)}/resume`, body, callOptions);
    },

    fork(threadId: string, body: ForkRequest): Promise<ForkResponse> {
      return requestJson<ForkResponse>('POST', `/chat/${encodeURIComponent(threadId)}/fork`, body);
    },

    getTrace(threadId: string): Promise<TraceResponse> {
      return requestJson<TraceResponse>('GET', `/threads/${encodeURIComponent(threadId)}/trace`);
    },

    listMemories(domainId: string, activeOnly: boolean = false): Promise<MemoryListResponse> {
      const query = `domain_id=${encodeURIComponent(domainId)}&active_only=${activeOnly ? 'true' : 'false'}`;
      return requestJson<MemoryListResponse>('GET', `/memories?${query}`);
    },

    getMemoryTimeline(entityKey: string, domainId: string): Promise<MemoryTimelineResponse> {
      const path = `/memories/${encodeURIComponent(entityKey)}/timeline?domain_id=${encodeURIComponent(domainId)}`;
      return requestJson<MemoryTimelineResponse>('GET', path);
    },

    async uploadKnowledge(
      domainId: string,
      file: Blob,
      filename: string,
    ): Promise<KnowledgeUploadResponse> {
      const form = new FormData();
      form.append('domain_id', domainId);
      form.append('file', file, filename);
      const headers: Record<string, string> = { Accept: 'application/json' };
      // 不手写 Content-Type，让 fetch 生成 multipart boundary
      const response = await doFetch(`${normalizedBase}/knowledge/upload`, {
        method: 'POST',
        headers,
        body: form,
      });
      const text = await readText(response);
      if (!response.ok) throw buildHttpError(text, response.status, response.headers.get('retry-after'));
      return parseJsonBody<KnowledgeUploadResponse>(text, response.status);
    },

    runEval(body: EvalRunRequest): Promise<EvalRunResponse> {
      return requestJson<EvalRunResponse>('POST', '/evals/run', body);
    },

    getEvalLatest(): Promise<EvalLatestResponse> {
      return requestJson<EvalLatestResponse>('GET', '/evals/latest');
    },
  };
}
