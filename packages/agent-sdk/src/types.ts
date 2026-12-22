// ============================================================================ 基础
export const SSE_EVENT_TYPES = [
  'session_init',
  'node_update',
  'token_delta',
  'tool_call',
  'context_compact',
  'hitl_interrupt',
  'saga_rollback',
  'ui_block',
  'run_complete',
] as const;
export type SseEventType = (typeof SSE_EVENT_TYPES)[number];
export type JsonObject = Record<string, unknown>;
export type RiskLevel = 'READ' | 'WRITE_REVERSIBLE' | 'IRREVERSIBLE';

/** 判断未知值是否为普通 JSON 对象（非 null、非数组）。 */
export function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

// ============================================================================ 9 种 SSE 事件 data（与 backend/app/api/chat.py、core/stream.py、tests/backend_support.py 逐字段一致）
export interface SessionInitData {
  thread_id: string;
  tx_id: string; // uuid
  domain_id: string;
}
export interface NodeUpdateData {
  checkpoint_id: string; // 可能为 ""（runtime 缺失时）→ Fork 按钮禁用
  node: string;
  status: 'running' | 'done';
  latency_ms: number; // running 时为 0；done 时为节点耗时
}
export interface TokenDeltaData {
  delta: string;
}
export type ToolCallStatus = 'started' | 'succeeded' | 'failed';
export interface ToolCallData {
  tool: string;
  risk_level: RiskLevel;
  args: JsonObject;
  status: ToolCallStatus;
  result_preview: string; // 后端最多 300 字符 + "…"
}
export interface ContextCompactData {
  blob_id: string; // "blob_" + 8 位 hex
  tool: string;
  raw_tokens: number;
  compressed_tokens: number;
  summary: string;
}
export interface ImpactDiff {
  target_entity: string;
  current_value: unknown; // 从最近一次工具结果推断，可能为 null 或任意 JSON
  proposed_value: JsonObject;
  risk_description: string;
}
export interface HitlInterruptData {
  tx_id: string;
  tool: string;
  risk_level: 'IRREVERSIBLE';
  impact_diff: ImpactDiff;
  editable_args: JsonObject; // 模型原始待执行参数；该事件没有 args 字段
}
export type SagaCompensationStatus = 'COMPENSATED' | 'COMPENSATE_FAILED';
export interface SagaRollbackStep {
  tool: string;
  compensate_tool: string;
  status: SagaCompensationStatus;
}
export interface SagaRollbackData {
  tx_id: string;
  reason: string;
  steps: SagaRollbackStep[]; // 已按补偿执行顺序（step_order DESC）排列
}
export type UiBlockType = 'metric_chart' | 'alert_card';
export interface MetricChartThreshold {
  value: number;
  label: string;
  color: string;
}
export type MetricSample = Record<string, string | number | null>;
export interface MetricChartPayload {
  x_key: string; // 实测为 "ts"
  series: MetricSample[];
  y_keys: string[];
  units?: Record<string, string>;
  highlight?: Record<string, number>; // it_ops: 各指标最大值
  thresholds?: Record<string, MetricChartThreshold[]>; // industrial_scada: 告警阈值/设计极限
  [key: string]: unknown;
}
export interface UiBlockData {
  block_type: UiBlockType;
  title: string;
  payload: JsonObject; // metric_chart 时按 MetricChartPayload 读取
}
export interface RunCompleteData {
  prompt_tokens: number;
  cached_tokens: number;
  completion_tokens: number;
  total_latency_ms: number;
}

export interface SseEventMap {
  session_init: SessionInitData;
  node_update: NodeUpdateData;
  token_delta: TokenDeltaData;
  tool_call: ToolCallData;
  context_compact: ContextCompactData;
  hitl_interrupt: HitlInterruptData;
  saga_rollback: SagaRollbackData;
  ui_block: UiBlockData;
  run_complete: RunCompleteData;
}
export type ServerSseEvent = {
  [K in SseEventType]: { id: string | null; type: K; data: SseEventMap[K] };
}[SseEventType];

// ============================================================================ REST 契约
export interface ToolPolicy {
  tool_name: string;
  domain_id: string;
  risk_level: RiskLevel;
  preconditions: string[];
  compensate_tool: string | null;
  compensate_arg_map: Record<string, string>;
  timeout_sec: number;
  max_retries: number;
}
export interface DomainInfo {
  domain_id: string;
  display_name: string;
  description: string;
  tools: ToolPolicy[];
}
export interface DomainsResponse {
  domains: DomainInfo[];
}

