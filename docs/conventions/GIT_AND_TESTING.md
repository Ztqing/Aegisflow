> 类型：规范
> 读者：在 AegisFlow 仓库提交代码、跑测试、做合并评审的工程师
> 真源：git 历史与里程碑 tag、backend/tests/、apps/web/tests/、packages/agent-sdk/tests/、evals/dataset.json、evals/runner.py
> 更新触发：调整分支策略、提交格式、测试分层或合并门槛时同批修改
> 规模上限：400

# Git 协作、测试金字塔与门禁规范（GIT_AND_TESTING）

## 范围

本规范约定在 AegisFlow 仓库里如何分支、如何写提交、每类改动要跑哪些测试，以及收口前必须满足的条件。单次交付的阶段顺序与验收口径归 [WORKFLOW](WORKFLOW.md)；代码风格归 [CODING](CODING.md)；离线评测的口径归 [SPEC §1.11](../contracts/SPEC.md)。

## 1 分支与里程碑 Tag

仓库当前以里程碑分支和 annotated tag 组织交付，不设长期 `main` 分支：每个交付面对应一条 `feat/stage-<N>-<slug>` 分支，在该分支的里程碑提交上打 tag，六条分支与 tag 都保留以便回溯。

- `feat/stage-<N>-<slug>`：为一个交付面拉独立分支并在其上提交。已交付的里程碑如下（事实表，不是待执行的命令）：

| 已交付里程碑 | 分支名 | Tag |
| --- | --- | --- |
| 基础设施与模拟环境 | `feat/stage-1-infra` | `v0.1-infra` |
| 三大核心引擎与单测 | `feat/stage-2-engines` | `v0.2-engines` |
| LangGraph 与 FastAPI | `feat/stage-3-backend` | `v0.3-backend` |
| 多端 SDK 与 Web 控制台 | `feat/stage-4-frontend` | `v0.4-frontend` |
| 端到端回环验收 | `feat/stage-5-e2e` | `v0.5-e2e` |
| 离线评测与发布打包 | `feat/stage-6-evals-release` | `v1.0-release` |

- `fix/<issue-slug>`：修复联调或运行中发现的独立缺陷，分支保持可独立审阅。
- Tag 用 annotated tag（`git tag -a <里程碑名> -m "…"`）指向该里程碑的提交，名称与上表逐字一致以便对照历史。
- 里程碑之外的小改动沿用 `feat/<slug>`、`fix/<slug>`，不新建阶段编号也不另设 tag；对外可感知的变化记进 [CHANGELOG](../../CHANGELOG.md)。

### 1.1 Conventional Commits

提交标题统一为 `<type>(<scope>): <subject>`：

- `type`：`feat`、`fix`、`test`、`docs`、`refactor`、`chore`；
- `scope`：`infra`、`memory`、`saga`、`context`、`graph`、`api`、`mcp`、`sdk`、`web`、`evals`（以本次触及的模块为准；跨阶段的里程碑提交可用 `stage-N-<slug>`）；
- 例：`feat(saga): implement LIFO compensating rollback in SagaCoordinator`。

正文讲「为什么」和影响面，不写工具自检流水；破坏性改动在正文写明迁移方式。

## 2 测试金字塔

### 2.1 L1 核心引擎单元测试

- 对象：双时态记忆引擎、Saga 策略与回滚协调器、可逆指针上下文中间件。
- LLM 与 Embedding 可用确定性替身（固定向量、固定抽取输出、脚本化回复），让单测零 API 成本、可复现、秒级结束。
- PostgreSQL 与 Redis 依赖真实服务或测试容器执行真实 SQL 与 Lua，不用假字典替身：`pgvector` 排序、HNSW/GIN 索引、事务回滚与锁语义在这些替身上测不出来。测试数据用独立域与线程前缀，结束后清理自建行。
- 入口：`backend/.venv/bin/pytest backend/tests/test_memory_bitemporal.py backend/tests/test_saga_rollback.py backend/tests/test_context_compaction.py -q`（三个引擎的单元测试；存储层、注册表、图编排与接口层测试按层级见 §2.2–§2.4）。

### 2.2 L2 接口契约与构建

