# CLAUDE.md

请先完整阅读根目录的 `AGENTS.md`，并严格遵循以下文档作为唯一工程事实源：

- 系统设计、DDL、API/SSE 契约与核心引擎算法：`docs/SPEC.md`
- 6 阶段开发顺序与出口门禁：`docs/WORKFLOW.md`
- 编码与错误处理规范：`docs/CODING_STANDARDS.md`
- Git 与测试门禁规范：`docs/GIT_AND_TESTING_SOP.md`
- 架构决策记录（不可随意推翻）：`docs/ADR.md`

## 常用本地验证命令

```bash
# 1. 启动基础设施与两套 MCP Server
docker compose up -d postgres redis mcp-it-ops mcp-industrial

# 2. 运行三大核心引擎单元测试
pytest backend/tests/test_memory_bitemporal.py backend/tests/test_saga_rollback.py backend/tests/test_context_compaction.py -v

# 3. 运行前端 SDK 与 Web 类型构建校验
pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build

# 4. 运行端到端 4 剧本验收测试
pytest backend/tests/test_e2e_workflows.py -v

# 5. 运行 60 条离线评测集
python evals/runner.py
```
