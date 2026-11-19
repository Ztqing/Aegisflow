# Changelog

本文件记录 AegisFlow 面向使用者的重要变更，格式遵循 [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/)，版本号遵循 [语义化版本 2.0.0](https://semver.org/)。每个版本标题下的第一行注明它对应的里程碑 tag，`v0.x` 阶段里程碑与 `1.0.0` 发布版的对应关系以那行文字为准。

## [Unreleased]

### Changed

- **文档体系重构**：根目录说明改为只面向使用者；技术条款整理为契约与流程规范；旧过程稿与阶段验证证据移出工作树，历史由 git 提交与里程碑 tag 保存。运行行为不变。

## [1.0.0] - 2026-12-18

对应里程碑 tag `v1.0-release`。

### Added

- **离线评测**：`evals/dataset.json` 与 `evals/runner.py` 用真实引擎链路跑五类场景（双时态冲突问答、前置护栏、Saga 回滚、上下文压缩、RAG 检索），结果写入 `eval_runs` 并在 `/api/v1/evals/latest` 与 Web「上下文与评测」面板展示；`POST /api/v1/evals/run` 同步返回 `run_id` 与指标，占用时返回 409，调用方式见 README。
- **发布打包与演示**：Web 控制台随栈默认启动，`docker compose up --build -d` 一条命令起全栈；README 提供快速开始与 30 秒演示 GIF。

### Changed

- **【不兼容】默认启动全栈**：`docker compose up -d` 默认启动 postgres、redis、两套 MCP、backend、web 六个服务，不再需要启用 profiles。此前只想起数据库与模拟服务的脚本，需要给 `docker compose` 加上 `postgres redis mcp-it-ops mcp-industrial` 或调整 `--profile`。
- **命名、端口与镜像可覆盖**：compose 的项目名、容器名前缀、卷名前缀、六个宿主端口与基础镜像名都可用环境变量覆盖（`COMPOSE_PROJECT_NAME`、`CONTAINER_PREFIX`、`VOLUME_PREFIX`、`POSTGRES_PORT`、`REDIS_PORT`、`MCP_IT_OPS_PORT`、`MCP_INDUSTRIAL_PORT`、`BACKEND_PORT`、`WEB_PORT`、`POSTGRES_IMAGE`、`REDIS_IMAGE`），默认值与旧版一致；便于并行起隔离栈。
- **单飞评测**：同一时间只允许一个评测运行，其他调用得到 409 `EVAL_RUNNER_BUSY`，不再排队。

## [0.5.0] - 2026-12-17

对应里程碑 tag `v0.5-e2e`。

### Added

- **Fork 父子轨迹对比**：分叉后保存父线程轨迹快照，子线程继续运行时可与分叉点之前的父轨迹对照查看。
- **审批生效参数回显**：批准或改参后，工具卡、轨迹与审计步骤展示人工修改后的生效参数，并标注审批结果。
- **知识上传错误反馈**：上传失败时在知识库面板说明原因（如非 UTF-8、超过 10 MiB）。
- **Markdown 渲染**：对话回复支持代码块与表格等结构化内容。

## [0.4.0] - 2026-12-16

对应里程碑 tag `v0.4-frontend`。

### Added

- **`@aegisflow/agent-sdk`**：无 React/DOM 依赖的 TypeScript 客户端与 Zustand vanilla store，封装 REST、SSE 流解析与状态机，可接到自有前端或 Node 环境；构建时自动做隔离检查。
- **Web 控制台**：左侧对话与 HITL 审批卡、`as_of` 历史时间点选择器，右侧节点轨迹与 Saga 回滚、双时态记忆时间轴、上下文压缩与评测面板、知识库上传；Fork 从检查点分叉出新线程。

## [0.3.0] - 2026-12-16

对应里程碑 tag `v0.3-backend`。

### Added

- **REST 与 SSE 运行时**：后端在 `/api/v1` 提供对话、恢复、Fork、轨迹、记忆、知识上传、场景与评测接口；一次运行以 `id`、`event`、`data` 格式推送九类事件，读到 `run_complete` 或 `hitl_interrupt` 结束。
- **断点续批**：不可逆工具把图挂起后重启后端仍可经 `/resume` 批准、改参或拒绝，事务与检查点都从 PostgreSQL 恢复。
- **健康检查与种子**：`/api/v1/health` 汇报数据库、Redis、两套 MCP 与种子状态；首次启动写入两个场景、油田阈值与设计极限版本链、两份 SOP 文档，重启不重复写入。
- **内置资产回读工具**：`read_artifact_blob` 供模型按关键字或行号取回被压缩原文。

### Changed

- **【不兼容】compose 仍分阶段启用**：本版 `backend` 与 `web` 还在 profiles 门控下，要 `--profile backend up -d` 才起后端（v1.0-release 起默认全启）。

## [0.2.0] - 2026-12-16

对应里程碑 tag `v0.2-engines`。

### Added

- **双时态记忆引擎**：`EVOLVING` 事实更新时关闭旧版本而不删除，可按历史时间点查询；`PERSISTENT` 事实去重保留并参与向量与全文融合检索。
- **确定性护栏与 Saga 补偿**：工具前置只读依赖缺失时零外部调用即拦截；可逆写操作失败或审批被拒后按逆序自动补偿并记录步骤状态。
- **可逆上下文压缩**：超过 token 阈值的工具观测原文落盘、上下文改为可回读的指针摘要；系统前缀与工具定义保持稳定。
- **知识库父子切片**：Markdown 文档切为父子块，检索以子块匹配、以完整父段返回。

## [0.1.0] - 2026-12-15

对应里程碑 tag `v0.1-infra`。

### Added

- **数据与缓存底座**：PostgreSQL（pgvector）初始化十张业务表与向量、全文索引；Redis 提供写锁、滑动窗口限流、按域版本失效的查询缓存与 SSE 事件缓冲。
- **两套 MCP 模拟服务**：`it_ops`（运维排障，含配置补丁故障注入与补偿专用的第 7 个工具 `rollback_config_patch`）与 `industrial_scada`（井口与矿区传感模拟，含需人工审批的阀门操作）。
- **配置模板**：`.env.example` 列出模型、数据库、Redis 与策略参数的默认值，`docker compose up -d` 起四个基础设施容器。