- 后端：用 `httpx.AsyncClient`（`test_stage3_api.py`、`test_stage3_graph.py`、`test_stage5_fix_hitl.py`）或 `curl -N` 验证 REST 响应结构、错误码与 SSE 事件流格式符合 [API_SSE](../contracts/API_SSE.md)；`test_stage3_registry.py` 与 `test_stage3_seed.py` 覆盖 MCP 注册表重连/熔断与种子幂等。
- 前端与 SDK：强制 `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 在严格模式下零错误，SDK 构建同时跑隔离检查；`node --test apps/web/tests/*.test.ts packages/agent-sdk/tests/*.test.ts` 通过。

### 2.3 L3 端到端闭环（`backend/tests/test_e2e_workflows.py`）

串联真实的 PostgreSQL、Redis、两套 MCP Server 与 LangGraph 状态机，断言四条业务闭环：

1. **Saga 自动回滚**：注入配置补丁失败，主事务 `ROLLED_BACK`，前序步骤逆序 `COMPENSATED`，工单与副本状态复原。
2. **双时态冲突与历史回溯**：`as_of=None` 命中 `12.0 MPa`，`as_of` 为 7 天前命中 `10.0 MPa`，`PERSISTENT` 的设计极限仍在。
3. **确定性拦截 + HITL 恢复**：直接调用不可逆关阀被硬拦截；补齐只读检查后挂起 `hitl_interrupt`，`/resume` 批准（或改参）后执行成功，拒绝则回滚。
4. **可逆指针压缩与回读**：超长日志触发压缩且 `compressed_tokens < raw_tokens * 0.25`，经 `read_artifact_blob` 精确提取报错码。

入口：`backend/.venv/bin/pytest backend/tests/test_e2e_workflows.py -q`。

### 2.4 L4 离线量化评测

核心 Prompt、检索参数或压缩阈值改动后，从仓库根重跑 `evals/dataset.json` 全量并对比前后指标，防止修好一类样本反而打坏另外几类：

```bash
backend/.venv/bin/python evals/runner.py --domain all --output /tmp/aegisflow-eval.json
backend/.venv/bin/python evals/runner.py --domain all --strict   # 质量门未达时退出码 3
```

评测会真实调用模型与 MCP，耗时较长。一次运行只要走到写库这一步就向 `eval_runs` 追加一行，与质量门是否达标无关：`--strict` 只在报告返回之后检查三个确定性质量门，未达标时以退出码 3 结束（不加 `--strict` 完成即返回 0）。参数错误、数据集非法或运行异常时退出码 2，不写评测记录。不想改动已有基线时，先用 `docker compose ps` 确认面对的是哪一套环境，或在隔离栈上运行；runner 只清理本次自己创建的 `evals6-` 前缀线程与对应 Redis 流，不触碰种子与用户数据。

## 3 合入分支或交付收口之前

- [ ] 与改动范围对应的验证面全部通过：后端改动跑 FULL `backend/.venv/bin/pytest backend/tests -q`，前端或 SDK 改动跑构建与 Node 测试，触及 Prompt、检索或压缩参数时另跑 L4 全量。
- [ ] 改了 REST/SSE、表结构或引擎公开契约的，同批更新对应契约文档与测试；`node scripts/check-docs.mjs --root .` 没有 red。
- [ ] 没有遗留调试输出（裸 `print()`、`console.log` 刷屏）、硬编码 API Key，或注释掉的临时代码。
- [ ] 涉及核心引擎、护栏或事务的改动，已亲手做一次破坏性实验并记录关键现象（仅机械改动可跳过）。
- [ ] 提交按 Conventional Commits 拆分为可独立回退的单元；每个里程碑在对应提交上打 annotated tag。

## 验收

- [ ] `git log --format=%s` 的近期主题行符合 `<type>(<scope>): <subject>`；`git tag -l` 能列出 §1 表中的六个里程碑。
- [ ] `backend/.venv/bin/pytest backend/tests -q` 全绿（需要 postgres、redis 与两套 MCP 在跑）。
- [ ] `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 退出码 0，`node --test apps/web/tests/*.test.ts packages/agent-sdk/tests/*.test.ts` 全绿。
- [ ] 一次 L4 运行 `backend/.venv/bin/python evals/runner.py --domain all --strict` 退出码 0，报告写入 `eval_runs` 一行。
- [ ] 收口前 checklist 的每一项都能在提交说明或评审记录中找到对应证据（命令输出、实验现象或契约变更清单）。
