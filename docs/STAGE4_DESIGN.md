# AegisFlow Stage 4 系统设计：`packages/agent-sdk` 与 `apps/web`

> 范围：仅 Stage 4（SPEC 第 8、10 节）。不改动 `backend/`、`mcp_servers/`、`evals/`、`docker-compose.yml` 与根 `package.json`。
> 设计已逐项对照 Stage 3 后端实际响应（`backend/app/api/*.py`、`core/stream.py`、`core/graph/builder.py`、`core/tracing.py`、`core/saga/coordinator.py`、`core/context/compactor.py`、`core/memory/schemas.py`），与 SPEC 表格不一致处以“后端实际行为 + 前端兼容”处理，并在正文标注来源。

## 1. 实现方案与框架选型

### 1.1 核心难点与应对

| 难点 | 具体表现（后端实测） | 设计应对 |
| --- | --- | --- |
| 9 种 SSE 事件严格契约 | 后端固定输出 `id: / event: / data:` 三段，终态只有 `run_complete` 与 `hitl_interrupt`；图异常时**不发终态事件**直接关流 | `sseClient.ts` 做增量缓冲解析 + 已知事件白名单解码；Store 收到终态立即停读；EOF 无终态判定为 `STREAM_ENDED_WITHOUT_TERMINAL` 并 `refreshTrace()` 自愈 |
| SSE 只能 POST | 浏览器 `EventSource` 不能 POST；后端 `/chat/stream`、`/resume` 均只接受 POST JSON | 用 `fetch` + `ReadableStream` + `TextDecoder(stream:true)` 实现 `streamSse` |
| 重连语义 | 后端不读取 `Last-Event-ID` 请求头；重发 POST 会新开一轮对话或重复 resume（409/重复执行） | 保存每条事件的 `id` 到 `lastEventId`，但**非幂等 POST 流默认 `maxReconnectAttempts=0`**；断流后以 `/trace` 对账（可从 trace 恢复错过的 `hitl_interrupt`），不自动重放 |
| SDK 无 React / 无 DOM | `zustand` 根入口会引入 React；SPEC 禁止 `packages/agent-sdk` 导入 react 或访问 `window`/`document`/`localStorage` | SDK 仅从 `zustand/vanilla` 导入 `createStore`，返回框架无关的 `StoreApi`；Web 侧用 `useStore(agentStore, selector)` 订阅。构建前执行 `scripts/check-isolation.mjs` 静态门禁 |
| 真实响应与 SPEC 简表有细节差 | `tool_call` 无 call id；`saga_rollback.steps` 只有 3 个字段；`context_compact` 无原文；`hitl_interrupt` 无 `args` 只有 `editable_args`；`/trace` 字段是 `payload` 不是 `payload_json` | 类型按后端实际响应定义（3.1/3.2）；工具调用按 `tool` FIFO 配对；回滚详情由 `/trace` 补齐；原文通过 `/trace.blobs[].raw_content` 回读 |
| HITL 改参 | `/resume` 的 `edit` 语义是把 `edited_args` **浅合并**到模型原始参数上；后端 `tool_call: succeeded` 事件回传的是模型原始 `args`，只有 resume 后 `tool_call: started` 带生效参数 | 审批卡“批准执行”按钮自动判定：草稿 JSON 与 `editable_args` 深比较，相同发 `approve`，不同发 `edit`；`toolCalls` 配对到 `started` 后，终态事件只更新状态与预览、不回写 `args` |
| Fork 仅克隆不重放 | 后端 `/fork` 只克隆 checkpoint 链并建 `fork-*` 会话，没有“从检查点自动执行”的接口 | 采用已记录的方案 A：`forkFromCheckpoint` 切到新 `threadId`、重置线程级运行态、保留对话记录并插入系统分隔消息，由用户在输入框继续发送；不自动 `sendMessage` |
| 评测未接入 | `POST /evals/run` 在 Stage 6 前返回 `503 {"code":"EVAL_RUNNER_UNAVAILABLE",...}` | 看板单独维护 `evalUnavailable` 态，显示“评测尚未接入”，**不渲染任何指标、不估算分数** |
| 异步态与渲染性能 | token 逐片到达；同时存在流式、记忆、评测、上传、Fork 多类异步 | 单一 store 管理全部数据与 loading/error；组件用细粒度 selector；每条记录带单调 `seq` 以稳定消息流顺序 |

### 1.2 技术选型

| 层 | 选择 | 理由 |
| --- | --- | --- |
| 语言 | TypeScript `^5.9.3`（strict + `noUncheckedIndexedAccess` + 禁止 `any`） | SPEC ≥ 5.5；不追 TypeScript 7 预览线，避免破坏性变更 |
| SDK 状态 | Zustand `^5.1.0`，仅 `zustand/vanilla` 的 `createStore` | SPEC 锁定；vanilla 入口零 React 依赖，可跑在 Node / Tauri / RN |
| 传输 | 标准 `fetch` / `ReadableStream` / `TextDecoder` / `FormData` / `Blob` | 无第三方运行时依赖；支持 POST 流式与 multipart |
| Web | React `18.3.1` + Vite `6.4.6` + `@vitejs/plugin-react` `4.7.0` | SPEC 锁定 ≥18.3 / ≥6.0；React 18 与 Recharts 2 组合稳定 |
| 样式与图标 | Tailwind CSS `3.4.19`（经典 PostCSS 插件 + `tailwind.config.ts`）+ Lucide | SPEC 锁定 ≥3.4 且明确要求 `tailwind.config.ts`；Tailwind 4 的 CSS-first 配置不适用 |
| 图表 | Recharts `2.15.4` | SPEC 锁定；`metric_chart` 折线图、上下文压缩柱状图 |
| Markdown | 自研 `MarkdownMessage.tsx` 最小安全渲染器 | 不新增 SPEC 技术栈外依赖；纯 React 节点渲染，杜绝 `dangerouslySetInnerHTML` 注入 |
| 版本链 diff | 自研 `lib/diff.ts` 相邻版本对照（旧/新内容并列），不做字符级 diff 库 | 依赖最小、内容为中文事实句，并列对照足够表达版本链变更 |

模块依赖方向（严格单向，Web 组件不得跨层直连后端）：

```mermaid
graph LR
    subgraph WEB["apps/web"]
        C["5 个业务组件 + 辅助组件"] --> W["src/agentStore.ts（单例）"]
    end
    subgraph SDK["packages/agent-sdk（无 React / 无 DOM）"]
        W --> S["store.ts（zustand/vanilla）"]
        S --> A["apiClient.ts（REST 封装）"]
        A --> E["sseClient.ts（fetch + 解析）"]
        S --> T["types.ts（全部契约类型）"]
        A --> T
        E --> T
    end
    A -->|"HTTP /api/v1（Vite 代理同源）"| B["FastAPI backend :8000"]
```

## 2. 文件清单与职责

`[SPEC]` = SPEC 第 3 节目录树已列出的文件；`[新增]` = 为让 `tsc`/Vite 构建与组件可读性成立而必须增加的辅助文件，均位于 SPEC 规定的目录内。不改动任何既有文件。

```text
packages/agent-sdk/
├── package.json                         [SPEC] 包名 @aegisflow/agent-sdk，type=module，exports 指向 dist ESM + d.ts，scripts: build/typecheck/lint
├── tsconfig.json                        [SPEC] strict/noUncheckedIndexedAccess/noImplicitAny，声明产物 outDir=dist
├── scripts/
│   └── check-isolation.mjs              [新增] 隔离门禁：扫描 src/*.ts，禁止 react/react-dom 导入与 window/document/localStorage/sessionStorage 标识符，违规 exit 1
└── src/
    ├── index.ts                         [新增] 公共入口，re-export types、createAgentStore、AegisApiError、streamSse/createSseParser
    ├── types.ts                         [SPEC] 9 种 SSE 事件 data、REST 请求/响应、Trace/Memory/Saga/HITL/Domain/Eval 类型、Store 视图类型
    ├── sseClient.ts                     [SPEC] SseParser 增量解析器、streamSse（POST fetch + 读流 + id 跟踪 + 可选幂等流重连）、SseHttpError
    ├── apiClient.ts                     [SPEC] createApiClient + AegisApiError：domains/chat/resume/fork/trace/memories/timeline/knowledge/evals 封装与错误归一
    └── store.ts                         [SPEC] createAgentStore(baseUrl?)：Zustand vanilla store，全部状态、actions、SSE reducer、并发与中断控制

apps/web/
├── package.json                         [SPEC] @aegisflow/web，scripts: dev/build/preview/typecheck/lint，依赖见第 6 节
├── index.html                           [新增] Vite 入口 HTML，挂载 #root，lang=zh-CN，标题 AegisFlow 控制台
├── vite.config.ts                       [SPEC] react 插件；server.host=0.0.0.0、port=5173；/api 代理到 VITE_API_PROXY_TARGET 或 http://localhost:8000；build.outDir=dist
├── tailwind.config.ts                   [SPEC] content: index.html + src/**/*.{ts,tsx}；扩展风险/状态色
├── postcss.config.js                    [新增] tailwindcss + autoprefixer（ESM export default）
├── tsconfig.json                        [新增] Web 应用源码严格 TS 配置（noEmit，jsx=react-jsx，types: vite/client）
├── tsconfig.node.json                   [新增] vite.config.ts / tailwind.config.ts 的 Node 侧类型检查（types: node）
└── src/
    ├── main.tsx                         [SPEC] createRoot(#root) 渲染 <App/>，导入 index.css，不用 StrictMode 重复触发首屏请求（或保证 loader 幂等）
    ├── App.tsx                          [SPEC] 顶部导航栏（场景下拉、新建会话、4 个右侧 Tab）+ 左 60% / 右 40% 分栏；首屏加载编排；全局错误横幅
    ├── index.css                        [新增] @tailwind base/components/utilities；html/body/#root 高度 100%、深色底
    ├── vite-env.d.ts                    [新增] /// <reference types="vite/client" /> 与 ImportMetaEnv 声明
    ├── agentStore.ts                    [新增] 单例：createAgentStore(import.meta.env.VITE_API_BASE_URL ?? '/api/v1')，导出 agentStore
    ├── lib/
    │   ├── format.ts                    [新增] 时间/毫秒/百分比/token/JSON 摘要截断/UTC 日期转 ISO 工具
    │   ├── labels.ts                    [新增] 域、节点、工具、风险等级、Saga 状态、记忆徽章、错误码的中文标签表
    │   ├── diff.ts                      [新增] 记忆版本链相邻版本变更对提取（old → new）
    │   └── metrics.ts                   [新增] 离线评测指标中文标签映射与原始值格式化（只格式化、不计算、不补值）
    └── components/
        ├── ChatWorkspace.tsx            [SPEC] 消息流、合并排序的对话 feed、底部输入框、as_of 日期选择、流式开关、系统分隔消息
        ├── HitlApprovalCard.tsx         [SPEC] 审批卡：影响面 Diff、editable_args JSON 编辑器、批准（自动 approve/edit）与拒绝并回滚
        ├── TraceSagaPanel.tsx           [SPEC] 节点轨迹卡片（耗时/状态/checkpoint/Fork）、Saga 事务栈、回滚高亮
        ├── MemoryTimeline.tsx           [SPEC] 按 entity_key 分组的版本时间轴、Active/Superseded/Persistent 徽章、版本链 Diff、历史时间点查看器
        ├── ContextEvalBoard.tsx         [SPEC] 压缩柱状图、KV-cache 估算、token 统计、离线评测按钮与指标表、503“评测尚未接入”态、历史评测
        ├── KnowledgeUploadPanel.tsx     [新增] 知识库上传表单（SDK store.uploadKnowledge）
        ├── MarkdownMessage.tsx          [新增] 安全的最小 Markdown 渲染（代码块/标题/列表/粗体/行内代码）
        ├── ToolCallCard.tsx             [新增] 折叠式工具调用卡片（工具名、风险徽章、状态、args、result_preview）
        ├── UiBlockCard.tsx              [新增] 动态 UI 卡片：metric_chart 用 Recharts 折线图，alert_card/未知类型降级为结构化卡片
        ├── ArtifactBlobModal.tsx        [新增] 被压缩工具输出的原文回读弹窗（数据来自 store.fetchArtifactBlob）
        ├── ErrorBanner.tsx              [新增] 展示 store.error（动作 + 错误码 + 信息 + 可关闭）
        └── StatusBadge.tsx              [新增] 统一状态/风险/徽章样式原子组件
```

## 3. 数据结构与接口

### 3.1 `packages/agent-sdk/src/types.ts`（可直接落盘的完整定义）

```ts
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

// ============================================================================ 9 种 SSE 事件 data（与 backend/app/api/chat.py、core/stream.py、tests/stage3_support.py 逐字段一致）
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
```

### 3.2 后端实际契约对照（以源码为准，不凭 SPEC 表格猜测）

