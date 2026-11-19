> 类型：规范
> 读者：规划或复跑 AegisFlow 各交付面验收的工程师与 QA
> 真源：docs/contracts/SPEC.md 的交付验收口径（§1.12）、backend/tests/、evals/runner.py、git tag 与 docker-compose.yml
> 更新触发：调整阶段范围、DoD 命令、破坏性实验或收口方式时同批修改
> 规模上限：400

# 分阶段交付流程（WORKFLOW）

## 范围

本规范给出 AegisFlow 六个交付面的执行顺序、每阶段的任务边界、完成判据（DoD）与收口方式（里程碑 tag），以及每阶段至少做一次破坏性实验的清单。技术要求与验收条款以 [SPEC](../contracts/SPEC.md) 为准；分支、提交与测试分层见 [GIT_AND_TESTING](GIT_AND_TESTING.md)。各阶段已完成并打标，本规范用于复跑或核对；过程记录保存在 git 历史与里程碑 tag 中。

## 1 执行原则

1. **顺序推进**：按 §2 的六阶段顺序交付，前一阶段的 DoD 未通过不进入下一阶段；每阶段只改本阶段范围内的文件，不提前写后阶段代码。
2. **先契约后实现**：动手前先读 SPEC 对应章节与 [ENGINE_INTERFACES](../contracts/ENGINE_INTERFACES.md) / [API_SSE](../contracts/API_SSE.md)，把表结构、类型或测试用例先落地，再写实现。
3. **以可运行的验证收口**：每阶段以 DoD 命令通过和一次破坏性实验的现象确认完成，再合并分支并打里程碑 tag。
4. **命令统一写法**：后端测试从仓库根执行 `backend/.venv/bin/pytest backend/tests/… -q`（虚拟环境激活后可用 `pytest …`）；页面与容器验证依赖已启动的 Docker 栈。

## 2 六阶段任务范围与 DoD

### Stage 1 基础设施、存储层与两套 MCP Server — `v0.1-infra`

- **目标**：让数据库、Redis 与两个行业模拟服务先可用。
- **范围**：Monorepo 根配置（`pnpm-workspace.yaml`、`package.json`、`.env.example`、`docker-compose.yml`）；`backend/app/db/init.sql`（`vector` / `pgcrypto` 扩展、十张业务表与 HNSW / GIN 索引）；`backend/app/config.py`、`db/postgres.py`、`db/redis_client.py`（Lua 校验 token 的分布式锁、ZSET 滑动窗口限流、按域版本失效的语义缓存、SSE Stream）；`mcp_servers/it_ops_server/server.py`（7 个工具，含 `rollback_config_patch` 与故障注入）与 `mcp_servers/industrial_scada_server/server.py`（5 个工具）及各自 Dockerfile；`backend/tests/test_stage1_infra.py`。
- **DoD**：`docker compose up --build -d` 后六个服务全部 healthy；进 Postgres 执行 `\dt public.*` 见十张业务表、`\dx` 见 `vector`；`backend/.venv/bin/pytest backend/tests/test_stage1_infra.py -q` 通过，两个端口分别可列出 7 个与 5 个工具的 Schema。
- **破坏性实验**：两个并发协程同时申请同一把 `aegis:lock:it_ops:payment_svc`，第二个被拒；1 分钟内连续请求超过 `RATE_LIMIT_RPM` 触发限流。
- **收口**：`git tag -a v0.1-infra -m "<说明>"` 指向该阶段提交。

### Stage 2 三大核心引擎与单元测试 — `v0.2-engines`

