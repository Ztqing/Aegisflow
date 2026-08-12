# AegisFlow 分阶段开发工作流与知识内化任务书

本文档配套 `AEGISFLOW_ENGINEERING_SPEC.md` 使用，专为 **AI 辅助编程（Claude Code / Cursor / Codex / CLI 编码助手）+ 个人深度吃透面试知识点** 的双目标模式设计。

## 1. AI 结对开发的时间复盘与双轨原则

传统手写代码估算把大量时间耗在“写样板文件与 CRUD”上，但在有完整 `SPEC.md` 且配合 AI 编程工具的场景下，**真实时间分布完全反转**：

* **AI 编码生成（约 25%）**：基础设施、Schema、MCP Mock、React 组件在规范明确时，AI 几分钟到 1–2 小时即可生成完毕。

* **联调与环境排坑（约 30%）**：容器网络、异步驱动、LangGraph `interrupt()` 恢复、SSE 流解析等集成细节最容易踩坑。

* **源码精读与知识内化（约 45%）**：为了面试时扛住二面底层追问，你必须把省下来的写代码时间，投入到**逐行审阅关键逻辑、亲手做破坏性实验、回答阶段自检题**上。

**重估总周期**：累计 **34–42 小时**（每天投入 3–4 小时，约 **8–10 天** 即可高质量完成全栈交付并吃透全部工程与面试考点）。

### 防止“AI 写完但自己一问三不知”的三条执行铁律

1. **禁止盲目 Accept All**：每阶段 AI 生成后，必须通读本阶段指定的“必读核心文件”，理解每一行关键 SQL、锁逻辑和状态流转。

2. **每阶段做 1 次破坏性实验**：主动改错一个参数、触发一次超时或绕过一次前置校验，亲眼观察系统如何拦截、回滚或降级，直接沉淀为面试 Badcase 谈资。

3. **过“代码门禁 + 自检门禁”双关才打 Tag**：自动化测试绿灯只算过了一半，必须能脱稿讲清本阶段的 2–3 道核心自检题，才允许 `git tag` 并开启下一阶段。

## 2. 全局 6 阶段里程碑与真实耗时总览

| 阶段 | 里程碑 Tag | AI 生成 | 联调排坑 | 吃透知识点 | 合计耗时 | 核心交付物 | 
| ----- | ----- | ----- | ----- | ----- | ----- | ----- | 
| **Stage 1：基础设施与模拟环境** | `v0.1-infra` | 1.5 h | 1.5 h | 1.5 h | **4.5 h（约 1 天）** | Docker Compose、PG+pgvector 建表、Redis 封装、两套 MCP Server | 
| **Stage 2：三大核心引擎与单测** | `v0.2-engines` | 2.5 h | 2.5 h | 5.0 h | **10 h（约 2.5 天）** | 双时态记忆引擎、确定性护栏+Saga 回滚引擎、可逆指针上下文中间件 | 
| **Stage 3：LangGraph 与 FastAPI** | `v0.3-backend` | 2.0 h | 2.5 h | 3.0 h | **7.5 h（约 2 天）** | StateGraph 编排、Checkpointer、REST/SSE 全接口、种子数据 | 
| **Stage 4：多端 SDK 与 Web 控制台** | `v0.4-frontend` | 2.5 h | 2.0 h | 1.5 h | **6.0 h（约 1.5 天）** | `agent-sdk`、5 大交互面板（对话/审批/轨迹回滚/记忆时间轴/评测） | 
| **Stage 5：端到端 4 剧本验收** | `v0.5-e2e` | 1.0 h | 2.0 h | 2.0 h | **5.0 h（约 1 天）** | `test_e2e_workflows.py` 4 大剧本全绿 + 浏览器实操复盘 | 
| **Stage 6：离线评测与开源发布** | `v1.0-release` | 1.5 h | 1.5 h | 2.0 h | **5.0 h（约 1 天）** | 60 条评测集基线报告、一键启动验证、README 与演示 GIF | 