| 契约点 | 后端事实 | 来源 | 前端处理 |
| --- | --- | --- | --- |
| 事件字段全集 | 9 种事件 data 字段逐一为：`session_init{thread_id,tx_id,domain_id}`、`node_update{checkpoint_id,node,status,latency_ms}`、`token_delta{delta}`、`tool_call{tool,risk_level,args,status,result_preview}`、`context_compact{blob_id,tool,raw_tokens,compressed_tokens,summary}`、`hitl_interrupt{tx_id,tool,risk_level,impact_diff,editable_args}`、`saga_rollback{tx_id,reason,steps}`、`ui_block{block_type,title,payload}`、`run_complete{prompt_tokens,cached_tokens,completion_tokens,total_latency_ms}`；测试断言字段集合必须**恰好相等** | `backend/tests/stage3_support.py:56-70` | `types.ts` 逐字段照抄；解码时不做字段增删 |
| SSE 文本格式 | `id: <redis-entry-id>\nevent: <type>\ndata: <json>\n\n`，`data` 为 `sort_keys=True` 单行 JSON，可能含中文与转义 | `backend/app/core/stream.py:46-48`、`dumps_event_data` | 解析器必须按 SSE 规范处理多行 `data:` 拼接、CRLF；`JSON.parse` 后的对象再交给类型守卫 |
| 流结束条件 | 读到 `run_complete` 或 `hitl_interrupt` 立即结束；后台任务异常结束时**不伪造事件**，流静默结束 | `backend/app/core/stream.py:42-43,59-95`、`chat.py:_sse_response` | 终态即停读并收尾；EOF 无终态 → error + `refreshTrace()` 对账 |
| `session_init` | 每次 `/chat/stream`、`/resume` 由 runtime 首先发布；`thread_id` 未传时服务端生成 32 位 hex | `backend/app/runtime.py:142-149,205-207,249-251`、`chat.py:236` | 以事件里的 `thread_id` 绑定；`tx_id` 变化视为新事务 |
| `node_update` | `_enter_node` 发 `running`（latency 0），`_complete_node`/`memory_writer` 发 `done`（latency_ms 实测）；`checkpoint_id` 取 `runtime.execution_info.checkpoint_id`；同名节点会因循环多次出现 | `backend/app/core/graph/builder.py:391-425,427-481,1200-1209` | 按 `(node, checkpoint_id, status=running)` 配对；每次运行事件追加为一张卡片；Fork 用卡片上的 `checkpoint_id` |
| 节点名 | `context_loader` / `agent_planner` / `tool_executor` / `saga_rollback_node` / `final_responder` / `memory_writer` | `builder.py:326-358` | 中文标签映射；未知节点原样显示 |
| `token_delta` | `agent_planner` 与 `final_responder` 的 LLM 流式输出都会发；每次进入 planner 都会重新流式说话 | `builder.py:602-603,1092-1093` | 每次 `agent_planner/final_responder` 进入 `running` 或工具事件后关闭当前助手气泡，下一条 delta 新建气泡 |
| `tool_call` | 前置：`started`（args=原始参数；HITL 批准/修改恢复后 `started` 的 args 为**生效参数** `effective_args`）；终态：`succeeded` / `failed`，其 `args` **始终是模型原始 `args`**；无 call id；`result_preview` 最多 300 字符 | `builder.py:678-755,777-786,843,899-908` | 按 `tool` FIFO 配对；终态只更新 status/result_preview，不覆盖已配对条目的 args；无配对则新建 |
| `context_compact` | compactor 在工具输出 > `COMPACT_THRESHOLD_TOKENS`（默认 800）时写 `artifact_blobs` 并发布；SSE 只有摘要，**不含原文**；同时 builder 另写一条 trace 记录 `event_type=context_compact` | `backend/app/core/context/compactor.py:235-283`、`builder.py:790-807` | 事件 upsert `compactedBlobs`（按 `blob_id` 去重）；原文用 `fetchArtifactBlob(blobId)` → `GET /trace` 的 `blobs[].raw_content` |
| `ui_block` | `metric_chart` payload 实测键：`x_key:"ts"`、`series[]`（it_ops 每点 `ts,latency_p95_ms,qps,error_rate_pct`；industrial 每点 `ts,pressure_mpa,temperature_c,gas_ch4_pct`，离线节点值为 `null`）、`y_keys[]`、`units{}`、it_ops 有 `highlight{}`、industrial 有 `thresholds{y_key:[{value,label,color}]}`；在内置工具中仅 `metric_chart` 会被发出，`alert_card` 是 SPEC 允许的契约类型，需防御性渲染 | `mcp_servers/it_ops_server/server.py:369-386`、`mcp_servers/industrial_scada_server/server.py:266-...`、`builder.py:808-820` | `UiBlockCard` 按 `block_type` 分发；折线 `connectNulls=false`；未知 `block_type` 显示 JSON 卡片 |
| `hitl_interrupt` | 由 `coordinator.suspend_for_hitl` 发布，payload = `HitlRequest.to_payload()`：无 `args` 字段；`impact_diff` 恰为 4 键 `target_entity`（string）、`current_value`（unknown，可能 null）、`proposed_value`（原始 args 对象）、`risk_description`；`editable_args` = 原始 args 深拷贝；触发后本轮 HTTP 流终止，**不发 `run_complete`**；之后新消息会被 409 `THREAD_INTERRUPTED` 拒绝 | `backend/app/core/saga/coordinator.py:157-212,570-580`、`builder.py:714-729`、`chat.py:246-258` | `pendingHitl` 来自此事件；审批卡渲染在消息流底部；存在 `pendingHitl` 时禁止发送新消息 |
| `/resume` 语义 | 请求体 `{decision, edited_args, reason?}`；`edit` 时后端 `effective_args = 原 args; effective_args.update(edited_args)`（浅合并覆盖同名键）；`reject` 时置 `HITL_REJECTED` 并走 `rollback_transaction`；必须是 `RUNNING` 事务且线程处于 interrupt，否则 409/400 | `backend/app/api/chat.py:293-354`、`coordinator.py:583-640` | 审批卡发送 `edit` 时传“完整的编辑后参数对象”（浅合并结果等价）；approve/reject 传 `edited_args:{}` |
| `saga_rollback` | 由 `coordinator.rollback_transaction` 发布（含 HITL reject 触发的回滚）；`steps` 元素**只有** `{tool, compensate_tool, status}`，`status ∈ COMPENSATED / COMPENSATE_FAILED`；列表为补偿执行顺序（`step_order DESC`）；幂等重入不重复发布；`reason` 可能是工具错误文本或 `HITL_REJECTED: ...` / `RUN_FAILED: ...` | `coordinator.py:727-743,565-580`、`builder.py:1000-1022` | 收到后写 `rollbackEvent` 并 `refreshTrace()` 取权威 `saga_tx/saga_steps`；trace 未返回前可用 `rollbackEvent.steps` 渲染 |
| `run_complete` | `memory_writer` 用 `trace_recorder.token_totals(thread_id, tx_id)` 从 `run_traces` 汇总，数值与同事务 trace 一致；`payload` 恰为 4 个整数字段；只在成功收尾时发 | `builder.py:1211-1222`、`tracing.py:47-56,169-183` | `tokenStats` 直接替换为该 payload；作为终态清 `pendingHitl` 并停读 |
| `GET /threads/{id}/trace` | `{"traces":[{trace_id,thread_id,checkpoint_id,node_name,event_type,payload,latency_ms,prompt_tokens,cached_tokens,completion_tokens,created_at}],"saga_tx":{tx_id,thread_id,domain_id,status,error_message,created_at,updated_at}|null,"saga_steps":[{step_id,tx_id,step_order,tool_name,args,result,compensate_tool,compensate_args,status,executed_at}],"blobs":[{blob_id,thread_id,source_tool,summary_text,raw_content,raw_tokens,compressed_tokens,created_at}]}`；`traces` 按 `trace_id ASC`；`saga_tx` 仅最近一次事务；`saga_steps` 按 `step_order ASC, step_id ASC`；`args/result/compensate_args` 是解析后的 JSON 对象（不是字符串）；不存在线程 404 `THREAD_NOT_FOUND` | `chat.py:139-161,502-561`、`tracing.py:58-64,185-207` | `TraceSagaPanel` 的 Saga 栈按 `step_order` 倒序展示（栈顶在上）；轨迹字段名用 `payload` |
| `GET /memories` | 必填 `domain_id`，`active_only` 默认 `true`；返回 `{items: MemoryRecord[]}`；`active_only=false` 才包含被替代版本；时间字段为 ISO 8601（UTC，`+00:00` 形式） | `backend/app/api/memory.py:91-105`、`schemas.py:54-68` | `loadMemories` 固定传 `active_only=false` 以展示 Superseded |
| `GET /memories/{entity_key}/timeline` | 必填 `domain_id`；返回 `{entity_key, versions}`，`entity_key` 为后端规范化（小写、非字母数字折叠为 `_`）；`versions` 按 `valid_from ASC, id ASC`；空 key 等非法输入 400 `INVALID_ARGUMENTS` | `memory.py:108-125`、`engine.py:334-344` | 路径参数 `encodeURIComponent(entityKey)`；以返回值 `entity_key` 回填 |
| `POST /knowledge/upload` | `multipart/form-data` 字段 `domain_id` + `file`；UTF-8 Markdown/文本，≤ 10 MiB；返回 `{doc_id, chunks_count}`；文件名空/超限/非 UTF-8 → 400 `INVALID_ARGUMENTS`；embedding 失败 → 502 `EMBEDDING_ERROR` | `backend/app/api/knowledge.py:19-53` | `FormData` 追加；不手写 `Content-Type`（让 fetch 生成 boundary） |
| `GET /domains` | `{domains:[{domain_id,display_name,description,tools:[ToolPolicy全字段]}]}`，SQL `ORDER BY domain_id ASC`（实际顺序 `industrial_scada` 在前）；种子 `display_name` 分别 `IT 运维排障`、`矿场与石油监控`；`tools` 为各域全部 MCP 工具（it_ops 7 个含 `rollback_config_patch`、industrial_scada 5 个）的 `ToolPolicy` 全字段；内置 `read_artifact_blob` 不在其中 | `backend/app/api/domains.py:21-52`、`seed/bootstrap.py:96-104`、`saga/policy.py` | 顶部下拉按 `it_ops` → `industrial_scada` → 其他的固定偏好排序；初始 `activeDomain='it_ops'` |
| `POST /evals/run` | Stage 6 前返回 HTTP 503 `{"code":"EVAL_RUNNER_UNAVAILABLE","message":"...","detail":{"stage":"Stage 6","domain_id":"..."}}`；成功时 `{run_id, metrics}` | `backend/app/api/evals.py:99-135`、`api/errors.py` | 按 `code === 'EVAL_RUNNER_UNAVAILABLE'` 识别为“评测尚未接入”，不做错误 Toast，不显示指标 |
| `GET /evals/latest` | `{runs:[{run_id,domain_id,total_cases,metrics,details,created_at}]}`，最近 20 条按 `created_at DESC, run_id DESC` | `evals.py:79-96` | 历史记录表动态展示 `metrics` 条目 |
| 统一错误体 | 非流式错误统一 `{"code","message","detail":{}}`；校验失败 422 但 `code` 仍是 `INVALID_ARGUMENTS`（`detail.errors[]`）；429 带 `Retry-After` 头且 `detail.retry_after_sec`；`THREAD_INTERRUPTED` 409、`THREAD_NOT_INTERRUPTED` 409、`THREAD_NOT_FOUND`/`CHECKPOINT_NOT_FOUND` 404、`EVAL_RUNNER_UNAVAILABLE` 503 | `backend/app/api/errors.py:25-57` | `AegisApiError{code,status,detail,retryAfterSec}`；Store 归一为 `StoreError` 供 UI 展示 |
| CORS | 后端 `main.py` **没有** 注册 CORSMiddleware | `backend/app/main.py:39-55` | 浏览器一律走同源 `/api/v1`（Vite/Nginx 代理）；不直连 `http://localhost:8000` |

### 3.3 `sseClient.ts` 接口与解析算法

```ts
export interface ParsedSseEvent {
  id: string | null; // 最近一次合法 id 字段（Redis Stream entry id），随事件快照带出
  event: string; // 缺省 "message"
  data: string; // 多行 data: 以 "\n" 拼接后的原始字符串
}
export type SseEventHandler = (event: ParsedSseEvent) => void | 'stop';

export class SseParser {
  constructor(private readonly onEvent: SseEventHandler);
  push(chunk: string): void; // 喂入任意切分的文本块；返回 'stop' 后内部停止派发并忽略后续
  finish(): void; // 流结束：处理尾行，若有未派发的 data 则派发一次
}

export interface SseHttpErrorInfo {
  status: number;
  contentType: string;
  bodyText: string;
  retryAfter: string | null;
}
export class SseHttpError extends Error {
  readonly info: SseHttpErrorInfo;
}

export interface SseConnectOptions {
  method?: 'POST'; // chat/resume 固定 POST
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
/** POST/GET fetch 流式读取 text/event-stream；非 2xx 或非 SSE 响应抛 SseHttpError；网络错误原样抛出让调用方归一。 */
export function streamSse(url: string, options: SseConnectOptions): Promise<SseStreamSummary>;
```

解析规则（逐条实现，供 QA 写解析器单测）：

1. `fetch` 发请求，`Accept: text/event-stream`；`Content-Type: application/json` 仅用于 POST。`signal` 透传。
2. 响应校验：`response.ok` 且 `content-type` 以 `text/event-stream` 开头；否则 `await response.text()` 后抛 `SseHttpError(status, contentType, bodyText, retryAfter)`。
3. 读取：`const reader = response.body?.getReader()`；为空流直接返回摘要。用单个 `TextDecoder('utf-8')`，每次 `decoder.decode(value, { stream: true })`，流结束 `decoder.decode()`（冲洗跨 chunk 的多字节字符）。
4. 行切分：内部 `buffer` 累积字符串；循环查找最早的 `\n` 或 `\r` 完成行。
   - 若结尾是孤立的 `\r` 且本 chunk 已结束，保留到下一 chunk（可能是 `\r\n`）。
   - `\r\n` 视为一个行结束符；`\r` 单独也视为行结束符。
