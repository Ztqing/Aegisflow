import { createStore } from 'zustand/vanilla';
import type { StoreApi } from 'zustand/vanilla';
import { AegisApiError, createApiClient } from './apiClient.js';
import type { ApiClient, StreamCallOptions } from './apiClient.js';
import { isAbortError } from './sseClient.js';
import type { SseStreamSummary } from './sseClient.js';
import { EMPTY_TOKEN_STATS, isJsonObject } from './types.js';
import {
  uploadBeginPatch,
  uploadDomainChangePatch,
  uploadLocalRejectPatch,
  uploadSettlePatch,
} from './uploadLifecycle.js';
import type { UploadGate, UploadRuntime, UploadSettlement } from './uploadLifecycle.js';
import type {
  ArtifactBlob,
  ChatMessage,
  ChatStreamRequest,
  CompactedBlob,
  DomainInfo,
  EvalDomainId,
  EvalLatestRun,
  EvalRunResponse,
  ForkRequest,
  ForkOrigin,
  HitlDecisionType,
  HitlInterruptData,
  ImpactDiff,
  JsonObject,
  KnowledgeUploadResponse,
  MemoryRecord,
  MemoryTimelineResponse,
  PendingHitl,
  ResumeRequest,
  RollbackEventRecord,
  RunStatus,
  SagaStep,
  SagaTransaction,
  ServerSseEvent,
  StoreAction,
  StoreError,
  ThreadTraceSnapshot,
  TokenStats,
  ToolCallRecord,
  TraceNode,
  TraceRecord,
  UiBlockRecord,
} from './types.js';

export interface AgentState {
  // ---- SPEC §1.10 锁定字段
  activeDomain: string; // 初始 'it_ops'
  threadId: string | null; // 初始 null，收到 session_init 后绑定
  messages: ChatMessage[];
  traceNodes: TraceNode[];
  sagaSteps: SagaStep[]; // 来自 /trace，当前最近事务的权威步骤
  pendingHitl: PendingHitl | null;
  compactedBlobs: CompactedBlob[]; // 当前线程累计，按 blobId 去重
  tokenStats: TokenStats; // 最近一次 run_complete；初始 EMPTY_TOKEN_STATS
  isStreaming: boolean;

  // ---- 扩展状态（服务端缓存 + 异步反馈）
  domains: DomainInfo[];
  isLoadingDomains: boolean;
  toolCalls: ToolCallRecord[];
  uiBlocks: UiBlockRecord[];
  rollbackEvent: RollbackEventRecord | null;
  traceRecords: TraceRecord[];
  sagaTx: SagaTransaction | null;
  blobs: ArtifactBlob[];
  memories: MemoryRecord[]; // 当前 activeDomain 的全部版本（active_only=false）
  isLoadingMemory: boolean;
  selectedMemoryEntity: string | null;
  memoryTimeline: MemoryTimelineResponse | null;
  isLoadingTimeline: boolean;
  timelineLoadingEntity: string | null;
  evalRuns: EvalLatestRun[];
  evalResult: EvalRunResponse | null;
  evalUnavailable: boolean;
  isLoadingEvalHistory: boolean;
  isRunningEvaluation: boolean;
  lastUpload: KnowledgeUploadResponse | null;
  isUploadingKnowledge: boolean;
  isSubmittingHitl: boolean;
  isForking: boolean;
  isRefreshingTrace: boolean;
  forkOrigin: ForkOrigin | null; // 最近一次 Fork 的父子关系与父轨迹快照；新会话/切域清空
  runStatus: RunStatus;
  activeTxId: string | null;
  lastAsOf: string | null; // 本轮发送使用的 as_of（ISO）
  lastEventId: string | null;
  error: StoreError | null;
  activeAssistantId: string | null;
}

export interface AgentActions {
  /** 拉取 GET /domains；修正 activeDomain 为有效值后触发一次 loadMemories。并发调用只发一次。 */
  loadDomains(): Promise<void>;
  /** 切换行业场景：中止在途流 → 清空全部线程级状态 → 设置 activeDomain → loadMemories(新域)。域非法时记 INVALID_DOMAIN 错误并保持原值。 */
  setActiveDomain(domainId: string): Promise<void>;
  /** 新建会话：中止在途流 + 清空线程级状态；保留 activeDomain/domains/memories/eval 历史。 */
  resetThread(): void;
  clearError(): void;

  /** 发送一条消息并消费 SSE 直到 run_complete / hitl_interrupt / 异常结束。空串、isStreaming、pendingHitl 非空时直接返回并（后两种）记错。 */
  sendMessage(text: string, asOf?: string): Promise<void>;
  /** 提交审批决策并消费 resume SSE。pendingHitl 为空或 threadId 为空时记错返回；失败（如 409）保留卡片。 */
  submitHitlDecision(decision: HitlDecisionType, editedArgs?: JsonObject, reason?: string): Promise<void>;
  /** 主动中止当前流（不报错）；之后到达的事件因代号不匹配被丢弃。 */
  abortStream(): void;

  /** POST fork → 保存父线程标识与父轨迹快照到 forkOrigin → 切到 new_thread_id → 清空线程级运行态、保留 messages 并追加系统分隔消息 → 返回新线程 id；失败返回 null。不自动发送新消息。 */
  forkFromCheckpoint(checkpointId: string, overrideMessage?: string, overrideArgs?: JsonObject): Promise<string | null>;
  /**
   * 方案 A 的父轨迹回取：GET /trace(parentThreadId)，把权威轨迹回填到 forkOrigin.parentSnapshot
   * 的 traceRecords/sagaTx/sagaSteps/blobs（不覆盖 Fork 时刻的实时 traceNodes/toolCalls 快照，避免把父线程
   * 分叉后的新运行混入分叉点之前的快照）；失败只写入 parentTraceError，不影响当前线程。
   */
  refreshForkParentTrace(): Promise<void>;
  /** GET trace，回填 traceRecords/sagaTx/sagaSteps/blobs；并执行恢复规则 R1/R2。 */
  refreshTrace(): Promise<void>;
  /** 取 blob 原文：先查 state.blobs，未命中则 refreshTrace 后再查；仍无返回 null。 */
  fetchArtifactBlob(blobId: string): Promise<ArtifactBlob | null>;

