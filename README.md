# AegisFlow

AegisFlow — 高可靠通用多智能体运行时（FastAPI + LangGraph + pgvector + Redis + MCP + React Monorepo）

AegisFlow 面向这样的智能体场景：工具调用要先证明前置条件成立，写操作失败要能撤回，记忆要能追溯版本。运行时把前置依赖硬校验、补偿事务、人工审批、上下文压缩与知识检索做成确定性基础设施，行业能力以 MCP Server 接入，内置 `it_ops`（IT 运维排障）与 `industrial_scada`（矿场与石油井口监控）两套场景，可从 Web 控制台对话与审批，也可在自有前端复用 TypeScript SDK。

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
    Context["ContextManager + ContextCompactor"]
    RAG["KnowledgeRetriever · 父子文档 RRF"]
    Registry["McpRegistry · 重试 / 熔断"]
    Runner["evals.runner · 离线评测"]
  end
  subgraph Infra["基础设施"]
    PG[("PostgreSQL + pgvector")]
    Redis[("Redis · Stream / 锁 / 限流 / 缓存")]
    ItOps["MCP it_ops"] --- SCADA["MCP industrial_scada"]
    LLM["OpenAI 兼容 LLM & Embedding"]
  end
  Web -->|"/api 流式代理"| API
  SDK --> API
  API --> Graph
  Graph --> Memory & Saga & Context & RAG
  Memory & RAG & Context & Graph & Runner --> PG
  Runner --> Memory & RAG & Registry
  Saga --> Redis
  API --> Redis
  Saga --> Registry
  Registry --> ItOps & SCADA
  Graph -.-> LLM
  Memory -.-> LLM
  RAG -.-> LLM
  Runner -.-> LLM