5. 逐行字段解析（SSE 规范）：
   - 空行 → 派发：若 `dataLines.length === 0` 则仅重置 `eventName` 不派发；否则 `data = dataLines.join('\n')`、`event = eventName || 'message'`，调用 `onEvent({id: lastEventId, event, data})`；随后清空 `eventName`、`dataLines`。
   - 以 `:` 开头 → 注释，忽略。
   - 第一个 `:` 前的字段名；值去掉紧跟的一个空格（仅一个）。无冒号时值为 `""`。
   - `event` → `eventName = value`；`data` → `dataLines.push(value)`；`id` → 若 `value` 不含 `\0` 则 `lastEventId = value`（空值也按规范置空）；`retry` → 忽略；其他字段忽略。
   - 若回调返回 `'stop'`：记录 `stoppedByClient=true`，`await reader.cancel()`，跳出循环返回摘要。
6. 流自然结束：`parser.finish()`；若缓冲区有未换行的尾行按一行处理；若仍有未派发 `dataLines` 则派发一次（防御代理吞掉末尾空行）。
7. `id` 保存：`ParsedSseEvent.id` 由事件带出，Store 每条事件写入 `state.lastEventId`；用于排障展示与未来幂等补流。
8. 重连策略：
   - `chat/stream` 与 `resume` 是非幂等 POST，Store 调用时 `maxReconnectAttempts: 0`；网络中断或非正常 EOF 时**不重发请求**，依据 3.4 的流结束规则报错并对账。
   - `streamSse` 保留 `maxReconnectAttempts>0` 的通用实现（仅用于未来幂等 GET 流）：指数退避 `delay * 2^(attempt-1)`，重连请求附带 `Last-Event-ID: <lastEventId>`（若有），收到 `id` 小于等于已见 id 的事件时跳过（Redis entry id 按 `<ms>-<seq>` 词法可比较）。Stage 3 后端没有可重连的 GET SSE 端点，此分支 Stage 4 不启用。
9. 解码（`apiClient.ts`）：对每条 `ParsedSseEvent` 执行 `JSON.parse(data)`；`event` 不在 `SSE_EVENT_TYPES` 中则忽略（前向兼容）；已知事件返回 `{id, type: event, data}`；`JSON.parse` 失败或 `data` 非对象抛 `AegisApiError('STREAM_PROTOCOL_ERROR', ...)`，由 Store 终止流并报错。回调返回 `'stop'` 时由 `streamSse` 透传停止读取。

### 3.4 `apiClient.ts` 接口

```ts
export interface ApiClientOptions {
  fetchImpl?: typeof fetch;
}
export class AegisApiError extends Error {
  readonly code: string;
  readonly status: number | null;
  readonly detail: JsonObject | null;
  readonly retryAfterSec: number | null;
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
export function createApiClient(baseUrl?: string, options?: ApiClientOptions): ApiClient;
```

- `baseUrl` 默认 `'/api/v1'`，去掉末尾 `/`。URL 拼接：`${baseUrl}/chat/stream`、`${baseUrl}/chat/${encodeURIComponent(threadId)}/resume`、`${baseUrl}/chat/${encodeURIComponent(threadId)}/fork`、`${baseUrl}/threads/${encodeURIComponent(threadId)}/trace`、`${baseUrl}/memories?domain_id=...&active_only=false`、`${baseUrl}/memories/${encodeURIComponent(entityKey)}/timeline?domain_id=...`、`${baseUrl}/knowledge/upload`、`${baseUrl}/evals/run`、`${baseUrl}/evals/latest`、`${baseUrl}/domains`。
- JSON 请求统一 `Accept: application/json`、`Content-Type: application/json`；`uploadKnowledge` 用 `FormData`（`domain_id`、`file`）且不手动设置 `Content-Type`。
- 非 2xx：读取文本 → 尝试 `JSON.parse` 取 `{code,message,detail}`；解析失败回退 `code = HTTP_<status>`、`message = bodyText.slice(0,300)`；`retryAfterSec` 取响应头 `Retry-After`（数字）或 `detail.retry_after_sec`；抛 `AegisApiError`。
- 流式方法：`streamSse` 抛出的 `SseHttpError` 转成 `AegisApiError`（解析其 `bodyText`）；`AbortError` 原样抛出；其余网络异常包成 `AegisApiError('NETWORK_ERROR', ...)`（`status=null`）。
- 未列出的认证头：后端无鉴权，Stage 4 不添加 `Authorization`，不发自定义 `X-Client-ID`（后端回落客户端 IP）。

### 3.5 `store.ts`：`createAgentStore(baseUrl?)` 状态与动作

```ts
import type { StoreApi } from 'zustand/vanilla';

export interface AgentState {
  // ---- SPEC 10.1 锁定字段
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

  /** POST fork → 切到 new_thread_id → 清空线程级运行态、保留 messages 并追加系统分隔消息 → 返回新线程 id；失败返回 null。不自动发送新消息。 */
  forkFromCheckpoint(checkpointId: string, overrideMessage?: string, overrideArgs?: JsonObject): Promise<string | null>;
  /** GET trace，回填 traceRecords/sagaTx/sagaSteps/blobs；并执行恢复规则 R1（见 3.7）。 */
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
export function createAgentStore(baseUrl?: string, options?: AgentStoreOptions): AgentStore;
```

实现约束：

- 只能用 `import { createStore } from 'zustand/vanilla'`，不得从 `'zustand'` 或 `'zustand/react'` 导入；store 定义：`createStore<AgentStoreState>()((set, get) => ({ ...initialState, ...actions }))`。
- 所有异步 action 内部 `try/catch` 归一错误并写入 `error: StoreError`，**不向调用方抛异常**（返回值见签名）。唯一例外：不捕获 `AbortError`，视为正常中止不写 error。
- 日期时间统一用 `new Date().toISOString()`；消息、工具、压缩、回滚、UI 卡片各自带 `seq`，由 store 闭包内的单调计数器 `nextSeq()` 生成，供 `ChatWorkspace` 按 `seq` 合并排序渲染。
- 每个 store 实例持有闭包级（非 state）运行变量：`let seqCounter = 0; let activeAbort: AbortController | null = null; let activeStreamGen = 0; let traceReqSeq = 0; let memReqSeq = 0;`。所有流事件回调先检查捕获的 `gen === activeStreamGen`，不等则丢弃——防止 `resetThread`/`setActiveDomain`/`abortStream` 之后旧流的迟到事件污染新状态。

### 3.6 Store 事件 reducer（`applyEvent` 精确规则）

所有事件先执行：`lastEventId = event.id ?? state.lastEventId`。

| 事件 | 状态更新 |
| --- | --- |
| `session_init` | `threadId = data.thread_id`；若 `data.tx_id !== activeTxId`（新一轮）则清空 `sagaTx/sagaSteps/rollbackEvent`；`activeTxId = data.tx_id`；`pendingHitl = null`（resume 已被服务端接受，或新回合开始）；`isStreaming = true`；`runStatus = 'streaming'` |
| `node_update` | `running`：追加 `TraceNode{seq, checkpointId, node, status:'running', latencyMs:0, txId:activeTxId}`；若 `node` 为 `agent_planner` 或 `final_responder`，关闭当前流式助手气泡（`streaming=false`、`activeAssistantId=null`）。`done`：在 `traceNodes` 中查找最后一个 `status==='running' && node 相同 && checkpointId 相同 && txId 相同` 的条目，更新 `status='done'`、`latencyMs=data.latency_ms`；找不到则追加一条 `done` 节点（同样关闭气泡规则可不做） |
| `token_delta` | 若 `activeAssistantId` 为空：新建助手消息 `{role:'assistant', content:data.delta, streaming:true, threadId, txId:activeTxId}` 并设 `activeAssistantId`；否则把 `data.delta` 追加到该消息 `content` |
| `tool_call` | 先关闭当前流式助手气泡。`status==='started'`：追加 `ToolCallRecord{riskLevel, args, status:'started', resultPreview:''}`。`succeeded`/`failed`：找最早的 `status==='started' && tool 相同 && txId 相同` 的条目 → 仅更新 `status` 与 `resultPreview = data.result_preview`，**保留已存 args**；无匹配则追加终态条目（args 用事件 args） |
| `context_compact` | 按 `blobId` upsert `CompactedBlob{blobId, seq, tool, rawTokens, compressedTokens, summary, threadId, txId}` |
| `hitl_interrupt` | `pendingHitl = {...data, threadId: state.threadId ?? '', receivedAt: now}`；关闭流式气泡；`isStreaming=false`；`runStatus='awaiting_hitl'`；`void get().refreshTrace()`；回调返回 `'stop'`（终态） |
| `saga_rollback` | `rollbackEvent = {...data, seq, threadId, receivedAt: now}`；若 `sagaSteps` 非空，将 `tool_name` 匹配的步骤状态更新为对应 step 的 `status`（乐观更新）；`void get().refreshTrace()`；不终止流 |
| `ui_block` | 追加 `UiBlockRecord{seq, blockType:data.block_type, title, payload, threadId, txId}` |
| `run_complete` | `tokenStats = {...data}`；关闭流式气泡；`isStreaming=false`；`isSubmittingHitl=false`；`pendingHitl=null`；`runStatus='completed'`；`void get().refreshTrace()`；`void get().loadMemories()`；回调返回 `'stop'`（终态） |

### 3.7 流式收尾与恢复规则

`runStream(gen, controller, invoke, action)` 统一包裹 `sendMessage` / `submitHitlDecision` 的流消费：

1. 请求前捕获 `gen = ++activeStreamGen`、`activeAbort = controller`；`onEvent` 中若 `gen !== activeStreamGen` 直接返回 `'stop'`。
2. 收到终态事件时 reducer 已更新状态，回调返回 `'stop'` 让 `streamSse` 取消 reader；`terminal` 局部标记置位。
3. `catch(err)`：
   - `err.name === 'AbortError'` 或 `gen !== activeStreamGen` → 静默结束（用户主动中止/切换）。
   - `AegisApiError` → `error = toStoreError(err, action)`；`runStatus='failed'`；若已是 `awaiting_hitl`（审批提交失败）则保持 `awaiting_hitl` 并保留 `pendingHitl`；关闭流式气泡；尽力 `await refreshTrace()`。
   - 其他异常 → 归一为 `UNKNOWN_ERROR`。
4. `finally`（仅当 `gen === activeStreamGen`）：`activeAbort = null`；`isStreaming=false`；`isSubmittingHitl=false`；关闭流式气泡；若 `terminal === null` 且非中止 → `error = {action, code:'STREAM_ENDED_WITHOUT_TERMINAL', message:'事件流在收到 run_complete / hitl_interrupt 之前结束；后端可能已失败或连接中断，已尝试读取轨迹。'}`、`runStatus='failed'`，并 `await refreshTrace()`（不覆盖已有更具体的错误码）。
5. 恢复规则 **R1（P1，建议实现）**：`refreshTrace()` 成功回填后，若当前 `pendingHitl === null && runStatus !== 'streaming' && !isStreaming && saga_tx?.status === 'RUNNING'`，在 `traces` 中找 `tx_id === saga_tx.tx_id && event_type === 'hitl_interrupt'` 的最后一条，且其后没有同一 tx 的 `tool_executor` `node_completed` 记录 → 用该 trace 的 `payload`（形状即 `HitlInterruptData`）重建 `pendingHitl`（`receivedAt=created_at`、`threadId`）并置 `runStatus='awaiting_hitl'`。用于流在 `hitl_interrupt` 投递前断开时自愈。
6. 恢复规则 **R2**：`refreshTrace()` 回填后，若当前 `activeTxId` 对应 trace 中存在 `event_type === 'run_failed'` 且 `runStatus` 仍为 `streaming` 以外且非 `completed/awaiting_hitl`，将 `runStatus='failed'`；`TraceSagaPanel` 可读取 `traceRecords` 中 `run_failed.payload.error` 展示失败原因（后端 `runtime._handle_run_failure` 写入，且可能已回滚事务）。

### 3.8 核心对象关系（`classDiagram`）

```mermaid
classDiagram
    class AgentStoreState {
        <<interface>>
        +activeDomain string
        +threadId string|null
        +messages ChatMessage[]
        +traceNodes TraceNode[]
        +sagaSteps SagaStep[]
        +pendingHitl PendingHitl|null
        +compactedBlobs CompactedBlob[]
        +tokenStats TokenStats
        +isStreaming boolean
    }
    class AgentActions {
        <<interface>>
        +loadDomains() Promise
        +setActiveDomain(domainId) Promise
        +resetThread() void
        +sendMessage(text, asOf) Promise
        +submitHitlDecision(decision, editedArgs, reason) Promise
        +forkFromCheckpoint(checkpointId, overrideMessage, overrideArgs) Promise
        +refreshTrace() Promise
        +fetchArtifactBlob(blobId) Promise
        +loadMemories(domainId) Promise
        +fetchMemoryTimeline(entityKey) Promise
        +uploadKnowledge(file, filename) Promise
        +runEvaluation(domainId) Promise
        +loadEvalLatest() Promise
        +abortStream() void
        +clearError() void
    }
    class AgentStore {
        <<interface>>
        +getState() AgentStoreState
        +subscribe(listener) function
        +setState(partial) void
    }
    class ApiClient {
        <<interface>>
        +listDomains() Promise
        +chatStream(body, options) Promise
        +resume(threadId, body, options) Promise
        +fork(threadId, body) Promise
        +getTrace(threadId) Promise
        +listMemories(domainId, activeOnly) Promise
        +getMemoryTimeline(entityKey, domainId) Promise
        +uploadKnowledge(domainId, file, filename) Promise
        +runEval(body) Promise
        +getEvalLatest() Promise
    }
    class SseParser {
        +push(chunk) void
        +finish() void
    }
    class AegisApiError {
        +code string
        +status number|null
        +detail JsonObject|null
        +retryAfterSec number|null
    }
    class createAgentStore {
        <<function>>
        +createAgentStore(baseUrl, options) AgentStore
    }
    class ReactConsumers {
        +useStore(agentStore, selector)
    }
    AgentActions <|-- AgentStoreState : 合并为
    createAgentStore --> AgentStore : 创建 zustand/vanilla StoreApi
    AgentStore --> AgentStoreState : 持有
    AgentStore --> ApiClient : 调用 REST 与 SSE
    AgentStore --> SseParser : 经 streamSse 解析
    ApiClient --> AegisApiError : 抛出
    ReactConsumers --> AgentStore : useStore 订阅
```

