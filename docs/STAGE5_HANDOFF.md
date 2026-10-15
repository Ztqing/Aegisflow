# Stage 5 开工交接与待确认事项

> 用途：为新会话执行 Stage 5 保留上下文。Stage 5 的唯一规范仍是 `docs/SPEC.md`（第 12 节 Phase 5）与 `docs/WORKFLOW.md`（Stage 5），本文件只登记当前状态与待拍板事项。

## 1. 当前基线

- **分支**：`feat/stage-4-frontend`（由 `feat/stage-3-backend` 切出，Stage 3 提交 `335faab` / tag `v0.3-backend`）。
- **标签**：Stage 4 收口时打 annotated tag `v0.4-frontend`。
- **未合入 main**：Stage 3、Stage 4 均尚未合并回 `main`；后续需要决定合并顺序与发布节奏。
- **Stage 4 交付物**：
  - `packages/agent-sdk/`：`createAgentStore(baseUrl?, {fetchImpl?})`、9 种 SSE 事件类型与解析器、REST API 封装、Zustand vanilla 状态机、隔离门禁脚本。
  - `apps/web/`：Vite + React + Tailwind + Recharts 控制台，5 个 SPEC 指定组件及辅助组件；所有网络请求经 SDK store。
  - `docs/STAGE4_DESIGN.md`：架构师冻结的接口、契约对照与组件设计。
- **当前验证基线**：
  - `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` → 退出码 0，零 TypeScript 错误。
  - QA：41/41 行为用例通过（9 事件分发、分块/半包/CRLF/多行 data、HITL edit 请求体、Fork 切线程、EOF 无终态、abort 丢弃迟到事件、evals 503 不伪造指标等）；真实后端只读探活与 Headless Chrome 只读烟测通过。
  - 未做**真实写库**的浏览器端到端联调（见第 3 节待办）。
- **工具链**：本机 PATH 默认无 pnpm，可用
  `node ~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm/bin/pnpm.cjs`
  或将其包装为 `/tmp/aegis-pnpm-bin/pnpm` 后加入 PATH。端口 5173 的 `[::1]` 被无关进程占用，浏览器验收请使用 `http://127.0.0.1:5173`（或显式换端口）。

## 2. 待拍板：Fork 语义（Stage 5 开工前确认）

- **Stage 4 现状（方案 A）**：`POST /api/v1/chat/{thread_id}/fork` 只按 `checkpoint_id` 克隆检查点历史并返回 `new_thread_id`；前端 `forkFromCheckpoint` 切换到新线程、清空线程级运行态、保留消息并追加系统分隔提示，**不自动发送消息或重放**。后端也没有从检查点自动重放的执行接口。
- **Stage 5 要求**：`docs/WORKFLOW.md` Stage 5 写有“在浏览器中亲手完整演练 4 个剧本，包括点击 Trace 树上的 Fork 按钮分叉重跑并对比两条轨迹”；`docs/SPEC.md` 第 12 节 Phase 5 只列 4 个 pytest 用例，未规定 Fork 的接口扩展。
- **可选方案**：
  - **方案 A（不改后端执行接口）**：把“Fork 后由用户在新线程继续发送消息”视为重跑；在 Web 端补充父/子轨迹对比视图（例如保留父线程轨迹快照或支持两线程轨迹并排对比）。需明确“对比两条轨迹”的验收口径。
  - **方案 B（新增后端执行接口）**：补一个从 checkpoint 自动重放的执行/流式接口，SDK 与 Web Fork 按钮触发自动重放，再对比父线程与新线程轨迹。涉及新增未冻结接口，需先更新设计与契约，不能擅改已锁定 API/SSE 字段名。
- **行动**：重开 Stage 5 会话后，先向用户确认选 A 还是 B，再决定是否修改后端/前端与测试范围。

## 3. 待补：真实写库浏览器冒烟清单（原计划与 Stage 5 联调一起做）

以下场景 Stage 4 只经 mock 行为测试 + 真实后端只读探活，未在浏览器中实际写库验证，Stage 5 联调时需逐项补验：

