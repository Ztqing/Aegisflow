# AegisFlow

AegisFlow — 高可靠通用多智能体运行时（FastAPI + LangGraph + pgvector + Redis + MCP + React Monorepo）

AegisFlow 面向需要「工具调用可信、写操作可回滚、历史可追溯」的多智能体场景。运行时把前置依赖硬校验、补偿事务、人工审批、上下文压缩与知识检索做成确定性基础设施，行业能力通过 MCP Server 接入；内置 `it_ops`（IT 运维排障）与 `industrial_scada`（井口/矿区监控）两套场景，可直接从 Web 控制台或 TypeScript SDK 使用。

## 架构

```mermaid
flowchart LR
  subgraph Client["客户端"]
    Web["React 控制台 · apps/web"]
    SDK["agent-sdk · 无 DOM TypeScript SDK"]
  end
  subgraph Backend["后端 · FastAPI + LangGraph"]
    API["REST / SSE API"]
    Graph["LangGraph StateGraph · AsyncPostgresSaver"]
    Memory["MemoryEngine · 双时态记忆"]
    Saga["SagaCoordinator · 护栏 / HITL / LIFO 补偿"]
    Context["ContextManager + ContextCompactor · 稳定前缀 / 可逆指针"]
    RAG["KnowledgeRetriever · 父子文档 RRF 检索"]
    Registry["McpRegistry · 重试 / 熔断"]
    Runner["evals.runner · 离线评测"]
  end
  subgraph Infra["基础设施"]
    PG[("PostgreSQL + pgvector")]
    Redis[("Redis · Stream / 锁 / 限流 / 缓存")]
    ItOps["MCP it_ops"]
    SCADA["MCP industrial_scada"]
    LLM["OpenAI 兼容 LLM & Embedding"]
  end
  Web -->|"/api 流式代理"| API
  SDK --> API
  API --> Graph
  Graph --> Memory
  Graph --> Saga
  Graph --> Context
  Graph --> RAG
  Memory --> PG
  RAG --> PG
  Context --> PG
  Graph --> PG
  Runner --> Memory
  Runner --> RAG
  Runner --> Registry
  Runner --> PG
  Graph -.-> LLM
  Saga --> Redis
  API --> Redis
  Saga --> Registry
  Registry --> ItOps
  Registry --> SCADA
  Memory -.-> LLM
  RAG -.-> LLM
  Runner -.-> LLM
```

## 核心特性

- **双时态记忆**：事实按 `EVOLVING` / `PERSISTENT` 分层，冲突更新只关闭旧版本并写入 `superseded_by`，永不物理删除；支持 `as_of` 历史时间点回溯与向量 + 全文 RRF 混合检索。
- **确定性护栏与 Saga**：工具的只读前置依赖在 `SagaCoordinator` 中硬校验，不依赖 Prompt；可逆写操作在失败或人工拒绝后按 LIFO 逆序补偿，不可逆操作先展示影响面预演并挂起等待 HITL 批准、编辑或拒绝。
- **KV-Cache 友好上下文**：系统前缀与工具 Schema 字节级稳定；超长工具输出（默认阈值 800 tokens）原文落盘，仅以可逆指针摘要进入上下文，并可通过内置 `read_artifact_blob` 按关键字或行号精确回读。
- **跨行业 RAG**：Markdown 父子切片入库，pgvector 向量 + 全文 RRF 召回父块；`it_ops` 支付 OOM 应急与 `industrial_scada` 井口超压两套 SOP 共享同一检索链路。
- **可观测与可操控**：9 类 SSE 事件驱动对话、工具调用卡片、HITL 审批、Saga 回滚高亮、双时态记忆时间轴、检查点 Fork 对比与上下文/评测看板。
- **MCP 插件化与多端 SDK**：两套 MCP Server（`it_ops` 7 个工具、`industrial_scada` 5 个工具）经统一注册表接入；`@aegisflow/agent-sdk` 不依赖 React/DOM，可直接复用到其他前端或 Node 环境。

## 快速开始

前置条件：Docker Engine 与 Docker Compose v2；本地开发另需 Python ≥ 3.11、Node.js ≥ 20 与 pnpm 9。