## 4. 调用流程与 Web 工作台设计

### 4.1 发送消息与流式渲染

```mermaid
sequenceDiagram
    participant U as 用户
    participant C as ChatWorkspace
    participant S as AgentStore
    participant A as ApiClient
    participant E as SseClient
    participant B as FastAPI
    U->>C: 输入文本并点击发送（可带 as_of 日期）
    C->>S: sendMessage(text, asOfIso)
    S->>S: 追加 user 消息; isStreaming=true; runStatus=streaming
    S->>A: chatStream(body, {signal, onEvent})
    A->>E: streamSse(POST /api/v1/chat/stream)
    E->>B: fetch POST JSON
    B-->>E: 200 text/event-stream
    loop 直到 run_complete 或 hitl_interrupt
        B-->>E: chunk（任意边界，含中文多字节）
        E->>E: TextDecoder(stream) → 行缓冲 → 字段解析
        E->>A: onEvent({id,event,data})
        A->>S: onEvent({id,type,data})（JSON.parse + 白名单）
        S->>S: applyEvent 更新 state（seq 单调）
        S-->>C: useStore selector 触发重渲染
    end
    S->>S: 终态置位并返回 'stop' → reader.cancel()
    S->>A: refreshTrace() / loadMemories()（异步）
    A->>B: GET /threads/{id}/trace, GET /memories
```

- 新助手气泡规则：`token_delta` 到达且 `activeAssistantId===null` 时新建；`agent_planner`/`final_responder` 的 `node_update: running`、任何 `tool_call`、终态与中止都会关闭当前气泡。
- 发送前 guard：`text.trim()` 为空、`isStreaming`、`isSubmittingHitl` 为真时直接返回；`pendingHitl != null` 时写 `StoreError{code:'HITL_PENDING'}` 并返回（同时 UI 禁用输入框）。
- 用户消息在请求前乐观追加；HTTP 非 2xx 时保留该消息（`failed=true` 可选），错误由 `ErrorBanner` 展示；`isStreaming` 复位后可重试。

### 4.2 HITL 审批：approve / edit / reject

```mermaid
sequenceDiagram
    participant U as 用户
    participant H as HitlApprovalCard
    participant S as AgentStore
    participant A as ApiClient
    participant B as FastAPI / LangGraph
    Note over B: 首轮流在 tool_executor 内 interrupt(payload)，coordinator.suspend_for_hitl 发布 hitl_interrupt 并将会话置 INTERRUPTED
    B-->>S: SSE hitl_interrupt（终态）
    S->>S: pendingHitl=事件 data; runStatus=awaiting_hitl; isStreaming=false
    H->>H: 以 editable_args 初始化 JSON 草稿
    U->>H: 修改参数或留空 → 点击“批准执行”，或填写原因 → “拒绝并回滚”
    H->>H: JSON.parse 校验且必须为对象；与 editable_args 深比较
    alt 批准且草稿未改
        H->>S: submitHitlDecision('approve')
    else 批准且草稿已改
        H->>S: submitHitlDecision('edit', 草稿对象)
    else 拒绝
        H->>S: submitHitlDecision('reject', undefined, reason)
    end
    S->>A: resume(threadId, {decision, edited_args, reason})
    A->>B: POST /api/v1/chat/{thread_id}/resume
    alt 成功 200 text/event-stream
        B-->>A: session_init（同 tx_id）
        A->>S: applyEvent session_init → pendingHitl=null; runStatus=streaming
        B-->>A: node_update / tool_call(started: 生效参数) / token_delta / …
        opt reject 或后续写失败
            B-->>A: saga_rollback（steps 为补偿顺序）
            A->>S: rollbackEvent + refreshTrace()
        end
        B-->>A: run_complete（终态）
        A->>S: tokenStats 更新、refreshTrace()、loadMemories()
    else 409/400 JSON 错误
        A-->>S: AegisApiError
        S->>S: 保留 pendingHitl; isSubmittingHitl=false; error 写入
    end
```

`HitlApprovalCard` 行为规范：

- 数据：`pendingHitl`、`isSubmittingHitl`、`isStreaming`、`submitHitlDecision`（`useStore` selector）。
- 展示：标题“高危操作人工审批”、工具中文名 + 原始工具名、`IRREVERSIBLE` 红色徽章、`tx_id`、`target_entity`；影响面 Diff 三栏：`current_value`（未知显示“未能从上下文推断”）、`proposed_value`（原始模型参数 pretty JSON）、`risk_description`；随后是 `editable_args` 的 `<textarea>` JSON 编辑器（等宽字体，`aria-label="审批参数 JSON"`）与“拒绝原因（可选）”输入框。
- 草稿初始化与依赖变化：在 `pendingHitl.receivedAt`（或 `tx_id + tool`）变化时重置 `draft = JSON.stringify(pendingHitl.editable_args, null, 2)`、`reason=''`、`jsonError=null`。`useEffect` 监听 `pendingHitl?.receivedAt`。
- 批准按钮（文案“批准执行”，当草稿已改时追加小标记“将按修改后参数执行（edit）”）：
  1. 禁用条件：`isSubmittingHitl || isStreaming`（若 `pendingHitl` 在流恢复成功后被清空，卡片卸载）。
  2. `JSON.parse(draft)`；失败或结果不是普通对象（`null`/数组/原始值）→ `setJsonError('参数必须是合法的 JSON 对象')` 并阻止提交。
  3. 用自实现的 `deepEqual` 比较解析结果与 `pendingHitl.editable_args`：相等 → `await submitHitlDecision('approve')`；不等 → `await submitHitlDecision('edit', parsed)`。
  4. 提交期间按钮文案“提交中…”，两按钮禁用；成功后由 `session_init` 清空 `pendingHitl` 卸载卡片；失败保留卡片与草稿，错误由 `ErrorBanner` 展示，可再次提交。
- 拒绝按钮（文案“拒绝并回滚”）：`await submitHitlDecision('reject', undefined, reason.trim() || undefined)`；无需解析 JSON。
- 提交给后端的 `edited_args` 采用**完整编辑后对象**（后端 `effective_args.update(edited_args)` 与原对象浅合并，等价于全量覆盖同名键；原参数中未出现在草稿的键会被后端保留，因此草稿必须基于完整 `editable_args` 初始化，不能只放差异键）。
- 可访问性/测试定位：按钮 `data-testid="hitl-approve"`、`data-testid="hitl-reject"`；编辑器 `data-testid="hitl-args-editor"`。

### 4.3 Fork 分叉流程

```mermaid
sequenceDiagram
    participant U as 用户
    participant T as TraceSagaPanel
    participant S as AgentStore
    participant B as FastAPI
    U->>T: 在某个节点卡片点击 Fork
    T->>T: 展开可选“覆盖最后一条用户消息”输入框
    U->>T: 确认分叉（overrideMessage 可空）
    T->>S: forkFromCheckpoint(node.checkpointId, overrideMessage)
    S->>S: 校验 threadId 非空、非流式中、非 isForking
    S->>B: POST /api/v1/chat/{old}/fork {checkpoint_id, override_message?}
    alt 200 {new_thread_id: "fork-..."}
        B-->>S: new_thread_id
        S->>S: threadId=new_thread_id；清线程级运行态（traceNodes/toolCalls/uiBlocks/compactedBlobs/rollbackEvent/saga*）/ blobs/tokenStats/pendingHitl；保留 messages
        S->>S: messages 追加 role=system 的分叉提示（含新旧线程短 id、是否覆盖消息、不自动重放说明）
        T-->>U: 顶部标题栏/输入区显示已切到 fork-…；用户可继续发送
    else 400/404（CHECKPOINT_NOT_FOUND / INVALID_ARGUMENTS）
        B-->>S: 错误体 → StoreError(action=forkFromCheckpoint)
        T-->>U: ErrorBanner 提示；threadId 不变
    end
```

- `forkFromCheckpoint` 成功后**不自动调用 `sendMessage`**，原因：后端 fork 只克隆快照，没有“从 checkpoint 执行”的接口；`override_message` 仅替换克隆快照中最后一条 `HumanMessage` 内容，由用户后续发送的新消息触发下一轮运行。若用户需要“用新指令重放”，由其在切到新线程后的输入框发送；此语义需在 UI 提示中写明。
- `override_args` 不在 Stage 4 UI 暴露，仅 SDK 预留可选第三参数；后端要求克隆快照中存在 AIMessage 工具调用，否则 400 `INVALID_ARGUMENTS`。
- 分叉后新线程的 `saga_tx/saga_steps` 为空（后端的 trace 记录不随 checkpoint 克隆），直到新线程下一轮运行结束；`messages` 保留是为了视觉连续性，权威状态以服务端克隆的 checkpoint 为准。
- Fork 按钮禁用条件：`!checkpointId || isStreaming || isSubmittingHitl || isForking`。`resetThread`/`setActiveDomain` 中止流期间同样禁用。

### 4.4 右侧面板数据加载流程

```mermaid
sequenceDiagram
    participant App as App.tsx
    participant P as RightPanels
    participant S as AgentStore
    participant B as FastAPI
    App->>S: loadDomains()（首屏一次）
    S->>B: GET /api/v1/domains
    B-->>S: {domains:[...]}
    S->>S: domains=..., 校验 activeDomain
    S->>B: loadMemories() → GET /memories?domain_id=...&active_only=false
    App->>S: loadEvalLatest() → GET /evals/latest
    P->>S: 用户点击记忆实体 → fetchMemoryTimeline(entityKey)
    S->>B: GET /memories/{entityKey}/timeline?domain_id=...
    B-->>S: {entity_key, versions}
    P->>S: 用户点击“运行离线评测” → runEvaluation(domain)
    S->>B: POST /evals/run {domain_id}
    alt 200 {run_id, metrics}
        B-->>S: metrics → evalResult；随后 loadEvalLatest()
    else 503 EVAL_RUNNER_UNAVAILABLE
        B-->>S: error body → evalUnavailable=true, evalResult=null
    end
    P->>S: 用户上传文件 → uploadKnowledge(file)
    S->>B: POST /knowledge/upload multipart (domain_id, file)
    B-->>S: {doc_id, chunks_count} → lastUpload
```

### 4.5 `apps/web` 页面布局与组件规范

**整体布局（`App.tsx`）**

- 根容器：`h-screen flex flex-col bg-slate-950 text-slate-100 overflow-hidden`。
- 顶部导航栏（`h-14 shrink-0 border-b border-slate-800 flex items-center gap-3 px-4`）：
  - 品牌区：图标 + “AegisFlow 控制台”。
  - 场景切换 `<select aria-label="场景切换" data-testid="domain-select">`：选项来自 `domains`，按偏好顺序 `it_ops` → `industrial_scada` → 其余按 `domain_id` 升序；显示 `display_name`；`value=activeDomain`；`onChange` 调用 `setActiveDomain`；`isLoadingDomains || isStreaming` 时禁用。`domains` 为空且有错误时显示重试按钮调用 `loadDomains`。
  - “新建会话”按钮（`data-testid="new-session"`）：`resetThread()`；`isStreaming` 时禁用并 title 提示。
  - 当前 `runStatus` 小徽章（idle/流式生成中/等待审批/已完成/失败/已中断）与 `threadId` 短标识（可复制/悬停完整值）。
  - 右侧 4 个 Tabs（`role="tablist"`）：`轨迹与回滚`（默认）、`双时态记忆`、`上下文与评测`、`知识库上传`；本地 `useState<TabKey>('trace')` 管理，不进入 SDK。
- 主区 `flex flex-1 min-h-0`：左侧 `w-[60%] shrink-0 min-w-0 flex flex-col border-r border-slate-800` 放 `ChatWorkspace`；右侧 `w-[40%] min-w-0 min-h-0 overflow-y-auto p-4` 按 Tab 渲染 `TraceSagaPanel` / `MemoryTimeline` / `ContextEvalBoard` / `KnowledgeUploadPanel`。
- 全局 `ErrorBanner`：放在主区顶部（跨两栏上方或左栏顶部），数据 `error`，提供关闭按钮 `clearError()`；所有 action 的 loading 状态在对应按钮/区域展示 spinner 与禁用态。
- 首屏 `useEffect`（仅一次）：`void agentStore.getState().loadDomains(); void agentStore.getState().loadEvalLatest();`。`main.tsx` 可不使用 `StrictMode`，或保证两个 loader 有 in-flight 去重（`isLoadingDomains`/`isLoadingEvalHistory`）。
- 响应式：窄屏（< 1024px）可选改为纵向堆叠（`lg:flex-row flex-col`），但 ≥1024px 必须保持 60/40 宽度比例。

**数据来源约束**：下表所有字段与方法均来自 `useStore(agentStore, selector)`；任何组件文件内禁止出现 `fetch(`、`XMLHttpRequest`、`EventSource`、`axios` 或硬编码 `/api/v1` 路径。唯一创建 SDK 实例的文件是 `src/agentStore.ts`。

