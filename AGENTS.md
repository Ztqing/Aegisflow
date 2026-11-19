# AegisFlow · AGENTS.md

给编码助手开工用的地图：真相在哪个文件、哪些事不能做。产品介绍与安装用法归 [README.md](README.md)。

AegisFlow 是高可靠通用多智能体运行时：Python（FastAPI + LangGraph）+ PostgreSQL/pgvector + Redis + MCP 后端，配 React 控制台与无 DOM 的 TypeScript SDK，用 pnpm workspace 组织。

## 文档地图

| 需求场景 | 对应文档 | 注意事项 |
|---|---|---|
| 现在必须成立的事实 | `docs/contracts/SPEC.md` | 技术栈、引擎算法、状态机、MCP 工具、种子、前端与评测的单一技术真源；实现与它不一致时以现行契约为准并同批修正 |
| 数据表、索引与 Redis 键 | `docs/contracts/DATA_MODEL.md` | 以 `init.sql` 与 `redis_client.py` 为准；改 DDL、索引、key 模板或 Lua 时同步 |
| 现行 REST 与 SSE 字段 | `docs/contracts/API_SSE.md` | 以后端路由和 `core/stream.py` 实际行为为准，改路由或字段要同步 |
| 引擎类、方法签名与注入点 | `docs/contracts/ENGINE_INTERFACES.md` | 改 `backend/app/core/` 的公开签名或写入语义时同步 |
| 架构理由与否掉的方案 | `docs/contracts/ARCHITECTURE_DECISIONS.md` | 不许以「简化」为名回退 ADR |
| 编码、错误码、安全约定 | `docs/conventions/CODING.md` | 错误码以 `backend/app/core/errors.py` 为准，改枚举要同步 |
| 提交格式、测试分层 | `docs/conventions/GIT_AND_TESTING.md` | L1–L4 各层怎么测、合并前查什么 |
| 交付顺序与验收口径 | `docs/conventions/WORKFLOW.md` | 六阶段任务范围、DoD 与破坏性实验 |
| 过去是什么 | `git log` | 旧过程稿与阶段验证证据已移出工作树，历史看提交记录与里程碑 tag |

## 硬约束

1. **禁止弱化确定性护栏**：工具 `preconditions` 只在 `backend/app/core/saga/policy.py` 用确定性的 Python 硬校验，缺失即零 MCP 调用、零步骤落库，不靠 System Prompt 约束。
2. **禁止物理删除双时态记忆**：`EVOLVING` 事实冲突时在单事务内插入新行并把旧行 `valid_to` 置为当前时间、写入 `superseded_by`，不得 `DELETE` 或覆盖原行。
3. **禁止破坏 KV-Cache 稳定前缀**：`Message[0]` 静态前缀不得含当前时间、会话 ID 或随机数；工具 Schema 按 `tool_name` 与 `sort_keys=True` 确定性序列化；工具报错消息与压缩后的指针不得删除或改写。
4. **禁止 `packages/agent-sdk` 耦合浏览器环境**：该包不得导入 `react`，不得引用 `window` / `document` / `localStorage` / `sessionStorage` / `indexedDB`；`@aegisflow/agent-sdk` 构建第一步 `check-isolation.mjs` 会扫源码。
5. **禁止用内存字典替代持久化状态**：LangGraph 状态走 `AsyncPostgresSaver`（`langgraph` schema），Saga 步骤落 `saga_steps`，超长工具输出落 `artifact_blobs`，交换机模拟状态只在 MCP server 自己那边。
6. **禁止编造供应商私有参数与端点**：所有 LLM 与 Embedding 走 OpenAI 兼容协议，模型名、Base URL 与密钥只从 `backend/app/config.py` 的 `Settings` 读取，不在调用处硬编码，也不给请求加供应商私有的限定字段。

## 常用验证命令

```bash
# 后端测试（需要 postgres / redis / 两套 MCP 在跑；容器名与端口以 `docker compose ps` 为准）
backend/.venv/bin/pytest backend/tests -q
backend/.venv/bin/pytest backend/tests/test_stage3_api.py -q                 # 只跑 API 契约
backend/.venv/bin/pytest backend/tests -q -k "e2e or hitl or max_steps"      # 按关键字筛选

# 前端构建与 Node 原生测试（仓库根）
pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build
node --test apps/web/tests/*.test.ts packages/agent-sdk/tests/*.test.ts
pnpm --filter @aegisflow/agent-sdk typecheck                                 # 只做类型检查

# 文档门禁（有任何 red 即退出码 1）
node scripts/check-docs.mjs --root .
```

## 动手前

- 动手写代码前列出将改的文件与核心签名；改了核心引擎或接口就同批更新对应契约与测试，不得带着失败测试宣告完成。
- 修缺陷只改直接相关模块；不要顺手改已锁定的 API 路径、SSE 事件名与字段名（9 种事件名见 `backend/app/core/stream.py`）。
- 提交信息遵循 Conventional Commits，分支与合并前检查见 `docs/conventions/GIT_AND_TESTING.md`。