- **目标**：把记忆、事务补偿与上下文压缩做成不依赖图与 HTTP 的纯引擎。
- **范围**：`backend/app/core/errors.py` 与 `ports.py`；`core/memory/schemas.py`、`engine.py`（单测以确定性替身验证 RRF 与版本链）；`core/saga/policy.py`、`coordinator.py`（`ToolPolicy`、前置硬校验、Redis 锁、`saga_steps` 压栈、LIFO 补偿）；`core/context/manager.py`、`compactor.py`（稳定前缀、确定性 JSON、工具掩码、`tiktoken` 阈值、`artifact_blobs` 落盘与 `read_artifact_blob`）；`core/ingestion/pipeline.py`；`test_memory_bitemporal.py`、`test_saga_rollback.py`、`test_context_compaction.py`。
- **DoD**：`backend/.venv/bin/pytest backend/tests/test_memory_bitemporal.py backend/tests/test_saga_rollback.py backend/tests/test_context_compaction.py -q` 全部通过。
- **破坏性实验**：同一 `entity_key` 连写两次 `EVOLVING` 事实，查库确认旧行仍在且被填上 `valid_to` 与 `superseded_by`；在 Saga 第 3 步强行抛错，`saga_steps` 中第 2、1 步按逆序变为 `COMPENSATED`。
- **收口**：`git tag -a v0.2-engines -m "<说明>"`。

### Stage 3 LangGraph 状态机、MCP 注册表与 FastAPI 接口 — `v0.3-backend`

- **目标**：让引擎在真实图编排与 HTTP/SSE 下工作，并有可演示的种子数据。
- **范围**：`mcp_client/registry.py`（长连接、工具发现、超时预算内的指数退避、业务错误不重试、CLOSED/OPEN/HALF_OPEN 熔断）；`core/graph/state.py`、`builder.py`（六个节点、`AsyncPostgresSaver` 持久化、`interrupt()` 挂起与 `/resume` 恢复、`MAX_AGENT_STEPS` 收敛、逐调用执行）；`core/knowledge/retriever.py`、`core/llm.py`、`core/stream.py`、`core/tracing.py`、`runtime.py`、`main.py`、`api/` 下的 `chat.py`、`memory.py`、`knowledge.py`、`domains.py`、`evals.py`、`health.py`；`seed/bootstrap.py`（幂等写入两个域、三条油田记忆与两份 SOP 文档）；对应 `test_stage3_*.py`。
- **DoD**：`docker compose up --build -d` 后种子自动入库且重启不重复插入；`curl -s http://localhost:8000/api/v1/domains` 返回 `it_ops` 与 `industrial_scada` 及各自 `ToolPolicy` 列表；`curl -N -X POST http://localhost:8000/api/v1/chat/stream` 流式收到完整标准 SSE 事件；`backend/.venv/bin/pytest backend/tests/test_stage3_api.py backend/tests/test_stage3_graph.py backend/tests/test_stage3_registry.py backend/tests/test_stage3_seed.py backend/tests/test_stage3_hitl_fork.py -q` 通过；评测接口已接入真实 runner（占用返回 409、不可用 503、运行异常 502，字段见 API_SSE §2.6）。
- **破坏性实验**：调用 `/chat/stream` 触发 `hitl_interrupt` 后**重启 `backend` 容器**，再调用 `/resume`，验证状态机从 PostgreSQL Checkpointer 断点无损恢复。
- **收口**：`git tag -a v0.3-backend -m "<说明>"`。

### Stage 4 多端解耦 SDK 与 Web 控制台 — `v0.4-frontend`

- **目标**：把协议与状态层独立成不依赖浏览器的包，并交付可操作的控制台。
- **范围**：`packages/agent-sdk`（`types.ts`、`sseClient.ts`、`apiClient.ts`、`store.ts`、`uploadLifecycle.ts` 与 `check-isolation.mjs`）；`apps/web` 布局与核心组件 `ChatWorkspace.tsx`、`HitlApprovalCard.tsx`、`TraceSagaPanel.tsx`、`MemoryTimeline.tsx`、`ContextEvalBoard.tsx`，以及工具卡、指针查看、知识上传、Fork 对比等辅助组件；`vite.config.ts` 把 `/api` 代理到后端 8000 端口。
- **DoD**：`pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 零 TypeScript 错误且隔离检查通过；浏览器打开 `http://localhost:5173` 可切换场景、流式对话、展开轨迹卡片并查看记忆时间轴。
- **破坏性实验**：在浏览器触发一次 `hitl_interrupt`，在审批卡 JSON 编辑框改一个参数再点批准，确认后端实际执行的参数与工具卡上显示的都是修改后的值。
- **收口**：`git tag -a v0.4-frontend -m "<说明>"`。