| 组件 | 读取的 store 字段 | 调用的 store 方法 | 本地 UI 状态 |
| --- | --- | --- | --- |
| `App` | `activeDomain, domains, isLoadingDomains, isStreaming, runStatus, threadId, error` | `loadDomains, loadEvalLatest, setActiveDomain, resetThread, clearError` | `activeTab` |
| `ChatWorkspace` | `messages, toolCalls, uiBlocks, rollbackEvent, pendingHitl, isStreaming, isSubmittingHitl, activeDomain, threadId, lastAsOf, runStatus, blobs` | `sendMessage, abortStream, fetchArtifactBlob, submitHitlDecision`(经子卡片) | 输入文本、`asOfDate`、展开的 blobId 弹窗 |
| `HitlApprovalCard` | `pendingHitl, isSubmittingHitl, isStreaming` | `submitHitlDecision` | `draft`, `reason`, `jsonError` |
| `TraceSagaPanel` | `threadId, traceNodes, sagaTx, sagaSteps, rollbackEvent, traceRecords, isStreaming, isSubmittingHitl, isForking, isRefreshingTrace, runStatus` | `refreshTrace, forkFromCheckpoint` | 展开的 Fork 输入框（checkpointId + override 文本） |
| `MemoryTimeline` | `activeDomain, memories, isLoadingMemory, memoryTimeline, selectedMemoryEntity` | `loadMemories, fetchMemoryTimeline` | 选中的历史查询时间点 `pointInTime` |
| `ContextEvalBoard` | `compactedBlobs, tokenStats, evalRuns, evalResult, evalUnavailable, isLoadingEvalHistory, isRunningEvaluation, blobs` | `runEvaluation, loadEvalLatest, fetchArtifactBlob` | 评测域选择（默认 `all`） |
| `KnowledgeUploadPanel` | `activeDomain, isUploadingKnowledge, lastUpload, error` | `uploadKnowledge` | 选中的 `File`、客户端校验提示 |
| `UiBlockCard` | 由 `ChatWorkspace` 传入 `UiBlockRecord`（数据源头仍是 store.uiBlocks） | — | — |
| `ToolCallCard` | 传入 `ToolCallRecord` | — | 展开/折叠 |
| `ArtifactBlobModal` | `blobs`（或经 `ChatWorkspace` 调 `fetchArtifactBlob` 的结果） | `close` 由父级控制 | — |
| `MarkdownMessage` / `StatusBadge` / `ErrorBanner` | 纯展示（ErrorBanner 接收 `store.error` 与 `clearError`） | — | — |

**`ChatWorkspace.tsx`**

- 结构：`<section class="flex h-full min-h-0 flex-col">`：
  1. 顶部条：当前场景名、线程 id 短标识、如 `lastAsOf` 非空显示 “本轮 as_of: {本地时间}（UTC ISO: …）” 徽章。
  2. 消息滚动区（`ref` + `useEffect` 在 feed 长度/content 变化时滚到底部；`flex-1 overflow-y-auto space-y-3 px-4 py-3`）：把 `messages`、`toolCalls`、`uiBlocks`、`rollbackEvent` 合并为一个 `feed` 数组按 `seq` 升序渲染：
     - `role==='user'`：右对齐气泡（slate-800）。
     - `role==='assistant'`：左对齐气泡，`<MarkdownMessage content={m.content}/>`；`m.streaming` 时尾部显示闪烁光标；内容为空且 streaming 时可显示“思考中…”。
     - `role==='system'`：居中分隔提示（Fork 通知等，amber 边框小字）。
     - `ToolCallCard`：折叠式工具调用卡片（默认折叠：工具中文名 + 原名、风险徽章、状态图标；展开：`args` pretty JSON、`result_preview` 全文 `whitespace-pre-wrap break-words`、`risk_level`）。`status==='started'` 显示旋转 Loader 与“执行中”。
     - `UiBlockCard`：`metric_chart` 用 Recharts `ResponsiveContainer height={220}` + `LineChart`：`XAxis dataKey={x_key}`，`tickFormatter` 将 ISO 时间显示为 `HH:mm`；`YAxis`；`Tooltip`（显示 `units[yKey]` 后缀）；`Legend`；对 `y_keys` 每个 key 画 `<Line type="monotone" dataKey={key} dot={false} isAnimationActive={false} connectNulls={false} stroke={palette[i % len]} />`；若 `thresholds[key]` 存在，为每条 `<ReferenceLine y={t.value} stroke={...} strokeDasharray="4 4" label={t.label} />`；`payload.highlight` 以“最大值”小徽章展示。`block_type==='alert_card'`：渲染告警卡（标题 + 从 payload 找 `severity/level`、`message/summary/description`，缺失时展示 pretty JSON）；未知类型同样降级为 JSON 卡片。`series` 为空时显示空态。
     - `rollbackEvent`（按 `seq` 插入对话流）：红色/琥珀色边框卡片，标题“Saga 逆序回滚”，显示 `reason` 与 `steps`（`tool → compensate_tool`、状态徽章 COMPENSATED 绿 / COMPENSATE_FAILED 红）。
     - 所有 `ToolCallCard` / `UiBlockCard` / rollback 卡片均可折叠或紧凑展示，不阻塞后续内容。
  3. 流式状态行：`isStreaming` 时显示“正在生成…”；等待审批（`pendingHitl!=null`）时输入区显示提示“请先在下方完成人工审批”。
  4. Feed 底部：`pendingHitl != null && <HitlApprovalCard />`。
  5. 底部输入区（`border-t border-slate-800 p-3 space-y-2`）：
     - 工具行：`<input type="date" aria-label="历史时间点查询 as_of" data-testid="as-of-input">` + 标签“历史时间点查询 as_of（可选，按 UTC 00:00 解释）”；若 `asOfDate` 非空显示清除按钮；日期转换为 ISO：`new Date(`${asOfDate}T00:00:00.000Z`).toISOString()`，非法则仅当非空时阻止发送并提示。
     - 输入行：`<textarea rows={2}>`（Enter 发送、Shift+Enter 换行，中文输入法 `isComposing` 时不发送）；发送按钮（Send 图标，`data-testid="send-button"`）；`isStreaming` 时改为“停止”按钮（Square 图标，`abortStream()`，`data-testid="stop-button"`）。发送按钮禁用条件：`!text.trim() || isStreaming || isSubmittingHitl || pendingHitl != null || !activeDomain`。发送时调用 `sendMessage(text, asOfIso)`，清空输入框；`asOfDate` 是否保留由实现定，建议保留以便重复历史查询，但在发送气泡上显示该轮 as_of。
- `ArtifactBlobModal`：由 `CompactedBlob` 徽章触发。工具 `context_compact.result_preview` 文本中可能出现 `[ARTIFACT_REF ...]`，但前端渲染的是 `compactedBlobs` 徽章（规则 3.6）；徽章显示 `tool`、`raw_tokens → compressed_tokens`、压缩比，点击后：若 `blobs` 中无该 `blob_id` 先 `await fetchArtifactBlob(blobId)`；有则弹窗显示 `summary_text`、`raw_tokens/compressed_tokens`、`raw_content`（`<pre>` 可滚动，等宽字体）与关闭按钮；未取到显示“原文尚未同步，请稍后重试”。

**`TraceSagaPanel.tsx`**

- 头部：标题“轨迹与回滚”+ 刷新按钮（`refreshTrace()`，`isRefreshingTrace` 时 spinner 禁用）+ 线程短标识。`threadId===null` 且 `traceNodes.length===0`：空态“发送一条消息后，这里会实时显示 LangGraph 节点轨迹。”
- 节点轨迹列表（按 `traceNodes` 的 `seq` 升序；时间顺序，不按树形缩进）：
  - 每张卡片：序号、节点中文名（`labels.ts` 映射，未知原样）、状态徽章（running：旋转 + “运行中”；done：对勾 + “完成”）、耗时（`latencyMs` 毫秒，`<1000` 显示 `xxx ms`，否则 `x.xx s`）、`checkpoint_id` 短标识（保留前 12 位，title 显示完整值）、Fork 按钮（`GitFork` 图标，文字“Fork”，`data-testid="fork-button"`；禁用条件见 4.3）。
  - 点击 Fork 后在卡片内展开一行：可选 `<input placeholder="可选：覆盖最后一条用户消息">` + “确认分叉”/“取消”。确认 → `const id = await forkFromCheckpoint(node.checkpointId, override.trim() || undefined)`；成功则收起输入框（面板将因 `threadId` 变化显示新线程空轨迹与提示区）；失败保留输入并展示 store.error。
  - 若 `traceRecords` 中存在当前 tx 的 `run_failed`，在列表顶部显示红色失败摘要（`payload.error`）。
- “Saga 事务栈”独立区块（节点列表下方，`mt-4 border-t border-slate-800 pt-4`）：
  - 无 `sagaTx` 且无 `rollbackEvent`：空态“暂无 Saga 事务记录。写操作执行后会在此压栈。”
  - 事务头：`tx_id` 短标识、状态徽章、`domain_id`、`error_message`（若有，红色文本）。`rollbackEvent?.reason` 优先展示为“回滚原因”。
  - 栈列表数据源：优先 `sagaSteps`（来自 `/trace`），若 `sagaSteps.length===0 && rollbackEvent` 则用 `rollbackEvent.steps` 渲染（仅 tool/compensate_tool/status）。展示顺序：`sagaSteps` 按 `step_order` **降序**（栈顶/最先补偿在最上，符合 LIFO）；SSE 步骤已按补偿顺序给出，按原序显示。每行：`step_order`、`tool_name`（中文 + 原名）、`args` 摘要（单行截断，title 完整 JSON）、`compensate_tool`（显示 `↩ compensate_tool`）、状态徽章（EXECUTED 蓝灰 / COMPENSATED 绿 / COMPENSATE_FAILED 红；SSE 的 COMPENSATED/COMPENSATE_FAILED 同样映射）、`error`（有则红字）。
  - 回滚高亮：当 `rollbackEvent != null || sagaTx?.status === 'ROLLED_BACK' || sagaTx?.status === 'FAILED' || sagaTx?.status === 'COMPENSATING'` 时，Saga 区块容器加 `border-rose-500/60 bg-rose-950/30` 高亮，标题加“逆序补偿链路（LIFO）”，每个被补偿步骤行加 `bg-emerald-950/30`（失败加 `bg-rose-950/40`）并在顶部横幅展示 `reason`（来自 `rollbackEvent.reason ?? sagaTx.error_message`）。当 `sagaTx.status==='COMMITTED'` 时用中性/绿色“已提交”样式，不高亮回滚。

**`MemoryTimeline.tsx`**

- 头部：标题“双时态记忆”+ 当前域标签 + 刷新按钮（`loadMemories()`，`isLoadingMemory` spinner）。
- 空态：无域名加载完成前显示“加载中…”；`memories.length===0` 显示“当前场景暂无记忆条目。”
- 分组：`const groups = groupBy(memories, m => m.entity_key)`，组按 `entity_key` 升序；组内版本按 `valid_from` 升序（解析时间比较）。每组卡片头部：`entity_key`、版本数、当前版本摘要；操作按钮“查看版本链”→ `await fetchMemoryTimeline(entity_key)`（loading 时该按钮 spinner）。`selectedMemoryEntity === entity_key` 且 `memoryTimeline?.entity_key === entity_key` 时，展示的版本列表以 `memoryTimeline.versions` 为准（否则用组内 `memories` 版本，已排序）。
- 每个版本条目（垂直时间轴：左侧圆点 + 竖线）：
  - 徽章规则：`volatility === 'PERSISTENT'` → 蓝色徽章 **Persistent**（始终显示）；`valid_to === null` → 绿色徽章 **Active**；`valid_to !== null || superseded_by !== null` → 灰色徽章 **Superseded**，且 `content` 加 `line-through text-slate-500`；持久事实若同时是当前有效，可同时显示 Persistent + Active。组内“当前生效”的最新版本不加删除线。
  - 内容：`content`（`whitespace-pre-wrap`）；时间行：`valid_from` → `valid_to ?? '至今'`（本地时区显示，title 为 ISO UTC）；`ingested_at` 可折叠小字；`superseded_by` 非空显示“被版本 {短 id} 替代”；`source_thread` 非空显示来源线程短 id。`aria-label`/`data-testid` 方便 QA：`data-status="active|superseded"`、`data-volatility="PERSISTENT|EVOLVING"`。
- 版本链 Diff（选中的实体或每组内相邻版本）：用 `lib/diff.ts` 的 `buildVersionPairs(versions)`：对每对相邻 `(older, newer)`（按 valid_from 升序）输出 `{older, newer}`；在组底部或选中实体的“版本链变更”折叠区渲染每一对：旧内容（rose 浅底 + 删除线，标注 `valid_to` 结束时间）→ 新内容（emerald 浅底，标注 `valid_from` 开始时间），中间箭头；只有内容不同才渲染。
- 时间点查询器（SPEC“版本链 Diff 与时间点查询器”）：卡片顶部/底部提供 `<input type="datetime-local" aria-label="记忆时间点回溯">`（空 = 关闭）。当用户选择时间 `t`（本地时间转 UTC epoch）后：
  - 对每个 `entity_key` 版本链计算 `activeAt(t)`：筛选 `valid_from <= t && (valid_to === null || t < valid_to)` 的版本（边界：`valid_from` 含、`valid_to` 不含，与双时态闭开区间一致）；多个命中取 `valid_from` 最大者。
  - 命中的版本加高亮边框与“该时间点生效”标签；未命中的组显示“该时间点无生效版本”；选中组下方显示“时间点有效版本：vN · content”。
  - 该查询纯客户端筛选已加载的版本链；与左侧聊天 `as_of`（后端检索参数）相互独立，UI 需用文案区分。
- 记忆更新时间：`run_complete` 时 store 已自动调用 `loadMemories()`，面板随 `memories` 刷新；也支持手动刷新。

