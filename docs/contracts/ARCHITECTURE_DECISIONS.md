> 类型：契约
> 读者：在改架构、评估替代方案或审计「为什么这样做」的工程师
> 真源：docker-compose.yml、backend/app/db/init.sql、backend/app/core/saga/、backend/app/core/memory/、backend/app/core/context/、packages/agent-sdk/ 与 backend/tests/
> 更新触发：推翻或修改任一已锁定决策（须先征得评审同意）时同批修改本表与验收判据
> 规模上限：300

# 架构决策记录（ADR）

## 范围

本文记录 AegisFlow 五项已锁定的架构决策：每项的现行约束写在「条款」，理由与否掉的方案写在「决策」，如何确认没有被悄悄回退写在「验收」。实现细节以 [SPEC](SPEC.md) 为准。

## 条款

| 编号 | 决策 | 状态 | 现行约束（不得违背的部分） |
| --- | --- | --- | --- |
| ADR-001 | PostgreSQL（pgvector）一库多用，不单独引入图数据库或专用向量库 | 已锁定，生效 | 关系业务表、LangGraph Checkpointer、双时态记忆（HNSW + GIN）、父子 RAG 切片与 Saga 事务日志同在一个 `pgvector/pgvector:pg16` 实例；Redis 7 只承担锁、限流、缓存与 SSE 缓冲。 |
| ADR-002 | 双时态加易变度分层结构化记忆，而非纯向量切片或本地 Markdown 文件 | 已锁定，生效 | `memories` 显式建模 `[valid_from, valid_to)`、`ingested_at`、`superseded_by` 与 `volatility`（`PERSISTENT` / `EVOLVING`）；演进只关闭旧行、不删除不覆盖；多租户按 `domain_id` 隔离，历史查询用 `as_of`，不使用时间衰减加权。 |
| ADR-003 | 确定性前置护栏加 Saga 逆序补偿保障写操作安全，不依赖 Prompt 软约束 | 已锁定，生效 | `SagaCoordinator` 与 `ToolPolicy` 用确定性代码强制校验前置只读工具；可逆写操作写 `saga_steps` 并在终态失败时按 `step_order DESC` 补偿；不可逆操作经 LangGraph `interrupt()` 挂起进入 HITL 影响面审批。 |
| ADR-004 | 稳定前缀加可逆指针压缩的上下文工程，优先于有损对话摘要 | 已锁定，生效 | `Message[0]` 静态系统前缀与工具定义字节级稳定；超长工具观测原文落 `artifact_blobs` 并注入带 ID 指针的结构化摘要；失败调用记录保留不擦除，细节经 `read_artifact_blob` 回读。 |
| ADR-005 | 前端采用 Monorepo 无 DOM 依赖的 `agent-sdk` 加统一 SSE 事件协议 | 已锁定，生效 | 通信、SSE 解析与 Zustand 状态机在 `packages/agent-sdk` 内，首批界面是 Vite + React 的 Web 控制台；UI 与 SDK 只通过协议与状态层衔接。 |

## 决策

### ADR-001：pgvector 一库多用

- **原方案**：用一个 `pgvector/pgvector:pg16` 实例同时承担关系业务表、LangGraph Checkpointer、双时态记忆（HNSW + GIN 混合检索）、父子 RAG 切片与 Saga 事务日志，Redis 7 处理锁与缓存。
- **理由**：跨表操作（双时态版本链写入、Saga 步骤落库与主表状态更新）能在单一 ACID 事务内完成，免去跨异构存储的分布式一致性难题；同时降低 `docker compose up` 的部署门槛与内存占用，保证单机一键可复现。
- **放弃的方案**：另引图数据库存关系、另引专用向量库存记忆与切片、用 Redis 存 Saga 状态。这些方案会把一次版本链更新或一次补偿切进多个存储的分布式事务。

### ADR-002：双时态加易变度分层的结构化记忆

- **原方案**：在 `memories` 表中显式建模 `[valid_from, valid_to)`、`ingested_at`、`superseded_by` 与 `volatility`（`PERSISTENT` / `EVOLVING`）。
- **理由**：传统向量库新旧事实同时可被召回，容易让模型拿过期阈值回答；按时间衰减又会误伤永久红线规程。结构化版本链按时间点取唯一现行事实，并把「长期有效的硬约束」与「会变更的状态」分开。相比单人本地 Markdown 蒸馏，数据库存储支持多用户并发安全写入、按 `domain_id` 的行级隔离以及精确 `as_of` 的合规审计。
- **放弃的方案**：只做向量切片不做版本链；按时间远近加权排序；把事实蒸馏进本地 Markdown 文件。