export interface ChatStreamRequest {
  thread_id?: string | null;
  domain_id: string;
  message: string;
  as_of?: string | null; // ISO 8601；date-only 选择器转 UTC 00:00:00Z 后发送
}
export type HitlDecisionType = 'approve' | 'edit' | 'reject';
export interface ResumeRequest {
  decision: HitlDecisionType;
  edited_args?: JsonObject; // edit 时为合并进原始参数的键值；approve/reject 传 {}
  reason?: string | null;
}
export interface ForkRequest {
  checkpoint_id: string;
  override_message?: string | null;
  override_args?: JsonObject;
}
export interface ForkResponse {
  new_thread_id: string;
}

// ---- /threads/{thread_id}/trace（字段名对照 backend/app/api/chat.py:502-561）
export type TraceEventType =
  | 'node_started'
  | 'node_completed'
  | 'tool_call'
  | 'context_compact'
  | 'ui_block'
  | 'hitl_interrupt'
  | 'run_complete'
  | 'run_failed';
export interface TraceRecord {
  trace_id: number;
  thread_id: string;
  checkpoint_id: string | null;
  node_name: string;
  event_type: TraceEventType | string;
  payload: JsonObject; // 已是解析后的对象（不是 payload_json）；含 tx_id
  latency_ms: number;
  prompt_tokens: number;
  cached_tokens: number;
  completion_tokens: number;
  created_at: string;
}
export type SagaTransactionStatus =
  | 'RUNNING'
  | 'COMMITTED'
  | 'COMPENSATING'
  | 'ROLLED_BACK'
  | 'FAILED'
  | string;
export interface SagaTransaction {
  tx_id: string;
  thread_id: string;
  domain_id: string;
  status: SagaTransactionStatus;
  error_message: string | null; // ROLLED_BACK/FAILED 时为原因文本
  created_at: string;
  updated_at: string;
}
export type SagaStepStatus = 'EXECUTED' | 'COMPENSATED' | 'COMPENSATE_FAILED';
export interface SagaStep {
  step_id: number;
  tx_id: string;
  step_order: number;
  tool_name: string;
  args: JsonObject;
  result: JsonObject | null;
  compensate_tool: string | null;
  compensate_args: JsonObject | null;
  status: SagaStepStatus;
  executed_at: string;
}
export interface ArtifactBlob {
  blob_id: string;
  thread_id: string;
  source_tool: string;
  summary_text: string;
  raw_content: string;
  raw_tokens: number;
  compressed_tokens: number;
  created_at: string;
}
export interface TraceResponse {
  traces: TraceRecord[];
  saga_tx: SagaTransaction | null; // 仅线程“最近一次”事务（按 created_at DESC, tx_id DESC）
  saga_steps: SagaStep[]; // 仅属于 saga_tx，按 step_order ASC, step_id ASC
  blobs: ArtifactBlob[]; // 该线程全部 artifact_blobs，按 created_at ASC, blob_id ASC
}

// ---- 双时态记忆（backend/app/core/memory/schemas.py MemoryRecord）
export type Volatility = 'PERSISTENT' | 'EVOLVING';
export interface MemoryRecord {
  id: string;
  domain_id: string;
  entity_key: string;
  volatility: Volatility;
  content: string;
  valid_from: string;
  valid_to: string | null; // null = 当前有效
  ingested_at: string;
  superseded_by: string | null; // 替代它的新版本 id
  source_thread: string | null;
}
export interface MemoryListResponse {
  items: MemoryRecord[];
}
export interface MemoryTimelineResponse {
  entity_key: string; // 后端规范化后的 key
  versions: MemoryRecord[]; // valid_from 升序
}

// ---- 知识库
export interface KnowledgeUploadResponse {
  doc_id: string;
  chunks_count: number;
}

// ---- 离线评测（metrics 的键由 Stage 6 runner 定义，前端不得硬编码 5 个键或补值）
export type EvalDomainId = 'all' | 'it_ops' | 'industrial_scada';
export type EvalMetrics = Record<string, unknown>;
export interface EvalRunRequest {
  domain_id?: EvalDomainId;
}
export interface EvalRunResponse {
  run_id: string;
  metrics: EvalMetrics;
}
export interface EvalLatestRun {
  run_id: string;
  domain_id: string;
  total_cases: number;
  metrics: EvalMetrics;
  details: JsonObject;
  created_at: string;
}
export interface EvalLatestResponse {
  runs: EvalLatestRun[];
}