### Stage 5 端到端闭环验收与故障演练 — `v0.5-e2e`

- **目标**：用真实依赖跑通四条业务闭环并在界面上逐条复核。
- **范围**：`backend/tests/test_e2e_workflows.py` 的四条用例（见 [GIT_AND_TESTING](GIT_AND_TESTING.md) §2.3）；前端修复审批卡参数回显、拒绝后回滚链路、指针查看、Fork 父子对比等联调缺陷与对应测试；验收证据保存在 git 历史中。
- **DoD**：`backend/.venv/bin/pytest backend/tests/test_e2e_workflows.py -q` 四条用例全部通过；浏览器里 Saga 回滚高亮、记忆 Diff 徽章、指针徽章查看原文、HITL 审批与 Fork 后继续执行均无报错。
- **破坏性实验**：在审批卡上分别执行拒绝与改参批准两条路径，核对回滚记录与生效参数；对没有待处理审批的线程调用 `/resume` 应得到 409。
- **收口**：`git tag -a v0.5-e2e -m "<说明>"`。

### Stage 6 离线评测与发布打包 — `v1.0-release`

- **目标**：用可复现的量化指标证明运行时能力，并交付一键启动与演示材料。
- **范围**：`evals/dataset.json`（五类场景：双时态冲突、前置护栏、Saga 回滚、上下文压缩、RAG 检索）与 `evals/runner.py`（计算五项主指标并写入 `eval_runs`，按域过滤时缺类的主指标省略）；`POST /api/v1/evals/run` 接入真实 runner 与 409/502/503 错误分支；离线评测结果写入 `eval_runs`；六服务默认全启的 `docker-compose.yml`、Web 运行时镜像、根目录 `README.md` 与 30 秒演示 GIF。
- **DoD**：`backend/.venv/bin/python evals/runner.py --domain all --output /tmp/aegisflow-eval.json` 退出码 0 并在 Web「上下文与评测」面板可见；在隔离栈上从零 `docker compose up --build -d` 能跑通全部演示；`backend/.venv/bin/pytest backend/tests/test_stage6_evals.py -q` 通过。
- **破坏性实验**：在隔离的全新项目名与端口上构建启动全栈，用 `POST /api/v1/evals/run` 触发一次评测，同时再发一次确认得到 409，核对结束后只清理了 `evals6-` 前缀的线程与流。
- **收口**：`git tag -a v1.0-release -m "<说明>"`。

## 3 收口清单

- [ ] 本阶段 DoD 命令全部通过，结果记入阶段提交说明或证据目录。
- [ ] 破坏性实验按阶段执行并留有关键现象（日志、数据库查询结果或截图）。
- [ ] 阶段分支已提交并在对应提交上打里程碑 tag；`CHANGELOG.md` 记录对外可感知的变化。

## 验收

- [ ] 对照 §2 逐阶段的 DoD 命令，全部能原样执行并得到所述结果；六个里程碑 tag 在 `git tag -l` 中存在。
- [ ] `backend/.venv/bin/pytest backend/tests -q` 全绿，其中 `test_e2e_workflows.py` 的四条用例分别覆盖 §2 Stage 5 的四个剧本。
- [ ] 任一阶段的破坏性实验现象都能在阶段证据或数据库查询中复现，例如重启后端后 `/resume` 仍成功、`saga_steps` 按逆序变为 `COMPENSATED`。