  /** GET /memories?domain_id&active_only=false，写入 memories；过期响应（已切域）丢弃。 */
  loadMemories(domainId?: string): Promise<void>;
  /** GET /memories/{entityKey}/timeline?domain_id=activeDomain；回填 memoryTimeline、selectedMemoryEntity，并用权威 versions 替换 memories 中该 entity_key 的记录；返回 versions。 */
  fetchMemoryTimeline(entityKey: string): Promise<MemoryRecord[]>;

  /** POST multipart 上传到 activeDomain；客户端先校验 10 MiB 上限；成功写 lastUpload 并返回，失败记错返回 null。 */
  uploadKnowledge(file: Blob, filename?: string): Promise<KnowledgeUploadResponse | null>;

  /** GET /evals/latest，写 evalRuns。 */
  loadEvalLatest(): Promise<void>;
  /** POST /evals/run（默认 domain_id='all'）。成功写 evalResult 并刷新历史；503 EVAL_RUNNER_UNAVAILABLE 时写 evalUnavailable=true、evalResult=null、不写 error；其他错误记 error。 */
  runEvaluation(domainId?: EvalDomainId): Promise<EvalRunResponse | null>;
}

export type AgentStoreState = AgentState & AgentActions;
export type AgentStore = StoreApi<AgentStoreState>;

export interface AgentStoreOptions {
  fetchImpl?: typeof fetch;
}

type TerminalKind = 'run_complete' | 'hitl_interrupt';
const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
const DOMAIN_PREFERENCE: readonly string[] = ['it_ops', 'industrial_scada'];

function nowIso(): string {
  return new Date().toISOString();
}

function copyEmptyTokenStats(): TokenStats {
  return { ...EMPTY_TOKEN_STATS };
}

function errorText(err: unknown): string {
  if (err instanceof Error) return err.message;
  if (typeof err === 'string') return err;
  return '未知错误';
}

function makeError(
  action: StoreAction,
  code: string,
  message: string,
  status: number | null = null,
  detail: JsonObject | null = null,
): StoreError {
  return { action, code, message, status, detail, at: nowIso() };
}

function toStoreError(action: StoreAction, err: unknown): StoreError {
  if (err instanceof AegisApiError) {
    return {
      action,
      code: err.code,
      message: err.message,
      status: err.status,
      detail: err.detail,
      at: nowIso(),
    };
  }
  return makeError(action, 'UNKNOWN_ERROR', errorText(err));
}

/** 关闭所有流式中的气泡（无变化时返回原数组引用）。 */
function closeStreamingMessages(messages: ChatMessage[]): ChatMessage[] {
  if (!messages.some((m) => m.streaming)) return messages;
  return messages.map((m) => (m.streaming ? { ...m, streaming: false } : m));
}

function shortId(value: string): string {
  return value.length > 12 ? value.slice(0, 12) : value;
}

function blobFallbackName(file: Blob): string {
  const maybe = (file as { name?: unknown }).name;
  return typeof maybe === 'string' && maybe.length > 0 ? maybe : 'upload.txt';
}

/** 域下拉偏好顺序：it_ops → industrial_scada → 其余按 domain_id 升序。 */
export function sortDomainsByPreference(domains: DomainInfo[]): DomainInfo[] {
  const rank = (id: string): number => {
    const idx = DOMAIN_PREFERENCE.indexOf(id);
    return idx === -1 ? DOMAIN_PREFERENCE.length : idx;
  };
  return [...domains].sort((a, b) => {
    const ra = rank(a.domain_id);
    const rb = rank(b.domain_id);
    if (ra !== rb) return ra - rb;
    return a.domain_id < b.domain_id ? -1 : a.domain_id > b.domain_id ? 1 : 0;
  });
}

/** 从 /trace 的 hitl_interrupt payload 重建 HitlInterruptData（恢复规则 R1 用）。 */
function hitlFromTracePayload(payload: JsonObject): HitlInterruptData | null {
  const txId = payload.tx_id;
  const tool = payload.tool;
  const riskLevel = payload.risk_level;
  const diff = payload.impact_diff;
  const editableArgs = payload.editable_args;
  if (
    typeof txId !== 'string' ||
    typeof tool !== 'string' ||
    riskLevel !== 'IRREVERSIBLE' ||
    !isJsonObject(diff) ||
    !isJsonObject(editableArgs)
  ) {
    return null;
  }
  const targetEntity = diff.target_entity;
  const riskDescription = diff.risk_description;
  const proposedValue = diff.proposed_value;
  if (
    typeof targetEntity !== 'string' ||
    typeof riskDescription !== 'string' ||
    !isJsonObject(proposedValue) ||
    !('current_value' in diff)
  ) {
    return null;
  }
  const impactDiff: ImpactDiff = {
    target_entity: targetEntity,
    current_value: diff.current_value,
    proposed_value: proposedValue,
    risk_description: riskDescription,
  };
  return {
    tx_id: txId,
    tool,
    risk_level: 'IRREVERSIBLE',
    impact_diff: impactDiff,
    editable_args: editableArgs,
  };
}

/** 用权威 versions 替换 memories 中该 entity_key 的记录（旧 key 形式也一并清除）。 */
function mergeEntityVersions(
  memories: MemoryRecord[],
  canonicalKey: string,
  requestedKey: string,
  versions: MemoryRecord[],
): MemoryRecord[] {
  const kept = memories.filter(
    (m) => m.entity_key !== canonicalKey && m.entity_key !== requestedKey,
  );
  return [...kept, ...versions];
}