### ADR-003：确定性护栏加 Saga 逆序补偿

- **原方案**：`SagaCoordinator` 与 `ToolPolicy` 用确定性代码强制校验前置只读工具依赖；可逆写操作压栈，终态失败时 LIFO 逆序补偿；不可逆操作通过 LangGraph `interrupt()` 挂起进入 HITL 影响面预演审批。
- **理由**：大语言模型的输出具有非确定性且易受提示词注入影响，生产级安全红线与多步事务一致性必须由代码级状态机与补偿机制兜底；模型只负责决定做什么，能否执行、如何撤回由运行时决定。
- **放弃的方案**：只在 System Prompt 里要求「先查再写」；失败直接重试不做补偿；两阶段提交式阻塞写。

### ADR-004：稳定前缀加可逆指针压缩

- **原方案**：保持 `Message[0]` 静态系统前缀与工具定义字节级不变；超长工具观测落盘 `artifact_blobs` 并注入带 ID 指针的结构化摘要；保留失败调用记录不擦除。
- **理由**：Agent 多轮交互中输入提示词远大于输出，稳定前缀能最大化模型服务的 Prefix/KV-Cache 命中率并降低首 token 延迟；可逆指针控制上下文长度的同时允许模型按需回读原始细节，不会像有损摘要那样丢掉关键错误码或数值（同一摘要可能把致命报错磨成「存在一些错误」）。
- **放弃的方案**：每轮重写系统提示插入时间或会话信息；把超长输出直接截断；用 LLM 改写历史对话做滚动摘要。

### ADR-005：Monorepo 无 DOM 依赖的 `agent-sdk` 与统一 SSE 事件协议

- **原方案**：把通信、SSE 流解析与 Zustand 状态机抽到 `packages/agent-sdk`，首批交付 Vite + React Web 控制台。
- **理由**：协议驱动 UI 与 SDK 解耦后，核心协议与状态层不绑浏览器，同一套客户端可复用到 Tauri 桌面端、Capacitor / React Native 移动端或飞书 / Slack 审批卡片，避免重复开发。
- **放弃的方案**：把 `fetch` 与流解析直接写在 React 组件里；改用 WebSocket 协议，或让 SDK 直接依赖 DOM 的 `EventSource`。

## 验收

- [ ] ADR-001：`grep -c "CREATE TABLE" backend/app/db/init.sql` 为 10，`grep -n "vector\|hnsw\|GIN" backend/app/db/init.sql` 可见两类索引；`backend/.venv/bin/pytest backend/tests/test_stage1_infra.py -q -k "ten_tables or indexes or vector_extension"` 通过；`docker-compose.yml` 只有 `postgres` 与 `redis` 两个数据服务。
- [ ] ADR-002：`grep -rn "DELETE FROM memories\|TRUNCATE.*memories\|UPDATE memories SET content" backend/app mcp_servers` 无输出；`backend/.venv/bin/pytest backend/tests/test_memory_bitemporal.py -q -k "supersedes or as_of or persistent or timeline"` 通过，断言旧版本仍在且带 `valid_to` 与 `superseded_by`；`backend/.venv/bin/pytest backend/tests/test_e2e_workflows.py -q -k bitemporal` 通过。
- [ ] ADR-003：`grep -n "validate_preconditions\|rollback_transaction\|interrupt(" backend/app/core/saga/coordinator.py backend/app/core/graph/builder.py` 三者都命中；`backend/.venv/bin/pytest backend/tests/test_saga_rollback.py backend/tests/test_stage3_graph.py -q -k "precondition or rollback or max_steps"` 通过，护栏拦截用例断言零 MCP 调用。
- [ ] ADR-004：`grep -n "build_system_message\|serialize_tool_schemas\|canonical_json" backend/app/core/context/manager.py backend/app/core/ports.py` 命中；`backend/.venv/bin/pytest backend/tests/test_context_compaction.py -q -k "prefix or deterministic or artifact or compact"` 通过，断言系统前缀与工具序列化字节级稳定。
- [ ] ADR-005：`pnpm --filter @aegisflow/agent-sdk build` 的第一步 `check-isolation.mjs` 退出码 0；`grep -rnE "from ['\"]react['\"]|\\bwindow\\b|document\\.|localStorage" packages/agent-sdk/src --include=*.ts` 只命中注释；`grep -rn "fetch(" apps/web/src --include=*.tsx` 无输出；`node --test packages/agent-sdk/tests/*.test.ts` 通过。