## 3. 单阶段微循环 SOP（每个 Stage 重复执行）

1. **拉取特性分支**：`git checkout -b feat/stage-X-name`。

2. **投喂局部规范**：在新开的干净 AI 对话中，仅引用 `docs/SPEC.md` 对应章节与本阶段提示词。

3. **先契约/测试，后业务实现**：让 AI 先落地表结构、类型定义或测试用例，再写实现逻辑。

4. **过双门禁**：先跑通 DoD 自动化命令，再做完本阶段的“破坏性实验”并回答“知识内化自检题”。

5. **合并打 Tag 并清空上下文**：提交代码合并至 `main`，打上里程碑 `git tag`，**关闭旧对话窗口**再开启下一阶段。

## 4. 分阶段详细任务书（Stage 1 至 Stage 6）

### Stage 1：基础设施、存储层与两套 MCP Server（约 4.5 小时）

**任务清单**

* \[ \] 创建 Monorepo 根配置：`pnpm-workspace.yaml`、`package.json`、`.env.example`、`docker-compose.yml`。

* \[ \] 落地 `backend/app/db/init.sql`（含 `vector` / `pgcrypto` 扩展与 8 张核心表、HNSW/GIN 索引）。

* \[ \] 实现 `backend/app/config.py`、`backend/app/db/postgres.py` 与 `backend/app/db/redis_client.py`（Lua 原子分布式锁、ZSET 滑动窗口限流、语义缓存版本失效、SSE Stream）。

* \[ \] 实现 `mcp_servers/it_ops_server/server.py`（6 个工具 + 故障注入开关）与 `mcp_servers/industrial_scada_server/server.py`（5 个工具）及各自 `Dockerfile`。

**直接复制给编程 AI 的执行指令**

```
请严格以 `docs/SPEC.md` 为唯一规范，当前仅执行【Stage 1：基础设施、存储层与 MCP Server】，禁止提前编写 LangGraph、三大引擎和前端代码。
请锚定 SPEC 第 2、3、4、5、9.1、9.2 节，依次生成：
1. `.env.example`、`docker-compose.yml`、`pnpm-workspace.yaml`、`package.json`
2. `backend/pyproject.toml`、`backend/Dockerfile`、`backend/app/config.py`、`backend/app/db/init.sql`、`postgres.py`、`redis_client.py`
3. `mcp_servers/it_ops_server/`（端口 8101）与 `mcp_servers/industrial_scada_server/`（端口 8102）
完成后给出 `docker compose up` 和验证数据库连接、Redis 原子锁及 MCP 工具列表的测试命令。

```

**出口门禁（DoD）**

* `docker compose up -d postgres redis mcp-it-ops mcp-industrial` 全部容器状态为 `healthy` / `running`。

* 进入 Postgres 执行 `\dt` 可见全部 8 张表，`\dx` 可见 `vector`。

* 编写极简验证脚本分别连上 `8101` 与 `8102`，成功拉取 6 个 IT 工具与 5 个工业工具 Schema。

**吃透知识点（必读 + 破坏性实验 + 面试自检）**

* **必读代码**：`init.sql` 的 HNSW 与 GIN 索引定义、`redis_client.py` 释放锁的 Lua 脚本。

* **破坏性实验**：用两个并发协程同时申请同一个 `aegis:lock:it_ops:payment_svc` 锁，观察第二个协程被拒绝；再在 1 分钟内连发超额请求触发 Redis ZSET 限流。

* **自检题**：1）为什么释放 Redis 分布式锁必须用 Lua 脚本校验 token？2）PG 的 `tsvector` GIN 索引和 `pgvector` HNSW 索引各自加速哪一类检索？

**收口**：`git tag v0.1-infra`

### Stage 2：三大核心创新引擎与单元测试（约 10 小时，全项目核心）

**任务清单**

