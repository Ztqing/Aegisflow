# AegisFlow

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white) ![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C?style=flat-square) ![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL%20%2B%20pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white) ![React](https://img.shields.io/badge/React-61DAFB?style=flat-square&logo=react&logoColor=black) ![MIT License](https://img.shields.io/badge/License-MIT-yellow?style=flat-square)

AegisFlow — 高可靠通用多智能体运行时（FastAPI + LangGraph + pgvector + Redis + MCP + React Monorepo）。它面向工具调用需要前置校验、写操作需要可回滚、记忆需要可追溯的生产场景，把护栏、Saga 补偿、人工审批与知识检索做成确定性基础设施。内置 `it_ops` 与 `industrial_scada` 两套场景，提供 Web 控制台与无 DOM TypeScript SDK。

## 界面与演示

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/console-dark.png"><source media="(prefers-color-scheme: light)" srcset="docs/assets/console-light.png">
  <img src="docs/assets/console-light.png" alt="AegisFlow 控制台（浅色模式）" width="100%">
</picture>

控制台集成对话、工具调用、人工审批、轨迹、双时态记忆与评测面板，深浅色外观随系统设置自动切换。

<details><summary>查看 30 秒演示 GIF</summary>

![AegisFlow 控制台演示](docs/assets/demo-30s.gif)

</details>

## 快速开始

需要 Docker Engine 与 Docker Compose v2；本地开发需 Python ≥ 3.11、Node.js ≥ 20 与 pnpm 9。

```bash
cp .env.example .env
# 编辑 .env：填写 OPENAI_API_KEY，并按你的服务设置 OPENAI_BASE_URL、LLM_MODEL 与 EMBEDDING_MODEL
docker compose up --build -d
```

打开 Web 控制台 <http://localhost:5173>，健康检查在 <http://localhost:8000/api/v1/health>。停止服务：`docker compose down`；加 `-v` 会删除数据卷，仅在需要重置时使用。

## 核心能力

- **双时态记忆**：事实按长期有效与随情况演进分层，旧版本只关闭不删除，可按指定历史时间点回答当时的取值。
- **确定性护栏与 Saga 补偿**：工具前置依赖由代码硬校验，不依赖提示词；写操作失败或被拒后按逆序补偿，不可逆操作先展示影响面并等待人工审批。
- **可逆上下文压缩与 KV-Cache 友好**：稳定系统前缀与工具定义，超长工具输出原文落盘、上下文只留可回读指针，模型需要细节时再取回。
- **父子文档混合 RAG**：上传的 Markdown 按章节切成父子块，检索先命中子块再召回完整父段，两套场景共用同一条检索链路。
- **MCP 插件化与无 DOM SDK**：两套 MCP Server 经统一注册表接入并具备重连与熔断；`@aegisflow/agent-sdk` 不依赖 React 或 DOM，可接入其他前端或 Node 环境。

## 架构与基础设施

```mermaid
flowchart LR
  subgraph Client["客户端"]
    Web["React 控制台 · apps/web"]; SDK["无 DOM TypeScript SDK"]
  end
  subgraph Backend["后端 · FastAPI + LangGraph"]
    API["REST / SSE"]; Graph["StateGraph · AsyncPostgresSaver"]
    Memory["双时态记忆"]; Saga["护栏 / HITL / Saga 补偿"]; Context["上下文压缩"]; RAG["父子文档 RAG"]
    Registry["MCP 注册表 · 重试 / 熔断"]; Runner["evals.runner"]
  end
  subgraph Infra["基础设施"]
    PG[("PostgreSQL + pgvector")]; Redis[("Redis · Stream / 锁 / 限流")]
    ItOps["MCP it_ops"]; SCADA["MCP industrial_scada"]; LLM["OpenAI 兼容 LLM & Embedding"]
  end
  Web -->|"/api 流式代理"| API
  SDK --> API
  API --> Graph
  Graph --> Memory & Saga & Context & RAG
  Graph & Memory & RAG & Context & Runner --> PG
  Runner --> Memory & RAG & Registry
  Saga --> Redis & Registry
  API --> Redis
  Registry --> ItOps & SCADA
  Graph -.-> LLM
  Memory -.-> LLM
  RAG -.-> LLM
  Runner -.-> LLM
```

| 组件 | 职责 |
| --- | --- |
| PostgreSQL + pgvector | 业务表、LangGraph checkpoint、双时态记忆与父子文档向量检索的统一持久层。 |
| Redis | SSE 流事件、分布式锁、限流与缓存。 |
| MCP Server | 以插件方式接入行业工具，经统一注册表提供重连与熔断。 |

## 离线评测与本地开发

离线评测通过真实引擎链路运行 `evals/dataset.json` 的五类场景；在仓库根、配好 `.env` 后运行：

```bash
backend/.venv/bin/python evals/runner.py --domain all
```

| 60 例真实基线（共享栈，2026-12-17，run_id `1af474c8-5bb9-43ca-8d5e-a53f03c49677`） | 结果 |
| --- | --- |
| 前置护栏拦截率 | 100% |
| Saga 逆序回滚率 | 100% |
| RAG 准确率 | 100% |
| 双时态冲突问答准确率 | 83.3% (10/12) |
| 超长工具输出 Token 节省率 | 99.7% |

本地开发常用命令：

```bash
backend/.venv/bin/pytest backend/tests -q
pnpm build
node --test apps/web/tests/*.test.ts packages/agent-sdk/tests/*.test.ts
```

## 文档导航

- [AGENTS.md](AGENTS.md)：工程约定、硬约束与验证命令。
- [技术总契约](docs/contracts/SPEC.md) · [数据模型与缓存](docs/contracts/DATA_MODEL.md) · [接口契约](docs/contracts/API_SSE.md) · [架构决策](docs/contracts/ARCHITECTURE_DECISIONS.md)
- [编码约定与错误码](docs/conventions/CODING.md) · [变更日志](CHANGELOG.md) · [许可证](LICENSE)

## 许可证

本项目采用 [MIT License](LICENSE)。Copyright (c) 2026 Ztqing.