1. 发送真实消息，观察流式 Markdown 气泡与折叠式工具调用卡片、动态 UI 卡片。
2. 触发 `hitl_interrupt` 后的审批卡：在 JSON 编辑器里修改参数再批准，确认后端实际执行的 `tool_call.started` 参数与最终结果已变为人工修改值；拒绝路径需验证 `saga_rollback` 高亮与逆序补偿链。
3. Saga 自动回滚剧本：确认对话流与轨迹面板高亮每条 LIFO 补偿记录（`tool → compensate_tool`、状态）。
4. Fork 后在 `fork-*` 新线程继续对话，并核对父/子轨迹对比口径（见第 2 节）。
5. 知识库上传返回 `doc_id` 与 `chunks_count`；非 UTF-8 或超限错误展示。
6. 长日志触发 `context_compact`：压缩率柱状图、`raw_tokens` vs `compressed_tokens`、点击指针徽章查看 `artifact_blobs` 原文、`run_complete` 的 KV-Cache 估算。
7. 记忆时间轴：Active/Superseded/Persistent 徽章、版本链 Diff、时间点回溯与 `as_of` 历史查询。

**数据清理要求**：真实写库测试完成后，按 Stage 3 口径清理自建 `sessions`、`run_traces`、`saga_transactions`、`saga_steps`、`artifact_blobs`、`langgraph` schema 检查点、Redis Stream，以及测试新增的记忆/知识文档；仅保留种子数据（2 domains / 3 memories / 2 SOP docs）。若测试触发过工业场景阀门操作，需按 Stage 3 约定复位 `mcp-industrial` 模拟阀门状态。注意共享库当前已存在既有测试产生的额外记忆 `well_03_inspection_event_latest`（非 Stage 4 写入）。

## 4. Stage 5 正式范围（唯一规范见 SPEC / WORKFLOW）

- 编写并运行 `backend/tests/test_e2e_workflows.py`，串联真实 PostgreSQL、Redis、两套 MCP Server，覆盖 4 个核心用例：
  1. **Saga 自动回滚**：断言 `saga_transactions.status == 'ROLLED_BACK'`，`cancel_incident_ticket` 与 `scale_deployment` 补偿均已执行。
  2. **双时态冲突与历史回溯**：`as_of=None` 命中 `12.0 MPa`、`as_of=7天前` 命中 `10.0 MPa`，持久极限 `15.0 MPa` 保留。
  3. **确定性前置拦截 + HITL 预演**：未做只读前置检查直接调用 `set_well_valve_state` 被硬拦截；补齐后触发 `hitl_interrupt`，`/resume` 批准后成功完成。
  4. **可逆指针压缩与回读**：`fetch_service_logs` 触发 `artifact_blobs`，`compressed_tokens < raw_tokens * 0.25`，模型可经 `read_artifact_blob` 精确回读日志报错码。
- 浏览器端亲手完整演练 4 个剧本（含 Saga 回滚高亮、记忆 Diff 徽章、指针徽章点击查看原文、HITL 审批、Fork 重放/继续对话）并记录实际遇到的 Bug/Badcase（Stage 5 复盘产出）。
- **边界**：当前仅执行 Stage 5，禁止提前实现 Stage 6（`evals/runner.py`、60 条离线评测集、README 收尾）。Stage 6 前 `POST /api/v1/evals/run` 仍返回 503 `EVAL_RUNNER_UNAVAILABLE`，前端显示“评测尚未接入”且不得伪造指标。
- **收口**：Stage 5 通过后按 GIT SOP 打 `v0.5-e2e`（需用户授权/确认后在 `feat/stage-5-e2e` 分支提交）。

## 5. 重开新会话时建议的首条指令

> 请严格以 `docs/SPEC.md` 第 12 节 Phase 5 和 `docs/WORKFLOW.md` Stage 5 为唯一规范，仅执行 Stage 5。先读 `docs/STAGE5_HANDOFF.md`；先确认 Fork 语义选方案 A 还是 B，再编写并运行 `backend/tests/test_e2e_workflows.py` 的 4 个用例，并补齐第 3 节真实写库浏览器冒烟与数据清理。
