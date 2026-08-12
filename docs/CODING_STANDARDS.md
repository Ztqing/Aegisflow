# AegisFlow 编码与工程规范（CODING_STANDARDS.md）

本规范约束 `backend/`、`mcp_servers/`、`packages/agent-sdk/` 与 `apps/web/` 的代码风格、类型安全、异步并发、数据库访问与错误处理。

## 1. Python 后端规范（`backend/` & `mcp_servers/`）

### 1.1 语言版本与静态检查
- 最低要求 **Python 3.11+**，统一使用现代类型注解（`list[str]`、`dict[str, Any]`、`str | None`），禁止使用旧版 `typing.List` / `typing.Optional`。
- 代码格式化与 Lint 统一使用 `ruff`（行宽 `100`），静态类型检查兼容 `mypy --ignore-missing-imports`。
- 所有配置项必须通过 `backend/app/config.py` 中的 `pydantic_settings.BaseSettings` 加载，严禁在业务代码中散落 `os.getenv()`。

### 1.2 异步 I/O 与数据库访问规范
- FastAPI 路由、PostgreSQL 查询（`asyncpg` / `SQLAlchemy AsyncSession`）、Redis 调用（`redis.asyncio`）、LLM 与 MCP HTTP 请求**必须全链路异步（`async def`）**，严禁在异步事件循环中调用阻塞式 `requests.get()` 或 `time.sleep()`。
- **事务边界**：涉及多表或版本链写入的操作（如双时态冲突覆盖 `UPDATE old + INSERT new`、Saga 步骤记录与主表状态变更）必须包裹在显式 `async with session.begin():` 事务块内。
- **防 SQL 注入**：所有原生 SQL（如 `pgvector` RRF 混合检索）必须使用参数化绑定（`:param`），严禁字符串拼接用户输入。
- **Redis 分布式锁**：所有 `WRITE_REVERSIBLE` 与 `IRREVERSIBLE` 工具执行前必须使用 `try ... finally` 包裹锁释放，且释放必须调用校验 `token` 的 Lua 脚本，防止误删他人持有的锁。

### 1.3 统一结构化错误码与日志规范
- 业务异常统一继承 `AegisError(code: str, message: str, detail: dict | None = None)`，核心错误码锁定如下：

| 错误码 | 触发场景 | 处理方式 |
| :--- | :--- | :--- |
| `PRECONDITION_VIOLATION` | 未满足工具前置只读依赖 | 拦截工具调用，将结构化提示注入模型上下文令其先查前置工具 |
| `LOCK_CONFLICT` | Redis 分布式锁被其他并发会话占用 | 返回可重试提示或终止写操作 |
| `RATE_LIMIT_EXCEEDED` | 触发 Redis ZSET 滑动窗口限流 | 返回 HTTP `429 Too Many Requests` |
| `TOOL_EXECUTION_FAILED` | MCP 工具超时或重试耗尽后失败 | 触发 `SagaCoordinator.rollback_transaction()` |
| `HITL_REJECTED` | 人工在审批卡拒绝高危操作 | 触发 `SagaCoordinator.rollback_transaction()` 并返回拒绝原因 |
| `MAX_STEPS_EXCEEDED` | 达到 `MAX_AGENT_STEPS` 上限 | 强制路由至 `final_responder` 优雅收敛 |

- 日志统一输出结构化 JSON（包含 `timestamp`、`level`、`thread_id`、`tx_id`、`node`、`event`），严禁使用裸 `print()`。

## 2. TypeScript 与前端规范（`packages/agent-sdk/` & `apps/web/`）

### 2.1 TypeScript 严格模式
- `tsconfig.json` 必须开启 `"strict": true`、`"noUncheckedIndexedAccess": true` 与 `"noImplicitAny": true`。
- 严禁使用 `any`（必要时使用 `unknown` + 类型守卫）。
- `packages/agent-sdk/src/types.ts` 中定义的 9 种 SSE 事件接口必须与 `docs/SPEC.md` 第 8.2 节逐字段完全一致。

### 2.2 SDK 与 UI 边界隔离
- `packages/agent-sdk` 仅允许依赖 `zustand` 与标准 Fetch API（`fetch` / `ReadableStream` / `TextDecoder`），**严禁引入 React、CSS、DOM API**，以确保后续可直接复用于 Tauri、React Native 或 Node IM Bot。
- `apps/web` 所有网络请求与状态变更必须经由 `agent-sdk` 暴露的 Store 方法调用，禁止在 React 组件内部直接手写 `fetch("/api/...")`。
- UI 组件使用 Tailwind CSS 原子类，避免全局 CSS 污染；所有异步操作（发送消息、提交审批、Fork、运行评测）必须有明确的 Loading 与 Error 反馈态。

## 3. 安全与敏感信息规范
- `.env` 严禁提交至 Git 仓库，仅提交不含真实密钥的 `.env.example`。
- 日志与 `run_traces` 落库前必须过滤 `OPENAI_API_KEY`、数据库密码与认证 Header。