**`ContextEvalBoard.tsx`**

1. **上下文压缩区块**（`compactedBlobs`、`blobs`）：
   - `compactedBlobs.length===0`：空态“本轮尚未触发上下文压缩（工具输出超过 800 tokens 时，后端会落盘原文并发布压缩事件）。”
   - 汇总卡片：`totalRaw = Σ rawTokens`、`totalCompressed = Σ compressedTokens`、`savingsRate = totalRaw>0 ? 1 - totalCompressed/totalRaw : null`、`ratio = totalRaw>0 ? totalCompressed/totalRaw : null`；展示“原始 tokens / 压缩后 tokens / 节省率”。口径文案注明“按 context_compact 事件上报值汇总”。
   - 柱状图（Recharts `ResponsiveContainer height={240}` + `BarChart`）：数据 `compactedBlobs.map(b => ({name: `${b.tool}#${b.blobId.slice(-4)}`, raw: b.rawTokens, compressed: b.compressedTokens, blobId: b.blobId}))`；`XAxis dataKey="name"`（倾斜或截断）、`YAxis allowDecimals={false}`、`Tooltip`、`Legend`、两个 `<Bar dataKey="raw" name="raw_tokens" fill="#f59e0b" />` 与 `<Bar dataKey="compressed" name="compressed_tokens" fill="#34d399" />`，`isAnimationActive={false}`。
   - 压缩徽章列表：每行显示 `tool`、`blob_id`、`raw → compressed tokens`、`summary` 摘要；点击“查看原文”调用 `fetchArtifactBlob(blobId)`，在弹窗（可复用 `ArtifactBlobModal` 或行内展开）显示 `raw_content`；`blobs.find(b=>b.blob_id===id)` 的 `raw_content` 是原文来源。
2. **KV-Cache 估算区块**（`tokenStats`）：
   - 四个统计卡：`prompt_tokens`、`cached_tokens`、`completion_tokens`、`total_latency_ms`（毫秒 → 秒显示）；若从未收到 `run_complete`（`prompt_tokens===0 && total_latency_ms===0 && completion_tokens===0`）显示“等待本轮运行完成（run_complete）…”，不显示 0% 命中率以免误导。
   - 估算命中率：`hitRate = prompt_tokens > 0 ? cached_tokens / prompt_tokens : null`；显示百分比（保留 1 位小数）与进度条；公式文案“估算 KV-Cache 命中率 = cached_tokens / prompt_tokens（最近一次 run_complete，后端按 tx 聚合 run_traces）”。`prompt_tokens===0` 时显示“—”。
3. **离线评测区块**：
   - 头部：标题“离线评测”+ 评测范围 `<select>`（`all` 全部场景 / `it_ops` IT 运维 / `industrial_scada` 矿场与石油）+ 按钮“运行离线评测”（Play 图标，`data-testid="run-eval-button"`；`isRunningEvaluation` 时 spinner + “评测运行中…”并禁用）+ “刷新历史”按钮（`loadEvalLatest()`）。
   - 初始 `loadEvalLatest()` 已由 App 首屏触发；本组件也可在 `evalRuns.length===0 && !isLoadingEvalHistory` 时提供手动刷新按钮，不重复自动请求。
   - 点击运行：`await runEvaluation(selectedDomain)`。成功且 `evalResult` 非空：渲染指标表（列：指标名称、指标键、原始值），行来自 `Object.entries(evalResult.metrics)`；名称用 `lib/metrics.ts` 的 `METRIC_LABELS[key] ?? key`；值由 `formatMetricValue(key, value)` 输出：保留原值（对象/数组用 `JSON.stringify(value)`，数字原样加千分位可选）；仅当 key 匹配 `/(^|_)(rate|accuracy|recall_at_5|faithfulness)$/` 且为 `0..1` 的数字时，额外显示百分比换算（例如 `0.95（95.0%）`），绝不补造缺失的指标或把不同键映射成固定 5 行。表格标题旁小字“指标由后端 evals.runner 产出，原样展示”。若 `Object.keys(metrics).length===0` 显示“后端返回的 metrics 为空”。
   - `evalUnavailable===true`：显示醒目但非报错的提示卡（`data-testid="eval-unavailable"`）：标题 **“评测尚未接入”**，正文“离线评测执行器（evals.runner）将在 Stage 6 接入；当前后端未产出任何指标，本看板不展示任何模拟、估算或占位分数。”并显示后端 `detail.stage`（如有）；不渲染任何指标行；同时评测历史区仍可展示 `evalRuns` 的真实历史记录。
   - 其他错误（如 `EVAL_RUNNER_FAILED`、网络错误）：显示 `ErrorBanner`，不清空 `evalUnavailable` 之外的已有 `evalResult`？简化：错误由全局 error 呈现，`evalResult` 保持上次成功值（若有）并在其下标注“上次成功结果”。`runEvaluation` 开始时清 `error`（`clearError` 仅清展示错误，不改变 evalUnavailable，成功后再置 false）。
4. **历史评测记录**（`evalRuns`）：表格/卡片列表，列：时间（本地时区）、`domain_id`、`total_cases`、`run_id` 短 id、指标摘要（将 `metrics` 的键值对渲染为 badges/小表，动态 key）。空态：“暂无离线评测记录。”

**`KnowledgeUploadPanel.tsx`**

- 显示当前作用域：`domain_id = activeDomain`（来自 store，只读；上传目标始终为当前场景）。
- `<input type="file" accept=".md,.markdown,.txt,text/markdown,text/plain" data-testid="knowledge-file-input">` 或拖拽区（`onDragOver/onDrop` 仅 Web 层处理）；选中后展示文件名与大小（KB/MB）。
- 客户端预校验：`file.size > 10 * 1024 * 1024` → 本地错误“文件超过 10 MiB 上限，后端会拒绝”；`!file.name` → 提示；扩展名非 `.md/.markdown/.txt` 给出非阻断提示（后端只要求 UTF-8 文本）。这些校验不替代后端校验。
- “上传到知识库”按钮（Upload 图标，`data-testid="knowledge-upload-button"`）：`isUploadingKnowledge` 时 spinner + “上传中…”并禁用；点击 `await uploadKnowledge(file, file.name)`；无选中文件时禁用。
- 成功后展示结果卡：`doc_id`、`chunks_count`（“已写入 N 个知识切片”）；保留上次结果 `lastUpload`，切换域或新上传覆盖。失败由 `ErrorBanner` 显示（如 400 非 UTF-8、502 EMBEDDING_ERROR），保留已选文件可重试。

**样式与标签约定**（`lib/labels.ts` 提供 `domainLabel`、`nodeLabel`、`toolLabel`、`riskLabel`、`sagaStatusLabel`、`runStatusLabel`、`errorHint`）：

| 类别 | 值 → 中文 | 颜色建议（Tailwind） |
| --- | --- | --- |
| 场景 | `it_ops` → IT 运维排障；`industrial_scada` → 矿场与石油监控 | — |
| 节点 | `context_loader` 加载上下文；`agent_planner` 规划决策；`tool_executor` 工具执行；`saga_rollback_node` Saga 回滚；`final_responder` 强制收敛；`memory_writer` 记忆写入与收尾；`runtime` 运行时 | running：sky；done：emerald |
| 工具 | `get_service_metrics` 查询服务指标；`fetch_service_logs` 拉取服务日志；`create_incident_ticket` 创建故障工单；`cancel_incident_ticket` 撤销故障工单；`scale_deployment` 调整副本数；`apply_config_patch` 下发配置补丁；`rollback_config_patch` 回滚配置补丁；`read_artifact_blob` 回读压缩原文；`read_sensor_telemetry` 读取井口遥测；`check_safety_interlock` 检查安全联锁；`log_inspection_event` 记录巡检事件；`delete_inspection_event` 撤销巡检事件；`set_well_valve_state` 调整井口阀门状态 | — |
| 风险 | READ 只读；WRITE_REVERSIBLE 可逆写；IRREVERSIBLE 不可逆高危 | READ：slate/sky；WRITE_REVERSIBLE：amber；IRREVERSIBLE：rose |
| Saga 事务 | RUNNING 执行中；COMMITTED 已提交；COMPENSATING 补偿中；ROLLED_BACK 已回滚；FAILED 回滚失败 | COMMITTED emerald；ROLLED_BACK/FAILED rose；RUNNING sky |
| Saga 步骤 | EXECUTED 已执行；COMPENSATED 已补偿；COMPENSATE_FAILED 补偿失败 | EXECUTED slate；COMPENSATED emerald；COMPENSATE_FAILED rose |
| 记忆徽章 | Active（绿）/ Superseded（灰 + 删除线）/ Persistent（蓝） | emerald / slate / sky |
| 错误提示映射（可选增强） | `THREAD_INTERRUPTED` → 当前会话等待人工审批，请先处理审批卡；`THREAD_NOT_INTERRUPTED` → 当前没有待审批操作；`RATE_LIMIT_EXCEEDED` → 请求过于频繁，请稍后重试；`EVAL_RUNNER_UNAVAILABLE` → 评测尚未接入；`NETWORK_ERROR` → 网络异常，请确认后端服务与代理；`STREAM_ENDED_WITHOUT_TERMINAL` → 事件流提前结束，已尝试从轨迹同步 | — |

## 5. 待明确事项（未决点、采用假设与影响面）

| # | 未决点 | 采用的假设 / 决定 | 影响面 |
| --- | --- | --- | --- |
| 1 | Fork 后是否从检查点自动重放 | **方案 A**：只克隆并切换线程，用户手动继续发送；`override_message` 仅作为克隆快照的覆盖项传给后端，不自动执行 | `store.forkFromCheckpoint`、`TraceSagaPanel` 文案与系统消息；若 Stage 5 改方案 B 需后端新增执行接口并扩 SDK |
| 2 | Fork 后本地 `messages` 如何处理 | 保留父线程可见对话并追加 `role:'system'` 分隔提示；权威状态以服务端克隆快照为准（后端无读取线程消息的接口） | `ChatWorkspace` feed 渲染；分叉后本地展示可能包含检查点之后的旧回合 |
| 3 | 离线评测 `metrics` 的键名与结构 | 由 Stage 6 `evals/runner.py` 定义；前端按 `Record<string, unknown>` 动态渲染、原样展示，不硬编码 5 个键、不补值 | `ContextEvalBoard`、`lib/metrics.ts`；已知 5 项类别见 WORKFLOW 第 6 阶段（冲突问答准确率、前置拦截率、Saga 回滚率、Token 压缩率、RAG Recall@5），中文标签映射为 best-effort |
| 4 | `docker compose --profile web` 启用容器化 Web | Stage 4 不提供 `apps/web/Dockerfile`：compose 的 `build.context: ./apps/web` 访问不到 workspace 内的 `packages/agent-sdk`，且 SPEC 未列 Dockerfile。Stage 4 浏览器验收走宿主机 `pnpm --filter @aegisflow/web dev`（Vite 代理到 `localhost:8000`） | 需要容器化 Web 时须另行调整 compose build context / 构建方案（属后续改动，不在本阶段写权限内） |
| 5 | 浏览器直连后端跨域 | 后端无 CORS 中间件；约定浏览器只使用同源 `/api/v1`（Vite/Nginx 反向代理）。绝对 `baseUrl` 仅用于 Node/Tauri 等非浏览器 SDK 调用 | `createAgentStore` 默认 `/api/v1`；Vite dev 与容器代理必须可用 |
| 6 | `as_of` 的日期时区 | 日期选择器 `YYYY-MM-DD` 按 **UTC 00:00:00** 转 ISO；后端 `ensure_utc` 把 naive 当 UTC。种子“7 天前”要求可用 UTC 日期往回选 7 天 | `ChatWorkspace` 转换逻辑与提示文案；如需按本地日界需另行约定 |
| 7 | 页面刷新后的会话恢复 | Stage 4 不做（无消息历史查询接口）；`threadId` 仅保存在内存 store；`resetThread`/刷新后需重新发起会话。`refreshTrace` 仅恢复轨迹/Saga/Blob 数据，不重建消息气泡 | 用户刷新页面丢失当前会话视图；Fork/审批恢复依赖同一页面会话 |
| 8 | 消息/工具等顺序的权威性 | 以 SSE 到达顺序 + Store 单调 `seq` 为准；`context_compact` 与 `ui_block` 在 `tool_call: succeeded` 之前到达 | `ChatWorkspace` feed 合并排序 |
| 9 | Token 统计口径 | `tokenStats` 为最近一次 `run_complete`（后端按 tx 聚合，含中断前后）；不做多轮累加；KV-cache 命中率为估算 `cached_tokens/prompt_tokens` | `ContextEvalBoard` 文案必须写明“最近一次运行 / 估算” |
| 10 | `context_compact` 原文查看时机 | SSE 不带原文；`fetchArtifactBlob` 先查 `blobs`（每次 `run_complete`/`refreshTrace` 回填全部线程 blobs），未命中则触发 `GET /trace` | 若 `/trace` 暂不可用，弹窗提示并允许重试 |
| 11 | 断流后错过 `hitl_interrupt` | P1：按 3.7 R1 从 `/trace` 的 `hitl_interrupt` 记录重建 `pendingHitl`；P0 至少报 `STREAM_ENDED_WITHOUT_TERMINAL` 并刷新轨迹 | 影响 `refreshTrace` 复杂度；不实现 R1 时断流后需用户手动刷新/重发（但后端已 INTERRUPTED 会 409） |

## 6. 依赖包与版本

### 6.1 `packages/agent-sdk/package.json` 依赖

```text
zustand@^5.1.0: 无 React 的 vanilla store（仅从 zustand/vanilla 导入 createStore）
typescript@^5.9.3: 开发依赖，tsc 编译 ESM + 类型声明（workspace 根提升）
```