// ---- 错误响应体（backend/app/api/errors.py）
export interface ApiErrorBody {
  code: string;
  message: string;
  detail?: JsonObject;
}

// ============================================================================ SDK 内部视图类型（Store / UI 共用）
export type ChatRole = 'user' | 'assistant' | 'system';
export interface ChatMessage {
  id: string;
  seq: number; // 单调递增，用于对话 feed 与工具卡片/压缩等按发生顺序合并
  role: ChatRole;
  content: string;
  threadId: string | null;
  txId: string | null;
  createdAt: string;
  streaming: boolean;
  failed?: boolean;
}
export interface TraceNode {
  id: string;
  seq: number;
  checkpointId: string;
  node: string;
  status: 'running' | 'done';
  latencyMs: number;
  receivedAt: string;
  txId: string | null;
}
export interface ToolCallRecord {
  id: string;
  seq: number;
  threadId: string | null;
  txId: string | null;
  tool: string;
  riskLevel: RiskLevel;
  args: JsonObject;
  status: ToolCallStatus;
  resultPreview: string;
  receivedAt: string;
}
export interface UiBlockRecord {
  id: string;
  seq: number;
  threadId: string | null;
  txId: string | null;
  blockType: UiBlockType;
  title: string;
  payload: JsonObject;
  receivedAt: string;
}
export interface CompactedBlob {
  blobId: string;
  seq: number;
  threadId: string | null;
  txId: string | null;
  tool: string;
  rawTokens: number;
  compressedTokens: number;
  summary: string;
  receivedAt: string;
}
export interface PendingHitl extends HitlInterruptData {
  threadId: string; // 收到事件时已绑定的线程
  receivedAt: string;
}
/** 某一时刻某线程的轨迹快照；Fork 时保存父线程侧，供子线程继续执行后并排对比。 */
export interface ThreadTraceSnapshot {
  threadId: string;
  capturedAt: string;
  runStatus: RunStatus;
  traceNodes: TraceNode[];
  traceRecords: TraceRecord[];
  toolCalls: ToolCallRecord[];
  uiBlocks: UiBlockRecord[];
  compactedBlobs: CompactedBlob[];
  sagaTx: SagaTransaction | null;
  sagaSteps: SagaStep[];
  blobs: ArtifactBlob[];
  tokenStats: TokenStats;
  activeTxId: string | null;
}
/**
 * 最近一次 Fork 的父子关系与父轨迹快照（方案 A：后端只克隆 checkpoint，
 * 子线程由用户继续发消息推进；全部为客户端状态，不新增后端字段）。
 */
export interface ForkOrigin {
  parentThreadId: string;
  childThreadId: string;
  checkpointId: string; // 分叉所基于的父线程 checkpoint 锚点
  forkedAt: string;
  parentSnapshot: ThreadTraceSnapshot;
  parentSyncedAt: string | null; // 最近一次从 GET /trace(parentThreadId) 同步父轨迹的时间
  isRefreshingParent: boolean;
  parentTraceError: string | null;
}
export interface TokenStats {
  prompt_tokens: number;
  cached_tokens: number;
  completion_tokens: number;
  total_latency_ms: number;
}
export const EMPTY_TOKEN_STATS: TokenStats = {
  prompt_tokens: 0,
  cached_tokens: 0,
  completion_tokens: 0,
  total_latency_ms: 0,
};
export interface RollbackEventRecord extends SagaRollbackData {
  seq: number;
  threadId: string | null;
  receivedAt: string;
}
export type StoreAction =
  | 'loadDomains'
  | 'sendMessage'
  | 'submitHitlDecision'
  | 'forkFromCheckpoint'
  | 'refreshTrace'
  | 'loadMemories'
  | 'fetchMemoryTimeline'
  | 'uploadKnowledge'
  | 'loadEvalLatest'
  | 'runEvaluation';
export interface StoreError {
  action: StoreAction;
  code: string; // 后端错误码或 SDK 错误码（NETWORK_ERROR / STREAM_PROTOCOL_ERROR / STREAM_ENDED_WITHOUT_TERMINAL / HITL_PENDING ...）
  message: string;
  status: number | null;
  detail: JsonObject | null;
  at: string;
}
export type RunStatus = 'idle' | 'streaming' | 'awaiting_hitl' | 'completed' | 'failed' | 'interrupted';
