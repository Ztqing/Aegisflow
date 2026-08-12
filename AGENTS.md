# AGENTS.md — AegisFlow 全局 AI 编码行为规范

本项目为 **AegisFlow**（高可靠通用多智能体运行时）。所有参与编码的 AI 助手（Claude Code、Cursor、Codex、OpenCode 及各类 CLI 编程助手）在修改或生成任何代码前，必须严格遵守本文件与 `docs/` 下的全部规范。

## 1. 权威文档索引（唯一事实源）

1. **`docs/SPEC.md`**：唯一技术架构、表结构、接口契约、三大引擎算法与验收标准。**禁止擅自更换技术栈、省略表字段或弱化安全约束。**
2. **`docs/WORKFLOW.md`**：6 阶段里程碑（Stage 1–6）执行顺序、任务范围与出口门禁（DoD）。**每次对话仅执行当前指定 Stage，禁止跨阶段偷跑。**
3. **`docs/CODING_STANDARDS.md`**：Python、TypeScript、SQL、Redis 编码规范与统一错误码标准。
4. **`docs/GIT_AND_TESTING_SOP.md`**：分支策略、提交规范、测试金字塔与门禁验证规则。
5. **`docs/ADR.md`**：核心架构决策记录，解释“为什么这样设计”，禁止以“简化”为名回退这些架构决策。

## 2. 不可违背的架构红线（Hard Invariants）

1. **禁止弱化确定性护栏**：所有工具的 `preconditions`（前置只读依赖）必须在 `backend/app/core/saga/policy.py` 中用确定性 Python 代码硬校验，严禁仅靠 System Prompt 约束。
2. **禁止物理删除双时态记忆**：`EVOLVING` 事实发生冲突更新时，必须在单事务内将旧记录 `valid_to = NOW()` 并写入 `superseded_by`，严禁 `DELETE` 或覆盖原行。
3. **禁止破坏 KV-Cache 稳定前缀**：`ContextManager` 组装消息时，`Message[0]` 静态系统前缀严禁注入当前时间、会话 ID 或随机数；工具 Schema 必须按 `tool_name` 与 `sort_keys=True` 确定性序列化；严禁删除工具报错的历史消息。
4. **禁止 `packages/agent-sdk` 耦合浏览器环境**：`packages/agent-sdk` 内严禁导入 `react` 或引用 `window` / `document` / `localStorage`。
5. **禁止用内存字典替代持久化状态**：LangGraph 状态必须走 `AsyncPostgresSaver`，Saga 步骤必须落 `saga_steps` 表，超长工具输出必须落 `artifact_blobs` 表。
6. **禁止编造模型供应商私有限定参数**：所有 LLM 与 Embedding 调用必须走 OpenAI 兼容协议，模型名与 Base URL 全部从 `config.py` 读取。

## 3. 标准编码执行流（每次任务必须遵循）

1. **先读规范，再列计划**：动手写代码前，先列出本次将创建/修改的文件清单与核心函数签名。
2. **测试先行或同步交付**：涉及核心引擎或接口变更时，必须同步编写/更新 `pytest` 测试或 TypeScript 类型检查。
3. **验证通过才算完成**：修改完成后必须给出或运行本阶段的 DoD 验证命令（`pytest`、`pnpm build`、`docker compose`、`curl`），不得在存在语法错误或失败测试时宣告完成。
4. **最小改动原则**：修复 Bug 时只修改直接相关的模块，禁止顺手重构无关文件或更改已锁定的 API / SSE 字段名。