- `zustand` 对 `react` 的 peer 是 optional（已核对 registry 元数据），SDK 不装 react 也不会产生必需 peer 警告或打包 React。
- `package.json` 关键字段：

```json
{
  "name": "@aegisflow/agent-sdk",
  "version": "0.1.0",
  "private": true,
  "type": "module",
  "main": "./dist/index.js",
  "module": "./dist/index.js",
  "types": "./dist/index.d.ts",
  "exports": {
    ".": { "types": "./dist/index.d.ts", "import": "./dist/index.js" },
    "./types": { "types": "./dist/types.d.ts", "import": "./dist/types.js" },
    "./store": { "types": "./dist/store.d.ts", "import": "./dist/store.js" }
  },
  "files": ["dist"],
  "sideEffects": false,
  "scripts": {
    "build": "node scripts/check-isolation.mjs && tsc -p tsconfig.json",
    "typecheck": "tsc -p tsconfig.json --noEmit",
    "lint": "tsc -p tsconfig.json --noEmit"
  },
  "dependencies": { "zustand": "^5.1.0" },
  "devDependencies": { "typescript": "^5.9.3" }
}
```

- `tsconfig.json` 关键项：`target: "ES2022"`、`module: "NodeNext"`、`moduleResolution: "NodeNext"`、`lib: ["ES2022", "DOM", "DOM.Iterable"]`（仅为 `fetch/ReadableStream/TextDecoder/Blob/FormData` 类型；运行时不访问 DOM）、`strict: true`、`noUncheckedIndexedAccess: true`、`noImplicitAny: true`、`noUnusedLocals: true`、`noUnusedParameters: true`、`declaration: true`、`declarationMap: true`、`sourceMap: true`、`outDir: "dist"`、`rootDir: "src"`、`verbatimModuleSyntax: true`、`skipLibCheck: true`。因为用 `NodeNext`，SDK 源码内部相对导入必须写 `./types.js`、`./sseClient.js`、`./apiClient.js` 这类带 `.js` 的说明符（TS 会解析到 `.ts` 源文件），产物 `dist` 才是可被 Node ESM 直接加载的合法模块。`src/index.ts` 只做 `export * from './types.js'` 等再导出。
- 隔离门禁 `scripts/check-isolation.mjs`：递归读取 `src/**/*.ts`，剥离 `//`、`/* */` 注释与字符串/模板字面量后，断言不存在 `from 'react' | 'react-dom' | 'react-native'`、`require('react')`、`import('react')`，以及标识符 `window`、`document`、`localStorage`、`sessionStorage`、`indexedDB`、`React`；发现违规打印 `文件:行` 并 `process.exit(1)`。`build` 第一步执行，违规即构建失败。

### 6.2 `apps/web/package.json` 依赖

```text
@aegisflow/agent-sdk@workspace:*: 本地 SDK（仅消费 dist 与类型声明，Web 不直接引用 SDK 的 src）
react@^18.3.1: UI 运行时
react-dom@^18.3.1: DOM 渲染
zustand@^5.1.0: Web 侧 useStore 绑定（与 SDK 的 vanilla store 同一实例）
lucide-react@^0.577.0: 图标
recharts@^2.15.4: metric_chart 折线图、压缩率柱状图
vite@^6.4.6: 开发服务器与生产构建（开发依赖）
@vitejs/plugin-react@^4.7.0: React JSX 转换（开发依赖）
typescript@^5.9.3: 类型检查与编译（开发依赖）
tailwindcss@^3.4.19: 原子 CSS（开发依赖，必须 3.4.x，勿升 4.x）
postcss@^8.5.35: PostCSS 管线（开发依赖）
autoprefixer@^10.7.1: 浏览器前缀（开发依赖）
@types/react@^18.3.33: React 类型（开发依赖）
@types/react-dom@^18.3.7: ReactDOM 类型（开发依赖）
@types/node@^22.20.8: vite.config.ts 中 process 的类型（开发依赖）
```

- 说明：registry 当前最新为 TypeScript 7.0.2 / Vite 8.4.4 / Tailwind 4.3.5 / React 19.3.1 / Recharts 3.11.3；均**不采用**——SPEC 要求 `tailwind.config.ts` + PostCSS 经典配置，Tailwind 4 不兼容；Recharts 3 与 React 18 组合、TS 7 破坏性未知，故锁定上表版本线，均为满足 SPEC 最低版本的真实可安装版本。
- `package.json` 关键字段：

```json
{
  "name": "@aegisflow/web",
  "version": "0.1.0",
  "private": true,
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "tsc -p tsconfig.json --noEmit && tsc -p tsconfig.node.json --noEmit && vite build",
    "preview": "vite preview --host 0.0.0.0 --port 5173",
    "typecheck": "tsc -p tsconfig.json --noEmit && tsc -p tsconfig.node.json --noEmit",
    "lint": "tsc -p tsconfig.json --noEmit && tsc -p tsconfig.node.json --noEmit"
  },
  "dependencies": {
    "@aegisflow/agent-sdk": "workspace:*",
    "lucide-react": "^0.577.0",
    "react": "^18.3.1",
    "react-dom": "^18.3.1",
    "recharts": "^2.15.4",
    "zustand": "^5.1.0"
  },
  "devDependencies": {
    "@types/node": "^22.20.8",
    "@types/react": "^18.3.33",
    "@types/react-dom": "^18.3.7",
    "@vitejs/plugin-react": "^4.7.0",
    "autoprefixer": "^10.7.1",
    "postcss": "^8.5.35",
    "tailwindcss": "^3.4.19",
    "typescript": "^5.9.3",
    "vite": "^6.4.6"
  }
}
```

- `vite.config.ts` 必须的代理逻辑：`const target = process.env.VITE_API_PROXY_TARGET ?? env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000';`，`server: { host: '0.0.0.0', port: 5173, strictPort: true, proxy: { '/api': { target, changeOrigin: true } } }`。SSE 经代理流式透传；后端已发送 `Cache-Control: no-cache`、`X-Accel-Buffering: no`。
- `src/agentStore.ts`：

```ts
import { createAgentStore } from '@aegisflow/agent-sdk';

export const agentStore = createAgentStore(import.meta.env.VITE_API_BASE_URL ?? '/api/v1');
```

  组件内订阅示例：`import { useStore } from 'zustand'; const isStreaming = useStore(agentStore, (s) => s.isStreaming);`（选择器返回稳定值/引用，避免每次返回新对象导致多余重渲染）。

### 6.3 工具链与本机命令

本机 `node v26.15.0`（满足 ≥20），PATH 中没有 `pnpm`；pnpm 9.15.4 位于运行时目录，可通过 `node .../pnpm.cjs` 调用，或在当前 shell 设别名：

```bash
alias pnpm='node "$HOME/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm/bin/pnpm.cjs"'
# 或显式变量：
PNPM="node $HOME/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm/bin/pnpm.cjs"

cd /Users/zhutongqing/Workspace/Agents/Aegisflow
$PNPM install                                                                 # 生成根 pnpm-lock.yaml 与 node_modules
$PNPM --filter @aegisflow/agent-sdk build
$PNPM --filter @aegisflow/web build
# 开发联调（后端已按 Stage 3 运行在 localhost:8000）：
$PNPM --filter @aegisflow/web dev                                              # http://localhost:5173
# 根脚本同样适用：$PNPM build / $PNPM dev / $PNPM lint
```

- `pnpm install` 需网络访问 npm registry；生成的 `pnpm-lock.yaml` 随 Stage 4 交付提交（`node_modules/`、`dist/` 已在 `.gitignore` 忽略）。
- 本机浏览器验收时后端需已启动（`docker compose --profile backend up -d` 或等价方式），且 Vite 代理目标可达；不修改后端代码。

## 7. 任务列表

> 5 个任务（≤5），每项 ≥3 个文件；T01 为基础设施（配置 + 入口 + 依赖声明同任务），T03/T04 在 T02 之后可并行，最终由 T05 总装。每个任务完成后都应保持 `pnpm --filter @aegisflow/agent-sdk build` 与 `pnpm --filter @aegisflow/web build` 零 TypeScript 错误（T01 结束时 Web 为骨架可编译态，T02 完成后 SDK 为完整态）。

| Task ID | Task Name | Priority | Dependencies | Source Files（相对项目根） |
| --- | --- | --- | --- | --- |
| T01 | 工程脚手架、依赖声明与入口骨架 | P0 | 无 | `packages/agent-sdk/package.json`、`packages/agent-sdk/tsconfig.json`、`packages/agent-sdk/src/index.ts`(骨架)、`apps/web/package.json`、`apps/web/tsconfig.json`、`apps/web/tsconfig.node.json`、`apps/web/vite.config.ts`、`apps/web/tailwind.config.ts`、`apps/web/postcss.config.js`、`apps/web/index.html`、`apps/web/src/vite-env.d.ts`、`apps/web/src/index.css`、`apps/web/src/main.tsx`、`apps/web/src/App.tsx`(骨架)、`apps/web/src/agentStore.ts`、`apps/web/src/lib/format.ts`、`apps/web/src/lib/labels.ts` |
| T02 | Agent SDK：契约类型、SSE 客户端、REST 封装与 Zustand Store | P0 | T01 | `packages/agent-sdk/src/types.ts`、`packages/agent-sdk/src/sseClient.ts`、`packages/agent-sdk/src/apiClient.ts`、`packages/agent-sdk/src/store.ts`、`packages/agent-sdk/src/index.ts`(最终)、`packages/agent-sdk/scripts/check-isolation.mjs` |
| T03 | 左侧对话工作区：消息流、动态 UI 卡片与 HITL 审批卡 | P0 | T02 | `apps/web/src/components/ChatWorkspace.tsx`、`apps/web/src/components/HitlApprovalCard.tsx`、`apps/web/src/components/MarkdownMessage.tsx`、`apps/web/src/components/ToolCallCard.tsx`、`apps/web/src/components/UiBlockCard.tsx`、`apps/web/src/components/ArtifactBlobModal.tsx`、`apps/web/src/components/ErrorBanner.tsx` |
| T04 | 右侧工程面板：轨迹 / Saga 回滚 / 双时态记忆时间轴 | P0 | T02 | `apps/web/src/components/TraceSagaPanel.tsx`、`apps/web/src/components/MemoryTimeline.tsx`、`apps/web/src/components/StatusBadge.tsx`、`apps/web/src/lib/diff.ts` |
| T05 | 上下文评测看板、知识库上传与工作台总装验收 | P0 | T03、T04 | `apps/web/src/components/ContextEvalBoard.tsx`、`apps/web/src/components/KnowledgeUploadPanel.tsx`、`apps/web/src/lib/metrics.ts`、`apps/web/src/App.tsx`(最终总装) |

### T01 工程脚手架、依赖声明与入口骨架

- 内容：建立两份 `package.json`（依赖/脚本/导出见第 6 节）、SDK tsconfig、Web tsconfig/tsconfig.node、Vite/Tailwind/PostCSS 配置、`index.html`、`main.tsx`、`index.css`、`vite-env.d.ts`、`App.tsx` 最小可编译骨架（顶部栏占位 + 60/40 两栏占位）、`src/agentStore.ts`、`src/lib/format.ts`、`src/lib/labels.ts`；SDK `src/index.ts` 先导出占位（T02 替换为完整再导出）。
- 验收：
  1. `$PNPM install` 成功，生成根 `pnpm-lock.yaml`；`node_modules/.pnpm` 中 `@aegisflow/agent-sdk` 以 workspace 链接被 `@aegisflow/web` 解析。
  2. `$PNPM --filter @aegisflow/agent-sdk build` 与 `$PNPM --filter @aegisflow/web build` 均成功、零 TS 错误。
  3. `vite.config.ts` 默认代理 `/api` → `http://localhost:8000`，设置 `VITE_API_PROXY_TARGET` 时指向该值；dev server 监听 5173。
  4. Tailwind 配置被 `vite build` 产出 CSS 实际使用（页面含 Tailwind 类样式）。

### T02 Agent SDK：契约类型、SSE 客户端、REST 封装与 Zustand Store

- 内容：按 3.1 落 `types.ts` 全部类型；按 3.3 实现 `SseParser`/`streamSse`/`SseHttpError`；按 3.4 实现 `createApiClient` 与 `AegisApiError`；按 3.5–3.7 实现 `createAgentStore` 全部状态、actions、事件 reducer、流收尾与恢复规则（R1/R2 至少 R1）；落 `scripts/check-isolation.mjs` 并接入 `build`；`index.ts` 完成公共导出。
- 验收：
  1. `$PNPM --filter @aegisflow/agent-sdk build` 成功，`dist/` 含 `index/types/sseClient/apiClient/store` 的 `.js`、`.d.ts`（及 map）；`$PNPM --filter @aegisflow/agent-sdk typecheck` 零错误。
  2. `node packages/agent-sdk/scripts/check-isolation.mjs` 退出码 0；人工 `grep -nE "\\b(react|react-dom|window|document|localStorage|sessionStorage)\\b" packages/agent-sdk/src/*.ts` 无违规命中（注释除外）。
  3. 解析器边界自测（可在 shell 用 node 临时脚本或由 QA 单测覆盖）：同一事件被拆成多个 chunk（含中文被拆在 UTF-8 多字节中间）、`\r\n` 分隔、`data:` 多行拼接、注释行 `: keep-alive`、无 `event` 默认 `message`、`id` 更新与末尾无空行的防御性派发。
  4. Store 具备 SPEC 10.1 的 9 个状态字段与 5 个必需方法签名；`sendMessage` 在 `pendingHitl != null` 时不发请求且写 `HITL_PENDING`；收到 `run_complete`/`hitl_interrupt` 后 `isStreaming=false` 且不再处理后续事件；EOF 无终态写 `STREAM_ENDED_WITHOUT_TERMINAL`；`abortStream` 后迟到事件不改变状态。

