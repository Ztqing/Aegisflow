> 类型：契约
> 读者：调用或修改 REST/SSE 的后端、SDK、前端工程师与 QA
> 真源：backend/app/api/*.py、backend/app/core/stream.py、backend/app/runtime.py、packages/agent-sdk/src/types.ts 与 backend/tests/test_stage3_api.py、test_stage3_graph.py、test_stage5_fix_hitl.py
> 更新触发：增删路由、改请求/响应字段、改 SSE 事件或错误映射时同批修改
> 规模上限：300

# 现行 REST 与 SSE 契约（API_SSE）

## 范围

本文记录 `/api/v1` 下现行路由的实际行为与 SSE 事件的真实字段；数值口径、引擎语义仍看 [SPEC](SPEC.md)。REST/SSE 是本文的唯一真源：字段名、事件名与 HTTP 状态以本文为准，协议边界与已知限制见 §3.1。时间字段均为带时区的 ISO 8601 字符串。

## 条款

## 1 通用约定

- **错误响应体**：非流式请求出错时统一为 `{"code": "…", "message": "…", "detail": {…}}`；HTTP 状态取 `api/errors.py` 的映射表。Pydantic 请求校验失败返回 422，`code = INVALID_ARGUMENTS`，`detail.errors` 为字段错误列表；未知路由 404 `NOT_FOUND`，方法不符 405 `METHOD_NOT_ALLOWED`；未捕获异常 500 `INTERNAL_ERROR`，不回显堆栈。全部错误码与默认状态见 [CODING](../conventions/CODING.md)。
- **流式与限流**：`/chat/stream` 与 `/resume` 先过限流与校验，失败返回 JSON 错误，通过后才返回 `text/event-stream`（`Cache-Control: no-cache`、`X-Accel-Buffering: no`）。限流的客户端标识取请求头 `X-Client-Id`（去空白、截断至 128 字符），缺省取来源 IP；超出 `RATE_LIMIT_RPM` 返回 429 `RATE_LIMIT_EXCEEDED`，附 `Retry-After` 与 `detail.limit`、`detail.retry_after_sec`。
- **健康检查**：`GET /api/v1/health` 始终 200，返回 `{"status": "ok" | "degraded", "checks": {"database": bool, "redis": bool, "mcp": {"it_ops": bool, "industrial_scada": bool}, "seed": "ok" | "failed"}, "seed_error": str | null}`；`status` 只看数据库与 Redis。

## 2 路由清单

### 2.1 `POST /api/v1/chat/stream`

请求体 `ChatStreamRequest`（`extra="ignore"`）：`thread_id: str | null`（缺省生成 32 位十六进制）、`domain_id: str`、`message: str`、`as_of: datetime | null`（naive 视为 UTC）。

处理顺序：限流 → 消息非空且非纯空白（否则 400 `INVALID_ARGUMENTS`）→ 域存在（否则 404 `DOMAIN_NOT_FOUND`）→ `thread_id` 不超过 128 字符（400）→ 已有会话的域必须一致（400）→ 挂起中的线程拒绝新消息（409 `THREAD_INTERRUPTED`，提示改走 `/resume`）。新线程插入 `sessions` 行（标题取消息前 80 字符），复用线程置 `ACTIVE`；随后为本轮新建一条 `RUNNING` 状态的事务，记录该线程 Redis 流末尾 id，在独立后台任务中驱动图运行并返回 SSE。客户端断开不中断后台任务，事件从 `session_init` 开始推送。

### 2.2 `POST /api/v1/chat/{thread_id}/resume`

请求体 `ResumeRequest`：`decision: "approve" | "edit" | "reject"`、`edited_args: dict = {}`、`reason: str | null`；决策另由 `HitlDecision` 校验（`extra="forbid"`，多传字段或非法值返回 400 `INVALID_HITL_DECISION`）。

线程不存在 404 `THREAD_NOT_FOUND`；没有待处理的 `interrupt` 返回 409 `THREAD_NOT_INTERRUPTED`；checkpoint 中缺事务为 404 `SAGA_TRANSACTION_NOT_FOUND`；事务不是 `RUNNING` 返回 409 `SAGA_TRANSACTION_NOT_ACTIVE`。通过后从 PostgreSQL checkpoint 用 `Command(resume=决策)` 继续同一事务并返回 SSE（先发一次 `session_init`）。`approve` 按原参数、`edit` 在原参数上浅合并 `edited_args`、`reject` 回滚；批准或改参的成功观测带运行时提示 `HITL_APPROVED_AND_EXECUTED` 与生效参数。

### 2.3 `POST /api/v1/chat/{thread_id}/fork`

请求体 `ForkRequest`：`checkpoint_id: str`（必填）、`override_message: str | null`、`override_args: dict = {}`。线程不存在 404 `THREAD_NOT_FOUND`；检查点不属于该线程 404 `CHECKPOINT_NOT_FOUND`；空 `checkpoint_id` 或无法应用覆盖项为 400 `INVALID_ARGUMENTS`。

Fork 在单个事务内把父线程从该检查点起的检查点链（含 `checkpoint_writes` 与该线程的 `checkpoint_blobs`）复制到新线程 `fork-<32 位十六进制>`，并插入同域的新会话。`override_message` 替换快照中最后一条用户消息；`override_args` 浅合并到最后一条带工具调用的 AI 消息的待执行调用（无待执行调用时取最后一个）。覆盖失败时清理刚建的新线程与本轮复制的检查点后报错。只克隆不重放，返回 `{"new_thread_id": "fork-…"}`，由用户在新线程继续发消息推进。

### 2.4 `GET /api/v1/threads/{thread_id}/trace`

线程不存在 404 `THREAD_NOT_FOUND`。返回：

- `traces`：按 `trace_id` 升序的数组，每项 `trace_id, thread_id, checkpoint_id, node_name, event_type, payload, latency_ms, prompt_tokens, cached_tokens, completion_tokens, created_at`；`event_type` 取 `node_started`、`node_completed`、`tool_call`、`context_compact`、`ui_block`、`hitl_interrupt`、`run_complete`、`run_failed`，`payload` 已是解析后的对象并带 `tx_id`。
- `saga_tx`：该线程最近一次事务（按 `created_at DESC, tx_id DESC`）或 `null`，字段 `tx_id, thread_id, domain_id, status, error_message, created_at, updated_at`。
- `saga_steps`：仅属于 `saga_tx` 的步骤，按 `step_order ASC, step_id ASC`，字段 `step_id, tx_id, step_order, tool_name, args, result, compensate_tool, compensate_args, status, executed_at`。
- `blobs`：该线程全部 `artifact_blobs`，按 `created_at ASC, blob_id ASC`，字段 `blob_id, thread_id, source_tool, summary_text, raw_content, raw_tokens, compressed_tokens, created_at`。

### 2.5 记忆、知识库与场景

- `GET /api/v1/memories?domain_id=…&active_only=true`：`domain_id` 必填；`active_only=false` 时含已被替代的版本。返回 `{"items": [MemoryRecord]}`，按 `entity_key ASC, valid_from ASC, id ASC`；每项 `id, domain_id, entity_key, volatility, content, valid_from, valid_to, ingested_at, superseded_by, source_thread`。
- `GET /api/v1/memories/{entity_key}/timeline?domain_id=…`：路径键先规范化（大写与连字符折叠为小写下划线，无字母数字则 400）；返回 `{"entity_key": 规范化后的键, "versions": [MemoryRecord]}`，按 `valid_from ASC, id ASC`，无记录时为空数组。
- `POST /api/v1/knowledge/upload`：`multipart/form-data`，字段 `domain_id` 与 `file`（UTF-8 的 Markdown / 文本）。空文件名、超过 10 MiB、非 UTF-8 或空内容为 400 `INVALID_ARGUMENTS`，未知域 404。成功返回 `{"doc_id": "…", "chunks_count": int}`（`chunks_count` 为子切片数）。
- `GET /api/v1/knowledge/search?domain_id=…&q=…&top_k=5`（辅助接口）：`q` 非空，`top_k` 取 1–20；返回 `{"domain_id", "query", "items": [KnowledgeHit 字典]}`。
- `GET /api/v1/domains`：从 `domains` 表读场景，按 `domain_id` 升序，每项附带后端策略注册表的 `tools`（`ToolPolicy` 列表，按 `tool_name` 升序）。返回 `{"domains": [{domain_id, display_name, description, tools}]}`。
- `GET /api/v1/domains/{domain_id}/tools`（辅助接口）：未知域 404；返回 `{"domain_id", "tools": [ToolPolicy]}`。

`ToolPolicy` 序列化字段：`tool_name, domain_id, risk_level, preconditions, compensate_tool, compensate_arg_map, timeout_sec, max_retries`。

### 2.6 评测

- `POST /api/v1/evals/run`：请求体 `{"domain_id": "all" | "it_ops" | "industrial_scada"}`（缺省 `all`，其他值 422 `INVALID_ARGUMENTS`）。调用 `evals.runner.run_eval`（同步函数，在线程池中执行），成功返回 `{"run_id": "…", "metrics": {…}}`；runner 单飞被占用返回 409 `EVAL_RUNNER_BUSY`；runner 不可用或抛 `NotImplementedError` 返回 503 `EVAL_RUNNER_UNAVAILABLE`；其余异常或返回结构不符返回 502 `EVAL_RUNNER_FAILED`，不编造指标。`metrics` 的键由 runner 按域给出（`all` 含五项主指标）。
- `GET /api/v1/evals/latest`：返回最近 20 条、按 `created_at DESC, run_id DESC` 的 `{"runs": [{run_id, domain_id, total_cases, metrics, details, created_at}]}`，`metrics` 与 `details` 为解析后的对象。

## 3 SSE 协议与事件字段

每条事件含 `id: <entry_id>`、`event: <type>`、`data: <单行 JSON>`，以空行结束。`data` 由发布端用 `sort_keys=True` 序列化；`id` 是 Redis Stream 中严格单调的 entry id。图运行时把事件写入 `aegis:stream:{thread_id}`（TTL 3600 秒，字段 `event`、`data`、`id`），HTTP 生成器从开流前记录的末尾 id 之后阻塞读取，读到 `run_complete` 或 `hitl_interrupt` 即结束本次 HTTP 流；后台任务结束且流中没有新事件时也结束，不补造事件。

| `event` | `data` 字段（到当前代码为止） | 何时发出 |
| --- | --- | --- |
| `session_init` | `thread_id: str, tx_id: str, domain_id: str` | 每轮新对话与每次 `/resume` 开始时各一次（恢复时 `tx_id` 不变） |
| `node_update` | `checkpoint_id: str, node: str, status: "running"｜"done", latency_ms: int` | 每个节点进入（`running`，耗时 0）与完成（`done`，耗时毫秒）；`running` 以线程、检查点、节点、事件类型四元组去重 |
| `token_delta` | `delta: str` | `agent_planner` 与 `final_responder` 流式输出每段文本 |
| `tool_call` | `tool: str, risk_level: "READ"｜"WRITE_REVERSIBLE"｜"IRREVERSIBLE", args: object, status: "started"｜"succeeded"｜"failed", result_preview: str` | 非高危调用开始前发 `started`，结束时发 `succeeded` 或 `failed`；高危调用在人工决策后、真正执行前发 `started`（`args` 为生效参数，被拒绝时不发 `started`）；失败预览为观测前 300 字符加省略号 |
| `context_compact` | `blob_id: str, tool: str, raw_tokens: int, compressed_tokens: int, summary: str` | 工具观测超过阈值并落盘后 |
| `hitl_interrupt` | `tx_id: str, tool: str, risk_level: "IRREVERSIBLE", impact_diff: {target_entity, current_value, proposed_value, risk_description}, editable_args: object` | 不可逆工具通过前置校验后挂起；**没有 `args` 字段**，原始参数在 `editable_args` |
| `saga_rollback` | `tx_id: str, reason: str, steps: [{tool: str, compensate_tool: str, status: "COMPENSATED"｜"COMPENSATE_FAILED"}]` | 回滚完成时；`steps` 已是逆序补偿的执行顺序，幂等重入不重复发 |
| `ui_block` | `block_type: "metric_chart"｜"alert_card", title: str, payload: object` | 工具成功结果携带 `ui_block` 时原样转发（缺 `block_type` 或 `title` 则不发） |
| `run_complete` | `prompt_tokens: int, cached_tokens: int, completion_tokens: int, total_latency_ms: int` | `memory_writer` 收尾时，数值取本次事务在 `run_traces` 的汇总 |

`node` 取值即六个节点名；`run_failed` 只写入轨迹，不发 SSE。`tool_call.args` 与 `hitl_interrupt.editable_args` 都是模型给出的原始参数对象；人工改参后所有出口（SSE、追踪、审计步骤）使用合并后的生效参数。

### 3.1 协议边界与已知限制

- `hitl_interrupt` 不携带 `args`；`tool_call.result_preview` 是截断预览而非完整结果；`saga_rollback.steps` 只含三个字段，不含步骤序号。
- `node_update.checkpoint_id` 是该节点开始执行时所在检查点的真实 id；运行时拿不到时为空串，前端据此禁用 Fork。
- HTTP 入口每次从当次流末尾读起，不读取客户端 `Last-Event-ID`；按 id 补发由 `redis_client.read_stream_events`（`XRANGE` 严格大于给定 id）提供，SDK 的 `SseParser` 能解析 `id:` 行并保留最近事件 id。
- 后端没有 CORS 中间件，浏览器经同源 `/api/v1` 代理访问（Web 运行时由 `apps/web/server.mjs` 反代到后端）；跨域调用方需自行代理。

## 验收

- [ ] `backend/.venv/bin/pytest backend/tests/test_stage3_api.py -q` 通过：错误响应体、429 的 `Retry-After`、域与策略列表、记忆排序与键规范化、评测接口的 200 / 409 / 502 / 503 分支。
- [ ] `backend/.venv/bin/pytest backend/tests/test_stage3_graph.py -q` 通过：一轮对话的严格事件序列、多工具逐个执行、护栏拦截零 MCP 调用、Saga 回滚事件、步数上限收敛。
- [ ] `backend/.venv/bin/pytest backend/tests/test_stage5_fix_hitl.py backend/tests/test_stage3_hitl_fork.py -q` 通过：审批 / 改参 / 拒绝的事件与生效参数，Fork 克隆与覆盖项持久化。
- [ ] 手工核对：

```bash
curl -s http://localhost:8000/api/v1/health
curl -s http://localhost:8000/api/v1/domains
curl -N -X POST http://localhost:8000/api/v1/chat/stream \
  -H 'Content-Type: application/json' -H 'X-Client-Id: smoke-1' \
  -d '{"domain_id":"it_ops","message":"查看 payment-svc 最近 15 分钟指标"}'
```

  输出依次应见到 `session_init`、`node_update`、`token_delta`、`tool_call`（`get_service_metrics` 成功时附 `ui_block`）与末尾的 `run_complete`。
- [ ] `grep -n "EVENT_" backend/app/core/stream.py` 列出的 9 个事件名与 `packages/agent-sdk/src/types.ts` 的 `SSE_EVENT_TYPES` 完全一致。