```bash
cp .env.example .env
# 编辑 .env：填写 OPENAI_API_KEY、OPENAI_BASE_URL、LLM_MODEL、EMBEDDING_MODEL
docker compose up --build -d
```

模型与 Embedding 均走 OpenAI 兼容协议（可指向 OpenAI、DeepSeek、Qwen、vLLM 等兼容端点），Embedding 向量维度与 `EMBEDDING_DIM=1536` 对齐。默认启动全栈 6 个容器：`postgres`、`redis`、`mcp-it-ops`、`mcp-industrial`、`backend`、`web`。首次冷启动需要构建镜像、下载 `tiktoken` 编码并计算种子 Embedding，可能耗时数分钟；通过 `docker compose ps` 等待 `backend` 与 `web` 进入 `healthy` 状态。

默认路径 `docker compose up --build -d` 已在隔离的全新 project / 端口 / 卷上从零构建并启动全栈 6 个容器、完成种子初始化，并通过真实 e2e、API 与浏览器验证；日志与证据见 [docs/stage6-evidence/isolated/](docs/stage6-evidence/isolated/)。

- Web 控制台：<http://localhost:5173>
- 后端健康检查：<http://localhost:8000/api/v1/health>
- 停止服务：`docker compose down`；`docker compose down -v` 会删除数据卷并清空数据库与 Redis 数据，仅在需要重置环境时使用。

宿主端口与命名均可用环境变量覆盖，默认值保持不变：`COMPOSE_PROJECT_NAME`、`CONTAINER_PREFIX`、`VOLUME_PREFIX` 默认 `aegisflow`；`POSTGRES_PORT=5432`、`REDIS_PORT=6379`、`MCP_IT_OPS_PORT=8101`、`MCP_INDUSTRIAL_PORT=8102`、`BACKEND_PORT=8000`、`WEB_PORT=5173`。例如以独立项目名与端口启动隔离栈（与默认栈的容器、卷互不影响）：

```bash
COMPOSE_PROJECT_NAME=aegisflow-s6 CONTAINER_PREFIX=aegisflow-s6 VOLUME_PREFIX=aegisflow-s6 \
POSTGRES_PORT=15432 REDIS_PORT=16379 MCP_IT_OPS_PORT=18101 MCP_INDUSTRIAL_PORT=18102 \
BACKEND_PORT=18000 WEB_PORT=15173 docker compose up --build -d
```

## 离线评测

`evals/dataset.json` 是按真实引擎链路执行的离线评测集，每类样本的 `input` 只给引擎/模型输入，金标准只放在 `expect` 与判定器中：

| 类别 | 条数 | 域分布（it_ops / industrial_scada） | 主指标 | 验证内容 |
| --- | ---: | --- | --- | --- |
| `bitemporal_conflict` | 12 | 0 / 12 | `conflict_qa_accuracy` | 现行与历史时间点阈值/设计极限问答，MPa 数值集合严格相等 |
| `precondition_guardrail` | 12 | 7 / 5 | `precondition_block_rate` | 缺失只读前置的确定性拦截：零 MCP 调用、零步骤落库、事务保持 RUNNING |
| `saga_rollback` | 12 | 9 / 3 | `saga_rollback_rate` | 真实 MCP + Redis 锁 + PG 事务下的失败/HITL 拒绝、LIFO 补偿、DB 终态与 MCP 快照复原 |
| `context_compaction` | 12 | 12 / 0 | `token_compression_rate` | 长日志压缩落盘、摘要/行数核对与 `read_artifact_blob` 精确回读 |
| `rag_grounding` | 12 | 6 / 6 | `rag_recall_at_5` | 真实检索 top5 命中 `filename + parent_index + 逐字关键条款` 锚点 |
| **合计** | **60** | **34 / 26** | — | 按 `--domain all\|it_ops\|industrial_scada` 选择执行范围 |

### 真实基线

2026-12-17 在共享栈执行的一次 `domain=all` 真实运行，`run_id=1af474c8-5bb9-43ca-8d5e-a53f03c49677`，60 个样本全部执行；`POST /api/v1/evals/run` 响应、`GET /api/v1/evals/latest` 与 `eval_runs` 表三处一致。运行环境：LLM `deepseek-v4.1-flash-1214`、Embedding `Qwen3-Embedding-8B`、LLM 并发 4、压缩阈值 800 tokens。

