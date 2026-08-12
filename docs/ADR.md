# AegisFlow 核心架构决策记录（ADR.md）

本文件记录 AegisFlow 关键技术选型与架构取舍的原因。AI 编程助手在实现或重构代码时，**不得违背以下已确认决策**。

## ADR-001：使用 PostgreSQL (`pgvector`) 一库多用，不单独引入图数据库或专用向量库
- **状态**：已锁定
- **决策**：使用单一 `pgvector/pgvector:pg16` 实例同时承担关系业务表、LangGraph Checkpointer、双时态记忆（HNSW + GIN 混合检索）、父子 RAG 切片与 Saga 事务日志，配合 Redis 7 处理锁与缓存。
- **理由**：
  1. 跨表操作（如双时态版本链覆盖、Saga 步骤落库与主表状态更新）可在单一 ACID 事务中完成，避免跨异构存储的分布式一致性难题。
  2. 极大降低 `docker compose up` 部署门槛与内存占用，确保单机一键可复现。

## ADR-002：采用“双时态 + 易变度分层”结构化记忆，而非纯向量切片或本地 Markdown 文件
- **状态**：已锁定
- **决策**：在 `memories` 表中显式建模 `[valid_from, valid_to)`、`ingested_at`、`superseded_by` 与 `volatility`（`PERSISTENT` / `EVOLVING`）。
- **理由**：
  1. 解决传统向量库中“新旧事实同时召回引发幻觉”与“时间衰减误杀永久红线规程”的问题。
  2. 相比单人本地 Markdown 蒸馏方案，数据库存储支持多用户高并发安全写入、行级多租户隔离（`domain_id`）及精确的历史时间点（`as_of`）合规审计。

## ADR-003：采用“确定性前置护栏 + Saga 逆序补偿”保障写操作安全，不依赖 Prompt 软约束
- **状态**：已锁定
- **决策**：在 `SagaCoordinator` 与 `ToolPolicy` 层用确定性代码强制校验前置只读工具依赖；对可逆写操作压栈并在终态失败时执行 LIFO 逆序补偿；对不可逆操作通过 LangGraph `interrupt()` 挂起进入 HITL 影响面预演审批。
- **理由**：大语言模型本质具有非确定性且易受 Prompt 注入影响，生产级安全红线与多步事务一致性必须由代码级状态机与补偿机制兜底。

## ADR-004：采用“稳定前缀 + 可逆指针压缩”上下文工程，优先于有损对话摘要
- **状态**：已锁定
- **决策**：保持 `Message[0]` 静态系统前缀与工具定义字节级不变；超长工具观测落盘 `artifact_blobs` 并注入带 ID 指针的结构化摘要；保留失败调用记录不擦除。
- **理由**：Agent 多轮交互中提示词输入远大于输出，稳定前缀可最大化大模型 API 的 Prefix/KV-Cache 命中率；可逆指针既控制了上下文长度，又允许模型通过 `read_artifact_blob` 精确回读原始细节，避免有损摘要丢失关键错误码或数值。

## ADR-005：前端采用 Monorepo 无 DOM 依赖 `agent-sdk` + 统一 SSE 事件协议
- **状态**：已锁定
- **决策**：将通信、SSE 流解析与 Zustand 状态机抽离至 `packages/agent-sdk`，首批交付 Vite + React Web 控制台。
- **理由**：通过协议驱动 UI 与 SDK 解耦，后续演进至 Tauri 桌面端、Capacitor/React Native 移动端或飞书/Slack 审批卡片时，可直接复用核心协议与状态层，避免重复开发。
