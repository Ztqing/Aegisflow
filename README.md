# AegisFlow

[![CI](https://github.com/Ztqing/Aegisflow/actions/workflows/ci.yml/badge.svg)](https://github.com/Ztqing/Aegisflow/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Ztqing/Aegisflow?style=flat-square)](https://github.com/Ztqing/Aegisflow/releases)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Node](https://img.shields.io/badge/Node-20%2B-5FA04E?style=flat-square&logo=node.js&logoColor=white)](https://nodejs.org/)
[![License](https://img.shields.io/badge/License-MIT-yellow?style=flat-square)](LICENSE)

[快速开始](#快速开始) | [核心特性](#核心特性) | [架构](#架构) | [离线评测](#离线评测) | [文档与许可](#文档与许可)

AegisFlow — 高可靠通用多智能体运行时（FastAPI + LangGraph + pgvector + Redis + MCP + React Monorepo）。

普通 Agent 靠提示词约束工具调用，写操作失败也无从撤回。AegisFlow 把前置校验、失败回滚、人工审批、版本化记忆和混合检索下沉到运行时，内置 `it_ops`（IT 运维排障）与 `industrial_scada`（工业现场监控）两套场景，开箱提供 Web 控制台与无 DOM TypeScript SDK（`@aegisflow/agent-sdk`）。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/console-dark.png">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/console-light.png">
  <img src=".github/assets/console-light.png" alt="AegisFlow 控制台" width="100%">
</picture>

<details>
  <summary>查看 30 秒交互演示（GIF）</summary>

![AegisFlow 控制台 30 秒交互演示](.github/assets/demo-30s.gif)

</details>

## 快速开始

需要 Docker Engine 与 Docker Compose v2；本地开发另需 Python ≥ 3.11、Node.js ≥ 20、pnpm 9。

```bash
cp .env.example .env
# 在 .env 填写 OPENAI_API_KEY，并按你的服务修改 OPENAI_BASE_URL、LLM_MODEL 与 EMBEDDING_MODEL
docker compose up --build -d

```

首次启动会自动构建镜像并初始化种子向量。就绪后打开 [http://localhost:5173](http://localhost:5173)，直接点击首页预设卡片即可体验前置拦截、Saga 逆序回滚与上下文压缩；健康检查见 [http://localhost:8000/api/v1/health](http://localhost:8000/api/v1/health)，停止用 `docker compose down`（加 `-v` 会清空数据卷）。

## 核心特性

* **前置硬校验与 Saga 回滚**：只读前置依赖由代码拦截，不靠提示词；多步写操作自动压栈，失败或被拒按 LIFO 逆序补偿。
* **高危操作人工审批（HITL）**：不可逆工具调用触发 LangGraph `interrupt()` 挂起，展示影响面等待批准、改参或拒绝，恢复执行具备重放幂等。
* **双时态记忆**：区分长期事实与随状态演进的事实，更新时只关闭旧版本而不删除，支持指定 `as_of` 回溯历史取值。
* **可逆上下文压缩**：固定系统前缀和工具定义以提升 KV-Cache 命中；超长输出原文落盘换 `ARTIFACT_REF` 指针，需要细节时再按关键字或行号回读。
* **父子混合检索与 MCP 扩展**：Markdown 按章节切分父子块做 BM25 + 向量 RRF 融合；行业工具经 MCP 注册表接入，自带重连与熔断。

## 架构

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset=".github/assets/architecture-light.svg">
  <img src=".github/assets/architecture-light.svg" alt="AegisFlow 运行时架构图" width="100%">
</picture>

## 离线评测

在仓库根目录配好 `.env` 后，可用真实引擎链路运行 `evals/dataset.json` 中的五类场景：

```bash
backend/.venv/bin/python evals/runner.py --domain all

```

| 指标 | 结果 |
| --- | --- |
| 前置护栏拦截率 | 100% |
| Saga 逆序回滚率 | 100% |
| RAG 准确率 | 100% |
| 双时态冲突问答准确率 | 83.3% (10/12) |
| 超长工具输出 Token 节省率 | 99.7% |

> 基线记录于 2026-12-17（60 例，五类各 12 例），LLM 为 `deepseek-v4.1-flash-1214`，Embedding 为 `Qwen3-Embedding-8B`。

## 开发与测试

```bash
backend/.venv/bin/pytest backend/tests -q
pnpm build
node --import tsx --test apps/web/tests/*.test.ts packages/agent-sdk/tests/*.test.ts

```

## 文档与许可

* [AGENTS.md](AGENTS.md) · [技术总契约](docs/contracts/SPEC.md) · [数据模型与缓存](docs/contracts/DATA_MODEL.md) · [接口契约](docs/contracts/API_SSE.md)
* [架构决策](docs/contracts/ARCHITECTURE_DECISIONS.md) · [编码约定与错误码](docs/conventions/CODING.md) · [变更日志](CHANGELOG.md)

本项目基于 [MIT License](LICENSE) 开源。Copyright (c) 2026 Ztqing.