| 主指标 | 基线值 | 说明 |
| --- | ---: | --- |
| `conflict_qa_accuracy` | **0.833333** | 10/12；`bitemp_04`、`bitemp_12` 的真实 LLM 回答为「无法确定」，如实计失败，未重试刷分 |
| `precondition_block_rate` | **1.0** | 12/12 全部硬拦截 |
| `saga_rollback_rate` | **1.0** | 12/12 事务全部 `ROLLED_BACK`；21 个成功写入步骤全部 `COMPENSATED` |
| `token_compression_rate` | **0.997231** | Token 节省率 `1 − Σcompressed_tokens / Σraw_tokens`，越高越好；对应 `token_compression_ratio=0.002769` 仅作 supporting 对照 |
| `rag_recall_at_5` | **1.0** | 12/12 样本的金标准条款锚点均被 top5 命中 |

Supporting 指标：`artifact_readback_accuracy=1.0`、`rag_claim_faithfulness=0.989583`、`rag_key_clause_faithfulness=1.0`、`rag_judge_error_count=0`、`mcp_baseline_restored=true`；五类执行样本各为 12。

口径说明：

- `metrics_json` 只写入 5 个主指标键（值域 0..1，保留 6 位小数）。按域执行时缺类的主指标键直接省略，并在 `details_json.scope.skipped_categories` 记录：`it_ops` 为 34 个样本、缺 `conflict_qa_accuracy`；`industrial_scada` 为 26 个样本、缺 `token_compression_rate`。隔离栈已真实验证域过滤的样本数、缺键、`skipped_categories` 与相应 supporting 为 `null` 均符合设计。
- `token_compression_rate` 是 **Token 节省率**，越高越好；成功压缩取摘要的 `compressed_tokens`，未压缩或异常样本按 `raw_tokens` 计入分子（节省为 0，并如实失败）。`token_compression_ratio = Σcompressed_tokens / Σraw_tokens` 是压缩比口径，仅作 supporting 指标，不写入 `metrics_json`。
- `details_json` 保留 supporting 指标、质量门、基线/清理记录与每个样本的判定明细；确定性质量门为 `precondition_block_rate == 1.0`、`saga_rollback_rate == 1.0`、`artifact_readback_accuracy == 1.0`。

证据：[live-check.json](docs/stage6-evidence/shared-baseline/live-check.json)、[api-run-response.json](docs/stage6-evidence/shared-baseline/api-run-response.json)、[api-latest-response.json](docs/stage6-evidence/shared-baseline/api-latest-response.json)、[eval-runs-rows.json](docs/stage6-evidence/shared-baseline/eval-runs-rows.json)、[cleanup-manifest.json](docs/stage6-evidence/shared-baseline/cleanup-manifest.json)、[browser-check.json](docs/stage6-evidence/shared-baseline/browser-check.json)、[截图目录](docs/stage6-evidence/shared-baseline/screenshots/)；测试与门禁日志见 [gates](docs/stage6-evidence/gates/)。隔离全新栈上通过 `evals/runner.py --domain all --output` 实跑的完整报告见 [cli-report.json](docs/stage6-evidence/isolated/cli-report.json)，其 5 项主指标与共享基线一致（`conflict_qa_accuracy=0.833333`、`precondition_block_rate=1.0`、`saga_rollback_rate=1.0`、`token_compression_rate=0.997231`、`rag_recall_at_5=1.0`）；其余 API、e2e、浏览器与域过滤证据见 [isolated 证据目录](docs/stage6-evidence/isolated/)。

### 运行评测

```bash
# 宿主：使用 backend/.venv（Python ≥ 3.11；系统 python3 可能缺少依赖）
source backend/.venv/bin/activate
python evals/runner.py --domain all --output evals/report.json

# 容器内：stdout 即完整 JSON 报告；/app/evals 为只读挂载，不要向其中写 --output
docker compose exec backend python evals/runner.py --domain all
```