```

## 核心特性

- **双时态记忆**：事实按「长期有效」与「随情况演进」分层，演进时旧版本只被关闭、不被删除，可按指定历史时间点回答当时的取值。
- **确定性护栏与 Saga**：工具的前置只读依赖由代码硬校验，不靠提示词；可逆写操作失败或被拒后自动按逆序补偿，不可逆操作先展示影响面并等待人工批准、改参或拒绝。
- **为缓存优化的上下文**：系统前缀与工具定义保持稳定，超长工具输出原文落盘，只在上下文里留下可回读的指针；模型需要细节时按关键字或行号取回原文。
- **跨行业知识检索**：上传的 Markdown 按章节切成父子块，检索先命中子块再召回完整父段；两套内置场景共用同一条检索链路。
- **可观测与可操控**：对话流里有工具调用卡片、审批卡与回滚结果；右侧可看节点轨迹、记忆版本链、压缩情况与评测记录，并能从检查点分叉线程继续对话。
- **MCP 插件化与可复用 SDK**：两套 MCP Server 经统一注册表接入，带重连与熔断；`@aegisflow/agent-sdk` 不依赖 React 或 DOM，可接到其他前端或 Node 环境。

## 快速开始

需要 Docker Engine 与 Docker Compose v2；本地开发另需 Python ≥ 3.11、Node.js ≥ 20 与 pnpm 9。

```bash
cp .env.example .env
# 编辑 .env：填写 OPENAI_API_KEY，并按你的服务改 OPENAI_BASE_URL、LLM_MODEL、EMBEDDING_MODEL
docker compose up --build -d
```

模型与 Embedding 都走 OpenAI 兼容协议，可指向任何兼容端点；Embedding 维度需与 `EMBEDDING_DIM=1536` 一致。首次启动要构建镜像、下载分词器编码并计算种子向量，需要几分钟；期间用 `docker compose ps` 等 `backend` 与 `web` 变成 healthy。
打开 Web 控制台 <http://localhost:5173>，在顶部选一个场景就能开始对话；健康检查在 <http://localhost:8000/api/v1/health>，`checks` 里数据库、Redis、两个 MCP 与种子都应就绪。停止服务用 `docker compose down`；加 `-v` 会连同数据卷删除数据库和 Redis 数据，只在要重置时用。环境变量清单见 [.env.example](.env.example)；改了 `POSTGRES_USER`、`POSTGRES_PASSWORD` 或 `POSTGRES_DB` 要同步改 `DATABASE_URL` 与 `CHECKPOINTER_DB_URI`。

默认启动六个服务：`postgres`、`redis`、`mcp-it-ops`、`mcp-industrial`、`backend`、`web`。项目名、容器名前缀、卷名前缀与六个宿主端口都可用环境变量覆盖，默认值不变；例如在另一组端口上起一套与已有默认栈互不影响的隔离环境：

```bash
COMPOSE_PROJECT_NAME=aegisflow-alt CONTAINER_PREFIX=aegisflow-alt VOLUME_PREFIX=aegisflow-alt \
POSTGRES_PORT=15432 REDIS_PORT=16379 MCP_IT_OPS_PORT=18101 MCP_INDUSTRIAL_PORT=18102 \
BACKEND_PORT=18000 WEB_PORT=15173 docker compose up --build -d
```

## 离线评测

离线评测用真实引擎链路跑 `evals/dataset.json` 的五类场景：双时态冲突问答、前置护栏、Saga 回滚、上下文压缩与 RAG 检索。在仓库根、配好 `.env` 后运行：

```bash
backend/.venv/bin/python evals/runner.py --domain all   # 可选 --output 保存完整报告
```

- `POST /api/v1/evals/run`（请求体 `{"domain_id":"all"}`）同步跑一次评测，返回 `run_id` 与五项指标，同一时间只允许一次运行，占用时返回 409；`GET /api/v1/evals/latest` 返回最近的评测记录，Web 的「上下文与评测」面板读的就是它。每次运行都会在评测表新增一行，不想改动已有基线时请在隔离项目里跑。

| 60 例真实基线（共享栈，2026-12-17，run_id `1af474c8-5bb9-43ca-8d5e-a53f03c49677`） | 结果 |
| --- | --- |
| 前置护栏拦截率 | 100% |
| Saga 逆序回滚率 | 100% |
| RAG 准确率 | 100% |
| 双时态冲突问答准确率 | 83.3% (10/12) |
| 超长工具输出 Token 节省率 | 99.7% |

五类各 12 例；另有 352 项后端自动化测试通过。

## 演示

![AegisFlow 控制台演示](docs/assets/demo-30s.gif)

录屏来自隔离栈的真实浏览器界面：在 `it_ops` 对话并查看工具调用与 Saga 状态，切到 `industrial_scada` 看双时态记忆的版本链，最后在「上下文与评测」面板查看结果与历史记录。录制使用隔离端口上的完整栈，真实浏览器对接真实 LLM、Embedding 与两套 MCP；录制过程的记录属于历史验证证据，不作为使用说明。

## 本地开发

```bash
backend/.venv/bin/pytest backend/tests -q
pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build
node --import tsx --test apps/web/tests/*.test.ts packages/agent-sdk/tests/*.test.ts
```

## 文档导航

- [AGENTS.md](AGENTS.md)：面向开发者的工程约定与验证命令，列明各类文档的位置、硬约束与常用验证命令。
- [技术总契约](docs/contracts/SPEC.md)：技术栈、引擎算法、图状态机、种子数据、前端职责与交付验收口径；[数据模型与缓存契约](docs/contracts/DATA_MODEL.md) 列出 PostgreSQL DDL、索引与 Redis 原子操作；[接口契约](docs/contracts/API_SSE.md) 列出 REST 路由与 SSE 事件字段。
- [约定与错误码](docs/conventions/CODING.md)：Python、TypeScript、安全约定与统一错误码表；[架构决策](docs/contracts/ARCHITECTURE_DECISIONS.md) 说明为什么选 pgvector 一库多用、双时态记忆与确定性护栏等；[交付流程](docs/conventions/WORKFLOW.md) 与 [Git/测试规范](docs/conventions/GIT_AND_TESTING.md) 同在 `docs/conventions/`。
- [变更日志](CHANGELOG.md)：各里程碑版本给使用者带来的变化。

## 许可证

本项目采用 [MIT License](LICENSE)。Copyright (c) 2026 Ztqing。
