> 类型：规范
> 读者：修改 backend/、mcp_servers/、packages/agent-sdk/ 或 apps/web/ 的工程师与编码助手
> 真源：backend/pyproject.toml、backend/app/config.py、backend/app/core/errors.py、packages/agent-sdk/tsconfig.json、apps/web/tsconfig.json、backend/.venv 可验证
> 更新触发：改依赖版本、tsconfig、错误码枚举或脱敏实现时同批修改
> 规模上限：400

# AegisFlow 编码约定（CODING）

## 范围

本规范约束仓库各端代码的风格、类型安全、异步并发、数据库与 Redis 访问、错误码和敏感信息处理。架构约束（为什么这样写）归 SPEC 与 ADR；这里只写写代码时直接照做的约定，重复内容不另抄一份。

## 1 Python 后端与 MCP Server（`backend/`、`mcp_servers/`）

### 1.1 语言版本与静态检查

- 最低 Python 3.11（`backend/pyproject.toml` 的 `requires-python` 与 ruff `target-version = "py311"`）；类型注解用内置泛型 `list[str]`、`dict[str, Any]`、`str | None`，不写 `typing.List` / `typing.Optional`。
- Lint 与格式化用 `ruff`，行宽 100（`[tool.ruff] line-length = 100`，规则集 `E`、`F`、`I`、`UP`、`B`）；`backend/.venv/bin/ruff check backend mcp_servers` 应无告警。仓库不强制 mypy，静态检查以 `tsc` 与测试为准。
- 配置只从 `backend/app/config.py` 的 `Settings`（`pydantic-settings`）读取，业务代码不写 `os.getenv()`；新变量先加进 `Settings` 与 `.env.example`，再由 compose 映射。模型名、Base URL、密钥不得在调用处写死。

### 1.2 异步 I/O 与数据库

- FastAPI 路由、PostgreSQL（`asyncpg` / `SQLAlchemy AsyncSession`）、Redis（`redis.asyncio`）、LLM、Embedding 与 MCP 请求一律 `async def`；事件循环里不调用 `requests.get()`、`time.sleep()`，阻塞调用包进 `asyncio.to_thread`。
- **事务边界**：`async_session_factory()` 产出的会话不做隐式提交。多表写入或版本链写入（`INSERT` 新版本加 `UPDATE` 旧版本、Saga 步骤与主表状态变更）必须包在 `async with session.begin():` 里；只读查询可用裸 `execute`。会话退出时有未提交事务会回滚。
- **参数化 SQL**：原生 SQL 一律 `text(...)` 加 `:param` 绑定，向量用 `vector_literal()` 并以 `CAST(:emb AS vector)` 传入；用户输入不进 SQL 文本。
- **Redis 锁**：所有 `WRITE_REVERSIBLE` 与 `IRREVERSIBLE` 工具执行前经 `LockManager`（默认 `RedisLockManager`）取锁，`try ... finally` 释放，释放必须是校验 token 的 Lua（`_LOCK_RELEASE_LUA`）；拿不到锁返回 `None` / `False`，不抛业务异常。
- 时间一律带时区 UTC（`ensure_utc` / `utcnow`）；JSON 用 `canonical_json`（`sort_keys=True`）以便稳定比较与缓存。

### 1.3 统一错误码

业务异常继承 `AegisError(code: str, message: str, detail: dict | None = None)`，`str(exc)` 固定为 `"{CODE}: {message}"`，`to_dict()` 给 JSON 响应，可直接作为观测注入模型。`code` 是普通字符串（枚举成员取 `.value`）。已定义的错误码以 `backend/app/core/errors.py` 的 `ErrorCode` 枚举为唯一真源，下表列出全部取值与处理方式；新增码先改枚举与 HTTP 映射，再改此表。

| 错误码 | 触发场景 | 处理方式 |
| --- | --- | --- |
| `PRECONDITION_VIOLATION` | 未满足工具前置只读依赖 | 拦截工具调用，结构化提示注入模型上下文令其先查前置工具；不取锁、不调 MCP |
| `LOCK_CONFLICT` | Redis 分布式锁被其他并发持有者占用 | 返回可重试提示或终止写操作，不调 MCP |
| `RATE_LIMIT_EXCEEDED` | 触发 Redis ZSET 滑动窗口限流 | HTTP 429，附 `Retry-After` 与 `detail.limit`、`detail.retry_after_sec` |
| `TOOL_EXECUTION_FAILED` | MCP 工具超时或重试耗尽 | 写操作触发 `SagaCoordinator.rollback_transaction()`，HTTP 502 |
| `HITL_REJECTED` | 人工在审批卡拒绝高危操作 | 触发 `rollback_transaction()` 并返回拒绝原因 |
| `MAX_STEPS_EXCEEDED` | 达到 `MAX_AGENT_STEPS` 上限 | 路由至 `final_responder` 禁用工具并优雅收敛 |
| `POLICY_NOT_FOUND` | domain 或该 domain 下工具无策略 | HTTP 404，不执行 |
| `SAGA_TRANSACTION_NOT_FOUND` | 事务 id 不存在（或 checkpoint 中无事务） | HTTP 404 |
| `SAGA_TRANSACTION_NOT_ACTIVE` | 事务不是 `RUNNING`（提交、执行或回滚已终止） | HTTP 409；`COMMITTED` 事务不可回滚 |
| `ARTIFACT_NOT_FOUND` | `read_artifact_blob` 的 `blob_id` 不存在 | HTTP 404；在图中作为工具失败观测返回模型 |
| `COMPENSATE_ARG_MISSING` | 补偿参数解析不到声明路径 | 该步不压栈，回滚此前已压栈步骤；HTTP 500 |
| `INVALID_HITL_DECISION` | 审批决策非法或用于非不可逆工具 | HTTP 400 |
| `INVALID_ARGUMENTS` | 请求体校验失败（422）或业务参数非法（如空消息、超限文件） | HTTP 400 / 422，`detail` 带字段信息 |
| `INVALID_HISTORY` | 历史消息不是映射或夹带 `system` 角色 | HTTP 400；`Message[0]` 只许由 `ContextManager` 生成 |
| `DOMAIN_NOT_FOUND` | 未知 `domain_id` 或无 MCP 端点 | HTTP 404 |
| `EMBEDDING_ERROR` | Embedder 未配置，或返回的条数、维度、有限性不符 | HTTP 502；不得写入残缺向量 |