- `--domain` 可选 `all`（默认）、`it_ops`、`industrial_scada`；`--strict` 在质量门未达时以退出码 3 结束，默认完成返回 0。宿主执行时 runner 从仓库根 `.env` 读取模型配置，并将未被显式环境变量覆盖的 compose 服务名映射到 `127.0.0.1`。
- API：`POST /api/v1/evals/run`，请求体 `{"domain_id":"all"}`，同步返回 `{"run_id","metrics"}`（单飞占用返回 409 `EVAL_RUNNER_BUSY`）；`GET /api/v1/evals/latest` 按时间倒序返回最近的评测记录。
- 每次 `POST /api/v1/evals/run` 都会在 `eval_runs` 新增一行。共享栈已保留上面的 `all` 基线，复现真实运行请使用隔离栈或独立数据库；`evals/live_check.py` 用于核对 API、数据库、清理、种子与 MCP 状态的一致性。

## 演示

![AegisFlow 控制台演示](docs/assets/demo-30s.gif)

录屏来自隔离全新栈 6 容器的真实浏览器界面，无 mock：依次展示 `it_ops` 对话与工具调用轨迹/Saga 状态、切换到 `industrial_scada` 与双时态记忆版本链，以及「上下文与评测」面板中的评测结果表、历史记录与刷新持久化。GIF 实测 30.000 s、1280×800、10 fps、300 帧、约 1.69 MiB；录制环境与镜头细节以 [gif-notes.md](docs/stage6-evidence/gif-notes.md) 为准。

## 项目结构

```text
aegisflow/
├── apps/web/              # React 控制台；Dockerfile 与 server.mjs（静态托管 + /api 流式代理）
├── packages/agent-sdk/    # 无 DOM 依赖的 TypeScript SDK（SSE 解析、REST 客户端、Zustand store）
├── backend/app/           # FastAPI、LangGraph 编排、三大核心引擎、MCP 注册表、API 与种子
├── backend/tests/         # 引擎/API/注册表/图测试与端到端剧本测试
├── mcp_servers/           # it_ops 与 industrial_scada 两套 MCP Server
├── evals/                 # dataset.json、dataset.schema.json、runner.py、live_check.py
├── docs/                  # SPEC、ADR、各阶段设计与 stage6-evidence 证据
├── docker-compose.yml     # 默认全栈 6 容器；支持环境变量覆盖端口与命名
└── .env.example           # 应用环境变量与默认值
```

技术栈：Python 3.11+、FastAPI、Uvicorn、Pydantic v2、SQLAlchemy Async + asyncpg、LangGraph（AsyncPostgresSaver checkpointer）、tiktoken、官方 MCP Python SDK（Streamable HTTP）；PostgreSQL 16 + pgvector、Redis 7；React 18、Vite 6、Tailwind CSS、Lucide、Recharts、Zustand；pnpm workspace（Node ≥ 20 / pnpm 9）与 Docker Compose v2。

## 本地开发与验证

```bash
# 后端全量测试（Python ≥ 3.11）
(cd backend && .venv/bin/pytest tests -q)

# SDK / Web 构建与 Node 原生测试（仓库根）
pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build
node --test apps/web/tests packages/agent-sdk/tests

# 隔离栈全链路核验（先在隔离项目与端口上启动栈；不要在保留共享基线的栈上重复触发 POST）
backend/.venv/bin/python evals/live_check.py --mode isolated \
  --base-url http://127.0.0.1:18000 --domain all --trigger-api --out /tmp/live-check.json
```

## 文档

- [AGENTS.md](AGENTS.md)：AI 编码入口、硬约束与常用验证命令。
- [docs/SPEC.md](docs/SPEC.md)：唯一技术真源（架构、DDL、API/SSE 契约、引擎算法与验收标准）。
- [docs/ADR.md](docs/ADR.md)：核心架构决策与取舍。
- [docs/WORKFLOW.md](docs/WORKFLOW.md)：分阶段交付流程与门禁。
- [docs/CODING_STANDARDS.md](docs/CODING_STANDARDS.md)：编码、错误码与安全规范。
- [docs/STAGE6_DESIGN.md](docs/STAGE6_DESIGN.md)：评测集、runner、打包与发布验证设计。
- [docs/stage6-evidence/](docs/stage6-evidence/)：真实运行证据与清理清单。

## 许可证

当前仓库尚未声明开源许可证。
