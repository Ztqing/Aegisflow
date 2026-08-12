# AegisFlow Git 协作、测试金字塔与门禁规范（GIT_AND_TESTING_SOP.md）

## 1. Git 分支与里程碑 Tag 策略

采用精简的 **Trunk-Based + Stage Branch** 模式，确保每个阶段可独立回滚：

- `main`：主干分支，**始终保持可运行、全测试通过状态**。禁止直接在 `main` 上让 AI 大面积改代码。
- `feat/stage-<N>-<slug>`：按 `docs/WORKFLOW.md` 的 6 个阶段依次拉取独立特性分支：
  - `feat/stage-1-infra` → 合并后打 Tag：`v0.1-infra`
  - `feat/stage-2-engines` → 合并后打 Tag：`v0.2-engines`
  - `feat/stage-3-backend` → 合并后打 Tag：`v0.3-backend`
  - `feat/stage-4-frontend` → 合并后打 Tag：`v0.4-frontend`
  - `feat/stage-5-e2e` → 合并后打 Tag：`v0.5-e2e`
  - `feat/stage-6-evals-release` → 合并后打 Tag：`v1.0-release`
- `fix/<issue-slug>`：用于修复联调中发现的独立缺陷。

### Conventional Commits 提交格式

所有提交信息必须遵循 `<type>(<scope>): <subject>`：
- `type`：`feat` | `fix` | `test` | `docs` | `refactor` | `chore`
- `scope`：`infra` | `memory` | `saga` | `context` | `graph` | `api` | `mcp` | `sdk` | `web` | `evals`
- 示例：`feat(saga): implement LIFO compensating rollback in SagaCoordinator`

## 2. 测试金字塔与编写约束

### L1：核心引擎单元测试（`backend/tests/test_*.py`）
- **覆盖对象**：双时态记忆引擎、Saga 策略与回滚协调器、可逆指针上下文中间件。
- **强制要求**：
  - LLM 与 Embedding 调用可使用确定性 Mock（固定向量与固定抽取输出），以保证单元测试零 API 成本、100% 可复现且秒级完成。
  - PostgreSQL 与 Redis 交互必须连接测试库/测试容器执行真实 SQL 与 Lua 脚本，**禁止用假字典 Mock 数据库 SQL 逻辑**（否则测不出 `pgvector`、事务和索引问题）。

### L2：接口与前端构建契约检查
- 后端：使用 `httpx.AsyncClient` 或 `curl -N` 验证 REST 响应结构与 SSE 事件流格式。
- 前端：强制执行 `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`，确保 TypeScript 严格模式零报错。

### L3：端到端自动化验收测试（`backend/tests/test_e2e_workflows.py`）
- 必须串联真实的 Postgres、Redis、两套 MCP Server 与 LangGraph 状态机，完整断言以下 4 条核心业务闭环：
  1. **Saga 自动回滚**：注入配置补丁失败，断言主表 `ROLLED_BACK` 且前序步骤均被逆序 `COMPENSATED`。
  2. **双时态冲突与历史回溯**：断言 `as_of=None` 命中 `12.0 MPa`、`as_of=7天前` 命中 `10.0 MPa`、`PERSISTENT` 极限 `15.0 MPa` 均保留。
  3. **确定性拦截 + HITL 恢复**：直接调用不可逆关阀被硬拦截；补齐只读检查后挂起 `hitl_interrupt`，调用 `/resume` 批准后执行成功。
  4. **可逆指针压缩与回读**：250+ 行日志触发压缩且 `compressed_tokens < raw_tokens * 0.25`，通过 `read_artifact_blob` 精准提取报错码。

### L4：离线量化评测（`evals/runner.py`）
- 每次核心 Prompt、检索参数或压缩阈值调整后，运行 60 条黄金测试集对比前后指标变化，防止“改好一个 Case 改崩十个 Case”。

## 3. 合并回 `main` 前的强制 Checklist

- [ ] 本阶段对应 `pytest` / `pnpm build` / `curl` 门禁全部通过。
- [ ] 无遗留调试 `print()`、硬编码 API Key 或临时注释代码块。
- [ ] 已在本地亲手完成本阶段 1 次“破坏性实验”并记录关键现象。
- [ ] 合并后已打上对应的 `v0.x` 里程碑 Tag。