### T03 左侧对话工作区：消息流、动态 UI 卡片与 HITL 审批卡

- 内容：按 4.5 实现 `ChatWorkspace`（feed 合并排序、滚动、输入区、`as_of` 日期、停止按钮）、`HitlApprovalCard`（草稿/JSON 校验/深比较自动 approve|edit/reject）、`MarkdownMessage`、`ToolCallCard`、`UiBlockCard`（metric_chart Recharts + alert_card/未知降级）、`ArtifactBlobModal`、`ErrorBanner`。所有数据经 store；不直接 fetch。
- 验收：
  1. `$PNPM --filter @aegisflow/web build` 零 TS 错误。
  2. `grep -rnE "fetch\\(|XMLHttpRequest|EventSource|axios" apps/web/src/components` 无命中（网络只在 SDK）。
  3. 静态/交互自查：审批卡对非法 JSON 显示 `jsonError` 且不发请求；草稿与 `editable_args` 相同发 `approve`，改动任一键后发 `edit` 且 `editedArgs` 为完整对象；`isSubmittingHitl` 时按钮禁用；`pendingHitl != null` 时输入框与发送按钮禁用；`as_of` 选日期后发送体含 `as_of` ISO 串，留空则不带；`stop-button` 调 `abortStream`。
  4. `UiBlockCard` 对 `series` 中 `null` 值不连线；`thresholds` 渲染 `ReferenceLine`；未知 `block_type` 不崩溃。

### T04 右侧工程面板：轨迹 / Saga 回滚 / 双时态记忆时间轴

- 内容：按 4.5 实现 `TraceSagaPanel`（节点卡片、耗时/状态、Fork 展开确认、Saga 栈降序、回滚高亮与 reason）、`MemoryTimeline`（实体分组、三色徽章与删除线、版本链 Diff、时间点查询器）、`StatusBadge`、`lib/diff.ts`。
- 验收：
  1. `$PNPM --filter @aegisflow/web build` 零 TS 错误。
  2. `TraceSagaPanel`：节点 `running` → `done` 更新同一卡片；空 `checkpoint_id` 时 Fork 禁用；Fork 确认后调用 `forkFromCheckpoint(checkpointId, override?)`，成功后由 store 切换线程并插入系统分隔消息；Saga 步骤按 `step_order` 降序；`rollbackEvent` 或 `ROLLED_BACK/FAILED` 时区块高亮且显示每条逆序补偿的 `tool → compensate_tool` 与状态。
  3. `MemoryTimeline`：Superseded 条目有 `line-through` 与灰色徽章；Active 绿色；PERSISTENT 蓝色；选择历史时间点后每个实体只高亮其在该时间生效的版本；`fetchMemoryTimeline` 成功后该组以权威 `versions` 展示。

### T05 上下文评测看板、知识库上传与工作台总装验收

- 内容：按 4.5 实现 `ContextEvalBoard`、`KnowledgeUploadPanel`、`lib/metrics.ts`，并将 T01 的 `App.tsx` 骨架替换为最终总装：顶部导航（场景下拉、新建会话、4 Tabs、runStatus）、左 60% `ChatWorkspace`、右 40% 四个面板切换、全局 `ErrorBanner`、首屏 `loadDomains` + `loadEvalLatest`。
- 验收：
  1. DoD 命令零 TypeScript 错误：`$PNPM --filter @aegisflow/agent-sdk build && $PNPM --filter @aegisflow/web build`；`$PNPM lint` 通过（两包 `lint` 为 tsc 检查）。
  2. `grep -rnE "fetch\\(|XMLHttpRequest|EventSource|axios" apps/web/src/components` 无命中；`packages/agent-sdk/src` 隔离门禁通过。
  3. 评测：后端 `POST /evals/run` 返回 503 时页面出现文本 **“评测尚未接入”**（`data-testid="eval-unavailable"`），指标表为空且无任何估算数字；若后端返回 `{run_id, metrics}`，表格逐项显示 `metrics` 原始条目。
  4. 浏览器手工验收（后端运行于 `localhost:8000`，`$PNPM --filter @aegisflow/web dev` 打开 `http://localhost:5173`）：
     - 顶栏场景下拉可在“IT 运维排障 / 矿场与石油监控”间切换，切换后线程区清空且记忆面板加载对应域的种子（industrial_scada 显示 `well_03_pressure_threshold` 的 Active 12.0 MPa 与 Superseded 10.0 MPa，以及 `well_03_max_design_limit` 的 Persistent 15.0 MPa）；“新建会话”清空线程状态。
     - 发送消息可看到 `token_delta` 逐片增长的 Markdown 气泡、折叠式工具调用卡片（风险徽章/状态/参数/预览）、`ui_block` 的 Recharts 折线图；对话框输入 `as_of` 日期再发送可在请求中携带（Network 面板核对 body）。
     - `fetch_service_logs` 触发压缩后出现指针徽章，ContextEvalBoard 显示 raw vs compressed 柱状图，点击可查看原文；token 区显示 run_complete 四项统计与估算 KV-cache 命中率。
     - `industrial_scada` 触发 `set_well_valve_state`：出现审批卡（影响面 Diff + JSON 编辑器）；修改参数后点“批准执行”，后端实际以修改后的参数执行（`tool_call: started` 生效参数和最终结果可核对），流继续到 `run_complete`；另一次流程点“拒绝并回滚”，对话流与轨迹面板出现 `saga_rollback` 高亮及逆序补偿链。
     - 轨迹面板每个节点显示耗时与状态；点击某节点 Fork 后顶栏线程变为 `fork-…`，消息区出现系统分隔提示，随后在新线程输入并发送可继续运行。
     - 右侧“知识库上传”Tab 上传 UTF-8 `.md` 文件返回 `doc_id` 与 `chunks_count`；非 UTF-8/超限显示后端错误。
     - 右侧 4 个 Tab 可切换，60/40 分栏在 ≥1024px 宽度下保持。
  5. 不修改 `backend/`、`mcp_servers/`、`evals/`：`git status` 应只出现 Stage 4 范围的 `packages/agent-sdk/`、`apps/web/`、根 `pnpm-lock.yaml`（以及既有未提交的记忆/文档不混入提交）。

## 8. 共享知识（跨模块约定）

1. **响应与错误格式**：REST 成功响应为后端 JSON 原样（无统一 `data` 包装）；错误统一 `{code, message, detail}`。SDK 只抛 `AegisApiError`（或返回 `StoreError`），UI 不解析原始响应文本。禁止在组件内手写 `fetch` 或拼 `/api/v1` 路径。
2. **Base URL 与代理**：浏览器默认使用同源 `/api/v1`；本地 Vite 代理 `/api` → `http://localhost:8000`（或 `VITE_API_PROXY_TARGET`）；后端无 CORS，不得在浏览器直连 `http://localhost:8000`。非浏览器 SDK 调用可传绝对地址 `createAgentStore('http://127.0.0.1:8000/api/v1')`。
3. **时间格式**：所有后端时间为 ISO 8601 UTC（`+00:00` 或 `Z`）；UI 展示用本地时区 `Intl.DateTimeFormat('zh-CN', { hour12: false, ... })` 或等价 `toLocaleString`，`title` 保留原始 ISO；`as_of` 发送统一 `toISOString()`（UTC 带 `Z`）。日期比较一律 `Date.parse()` 得 epoch ms，不比较字符串。
4. **命名与代码规范**：TypeScript strict + `noUncheckedIndexedAccess` + `noImplicitAny`，禁止 `any`（用 `unknown` + 类型守卫）；类型导入用 `import type`；SDK 内部相对导入带 `.js` 后缀；React 函数组件 PascalCase 导出（named export，`App` 可 default）；hooks 只在 Web 层；工具函数 camelCase；后端字段保持 snake_case（SDK 类型照抄后端字段名，视图类型用 camelCase 并集中在一处映射，避免两套命名混用）。SDK 视图类型字段如 `traceNodes`（camelCase）与后端 `node_name` 等的映射在 reducer 完成。
5. **SDK 边界**：`packages/agent-sdk` 只允许 `zustand/vanilla` 与标准 Fetch API（`fetch` / `ReadableStream` / `TextDecoder` / `AbortController` / `FormData` / `Blob`）；严禁 React、CSS、`window`/`document`/`localStorage`/`sessionStorage`。`apps/web` 不得绕过 store 调用 `apiClient`/`sseClient`（仅 `src/agentStore.ts` 创建实例）。
6. **状态与不可变性**：Zustand `set` 始终返回新数组/新对象；更新消息/节点/工具卡片用 `map`/展开生成新引用，保证 selector 能感知变化。token 追加只重建当前助手消息与 `messages` 数组；组件 selector 尽量返回原始值或稳定引用，避免返回新对象字面量。
7. **加载与错误态**：每个异步动作都有独立 loading 标志（`isLoadingDomains/isStreaming/isSubmittingHitl/isForking/isRefreshingTrace/isLoadingMemory/isUploadingKnowledge/isRunningEvaluation/isLoadingEvalHistory`），触发期间禁用对应按钮并显示 spinner；错误统一进 `error`（可关闭），`EVAL_RUNNER_UNAVAILABLE` 例外走 `evalUnavailable` 专属态。
8. **SSE 契约**：事件类型仅 9 种，不新增不改名；`run_complete`、`hitl_interrupt` 是终态；`id` 保存到 `lastEventId`；未知事件忽略、非法 JSON 报 `STREAM_PROTOCOL_ERROR`；非幂等 POST 不自动重发。
9. **测试与验证命令**：`$PNPM --filter @aegisflow/agent-sdk build`、`$PNPM --filter @aegisflow/web build`、`$PNPM lint` 零 TypeScript 错误；隔离门禁脚本退出码 0；组件内无直接网络调用 grep。QA 编写 SDK 单测时优先覆盖：`SseParser` 分块/多行/CRLF/id、`AegisApiError` 归一（含 503 EVAL_RUNNER_UNAVAILABLE、429 Retry-After、422）、store reducer 9 事件、FIFO 工具配对（含 HITL edit args 保留 started）、终态停止、EOF 无终态、abort 丢弃迟到事件、Fork 切换线程、503 不产生 metrics。
10. **安全**：不在前端存储或展示任何密钥；Markdown 渲染不使用 `dangerouslySetInnerHTML`；审批卡只把用户可见草稿透传给 `/resume`；`artifacts` 原文可能含日志，渲染用文本节点，不执行 HTML。
11. **提交边界**：Stage 4 只新增/修改 `packages/agent-sdk/`、`apps/web/` 与根 `pnpm-lock.yaml`（及本设计文档，由架构师落盘）；禁止改动 `backend/`、`mcp_servers/`、`evals/`、`docker-compose.yml`、根 `package.json`。

## 9. 任务依赖图

```mermaid
graph TD
    T01["T01 工程脚手架、依赖声明与入口骨架"] --> T02["T02 Agent SDK：类型 / SSE / API / Store"]
    T02 --> T03["T03 左侧对话工作区与 HITL 审批卡"]
    T02 --> T04["T04 右侧轨迹、Saga 回滚与记忆时间轴"]
    T03 --> T05["T05 上下文评测看板、知识库上传与总装验收"]
    T04 --> T05
```

说明：T03 与 T04 仅共享 store 契约（T02 冻结）与 `lib/format.ts`/`lib/labels.ts`（T01 提供），写文件集合互斥，可在 T02 完成后并行；T05 独占 `App.tsx` 最终总装与其余两个面板文件。任务顺序即建议实现顺序 T01 → T02 →（T03 ∥ T04）→ T05。

## 待明确 / 假设

- **Fork 重放**：按方案 A 实现——只按 `checkpoint_id` 克隆并切到新线程，由用户继续输入触发后续运行；不自动重放（后端无自动执行接口）。
- **评测指标**：`metrics` 键由 Stage 6 runner 定义，前端动态渲染原始键值，不硬编码 5 个键、不补值；503 `EVAL_RUNNER_UNAVAILABLE` 显示“评测尚未接入”。
- **容器化 Web**：`apps/web` 不新增 Dockerfile；`docker compose --profile web` 的 `build.context: ./apps/web` 无法访问 workspace 内 SDK，需后续调整 compose/构建方案，本阶段浏览器验收用宿主机 pnpm dev。
- **跨域**：后端无 CORS；浏览器只走同源 `/api/v1` 代理。绝对 `baseUrl` 仅用于非浏览器调用方。
- **as_of**：日期选择器按 UTC 00:00:00 解释并转 ISO 发送；历史时间点查看器仅做客户端版本链筛选，二者语义独立。
- **刷新与历史**：不做页面刷新后的会话消息恢复（无会话消息查询接口）；`threadId` 等仅驻留内存 store。
- **统计口径**：`tokenStats` 为最近一次 `run_complete`（tx 聚合）；KV-cache 命中率为估算 `cached_tokens / prompt_tokens`；压缩节省率按 `context_compact` 上报值汇总。
- **顺序与配对**：以 SSE 到达顺序 + 单调 `seq` 为准；`tool_call` 按工具名 FIFO 配对，终态不覆盖已记录的生效参数；回滚详情以 `/trace` 为权威、SSE steps 为即时回退。
- **版本**：TypeScript 5.9.x / React 18.3 / Vite 6.x / Tailwind 3.4.x / Recharts 2.15.x / Zustand 5.1.x；不升级至 registry 最新的 TS 7 / Vite 8 / Tailwind 4 / React 19 / Recharts 3。