* \[ \] **双时态记忆引擎**：实现 `backend/app/core/memory/schemas.py` 与 `engine.py`（LLM 结构化抽取、单事务内 `PERSISTENT` 去重与 `EVOLVING` 版本链覆盖、RRF 向量+全文混合检索、`as_of` 时间点查询）。

* \[ \] **确定性护栏 + Saga 引擎**：实现 `backend/app/core/saga/policy.py` 与 `coordinator.py`（`ToolPolicy` 契约、前置只读条件硬校验、Redis 锁、可逆写压栈 `saga_steps`、LIFO 逆序补偿 `rollback_transaction`）。

* \[ \] **上下文工程中间件**：实现 `backend/app/core/context/manager.py` 与 `compactor.py`（静态前缀保护、确定性 JSON Key 排序、工具掩码、`tiktoken` 阈值检测、超长观测落盘 `artifact_blobs` + `read_artifact_blob` 回读）。

* \[ \] **父子文档入库流水线**：实现 `backend/app/core/ingestion/pipeline.py`。

* \[ \] 编写并跑通 3 个核心单元测试文件：`test_memory_bitemporal.py`、`test_saga_rollback.py`、`test_context_compaction.py`。

**直接复制给编程 AI 的执行指令**

```
请严格以 `docs/SPEC.md` 为唯一规范，当前仅执行【Stage 2：三大核心引擎与单元测试】，暂不编写 FastAPI 路由与 LangGraph 图编排。
请锚定 SPEC 第 5.1、6.1、6.2、6.3 节：
1. 先输出 `memory/engine.py`、`saga/policy.py`、`saga/coordinator.py`、`context/manager.py`、`context/compactor.py` 与 `ingestion/pipeline.py` 的核心类与方法签名。
2. 先编写 `backend/tests/test_memory_bitemporal.py`、`test_saga_rollback.py`、`test_context_compaction.py` 单元测试，再补齐业务实现。
3. 严禁简化 RRF SQL 融合公式、单事务版本链更新、LIFO 逆序补偿和确定性 JSON 排序逻辑。

```

**出口门禁（DoD）**

* `pytest backend/tests/test_memory_bitemporal.py backend/tests/test_saga_rollback.py backend/tests/test_context_compaction.py -v` 全部通过。

**吃透知识点（必读 + 破坏性实验 + 面试自检）**

* **必读代码**：`engine.py` 的 RRF SQL 查询与事务冲突覆盖代码块、`coordinator.py` 的逆序回滚循环、`manager.py` 的消息拼接顺序。

* **破坏性实验**：1）故意在 `memories` 写入两条同 `entity_key` 的 `EVOLVING` 事实，查库确认旧记录未被删而是填上了 `valid_to` 和 `superseded_by`；2）在 Saga 第 3 步强行 `raise RuntimeError`，观察 `saga_steps` 中第 2、1 步按逆序变为 `COMPENSATED`。

* **自检题**：1）为什么不能用“按时间倒序加权”替代双时态 + 易变度分层？2）为什么不能靠 Prompt 约束写操作前置条件，而要放在 `policy.py` 硬校验？3）为什么把动态时间戳放在 System Prompt 开头会破坏 KV-Cache？

**收口**：`git tag v0.2-engines`

### Stage 3：LangGraph 状态机、MCP 注册表与 FastAPI 接口（约 7.5 小时）

**任务清单**

* \[ \] 实现 `backend/app/mcp_client/registry.py`（连接两套 MCP Server、超时与指数退避重试封装）。

* \[ \] 实现 `backend/app/core/graph/state.py` 与 `builder.py`（7 个核心节点、`AsyncPostgresSaver` 持久化、`interrupt()` 不可逆操作挂起、`MAX_AGENT_STEPS` 熔断、Fork 状态分叉）。

* \[ \] 实现 `backend/app/seed/bootstrap.py`（幂等写入 2 个 `domains`、油田双时态种子记忆与 2 份 SOP 文档）。