`backend/app/api/errors.py` 还登记了 API 层错误码（不属于 `ErrorCode`，以该文件为准）：`THREAD_NOT_FOUND` 404、`CHECKPOINT_NOT_FOUND` 404、`THREAD_INTERRUPTED` 409、`THREAD_NOT_INTERRUPTED` 409、`EVAL_RUNNER_BUSY` 409、`EVAL_RUNNER_FAILED` 502、`EVAL_RUNNER_UNAVAILABLE` 503、`NOT_FOUND` 404、`METHOD_NOT_ALLOWED` 405、`INTERNAL_ERROR` 500。非流式错误响应体统一为 `{"code", "message", "detail"}`；HTTP 状态取映射表，未登记的错误码默认 400。

### 1.4 结构化日志

日志统一经 `app.core.logging.configure_logging()` 输出单行 JSON，字段固定含 `timestamp`、`level`、`logger`、`event`、`thread_id`、`tx_id`、`node`，用 `log_event(logger, event, thread_id=, tx_id=, node=, **fields)` 绑定上下文；禁止裸 `print()`。

## 2 TypeScript 前端（`packages/agent-sdk/`、`apps/web/`）

### 2.1 严格模式与类型

- 两个包的 `tsconfig.json` 都开启 `"strict": true`、`"noUncheckedIndexedAccess": true`、`"noImplicitAny": true`，另有 `noUnusedLocals`、`noUnusedParameters`；Web 包还开 `noFallthroughCasesInSwitch`。
- 不使用 `any`；需要接受任意结构时用 `unknown` 并写类型守卫（如 `isJsonObject`）。
- `packages/agent-sdk/src/types.ts` 中 9 种 SSE 事件接口必须与 `backend/app/core/stream.py` 及 REST/SSE 契约逐字段一致；事件字段名不在组件层重命名。
- 构建与类型检查：`pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`，或 `pnpm lint` / `pnpm --filter @aegisflow/agent-sdk typecheck`。

### 2.2 SDK 与 UI 边界

- `@aegisflow/agent-sdk` 只依赖 `zustand` 与标准 Fetch API（`fetch`、`ReadableStream`、`TextDecoder`）；不引入 `react` / `react-dom` / `react-native`，不引用 `window`、`document`、`localStorage`、`sessionStorage`、`indexedDB` 与 `React` 标识符。构建第一步 `packages/agent-sdk/scripts/check-isolation.mjs` 对 `src/` 做词法扫描，命中即退出 1。
- `apps/web` 的网络请求与状态变更一律经 SDK 的 store action（`apps/web/src/agentStore.ts` 的 `agentStore`）；React 组件内不写 `fetch("/api/...")`，只读状态、调 action。
- 样式用 Tailwind CSS 原子类；发送消息、提交审批、Fork、上传知识、运行评测等异步动作都要有加载与错误反馈（store 的 `isLoading*` / `error` / `runStatus`）。

## 3 安全与敏感信息

- `.env` 与 `.env.local` 在 `.gitignore` 中，不得提交；只提交不含真实密钥的 `.env.example`。
- 日志、`run_traces`、`FAILED` 会话的错误文本在落盘或输出前经 `app.core.redaction` 的 `redact_text` / `sanitize`：键名命中 `api_key`、`authorization`、`password`、`secret`、`access_token`、`cookie` 等模式的整值替换为 `[REDACTED]`（`prompt_tokens` 等计数字段不受影响），自由文本中的 `Bearer <token>`、DSN 中的 `user:password@` 与真实 `OPENAI_API_KEY` 同样脱敏。`TraceRecorder.record` 与 JSON 日志格式化器已内置调用，新出口不要绕过。
- MCP Server 的 `FastMCP` 以 `enable_dns_rebinding_protection=False` 仅适配 compose 内网；对公网暴露前必须改为显式 `allowed_hosts` / `allowed_origins` 白名单。
- 知识库上传只接受 UTF-8 文本，单个文件上限 10 MiB（路由与 SDK store 各校验一次）。

## 验收

- [ ] `backend/.venv/bin/ruff check backend mcp_servers` 退出码 0。
- [ ] `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 退出码 0（含 SDK 隔离检查）。
- [ ] `grep -rn "os.getenv\|os.environ" backend/app --include=*.py` 只命中配置或测试替身，不在业务模块；真实密钥不出现在 `git ls-files` 的文本文件中。
- [ ] 业务块代码里的 `AegisError(...)` 第一参数都能在 `ErrorCode` 或 `backend/app/api/errors.py` 的映射中找到；新增错误码会在 `backend/tests` 中有对应断言。
- [ ] `backend/.venv/bin/pytest backend/tests/test_stage1_infra.py backend/tests/test_saga_rollback.py -q` 中锁、限流、缓存与错误语义相关用例通过。