/**
 * 创建框架无关的 Agent Store（Zustand vanilla）。
 * 所有状态变更与网络访问都封装在 action 内；不依赖 React / DOM 全局对象。
 */
export function createAgentStore(
  baseUrl: string = '/api/v1',
  options: AgentStoreOptions = {},
): AgentStore {
  const api: ApiClient = createApiClient(baseUrl, { fetchImpl: options.fetchImpl });

  // ---- 闭包级运行变量（不进入 state）
  let seqCounter = 0;
  let idCounter = 0;
  let uploadCounter = 0;
  let activeAbort: AbortController | null = null;
  let activeStreamGen = 0;
  let traceReqSeq = 0;
  let memReqSeq = 0;
  let threadEpoch = 0;

  const nextSeq = (): number => {
    seqCounter += 1;
    return seqCounter;
  };
  const nextId = (prefix: string): string => {
    idCounter += 1;
    return `${prefix}_${idCounter}`;
  };

  const initialState: AgentState = {
    activeDomain: 'it_ops',
    threadId: null,
    messages: [],
    traceNodes: [],
    sagaSteps: [],
    pendingHitl: null,
    compactedBlobs: [],
    tokenStats: copyEmptyTokenStats(),
    isStreaming: false,
    domains: [],
    isLoadingDomains: false,
    toolCalls: [],
    uiBlocks: [],
    rollbackEvent: null,
    traceRecords: [],
    sagaTx: null,
    blobs: [],
    memories: [],
    isLoadingMemory: false,
    selectedMemoryEntity: null,
    memoryTimeline: null,
    isLoadingTimeline: false,
    timelineLoadingEntity: null,
    evalRuns: [],
    evalResult: null,
    evalUnavailable: false,
    isLoadingEvalHistory: false,
    isRunningEvaluation: false,
    lastUpload: null,
    isUploadingKnowledge: false,
    isSubmittingHitl: false,
    isForking: false,
    isRefreshingTrace: false,
    forkOrigin: null,
    runStatus: 'idle',
    activeTxId: null,
    lastAsOf: null,
    lastEventId: null,
    error: null,
    activeAssistantId: null,
  };

  return createStore<AgentStoreState>()((set, get) => {
    /** 取消在途流并使旧流代号失效（迟到事件会被丢弃）。 */
    const cancelActiveStream = (): void => {
      activeStreamGen += 1;
      if (activeAbort !== null) {
        try {
          activeAbort.abort();
        } catch {
          // ignore
        }
        activeAbort = null;
      }
    };

    /** 单一 SSE 事件 reducer：更新状态并按需触发后续刷新任务。 */
    const applyEvent = (
      event: ServerSseEvent,
    ): { terminal: TerminalKind | null; tasks: Promise<unknown>[] } => {
      const tasks: Promise<unknown>[] = [];
      let terminal: TerminalKind | null = null;

      set((state) => {
        const now = nowIso();
        const patch: Partial<AgentState> = {};
        if (event.id !== null) patch.lastEventId = event.id;

        switch (event.type) {
          case 'session_init': {
            const data = event.data;
            patch.threadId = data.thread_id;
            if (data.tx_id !== state.activeTxId) {
              // 新一轮事务：清空上一事务的 Saga 视图
              patch.sagaTx = null;
              patch.sagaSteps = [];
              patch.rollbackEvent = null;
            }
            patch.activeTxId = data.tx_id;
            patch.pendingHitl = null;
            patch.isStreaming = true;
            patch.runStatus = 'streaming';
            break;
          }
          case 'node_update': {
            const data = event.data;
            if (data.status === 'running') {
              const node: TraceNode = {
                id: nextId('node'),
                seq: nextSeq(),
                checkpointId: data.checkpoint_id,
                node: data.node,
                status: 'running',
                latencyMs: 0,
                receivedAt: now,
                txId: state.activeTxId,
              };
              patch.traceNodes = [...state.traceNodes, node];
              if (data.node === 'agent_planner' || data.node === 'final_responder') {
                patch.messages = closeStreamingMessages(state.messages);
                patch.activeAssistantId = null;
              }
            } else {
              let matchIdx = -1;
              for (let i = state.traceNodes.length - 1; i >= 0; i -= 1) {
                const n = state.traceNodes[i];
                if (
                  n !== undefined &&
                  n.status === 'running' &&
                  n.node === data.node &&
                  n.checkpointId === data.checkpoint_id &&
                  n.txId === state.activeTxId
                ) {
                  matchIdx = i;
                  break;
                }
              }
              if (matchIdx === -1) {
                // 容错：running 与 done 的 checkpoint_id 不一致时，退化为按 (node, tx) 匹配最近的 running
                for (let i = state.traceNodes.length - 1; i >= 0; i -= 1) {
                  const n = state.traceNodes[i];
                  if (n !== undefined && n.status === 'running' && n.node === data.node && n.txId === state.activeTxId) {
                    matchIdx = i;
                    break;
                  }
                }
              }
              if (matchIdx >= 0) {
                patch.traceNodes = state.traceNodes.map((n, i) =>
                  i === matchIdx
                    ? {
                        ...n,
                        status: 'done',
                        latencyMs: data.latency_ms,
                        // done 事件带出该节点出口的最新 checkpoint 锚点
                        checkpointId: data.checkpoint_id !== '' ? data.checkpoint_id : n.checkpointId,
                      }
                    : n,
                );
              } else {
                const node: TraceNode = {
                  id: nextId('node'),
                  seq: nextSeq(),
                  checkpointId: data.checkpoint_id,
                  node: data.node,
                  status: 'done',
                  latencyMs: data.latency_ms,
                  receivedAt: now,
                  txId: state.activeTxId,
                };
                patch.traceNodes = [...state.traceNodes, node];
              }
            }
            break;
          }
          case 'token_delta': {
            const delta = event.data.delta;
            const activeId = state.activeAssistantId;
            const hasActive =
              activeId !== null && state.messages.some((m) => m.id === activeId);
            if (!hasActive) {
              const id = nextId('msg');
              const msg: ChatMessage = {
                id,
                seq: nextSeq(),
                role: 'assistant',
                content: delta,
                threadId: state.threadId,
                txId: state.activeTxId,
                createdAt: now,
                streaming: true,
              };
              patch.messages = [...state.messages, msg];
              patch.activeAssistantId = id;
            } else {
              patch.messages = state.messages.map((m) =>
                m.id === activeId ? { ...m, content: m.content + delta, streaming: true } : m,
              );
            }
            break;
          }
          case 'tool_call': {
            const data = event.data;
            patch.messages = closeStreamingMessages(state.messages);
            patch.activeAssistantId = null;
            if (data.status === 'started') {
              const record: ToolCallRecord = {
                id: nextId('tool'),
                seq: nextSeq(),
                threadId: state.threadId,
                txId: state.activeTxId,
                tool: data.tool,
                riskLevel: data.risk_level,
                args: data.args,
                status: 'started',
                resultPreview: '',
                receivedAt: now,
              };
              patch.toolCalls = [...state.toolCalls, record];
            } else {
              // 终态按 (tool, txId) FIFO 配对最早的 started 条目；保留已记录的生效参数
              const idx = state.toolCalls.findIndex(
                (c) => c.status === 'started' && c.tool === data.tool && c.txId === state.activeTxId,
              );
              if (idx >= 0) {
                patch.toolCalls = state.toolCalls.map((c, i) =>
                  i === idx
                    ? { ...c, status: data.status, resultPreview: data.result_preview }
                    : c,
                );
              } else {
                const record: ToolCallRecord = {
                  id: nextId('tool'),
                  seq: nextSeq(),
                  threadId: state.threadId,
                  txId: state.activeTxId,
                  tool: data.tool,
                  riskLevel: data.risk_level,
                  args: data.args,
                  status: data.status,
                  resultPreview: data.result_preview,
                  receivedAt: now,
                };
                patch.toolCalls = [...state.toolCalls, record];
              }
            }
            break;
          }
          case 'context_compact': {
            const data = event.data;
            const existing = state.compactedBlobs.find((b) => b.blobId === data.blob_id);
            if (existing !== undefined) {
              patch.compactedBlobs = state.compactedBlobs.map((b) =>
                b.blobId === data.blob_id
                  ? {
                      ...b,
                      threadId: state.threadId,
                      txId: state.activeTxId,
                      tool: data.tool,
                      rawTokens: data.raw_tokens,
                      compressedTokens: data.compressed_tokens,
                      summary: data.summary,
                    }
                  : b,
              );
            } else {
              const blob: CompactedBlob = {
                blobId: data.blob_id,
                seq: nextSeq(),
                threadId: state.threadId,
                txId: state.activeTxId,
                tool: data.tool,
                rawTokens: data.raw_tokens,
                compressedTokens: data.compressed_tokens,
                summary: data.summary,
                receivedAt: now,
              };
              patch.compactedBlobs = [...state.compactedBlobs, blob];
            }
            break;
          }
          case 'hitl_interrupt': {
            const data = event.data;
            patch.pendingHitl = {
              ...data,
              threadId: state.threadId ?? '',
              receivedAt: now,
            };
            patch.messages = closeStreamingMessages(state.messages);
            patch.activeAssistantId = null;
            patch.isStreaming = false;
            patch.runStatus = 'awaiting_hitl';
            terminal = 'hitl_interrupt';
            break;
          }
          case 'saga_rollback': {
            const data = event.data;
            patch.rollbackEvent = {
              ...data,
              seq: nextSeq(),
              threadId: state.threadId,
              receivedAt: now,
            };
            if (state.sagaSteps.length > 0) {
              const statusByTool = new Map<string, string>();
              for (const step of data.steps) statusByTool.set(step.tool, step.status);
              patch.sagaSteps = state.sagaSteps.map((s) => {
                const next = statusByTool.get(s.tool_name);
                if (next === 'COMPENSATED' || next === 'COMPENSATE_FAILED') {
                  return { ...s, status: next };
                }
                return s;
              });
            }
            break;
          }
          case 'ui_block': {
            const data = event.data;
            const block: UiBlockRecord = {
              id: nextId('ui'),
              seq: nextSeq(),
              threadId: state.threadId,
              txId: state.activeTxId,
              blockType: data.block_type,
              title: data.title,
              payload: data.payload,
              receivedAt: now,
            };
            patch.uiBlocks = [...state.uiBlocks, block];
            break;
          }
          case 'run_complete': {
            const data = event.data;
            patch.tokenStats = {
              prompt_tokens: data.prompt_tokens,
              cached_tokens: data.cached_tokens,
              completion_tokens: data.completion_tokens,
              total_latency_ms: data.total_latency_ms,
            };
            patch.messages = closeStreamingMessages(state.messages);
            patch.activeAssistantId = null;
            patch.isStreaming = false;
            patch.isSubmittingHitl = false;
            patch.pendingHitl = null;
            patch.runStatus = 'completed';
            terminal = 'run_complete';
            break;
          }
          default: {
            break;
          }
        }
        return patch;
      });

      if (event.type === 'hitl_interrupt' || event.type === 'saga_rollback') {
        tasks.push(get().refreshTrace());
      } else if (event.type === 'run_complete') {
        tasks.push(get().refreshTrace(), get().loadMemories());
      }
      return { terminal, tasks };
    };

    /** 统一包裹 sendMessage / submitHitlDecision 的流消费、收尾与错误归一。 */
    const runStream = async (
      action: 'sendMessage' | 'submitHitlDecision',
      invoke: (callOptions: StreamCallOptions) => Promise<SseStreamSummary>,
    ): Promise<void> => {
      const gen = ++activeStreamGen;
      const controller = new AbortController();
      activeAbort = controller;
      const flow: { terminal: TerminalKind | null; aborted: boolean; failed: boolean } = {
        terminal: null,
        aborted: false,
        failed: false,
      };
      const tasks: Promise<unknown>[] = [];

      try {
        await invoke({
          signal: controller.signal,
          onEvent: (event) => {
            if (gen !== activeStreamGen) return 'stop';
            const result = applyEvent(event);
            for (const task of result.tasks) tasks.push(task);
            if (result.terminal !== null) {
              flow.terminal = result.terminal;
              return 'stop';
            }
            return undefined;
          },
        });
      } catch (err) {
        if (isAbortError(err) || gen !== activeStreamGen) {
          flow.aborted = true;
        } else {
          flow.failed = true;
          const cur = get();
          const keepHitl = cur.pendingHitl !== null || cur.runStatus === 'awaiting_hitl';
          set({
            error: toStoreError(action, err),
            runStatus: keepHitl ? 'awaiting_hitl' : 'failed',
            messages: closeStreamingMessages(cur.messages),
            activeAssistantId: null,
          });
          if (cur.threadId !== null) await get().refreshTrace();
        }
      } finally {
        if (gen === activeStreamGen) {
          activeAbort = null;
          const cur = get();
          const noTerminal = flow.terminal === null && !flow.aborted && !flow.failed;
          const patch: Partial<AgentState> = {
            isStreaming: false,
            isSubmittingHitl: false,
            activeAssistantId: null,
            messages: closeStreamingMessages(cur.messages),
          };
          if (noTerminal) {
            // EOF 无终态：不伪造事件，报错并读取轨迹对账（恢复规则 R1/R2 在 refreshTrace 内）
            const keepHitl = cur.pendingHitl !== null || cur.runStatus === 'awaiting_hitl';
            patch.runStatus = keepHitl ? 'awaiting_hitl' : 'failed';
            patch.error = makeError(
              action,
              'STREAM_ENDED_WITHOUT_TERMINAL',
              '事件流在收到 run_complete / hitl_interrupt 之前结束；后端可能已失败或连接中断，已尝试读取轨迹。',
            );
          }
          set(patch);
          if (noTerminal && cur.threadId !== null) await get().refreshTrace();
          if (tasks.length > 0) await Promise.allSettled(tasks);
        }
      }
    };

    const actions: AgentActions = {
      loadDomains: async () => {
        if (get().isLoadingDomains) return;
        set({ isLoadingDomains: true });
        try {
          const res = await api.listDomains();
          const domains = Array.isArray(res.domains) ? res.domains : [];
          const current = get().activeDomain;
          let activeDomain = current;
          if (domains.length > 0 && !domains.some((d) => d.domain_id === current)) {
            const sorted = sortDomainsByPreference(domains);
            const first = sorted[0];
            if (first !== undefined) activeDomain = first.domain_id;
          }
          const changed = activeDomain !== current;
          const patch: Partial<AgentState> = {
            domains,
            activeDomain,
            isLoadingDomains: false,
          };
          if (changed) {
            patch.memories = [];
            patch.memoryTimeline = null;
            patch.selectedMemoryEntity = null;
          }
          set(patch);
          await get().loadMemories(activeDomain);
        } catch (err) {
          set({ isLoadingDomains: false, error: toStoreError('loadDomains', err) });
        }
      },

      setActiveDomain: async (domainId: string) => {
        if (!get().domains.some((d) => d.domain_id === domainId)) {
          set({
            error: makeError('loadDomains', 'INVALID_DOMAIN', `未知场景：${domainId}`),
          });
          return;
        }
        cancelActiveStream();
        threadEpoch += 1;
        const previousError = get().error;
        uploadCounter += 1;
        set({
          activeDomain: domainId,
          threadId: null,
          messages: [],
          traceNodes: [],
          toolCalls: [],
          uiBlocks: [],
          compactedBlobs: [],
          rollbackEvent: null,
          traceRecords: [],
          sagaTx: null,
          sagaSteps: [],
          blobs: [],
          pendingHitl: null,
          tokenStats: copyEmptyTokenStats(),
          runStatus: 'idle',
          activeTxId: null,
          activeAssistantId: null,
          lastEventId: null,
          lastAsOf: null,
          isStreaming: false,
          isSubmittingHitl: false,
          isForking: false,
          isRefreshingTrace: false,
          forkOrigin: null,
          memories: [],
          memoryTimeline: null,
          selectedMemoryEntity: null,
          isLoadingTimeline: false,
          timelineLoadingEntity: null,
          ...uploadDomainChangePatch(previousError),
        });
        await get().loadMemories(domainId);
      },

      resetThread: () => {
        cancelActiveStream();
        threadEpoch += 1;
        set({
          threadId: null,
          messages: [],
          traceNodes: [],
          toolCalls: [],
          uiBlocks: [],
          compactedBlobs: [],
          rollbackEvent: null,
          traceRecords: [],
          sagaTx: null,
          sagaSteps: [],
          blobs: [],
          pendingHitl: null,
          tokenStats: copyEmptyTokenStats(),
          runStatus: 'idle',
          activeTxId: null,
          activeAssistantId: null,
          lastEventId: null,
          lastAsOf: null,
          isStreaming: false,
          isSubmittingHitl: false,
          isForking: false,
          isRefreshingTrace: false,
          forkOrigin: null,
        });
      },

      clearError: () => {
        set({ error: null });
      },

      sendMessage: async (text: string, asOf?: string) => {
        const trimmed = text.trim();
        if (trimmed.length === 0) return;
        let state = get();
        if (state.isStreaming || state.isSubmittingHitl) return;
        if (state.pendingHitl !== null) {
          set({
            error: makeError(
              'sendMessage',
              'HITL_PENDING',
              '当前会话有待审批的高危操作，请先在审批卡中完成处理。',
            ),
          });
          return;
        }
        if (state.activeDomain.length === 0) {
          set({ error: makeError('sendMessage', 'INVALID_DOMAIN', '当前未选择有效场景。') });
          return;
        }

        const now = nowIso();
        const userMsg: ChatMessage = {
          id: nextId('msg'),
          seq: nextSeq(),
          role: 'user',
          content: trimmed,
          threadId: state.threadId,
          txId: null,
          createdAt: now,
          streaming: false,
        };
        state = get();
        set({
          messages: [...state.messages, userMsg],
          isStreaming: true,
          runStatus: 'streaming',
          activeAssistantId: null,
          lastAsOf: asOf ?? null,
          error: null,
        });

        const body: ChatStreamRequest = {
          domain_id: state.activeDomain,
          message: trimmed,
        };
        if (state.threadId !== null) body.thread_id = state.threadId;
        if (asOf !== undefined && asOf.length > 0) body.as_of = asOf;

        await runStream('sendMessage', (callOptions) => api.chatStream(body, callOptions));
      },

      submitHitlDecision: async (
        decision: HitlDecisionType,
        editedArgs?: JsonObject,
        reason?: string,
      ) => {
        const state = get();
        if (state.pendingHitl === null || state.threadId === null) {
          set({
            error: makeError(
              'submitHitlDecision',
              'HITL_NOT_PENDING',
              '当前没有待审批的高危操作。',
            ),
          });
          return;
        }
        if (state.isStreaming || state.isSubmittingHitl) return;
        const threadId = state.threadId;
        const body: ResumeRequest = { decision, edited_args: editedArgs ?? {} };
        if (reason !== undefined && reason !== null) body.reason = reason;
        set({ isSubmittingHitl: true, error: null });
        await runStream('submitHitlDecision', (callOptions) =>
          api.resume(threadId, body, callOptions),
        );
      },

      abortStream: () => {
        cancelActiveStream();
        const cur = get();
        const keepHitl = cur.pendingHitl !== null;
        let nextStatus: RunStatus = cur.runStatus;
        if (keepHitl) nextStatus = 'awaiting_hitl';
        else if (cur.runStatus === 'streaming') nextStatus = 'interrupted';
        set({
          isStreaming: false,
          isSubmittingHitl: false,
          activeAssistantId: null,
          messages: closeStreamingMessages(cur.messages),
          runStatus: nextStatus,
        });
      },

      forkFromCheckpoint: async (
        checkpointId: string,
        overrideMessage?: string,
        overrideArgs?: JsonObject,
      ): Promise<string | null> => {
        const state = get();
        if (state.threadId === null) {
          set({
            error: makeError('forkFromCheckpoint', 'NO_ACTIVE_THREAD', '当前没有可 Fork 的会话线程。'),
          });
          return null;
        }
        if (state.isStreaming || state.isSubmittingHitl || state.isForking) return null;
        if (checkpointId.length === 0) {
          set({
            error: makeError('forkFromCheckpoint', 'INVALID_ARGUMENTS', '缺少 checkpoint_id，无法 Fork。'),
          });
          return null;
        }
        const oldThreadId = state.threadId;
        const epoch = threadEpoch;
        set({ isForking: true, error: null });
        try {
          const body: ForkRequest = { checkpoint_id: checkpointId };
          if (overrideMessage !== undefined && overrideMessage !== null && overrideMessage.length > 0) {
            body.override_message = overrideMessage;
          }
          if (overrideArgs !== undefined) body.override_args = overrideArgs;
          const res = await api.fork(oldThreadId, body);
          if (epoch !== threadEpoch || get().threadId !== oldThreadId) {
            // 请求期间线程已被重置/切域：丢弃该响应
            if (epoch === threadEpoch) set({ isForking: false });
            return null;
          }
          const newThreadId = res.new_thread_id;
          if (typeof newThreadId !== 'string' || newThreadId.length === 0) {
            set({
              error: makeError('forkFromCheckpoint', 'INVALID_RESPONSE', '后端未返回 new_thread_id。'),
              isForking: false,
            });
            return null;
          }
          const note = overrideMessage
            ? `已从检查点分叉到新线程 ${shortId(newThreadId)}（原线程 ${shortId(oldThreadId)}），并覆盖最后一条用户消息为“${overrideMessage}”。Fork 仅克隆检查点快照，不会自动重放；请在新线程输入框继续发送以推进执行。`
            : `已从检查点分叉到新线程 ${shortId(newThreadId)}（原线程 ${shortId(oldThreadId)}），未覆盖历史消息。Fork 仅克隆检查点快照，不会自动重放；请在新线程输入框继续发送以推进执行。`;
          const sysMsg: ChatMessage = {
            id: nextId('msg'),
            seq: nextSeq(),
            role: 'system',
            content: note,
            threadId: newThreadId,
            txId: null,
            createdAt: nowIso(),
            streaming: false,
          };
          set((cur) => {
            if (cur.threadId !== oldThreadId) return { isForking: false };
            const forkedAt = nowIso();
            const parentSnapshot: ThreadTraceSnapshot = {
              threadId: oldThreadId,
              capturedAt: forkedAt,
              runStatus: cur.runStatus,
              traceNodes: [...cur.traceNodes],
              traceRecords: [...cur.traceRecords],
              toolCalls: [...cur.toolCalls],
              uiBlocks: [...cur.uiBlocks],
              compactedBlobs: [...cur.compactedBlobs],
              sagaTx: cur.sagaTx,
              sagaSteps: [...cur.sagaSteps],
              blobs: [...cur.blobs],
              tokenStats: { ...cur.tokenStats },
              activeTxId: cur.activeTxId,
            };
            const forkOrigin: ForkOrigin = {
              parentThreadId: oldThreadId,
              childThreadId: newThreadId,
              checkpointId,
              forkedAt,
              parentSnapshot,
              parentSyncedAt: null,
              isRefreshingParent: false,
              parentTraceError: null,
            };
            return {
              isForking: false,
              threadId: newThreadId,
              traceNodes: [],
              toolCalls: [],
              uiBlocks: [],
              compactedBlobs: [],
              rollbackEvent: null,
              sagaTx: null,
              sagaSteps: [],
              traceRecords: [],
              blobs: [],
              pendingHitl: null,
              tokenStats: copyEmptyTokenStats(),
              runStatus: 'idle',
              activeTxId: null,
              activeAssistantId: null,
              lastEventId: null,
              lastAsOf: null,
              isStreaming: false,
              isSubmittingHitl: false,
              isRefreshingTrace: false,
              forkOrigin,
              messages: [...cur.messages, sysMsg],
            };
          });
          return newThreadId;
        } catch (err) {
          set({ isForking: false, error: toStoreError('forkFromCheckpoint', err) });
          return null;
        }
      },

      refreshForkParentTrace: async () => {
        const origin = get().forkOrigin;
        if (origin === null || origin.isRefreshingParent) return;
        const parentId = origin.parentThreadId;
        set((cur) =>
          cur.forkOrigin !== null && cur.forkOrigin.parentThreadId === parentId
            ? {
                forkOrigin: {
                  ...cur.forkOrigin,
                  isRefreshingParent: true,
                  parentTraceError: null,
                },
              }
            : {},
        );
        try {
          const res = await api.getTrace(parentId);
          set((cur) => {
            const current = cur.forkOrigin;
            if (current === null || current.parentThreadId !== parentId) return {};
            const parentSnapshot: ThreadTraceSnapshot = {
              ...current.parentSnapshot,
              traceRecords: Array.isArray(res.traces) ? res.traces : [],
              sagaTx: res.saga_tx ?? null,
              sagaSteps: Array.isArray(res.saga_steps) ? res.saga_steps : [],
              blobs: Array.isArray(res.blobs) ? res.blobs : [],
            };
            return {
              forkOrigin: {
                ...current,
                parentSnapshot,
                parentSyncedAt: nowIso(),
                isRefreshingParent: false,
                parentTraceError: null,
              },
            };
          });
        } catch (err) {
          const message = errorText(err);
          set((cur) =>
            cur.forkOrigin !== null && cur.forkOrigin.parentThreadId === parentId
              ? {
                  forkOrigin: {
                    ...cur.forkOrigin,
                    isRefreshingParent: false,
                    parentTraceError: message,
                  },
                }
              : {},
          );
        }
      },

      refreshTrace: async () => {
        const threadId = get().threadId;
        if (threadId === null) return;
        const reqSeq = ++traceReqSeq;
        set({ isRefreshingTrace: true });
        try {
          const res = await api.getTrace(threadId);
          if (reqSeq !== traceReqSeq || get().threadId !== threadId) return;
          set((state) => {
            const traces = Array.isArray(res.traces) ? res.traces : [];
            const sagaTx = res.saga_tx ?? null;
            const sagaSteps = Array.isArray(res.saga_steps) ? res.saga_steps : [];
            const blobs = Array.isArray(res.blobs) ? res.blobs : [];
            const patch: Partial<AgentState> = {
              traceRecords: traces,
              sagaTx,
              sagaSteps,
              blobs,
            };
            const now = nowIso();

            // 恢复规则 R1：流在 hitl_interrupt 投递前断开时，从轨迹重建 pendingHitl
            if (
              state.pendingHitl === null &&
              state.runStatus !== 'streaming' &&
              !state.isStreaming &&
              sagaTx !== null &&
              sagaTx.status === 'RUNNING'
            ) {
              let lastHitlIdx = -1;
              for (let i = traces.length - 1; i >= 0; i -= 1) {
                const t = traces[i];
                if (
                  t !== undefined &&
                  t.event_type === 'hitl_interrupt' &&
                  t.payload.tx_id === sagaTx.tx_id
                ) {
                  lastHitlIdx = i;
                  break;
                }
              }
              const hitlTrace = lastHitlIdx >= 0 ? traces[lastHitlIdx] : undefined;
              if (hitlTrace !== undefined) {
                const resumed = traces
                  .slice(lastHitlIdx + 1)
                  .some(
                    (t) =>
                      t.payload.tx_id === sagaTx.tx_id &&
                      t.node_name === 'tool_executor' &&
                      t.event_type === 'node_completed',
                  );
                const payload = hitlFromTracePayload(hitlTrace.payload);
                if (!resumed && payload !== null) {
                  patch.pendingHitl = {
                    ...payload,
                    threadId,
                    receivedAt: hitlTrace.created_at || now,
                  };
                  patch.runStatus = 'awaiting_hitl';
                }
              }
            }

            // 恢复规则 R2：当前事务存在 run_failed 轨迹且未完成/未在等待审批时，标记为失败
            const currentTxId = state.activeTxId;
            const nextRunStatus = patch.runStatus ?? state.runStatus;
            if (
              currentTxId !== null &&
              nextRunStatus !== 'streaming' &&
              nextRunStatus !== 'completed' &&
              nextRunStatus !== 'awaiting_hitl'
            ) {
              const hasFailed = traces.some(
                (t) => t.event_type === 'run_failed' && t.payload.tx_id === currentTxId,
              );
              if (hasFailed) patch.runStatus = 'failed';
            }
            return patch;
          });
        } catch (err) {
          if (reqSeq !== traceReqSeq || get().threadId !== threadId) return;
          set({ error: toStoreError('refreshTrace', err) });
        } finally {
          if (reqSeq === traceReqSeq) set({ isRefreshingTrace: false });
        }
      },

      fetchArtifactBlob: async (blobId: string): Promise<ArtifactBlob | null> => {
        const existing = get().blobs.find((b) => b.blob_id === blobId);
        if (existing !== undefined) return existing;
        if (get().threadId === null) return null;
        await get().refreshTrace();
        return get().blobs.find((b) => b.blob_id === blobId) ?? null;
      },

      loadMemories: async (domainId?: string) => {
        const target = domainId ?? get().activeDomain;
        if (target.length === 0) return;
        const reqSeq = ++memReqSeq;
        set({ isLoadingMemory: true });
        try {
          const res = await api.listMemories(target, false);
          if (reqSeq !== memReqSeq || get().activeDomain !== target) return;
          set({
            memories: Array.isArray(res.items) ? res.items : [],
            isLoadingMemory: false,
          });
        } catch (err) {
          if (reqSeq !== memReqSeq || get().activeDomain !== target) return;
          set({ isLoadingMemory: false, error: toStoreError('loadMemories', err) });
        } finally {
          if (reqSeq === memReqSeq) set({ isLoadingMemory: false });
        }
      },

      fetchMemoryTimeline: async (entityKey: string): Promise<MemoryRecord[]> => {
        const key = entityKey.trim();
        const domainId = get().activeDomain;
        if (key.length === 0 || domainId.length === 0) return [];
        set({ isLoadingTimeline: true, timelineLoadingEntity: key });
        try {
          const res = await api.getMemoryTimeline(key, domainId);
          if (get().activeDomain !== domainId) return [];
          const versions = Array.isArray(res.versions) ? res.versions : [];
          const canonicalKey = res.entity_key.length > 0 ? res.entity_key : key;
          set((state) => ({
            memoryTimeline: { entity_key: canonicalKey, versions },
            selectedMemoryEntity: canonicalKey,
            memories: mergeEntityVersions(state.memories, canonicalKey, key, versions),
          }));
          return versions;
        } catch (err) {
          if (get().activeDomain !== domainId) return [];
          set({ error: toStoreError('fetchMemoryTimeline', err) });
          return [];
        } finally {
          set((state) =>
            state.timelineLoadingEntity === key
              ? { isLoadingTimeline: false, timelineLoadingEntity: null }
              : {},
          );
        }
      },

      uploadKnowledge: async (
        file: Blob,
        filename?: string,
      ): Promise<KnowledgeUploadResponse | null> => {
        const domainId = get().activeDomain;
        if (get().isUploadingKnowledge) return null;
        if (domainId.length === 0) {
          uploadCounter += 1;
          set(
            uploadLocalRejectPatch(
              makeError('uploadKnowledge', 'INVALID_DOMAIN', '当前未选择有效场景。'),
            ),
          );
          return null;
        }
        if (file.size > MAX_UPLOAD_BYTES) {
          uploadCounter += 1;
          set(
            uploadLocalRejectPatch(
              makeError(
                'uploadKnowledge',
                'INVALID_ARGUMENTS',
                '文件超过 10 MiB 上限，后端会拒绝。',
              ),
            ),
          );
          return null;
        }
        const name =
          filename !== undefined && filename.length > 0 ? filename : blobFallbackName(file);
        const gate: UploadGate = { attemptId: ++uploadCounter, domainId };
        set(uploadBeginPatch());
        try {
          const res = await api.uploadKnowledge(domainId, file, name);
          const runtime: UploadRuntime = {
            latestAttemptId: uploadCounter,
            activeDomain: get().activeDomain,
          };
          const settlement: UploadSettlement = { kind: 'success', response: res };
          const patch = uploadSettlePatch(gate, runtime, settlement);
          if (patch !== null) set(patch);
          return patch !== null ? res : null;
        } catch (err) {
          const runtime: UploadRuntime = {
            latestAttemptId: uploadCounter,
            activeDomain: get().activeDomain,
          };
          const settlement: UploadSettlement = {
            kind: 'failure',
            error: toStoreError('uploadKnowledge', err),
          };
          const patch = uploadSettlePatch(gate, runtime, settlement);
          if (patch !== null) set(patch);
          return null;
        }
      },

      loadEvalLatest: async () => {
        if (get().isLoadingEvalHistory) return;
        set({ isLoadingEvalHistory: true });
        try {
          const res = await api.getEvalLatest();
          set({
            evalRuns: Array.isArray(res.runs) ? res.runs : [],
            isLoadingEvalHistory: false,
          });
        } catch (err) {
          set({ isLoadingEvalHistory: false, error: toStoreError('loadEvalLatest', err) });
        }
      },

      runEvaluation: async (domainId: EvalDomainId = 'all'): Promise<EvalRunResponse | null> => {
        if (get().isRunningEvaluation) return null;
        set({ isRunningEvaluation: true, error: null });
        try {
          const res = await api.runEval({ domain_id: domainId });
          set({ evalResult: res, evalUnavailable: false, isRunningEvaluation: false });
          await get().loadEvalLatest();
          return res;
        } catch (err) {
          if (err instanceof AegisApiError && err.code === 'EVAL_RUNNER_UNAVAILABLE') {
            // 评测执行器尚未接入（Stage 6）：不写 error、不伪造任何指标
            set({ evalResult: null, evalUnavailable: true, isRunningEvaluation: false });
            return null;
          }
          set({ isRunningEvaluation: false });
          set({ error: toStoreError('runEvaluation', err) });
          return null;
        }
      },
    };

    return { ...initialState, ...actions };
  });
}