* \[ \] 实现 `backend/app/api/` 下 5 个路由模块（`chat.py`、`memory.py`、`knowledge.py`、`domains.py`、`evals.py`）及 `backend/app/main.py`。

**直接复制给编程 AI 的执行指令**

```
请严格以 `docs/SPEC.md` 为唯一规范，当前仅执行【Stage 3：LangGraph 编排与 FastAPI 服务层】。
请锚定 SPEC 第 7、8、9.3 节：
1. 实现 `mcp_client/registry.py`、`graph/state.py`、`graph/builder.py`、`seed/bootstrap.py`、`api/*` 与 `main.py`。
2. 严格按照第 8.2 节的 9 种 SSE 事件名与 JSON 字段输出流式响应，并将关键节点指标写入 `run_traces` 表。
3. 提供 `curl -N` 测试命令，验证 `/api/v1/domains`、`/api/v1/chat/stream` 与 `/api/v1/chat/{thread_id}/resume`。

```

**出口门禁（DoD）**

* 启动 `backend` 后自动完成种子数据入库且重启不重复插入。

* `curl http://localhost:8000/api/v1/domains` 返回 `it_ops` 与 `industrial_scada` 及各自 `ToolPolicy` 列表。

* `curl -N -X POST http://localhost:8000/api/v1/chat/stream` 能流式收到完整的标准 SSE 事件。

**吃透知识点（必读 + 破坏性实验 + 面试自检）**

* **必读代码**：`builder.py` 中 `interrupt()` 挂起与 `Command(resume=...)` 恢复逻辑、`chat.py` 的异步 SSE 生成器。

* **破坏性实验**：在调用 `/chat/stream` 触发 `hitl_interrupt` 后，**重启 `backend` 容器**，再调用 `/resume`，验证状态机能否从 PostgreSQL Checkpointer 断点无损恢复继续执行。

* **自检题**：1）LangGraph 的 Checkpointer 底层存了什么，如何支持 Time-Travel Fork？2）SSE 相比 WebSocket 在 AI Agent 流式输出场景有什么优劣？

**收口**：`git tag v0.3-backend`

### Stage 4：多端解耦 SDK 与 Web 控制台（约 6 小时）

**任务清单**

* \[ \] 实现 `packages/agent-sdk`（`types.ts`、`sseClient.ts`、`apiClient.ts`、`store.ts`），确保零 React / DOM 依赖。

* \[ \] 实现 `apps/web` 整体布局与 5 个核心组件：`ChatWorkspace.tsx`、`HitlApprovalCard.tsx`、`TraceSagaPanel.tsx`、`MemoryTimeline.tsx`、`ContextEvalBoard.tsx`。

* \[ \] 配置 `vite.config.ts` 代理 `/api` 到后端 `8000` 端口。

**直接复制给编程 AI 的执行指令**

```
请严格以 `docs/SPEC.md` 为唯一规范，当前仅执行【Stage 4：Monorepo 前端 SDK 与 Web 控制台】。
请锚定 SPEC 第 8、10 节：
1. 先实现 `packages/agent-sdk`（严禁导入 react 或访问 window/document），完整覆盖第 8.2 节的 9 种 SSE 事件解析与 Zustand 状态更新。
2. 再实现 `apps/web` 的 5 个组件，左侧占 60% 宽（对话 + `as_of` 时间点选择器 + HITL 可编辑审批卡），右侧占 40% 宽（Trace/Saga 回滚树与 Fork 按钮、双时态记忆时间轴、上下文压缩与评测看板）。
3. 完成后执行 `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 确保零类型报错。

```

**出口门禁（DoD）**

* `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 零 TypeScript 错误。

* 浏览器访问 `http://localhost:5173` 可切换两个行业场景、流式对话、展开轨迹卡片并查看记忆时间轴。

**吃透知识点（必读 + 破坏性实验 + 面试自检）**

* **必读代码**：`sseClient.ts` 的分块缓冲区解析（处理 TCP 粘包/半包）、`HitlApprovalCard.tsx` 的参数编辑与恢复调用。

* **破坏性实验**：在浏览器触发一次 `hitl_interrupt` 后，刻意在审批卡片的 JSON 编辑框里修改一个参数再点击“批准”，观察后端实际执行的参数是否已变更为人工修改值。

* **自检题**：1）为什么把 `agent-sdk` 抽成无 DOM 依赖的独立包就能支撑未来 Tauri/移动端/IM 多端扩展？2）前端用 `fetch ReadableStream` 解析 SSE 相比浏览器原生 `EventSource` 有什么关键区别（POST 请求与自定义 Header）？

**收口**：`git tag v0.4-frontend`

### Stage 5：端到端 4 剧本自动化验收与故障演练（约 5 小时）

**任务清单**

* \[ \] 编写并运行 `backend/tests/test_e2e_workflows.py`，完整覆盖 SPEC 第 12 节要求的 4 个端到端用例（Saga 自动回滚、双时态冲突与历史回溯、前置硬拦截 + HITL 审批、可逆指针压缩与回读）。

* \[ \] 在 Web 浏览器中亲手完整演练一遍 4 个剧本，包括点击 Trace 树上的 **Fork** 按钮分叉重跑并对比两条轨迹。

**直接复制给编程 AI 的执行指令**

```
请严格以 `docs/SPEC.md` 第 12 节 Phase 5 为唯一规范，编写 `backend/tests/test_e2e_workflows.py`，串联真实运行中的 PostgreSQL、Redis 与两套 MCP Server，实现并跑通全部 4 个端到端验收用例（Saga 回滚、双时态冲突与历史回溯、前置硬拦截+HITL 审批、可逆指针压缩与回读）。

```

**出口门禁（DoD）**

* `pytest backend/tests/test_e2e_workflows.py -v` 4 个端到端用例 100% 通过。

* 在浏览器端亲眼验证：Saga 回滚高亮、记忆 Diff 徽章、指针徽章点击查看原文、HITL 审批与 Fork 重放均无报错。

**吃透知识点（必读 + 复盘）**

* **复盘产出**：把你在 Stage 3–5 联调过程中实际遇到并修复的 **3 个真实 Bug / Badcase**（例如工具参数格式错、LLM 连续重复调同一工具、流式中断状态不同步）记成 1 页复盘笔记——这就是你面试时最真实的“项目难点与排查过程”。

**收口**：`git tag v0.5-e2e`

### Stage 6：60 条离线评测基线与开源发布打包（约 5 小时）

**任务清单**

* \[ \] 生成 `evals/dataset.json`（5 类共 60 条测试样本）与 `evals/runner.py`（计算 5 项核心指标并写入 `eval_runs` 表）。

* \[ \] 运行离线评测，记录真实量化数据（冲突问答准确率、前置拦截率、Saga 回滚率、Token 压缩率、RAG Recall@5），在前端 `ContextEvalBoard` 展示。

* \[ \] 验证全新环境 `docker compose up --build` 一键启动无报错。

* \[ \] 编写高质量 `README.md`（架构图、核心特性、一键启动命令、评测基准表）并录制 1 段 30 秒核心演示 GIF。

**直接复制给编程 AI 的执行指令**

```
请严格以 `docs/SPEC.md` 第 11 节与第 12 节 Phase 6 为规范：
1. 生成 `evals/dataset.json`（5 类各 12 条，共 60 条跨场景样本）与 `evals/runner.py`。
2. 运行评测并验证指标正确写入 `eval_runs` 表且可在前端 `GET /api/v1/evals/latest` 展示。
3. 编写面向 GitHub 开源展示的根目录 `README.md`。

```

**出口门禁（DoD）**

* `python evals/runner.py` 正常产出 JSON 评测报告并在 Web 看板渲染。

* `docker compose down -v && docker compose up --build` 从零初始化后能完整跑通全部演示流程。

**收口**：`git tag v1.0-release`