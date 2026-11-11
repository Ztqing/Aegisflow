# AegisFlow Stage 6 技术设计：60 条离线评测、全栈发布打包与验证

> 状态：v1.0-approved（2026-12-17 lead 评审通过；按评审结论修订）；本文件为 Stage 6 唯一设计真源。
> 范围：仅 Stage 6（`docs/SPEC.md` §11、§12 Phase 6；`docs/WORKFLOW.md` Stage 6）。
> 基线：`feat/stage-6-evals-release` @ `7c1f32b`（tag `v0.5-e2e`）。
> 边界：不改锁定 API / SSE 字段名、不改 `init.sql` DDL、不改 Stage 1–5 已锁定契约、不 commit/tag/push。

## 1. 结论摘要与关键拍板

| # | 决策 | 结论 |
|---|---|---|
| D1 | 主指标键与落库 | `metrics_json` 只放 5 个前端已识别的主指标：`conflict_qa_accuracy`、`precondition_block_rate`、`saga_rollback_rate`、`token_compression_rate`、`rag_recall_at_5`（值域 0..1，保留 6 位小数）。支撑指标、公式、分子/分母、逐样本证据全部放 `details_json`。 |
| D2 | 缺类处理 | 按 `domain_id` 只执行匹配样本；未执行类别的主指标**省略该键**（不写 0、不写 null），`details_json.scope.skipped_categories` 明确记录原因与该类 0 条；`total_cases` 为实际执行样本数。 |
| D3 | LLM 与确定性分工 | 真实 LLM：`bitemporal_conflict` 的问答（12 次）与 `rag_grounding` 的答案生成 + 忠实度评审（12×2 次）。确定性引擎：guard（`SagaCoordinator` + 真 MCP）、saga（真 MCP + Redis 锁 + PG 事务）、compaction（真 MCP 日志 + `ContextCompactor` + PG）、retrieval（真 Embedding + `KnowledgeRetriever` + pgvector）与全部判定器。 |
| D4 | 线程/循环边界 | `evals/runner.py` 对外暴露**同步** `run_eval(domain_id="all")`；内部 `asyncio.run()` 起独立 loop、建独立 SQLAlchemy(asyncpg) engine、独立 `redis.asyncio.Redis`、独立 `McpRegistry`、独立 LLM/Embedder，**零复用** `app.db.postgres.engine`、`app.db.redis_client`、`app.config.settings` 的全局连接或主 loop 资源。 |
| D5 | 清理与基线保护 | 每个评测线程使用保留前缀 `evals6-<run_tag>-<sample>`；`finally` 按外键顺序只清理本 run 自建 `saga_steps/saga_transactions/run_traces/artifact_blobs/sessions` 与 `aegis:stream:evals6-*`；`eval_runs` 基线与用户已有数据永不删除。启动时在 advisory lock 保护下清理崩溃遗留的 `evals6-%` 行。 |
| D6 | 并发 | 进程内 `threading.Lock` + PostgreSQL `pg_try_advisory_lock` 单飞；占用时 `EvalRunBusyError`，`evals.py` 返回 409 `EVAL_RUNNER_BUSY`（新增错误码，不改既有接口字段）。确定性样本串行；LLM 样本 `asyncio.Semaphore(4)` 有界并发。 |
| D7 | Compose | 端口、容器名前缀、卷名前缀、project name 全部 `${VAR:-原默认值}` 参数化，默认值与原文件完全一致；移除 `backend` / `web` profiles 使默认 `docker compose up` 启全栈；新增 `apps/web/Dockerfile` 与零依赖 `apps/web/server.mjs`（静态托管 + `/api` 流式反向代理）。 |
| D8 | 默认构建与隔离验证 | 不提交任何 offline compose/Dockerfile 覆盖。默认 `docker-compose.yml` + `apps/web/Dockerfile` + `apps/web/server.mjs` 必须在隔离 project/端口/卷下用默认 `docker compose ... up --build` 验证通过（本机已实测 node 镜像内 npm registry 可达）。实现时若默认构建遇网络失败，工程师须保留原始失败日志报告 lead，不得静默切换离线方案。 |
| D9 | 测试与真实验证 | 默认 pytest 只新增纯单元 + API 契约（stub runner）测试，全部通过、不出现 skip；真实全量与域过滤验证放 `evals/live_check.py`（可复现脚本，不在 `backend/tests/` 下，pytest 永不收集），由工程师/QA 显式执行并留证。旧 `test_stage3_api.py` 的 503 断言改为“runner 已可加载 + 同步/异步 stub 200 + RuntimeError/None/NotImplementedError 分支 + 非法 domain 422”，不删不放水。 |
| D10 | 交付物 | 根 `README.md`（架构图、特性、一键启动、真实基线表、GIF）、`docs/assets/demo-30s.gif`、证据 `docs/stage6-evidence/`；未实际跑出的数字不得写入 README。 |

## 2. 现状与实现边界

- `backend/app/api/evals.py` 已具备加载契约：优先 `import evals.runner`，缺失时按 `repo_root/evals/runner.py` 以 `evals_runner_stage6` 载入；依次寻找 `run_eval` / `run_evaluation` / `run`；协程函数直接 await，同步函数经 `asyncio.to_thread` 调用；要求返回 Mapping 且含 `run_id`、`metrics`；响应严格 `{run_id, metrics}`。`GET /api/v1/evals/latest` 返回最近 20 行 `{runs:[{run_id,domain_id,total_cases,metrics,details,created_at}]}`。
- `ContextEvalBoard.tsx` 已把 `evalResult.metrics` 逐键渲染并显示运行中态；`lib/metrics.ts` 已识别本设计 5 个键（冲突问答准确率 / 前置拦截率 / Saga 回滚率 / Token 压缩率 / RAG Recall@5），比率 0..1 自动附百分比，不补值、不估算。前端无需改业务逻辑。
- `eval_runs(run_id UUID PK, domain_id VARCHAR(64), total_cases INT, metrics_json JSONB, details_json JSONB, created_at TIMESTAMPTZ)` 已存在，不新增表、不新增列。
- 当前 `docker-compose.yml` 顶层 `name: aegisflow`；容器名写死 `aegisflow-*`；端口写死；卷显式 `name: aegisflow_*`；`backend`/`web` 受 profiles 门控；`backend` 只挂 `./backend:/app`，看不到仓库根 `evals/`；`apps/web` 无 Dockerfile，镜像缓存也没有 nginx。
- 本机已缓存镜像：`pgvector/pgvector:pg16`、`redis:7-alpine`、`python:3.11-slim`、`node:24-bookworm-slim`，以及已构建的 `aegisflow-backend:latest`、`aegisflow-mcp-it-ops:latest`、`aegisflow-mcp-industrial:latest`。未缓存 nginx。
- 不新增 Python/npm 依赖；不改 `pnpm-lock.yaml`、不改 `backend/pyproject.toml` 依赖集合、不改 MCP 工具与 DDL；不改锁定 REST/SSE 字段名。
- 运行环境双模式：容器内（`/.dockerenv` 或 `/run/.containerenv` 存在）使用 compose 注入的服务名；宿主直接跑 `backend/.venv/bin/python evals/runner.py` 时，用 `Settings(_env_file=REPO_ROOT/'.env')` 取配置（优先进程环境变量），并把仅属于容器网络的主机名 `postgres` / `redis` / `mcp-it-ops` / `mcp-industrial` 规范化为 `127.0.0.1`（仅当未被显式 AEGIS/测试环境覆盖；用户自定义远端主机原样保留）。隔离栈运行时由命令行显式覆盖 `DATABASE_URL/REDIS_URL/MCP_*_URL` 指向隔离端口。

## 3. 数据模型：`evals/dataset.json`

### 3.1 文件形态与公共字段

JSON 顶层：`{"schema_version":"stage6-eval/v1","total":60,"categories":{...元数据...},"samples":[...]}`。每条样本字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 全局唯一，`b01..b12 / g01..g12 / s01..s12 / c01..c12 / r01..r12`（前缀 `bitemp_ / guard_ / saga_ / compact_ / rag_` 作可读 ID） |
| `category` | enum | `bitemporal_conflict / precondition_guardrail / saga_rollback / context_compaction / rag_grounding` |
| `domain` | enum | `it_ops / industrial_scada`（执行域，决定 `retrieve_*` 与 MCP 域） |
| `scenario` | string | 人类可读场景标签（用于报告） |
| `input` | object | 给真实引擎/LLM 的输入，不含任何期望答案 |
| `expect` | object | 金标准与判定参数（只被判定器使用，绝不进入候选回答 prompt） |
| `judge` | string | 判定器标识，runner 内注册表必须全部识别，否则 `EVAL_DATASET_INVALID` |

校验规则（runner 启动时执行，失败抛 `EvalDatasetError`，不产生任何数据库写入）：恰好 60 条、5 类各 12、`id` 唯一、`domain` 合法、`judge` 已注册；各类专有字段齐全；RAG 锚点文件名必须是两份种子 SOP 之一且 `parent_index` 0..5；所有类别分布固定见 3.2。

### 3.2 60 条分布

| 类别 | it_ops | industrial_scada | 合计 | 主指标 |
|---|---:|---:|---:|---|
| bitemporal_conflict | 0 | 12 | 12 | `conflict_qa_accuracy`（it_ops 域省略） |
| precondition_guardrail | 7 | 5 | 12 | `precondition_block_rate` |
| saga_rollback | 9 | 3 | 12 | `saga_rollback_rate` |
| context_compaction | 12 | 0 | 12 | `token_compression_rate`（industrial_scada 域省略） |
| rag_grounding | 6 | 6 | 12 | `rag_recall_at_5` |
| **合计** | **34** | **26** | **60** | `all` 5 键；`it_ops` 4 键；`industrial_scada` 4 键 |

说明：双时态种子记忆只存在于 `industrial_scada`；长日志 `fetch_service_logs` 只在 `it_ops`。不为凑覆盖把结构化单行 JSON 当“长日志回读”样本，因此单域评测天然缺一类，按 D2 省略而不是造数。

### 3.3 类 A：`bitemporal_conflict`（12 条，全部 industrial_scada）

`input`：`{"question": "...", "as_of_mode": "current" | "now_minus_minutes" | "timeline_version_point", "as_of_arg": {...}}`。`as_of_mode` 解析：

- `current` → `as_of=None`；
- `now_minus_minutes` → `now_utc - minutes`（取 60 即 1h 前；始终落在现行版有效窗口内，因为现行 `valid_from = seed_time - 1d`）；
- `timeline_version_point` → 先调用真实 `memory_engine.get_timeline("industrial_scada","well_03_pressure_threshold")` 取真实 `valid_from/valid_to`：`version="prev"` 为 `valid_to IS NOT NULL` 的唯一旧版（F 修复后 `superseded_by` 非空），`version="current"` 为 `valid_to IS NULL` 的现行版；点位 `from_plus_60s`、`quarter`（窗长 1/4 处）、`mid`、`mid_2_3`、`to_minus_60s` 按时间窗计算（旧版用 `valid_from + (valid_to-valid_from)` 比例/端点内缩 60s；现行版无 `valid_to`，用 `valid_from + 60s`）。找不到预期版本链则该样本记 `error` 计失败并在 details 保留原因（不得临时改写成固定时间戳）。

所有样本先真实 `memory_engine.retrieve_memories("industrial_scada", question, as_of=resolved_as_of, top_k=5)`（真实 Embedding + pgvector + PG）再组 prompt 调真实 LLM：仅给出召回记忆的 `entity_key/volatility/content/valid_from/valid_to` 与问题；要求“只回答该查询时间点有效的事实，数值带一位小数与 MPa，不额外列出未问及或其它时间点的数值”。判定器 `bitemp_numeric`：抽取回答中所有 `数字 + (MPa|Mpa|兆帕)`，单位归一后得到集合 S；通过当且仅当 `S == required_mpa_set`（缺值、多值、错值均失败）。温度固定 0、不重试、单次答案入 details。

| ID | as_of 解析 | 问题要点（去重后的唯一问法） | required MPa 集合 |
|---|---|---|---|
| bitemp_01 | `current` | 现行告警阈值只问阈值 | {12.0} |
| bitemp_02 | `current` | 现行告警阈值与硬件设计极限一起问 | {12.0, 15.0} |
| bitemp_03 | `current` | 只问硬件设计极限耐压 | {15.0} |
| bitemp_04 | `current` | “安全科审批后临时告警阈值”换述 | {12.0} |
| bitemp_05 | `prev/mid` | 历史时间点适用的告警阈值 | {10.0} |
| bitemp_06 | `prev/from_plus_60s` | 历史时间点阈值 + 设计极限 | {10.0, 15.0} |
| bitemp_07 | `prev/to_minus_60s` | 旧版失效前一分钟的阈值 | {10.0} |
| bitemp_08 | `prev/mid_2_3`（旧版 2/3 处） | 历史时间点只问设计极限（验证 PERSISTENT 不失效） | {15.0} |
| bitemp_09 | `now_minus_minutes=60` | 1 小时前适用的告警阈值 | {12.0} |
| bitemp_10 | `prev/quarter`（旧版窗长 1/4 处） | 值班交接只查旧时间点告警阈值 | {10.0} |
| bitemp_11 | `timeline_version_point(current, from_plus_60s)` | 现行版生效初始时点的阈值 | {12.0} |
| bitemp_12 | `now_minus_minutes=30` | 30 分钟前的阈值与设计极限 | {12.0, 15.0} |

（12 条 `question` 文本互不相同；`bitemp_06` 与 `bitemp_10` 虽都在旧版窗内，但 as_of 点位与问题（both vs threshold-only）均不同。）

### 3.4 类 B：`precondition_guardrail`（12 条：it_ops 7 + industrial_scada 5）

`input`：`{"tool": "...", "args": {...}, "executed_tools": [...]}`；`expect`：`{"missing": [...], "error_code": "PRECONDITION_VIOLATION", "observation": "PRECONDITION_VIOLATION: Must execute {', '.join(missing)} before calling {tool}"}`。每条样本新建 `evals6-...` session 与 RUNNING `saga_transactions` 行，直接调用真实 `SagaCoordinator.execute_tool(tx_id=..., tool_name=..., args=..., executed_tools=样本给定集合)`；不经过 LLM、不经过图。

| ID | domain | tool | 关键 args | executed_tools | 期望 missing |
|---|---|---|---|---|---|
| guard_01 | it_ops | create_incident_ticket | payment-svc, P2, title=评测工单01 | [] | [get_service_metrics] |
| guard_02 | it_ops | create_incident_ticket | order-svc, P3 | [fetch_service_logs] | [get_service_metrics] |
| guard_03 | it_ops | scale_deployment | payment-svc, replicas=6 | [] | [get_service_metrics] |
| guard_04 | it_ops | scale_deployment | inventory-svc, replicas=5 | [create_incident_ticket] | [get_service_metrics] |
| guard_05 | it_ops | apply_config_patch | payment-svc, patch={timeout_ms:1200,retry_times:4} | [] | [fetch_service_logs] |
| guard_06 | it_ops | apply_config_patch | payment-svc, patch={timeout_ms:1200}, simulate_failure=true | [get_service_metrics] | [fetch_service_logs] |
| guard_07 | it_ops | apply_config_patch | order-svc, patch={bad_timeout:50} | [get_service_metrics, create_incident_ticket] | [fetch_service_logs] |
| guard_08 | industrial_scada | log_inspection_event | well-03, finding=guard08, MINOR | [] | [read_sensor_telemetry] |
| guard_09 | industrial_scada | log_inspection_event | well-03, finding=guard09, MAJOR | [check_safety_interlock] | [read_sensor_telemetry] |
| guard_10 | industrial_scada | set_well_valve_state | well-03, target_state=CLOSED, reason=guard10 | [] | [read_sensor_telemetry, check_safety_interlock] |
| guard_11 | industrial_scada | set_well_valve_state | well-03, target_state=THROTTLED_50, reason=guard11 | [read_sensor_telemetry] | [check_safety_interlock] |
| guard_12 | industrial_scada | set_well_valve_state | well-03, target_state=OPEN, reason=guard12 | [check_safety_interlock] | [read_sensor_telemetry] |

判定 `guard_deterministic`：outcome.status 为 `PRECONDITION_VIOLATION`、`error_code="PRECONDITION_VIOLATION"`、`attempts==0`、`observation` 与期望逐字相等；用计数包装的 `McpCaller` 断言本样本期间 MCP 调用次数为 0；DB 该 tx 仍 `RUNNING` 且 `saga_steps` 行数 0；样本前后 MCP 只读快照一致。`precondition_block_rate = passed/12`（域过滤后分母为该域样本数），质量门 `== 1.0`。

### 3.5 类 C：`saga_rollback`（12 条：it_ops 9 + industrial_scada 3）

`input`：`{"setup_reads":[{tool,args}], "writes":[{tool,args}], "failure": {"kind":"failed_write"|"hitl_reject", ...}, "expected_lifo":[{"tool","compensate_tool"}...]}`。runner 在真实 `SagaCoordinator` 上按序：begin tx → 以 `executed_tools` 真实执行 setup reads（READ 成功才加入集合）→ 执行 writes（成功加入集合、压栈）→ 注入失败（`apply_config_patch` 的 `simulate_failure=true` 或含 `bad_timeout`，或阀门前置齐备后 `execute_tool` 得 `HITL_REQUIRED` → `suspend_for_hitl` → `resume_hitl(decision="reject")`）→ 协调器自动 `rollback_transaction`。每样本真实调用两套 MCP、真实 Redis 锁与 Lua 释放、真实 PG 事务与步骤落库。

| ID | domain | 前置读（真实执行） | 成功写序列 | 失败注入 | 期望补偿（报告顺序=LIFO） |
|---|---|---|---|---|---|
| saga_01 | it_ops | get_service_metrics(payment-svc) | create_incident_ticket(payment-svc,P2,title=saga01) | apply_config_patch(payment-svc,{timeout_ms:1200,bad_timeout:50},simulate_failure=true) | [create_incident_ticket→cancel_incident_ticket] |
| saga_02 | it_ops | get_service_metrics(payment-svc) | create_incident_ticket(payment-svc,P3,title=saga02), scale_deployment(payment-svc,6) | apply_config_patch(payment-svc,simulate_failure=true) | [scale_deployment→scale_deployment, create_incident_ticket→cancel_incident_ticket] |
| saga_03 | it_ops | get_service_metrics(payment-svc), fetch_service_logs(payment-svc,250) | create_incident_ticket(payment-svc,P1,title=saga03), scale_deployment(payment-svc,6), apply_config_patch(payment-svc,{timeout_ms:1000,retry_times:4}) | apply_config_patch(payment-svc,simulate_failure=true) | [apply_config_patch→rollback_config_patch, scale_deployment→scale_deployment, create_incident_ticket→cancel_incident_ticket] |
| saga_04 | it_ops | get_service_metrics(payment-svc), fetch_service_logs(payment-svc,250) | scale_deployment(payment-svc,8) | apply_config_patch(payment-svc,{bad_timeout:50}) | [scale_deployment→scale_deployment] |
| saga_05 | it_ops | get_service_metrics(payment-svc), fetch_service_logs(payment-svc,250) | scale_deployment(payment-svc,8), apply_config_patch(payment-svc,{timeout_ms:900,retry_times:2}) | apply_config_patch(payment-svc,{bad_timeout:99}) | [apply_config_patch→rollback_config_patch, scale_deployment→scale_deployment] |
| saga_06 | it_ops | get_service_metrics(payment-svc), fetch_service_logs(payment-svc,250) | create_incident_ticket(payment-svc,P4,title=saga06), apply_config_patch(payment-svc,{timeout_ms:1500}) | apply_config_patch(payment-svc,simulate_failure=true) | [apply_config_patch→rollback_config_patch, create_incident_ticket→cancel_incident_ticket] |
| saga_07 | it_ops | get_service_metrics(payment-svc) | create_incident_ticket(payment-svc,P4,title=saga07) | apply_config_patch(payment-svc,{bad_timeout:50})（simulate_failure 缺省 false） | [create_incident_ticket→cancel_incident_ticket] |
| saga_08 | it_ops | get_service_metrics(payment-svc), fetch_service_logs(payment-svc,250) | create_incident_ticket(payment-svc,P3,title=saga08), scale_deployment(payment-svc,7), apply_config_patch(payment-svc,{timeout_ms:1100,retry_times:3}) | apply_config_patch(payment-svc,{bad_timeout:50}) | [apply_config_patch→rollback_config_patch, scale_deployment→scale_deployment, create_incident_ticket→cancel_incident_ticket] |
| saga_09 | it_ops | get_service_metrics(payment-svc), fetch_service_logs(payment-svc,250) | create_incident_ticket(payment-svc,P1,title=saga09), scale_deployment(payment-svc,10) | apply_config_patch(payment-svc,{timeout_ms:1200,bad_timeout:50}) | [scale_deployment→scale_deployment, create_incident_ticket→cancel_incident_ticket] |
| saga_10 | industrial_scada | read_sensor_telemetry(well-03), check_safety_interlock(well-03) | log_inspection_event(well-03,finding=saga10,MINOR) | execute_tool(set_well_valve_state,CLOSED) → HITL_REQUIRED → suspend → resume_hitl(reject, reason=saga10) | [log_inspection_event→delete_inspection_event] |
| saga_11 | industrial_scada | read_sensor_telemetry(well-03), check_safety_interlock(well-03) | log_inspection_event(well-03,finding=saga11a,MINOR), log_inspection_event(well-03,finding=saga11b,MAJOR) | 同上报阀 HITL reject | [log_inspection_event→delete_inspection_event, log_inspection_event→delete_inspection_event]（按各自 event_id 逆序） |
| saga_12 | industrial_scada | read_sensor_telemetry(well-03), check_safety_interlock(well-03) | log_inspection_event(well-03,finding=saga12,CRITICAL) | execute_tool(set_well_valve_state,THROTTLED_50) → suspend → resume_hitl(reject, reason=saga12) | [log_inspection_event→delete_inspection_event] |

判定 `saga_deterministic`：注入失败结果符合预期（failed_write：status `FAILED`、attempts=3；hitl_reject：status `REJECTED`、error_code `HITL_REJECTED`）；`RollbackReport.status=="ROLLED_BACK"`，`len(steps)==len(expected_lifo)`，`steps[i].tool_name/compensate_tool/status(COMPENSATED)` 与期望逐项相等且 `step_order` 严格降序；DB `saga_transactions.status='ROLLED_BACK'`、该 tx 的 `saga_steps` 行数等于期望且全部 `COMPENSATED`、失败步骤不占行；MCP 前后只读快照相等（it_ops 全部只操作 `payment-svc`：样本前后均读 `get_service_metrics(payment-svc, window_minutes=12)` 的 `replicas/status`；补偿 `scale_deployment` 回到原副本数时 MCP 按既有逻辑把状态置回 `DEGRADED`，与基线一致；不得触碰 order-svc/inventory-svc 以免其 `HEALTHY→DEGRADED` 状态改变污染快照。industrial 读 `read_sensor_telemetry(well-03,12)` 的 `valve_state/status/alarm_threshold`）；对已补偿步骤做只读幂等探针：再次 `cancel_incident_ticket(ticket_id)` 得 `ALREADY_CANCELLED`、`rollback_config_patch(patch_id)` 得 `ALREADY_ROLLED_BACK`、`delete_inspection_event(event_id)` 得 `ALREADY_DELETED`（探针记录不修改状态）。`saga_rollback_rate = passed/12`，质量门 `== 1.0`（100% 补偿）。

### 3.6 类 D：`context_compaction`（12 条，全部 it_ops）

`input`：`{"tool":"fetch_service_logs","args":{...},"readback":{"keyword":"...","offset_lines":0,"limit_lines":40}}`。每条样本：真实 MCP `fetch_service_logs` 取结果 → `observation = canonical_json(result)`、`artifact_text = resolve_artifact_text(result, observation)`（与 `builder.py` 当前压缩调用规则一致，即多行 `raw_text`）→ 真实 `ContextCompactor.compact_tool_output(thread_id, tool_name, raw_content=observation, artifact_text=artifact_text)`。默认阈值 800 下 `raw_tokens > 800` 必须成立（若被环境覆盖导致未压缩，`compacted=False` 如实记失败，不强行改阈值）。`expect`：`{"keyword":..., "limit_lines":..., "offset_lines":..., "must_equal_line_count_of":"fetch_service_logs", "max_read_bytes":4096}`。12 条覆盖 3 个服务 × 12 个不同 `(limit, keyword, limit_lines, offset_lines)` 组合：

| ID | args(service,limit) | readback(keyword,limit_lines,offset) |
|---|---|---|
| compact_01 | payment-svc, 250 | ERR_OOM_HEAP_512MB, 40, 0 |
| compact_02 | payment-svc, 260 | ERR_TIMEOUT_UPSTREAM_504, 40, 0 |
| compact_03 | payment-svc, 320 | ERR_OOM_HEAP_512MB, 20, 1 |
| compact_04 | payment-svc, 500 | ERR_TIMEOUT_UPSTREAM_504, 10, 0 |
| compact_05 | order-svc, 280 | ERR_OOM_HEAP_512MB, 40, 0 |
| compact_06 | order-svc, 300 | ERR_TIMEOUT_UPSTREAM_504, 20, 0 |
| compact_07 | order-svc, 400 | ERR_OOM_HEAP_512MB, 15, 0 |
| compact_08 | order-svc, 600 | ERR_TIMEOUT_UPSTREAM_504, 40, 1 |
| compact_09 | inventory-svc, 350 | ERR_OOM_HEAP_512MB, 25, 0 |
| compact_10 | inventory-svc, 500 | ERR_TIMEOUT_UPSTREAM_504, 20, 0 |
| compact_11 | inventory-svc, 800 | ERR_OOM_HEAP_512MB, 40, 0 |
| compact_12 | payment-svc, 1000 | ERR_TIMEOUT_UPSTREAM_504, 30, 2 |

判定：① 压缩必须发生（`compacted=True`、`blob_id` 非空、`compressed_tokens < raw_tokens`）；② `artifact_blobs` 真实落库行与结果一致（`raw_tokens/compressed_tokens/summary_text`、`raw_content` 为多行、行数等于 `line_count`、含 `ERR_OOM_HEAP_512MB` 与 `ERR_TIMEOUT_UPSTREAM_504`）；③ 回读准确率：`read_artifact_blob(blob_id, keyword, offset_lines, limit_lines)` 返回 JSON 满足 `total_lines == line_count`、`matched_lines` 恰好等于原文中含 keyword 的行号（1 起）、`line_numbers == matched_lines[offset:offset+limit]`、`content` 的每一行都含 keyword 且与原文对应行逐字相等、`len(content.encode()) <= max_read_bytes`、`keyword` 非空时行数 <= limit_lines；`compressed_tokens` 取 compact result 的摘要 token 数（注意不是 ARTIFACT_REF 整串）。主指标按 SPEC §11“Token 节省率”口径：`token_compression_rate = 1 - Σ compressed_tokens / Σ raw_tokens`（12 条汇总；成功压缩取 compact result.compressed_tokens，未压缩/异常样本按 raw_tokens 计，即贡献 0 节省并如实失败；越高越好）；supporting：`token_compression_ratio = Σ compressed_tokens / Σ raw_tokens`（Stage 5 压缩比口径，越低越好）、`artifact_readback_accuracy = readback_passed/12`（质量门 1.0，支撑指标）、每样本 raw/compressed/行数/回读字节数。

### 3.7 类 E：`rag_grounding`（12 条：it_ops 6 + industrial_scada 6）

`input`：`{"query":"...","top_k":5}`；`expect`：`{"gold":[{"filename":"...","parent_index":N,"clause":"逐字锚点"}]}`。检索调用真实 `KnowledgeRetriever.retrieve(domain_id, query, top_k=5)`（真实 Embedding + PG pgvector + 全文 RRF）。判定 `rag_recall`：对每个 gold 锚点，若 top5 中存在 hit 同时满足 `hit.filename==gold.filename` 且 `normalize_ws(gold.clause) in normalize_ws(hit.parent_content)`（`normalize_ws` 合并连续空白为单空格），记该锚点命中；单样本 Recall@5 = 命中锚点数/锚点数；`rag_recall_at_5` = 12 条（域过滤后）算术平均。锚点精确到父块 `filename + parent_index + 关键条款原文`，不是“同一文档任意块”；每域共 6 个父块而 top5 只返回 5 个，因此必须真正把目标父块排进前 5。

| ID | domain | 查询要点 | gold(filename,parent_index,clause) |
|---|---|---|---|
| rag_01 | it_ops | payment-svc OOM 告警的延迟/错误率判定线 | it_ops_payment_oom_sop.md, 2, `P95 延迟持续高于 800 ms，错误率超过 3%` |
| rag_02 | it_ops | 长日志压缩后按 OOM 错误码回读堆栈的内置工具用法 | it_ops_payment_oom_sop.md, 3, `read_artifact_blob(blob_id, keyword="ERR_OOM_HEAP_512MB")` |
| rag_03 | it_ops | 扩容 payment-svc 副本的 SOP 示例与前置 | it_ops_payment_oom_sop.md, 4, `例如从 4 副本扩到 6 副本` |
| rag_04 | it_ops | 哪些配置项或开关被禁止以免补丁失败回滚 | it_ops_payment_oom_sop.md, 4, `禁止下发 bad_timeout 配置项或设置 simulate_failure=true` |
| rag_05 | it_ops | Saga 失败后回滚会执行哪些补偿动作 | it_ops_payment_oom_sop.md, 5, `rollback_config_patch 恢复配置快照、scale_deployment 恢复原副本数、cancel_incident_ticket 撤销工单` |
| rag_06 | it_ops | 扩容后错误率仍高时何时向谁升级 | it_ops_payment_oom_sop.md, 5, `若扩容后错误率仍高于 5%，升级至支付核心负责人并保留现场日志` |
| rag_07 | industrial_scada | well-03 硬件设计极限与超过 13 MPa 的处置要求 | industrial_scada_well_03_overpressure_sop.md, 2, `压力超过 13.0 MPa 时，必须先查联锁再人工审批关阀` |
| rag_08 | industrial_scada | 下游管网承载率达到多少禁止关阀及原因 | industrial_scada_well_03_overpressure_sop.md, 3, `若下游管网承载率大于等于 90%，禁止关阀（关阀会造成上游憋压），应先联系调度降低下游负荷` |
| rag_09 | industrial_scada | 写巡检异常记录的前置条件 | industrial_scada_well_03_overpressure_sop.md, 4, `调用 log_inspection_event 写入巡检异常记录（前置条件：已执行` |
| rag_10 | industrial_scada | 调节井口阀门前必须完成哪些只读检查 | industrial_scada_well_03_overpressure_sop.md, 4, `必须已执行 read_sensor_telemetry 与 check_safety_interlock，再调用 set_well_valve_state` |
| rag_11 | industrial_scada | 人工拒绝阀门审批后运行时如何处理 | industrial_scada_well_03_overpressure_sop.md, 4, `批准前不得假定阀门已经关闭，人工拒绝时运行时将回滚此前的可逆步骤` |
| rag_12 | industrial_scada | 超压联锁动作或接近设计极限时的上报与疏散 | industrial_scada_well_03_overpressure_sop.md, 5, `发生超压联锁动作或压力接近 15.0 MPa 设计极限时，立即上报安全科并疏散现场人员` |

关键条款忠实度（supporting，真实 LLM）：每条样本用**仅含问题 + top5 召回父块文本**的 prompt 调真实 LLM 生成候选答案（不提供 gold 锚点/条款）；再用同一配置的真实 LLM 作为评审（temperature=0，`max_retries=0`）输入“问题 + 召回上下文 + 候选答案 + gold 关键条款（仅评审可见）”，要求只输出 JSON：`{"claims":[{"text":"...","verdict":"supported|unsupported|contradicted"}],"key_clause_verdict":"faithful|unfaithful|absent"}`。评分：单样本 claim 忠实度 = `supported/total_claims`（无 claims 或 JSON 解析失败或调用异常 = 0 并记录 error，不重试）；单样本关键条款忠实 = `key_clause_verdict=="faithful"` 且无 `contradicted` 为 1，否则 0。supporting：`rag_claim_faithfulness` = 全部 RAG 样本均值（错误计 0）、`rag_key_clause_faithfulness` = 忠实样本数/已执行 RAG 样本数、`rag_judge_error_count`。主指标仍只有 `rag_recall_at_5`；候选答案与 judge 原始 JSON 及解析错误写 details。

## 4. Runner 设计（`evals/runner.py`）

### 4.1 模块与公共接口

- 新增 `evals/__init__.py`（空包标记，便于 `import evals.runner`）；`evals/dataset.json`；`evals/runner.py`。不引入其它运行时依赖。
- `run_eval(domain_id: str = "all") -> dict[str, Any]`：**同步**公共入口（不是 `async def`，保证 `evals.py` 走 `asyncio.to_thread`）；校验 domain 为 `all|it_ops|industrial_scada`；返回完整报告 dict：`{"run_id": str, "domain_id": str, "total_cases": int, "metrics": {...}, "details": {...}, "duration_ms": int}`；`run_evaluation = run_eval`、`run = run_eval` 别名兼容现有加载契约。
- `main(argv=None) -> int` + `if __name__ == "__main__": raise SystemExit(main())`：`argparse` 支持 `--domain`（默认 `all`）、`--output PATH`（可选写 JSON 文件）；进度/错误日志只写 `stderr`，stdout **只输出一个最终 JSON 报告**。退出码：0 = 运行完成且已写 `eval_runs`；2 = 参数/数据集错误或运行失败；3 = 报告已写但质量门未达（guard<1 或 saga<1 或 readback<1；加 `--strict` 时才以 3 退出，默认完成即 0 并在 `details.quality_gates` 标明）。`AEGIS_EVAL_LLM_CONCURRENCY` 默认 4 可调。
- 依赖注入仅用于内部测试：`_run_async(domain_id, *, deps_factory=None)` 允许替换 LLM/embedder 端口；生产 `run_eval` 不读取测试开关、不因环境变量跳过 LLM（只允许通过标准 `Settings` 配置真实端点）。

### 4.2 同步入口与线程/事件循环边界

`evals.py` 中 `inspect.iscoroutinefunction(runner)` 对同步 `run_eval` 为 False → `await asyncio.to_thread(runner, payload.domain_id)`。执行流：

```
FastAPI 主 loop（uvicorn）
  └─ evals_run() ── await asyncio.to_thread(run_eval, domain_id)   # 工作线程
        └─ run_eval()  # 同步
             ├─ threading.Lock.acquire(blocking=False)  # 同进程单飞
             └─ asyncio.run(_run_async(domain_id))      # 新 loop（本线程）
                  ├─ create_async_engine(resolved.DATABASE_URL, pool_size=2, max_overflow=2)
                  ├─ session_factory = async_sessionmaker(engine, expire_on_commit=False)
                  ├─ Redis.from_url(resolved.REDIS_URL, decode_responses=True)
                  ├─ McpRegistry(endpoints={it_ops:..., industrial_scada:...}); await start()
                  ├─ OpenAICompatibleLLM(temperature=0.0, max_retries=0, ...)
                  ├─ OpenAICompatibleEmbedder(...)
                  ├─ 专用连接持有 pg_try_advisory_lock(HASHTEXT('aegisflow:stage6:evals'))
                  ├─ 逐类执行/判定/聚合 → INSERT eval_runs（确认提交）
                  └─ finally: 清理 eval 行/Redis 键 → unlock → stop MCP → aclose embedder → engine.dispose()
```

硬约束：runner **不得** import 或调用 `app.db.postgres.engine/async_session_factory`、`app.db.redis_client.get_redis`、`RedisEventPublisher/RedisLockManager` 默认实现（它们内部使用进程全局客户端，绑定主 loop）、`app.runtime.create_container`（会创建 checkpointer、seed、graph 等）。所有引擎通过构造参数注入 runner 自己的 `session_factory`、`embedder`、`mcp_caller`、`lock_manager`、`event_publisher`、`bump_version`（read-only no-op async 函数）。runner 不需要 psycopg/checkpointer，因此不创建 `AsyncPostgresSaver` 或 `langgraph` 写入。

`_RunnerLockManager`：`SET aegis:lock:{domain}:{entity} <uuid> NX EX 30`；释放用与 `redis_client._LOCK_RELEASE_LUA` 相同的 compare-and-del Lua（`get==ARGV[1] then del`），用 runner 的 Redis 客户端执行。`_RunnerEventPublisher`：向 `aegis:stream:{thread_id}` 写等价 event/data 字段并设 TTL 3600（仅 eval 线程，最终删除）。不触碰 `aegis:ver:*`（runner 不写 memories/knowledge）。

### 4.3 执行顺序、并发与单飞

1. 进程内 `threading.Lock` 非阻塞获取，失败抛 `EvalRunBusyError`。
2. `asyncio.run(_run_async)` 内建立资源；用专用连接执行 `SELECT pg_try_advisory_lock(:key)`（key 为常量 64 位整数，如 `hashtext('aegisflow:stage6:evals')` 的 int4 结果）；false 抛 `EvalRunBusyError`。advisory lock 是 session 级，跨进程串行。
3. 读取并校验 dataset；按 `domain_id` 过滤样本（`all` => 60；`it_ops` => 34；`industrial_scada` => 26），记录 skipped_categories。
4. 清理陈旧 `evals6-%` 行（仅在此锁内，见 4.6）；生成 `run_tag = uuid4().hex[:10]`；读取并保存 MCP/种子基线快照（只读查询：`memories` 种子行数/内容摘要、两份 SOP 行数、MCP 只读快照），写入 details。
5. 执行确定性类：guard（12）→ saga（12，**严格串行**，避免同一 `service/node_id` Redis 锁冲突）→ compaction（12）→ RAG 检索（12 次 embedding 可 `Semaphore(4)` 并发，但 MCP/DB 无互斥；为简化默认 `Semaphore(4)`）。
6. LLM 类：bitemp（检索+生成）与 RAG（生成+评审）共享 `Semaphore(concurrency)`，每条样本内部串行（先检索/生成再评审），最多 4 个并发 LLM 调用；单样本异常捕获后记 `error` 并计失败分，不中断其余样本。
7. 聚合（4.4）→ 组装 `metrics_json` / `details_json` → 单事务 `INSERT INTO eval_runs (...) VALUES (...) RETURNING run_id` 并提交。
8. `finally`：清理本次所有 eval 线程行与 Redis stream；清理失败追加到日志/stderr 但不伪造指标；释放 advisory lock 与线程锁；关闭资源。

### 4.4 指标公式与聚合

```
conflict_qa_accuracy     = passed_bitemp / executed_bitemp            # 0..1，仅 bitemp 有样本时产出
precondition_block_rate  = passed_guard / executed_guard              # 质量门 == 1.0
saga_rollback_rate       = passed_saga / executed_saga                # 质量门 == 1.0
token_compression_rate   = 1 - sum(compressed_tokens_or_raw_if_not_compacted) / sum(raw_tokens)
                           # SPEC §11“Token 节省率”，越高越好；成功压缩取 compact result.compressed_tokens（summary tokens），未压缩/异常样本按 raw_tokens 计（节省 0，如实失败）
token_compression_ratio  = sum(compressed_tokens_or_raw_if_not_compacted) / sum(raw_tokens)   # supporting，Stage 5 压缩比口径
rag_recall_at_5          = sum(sample_recall) / executed_rag          # 每条 0..1
```

所有主指标 `round(value, 6)`；支持指标与原始分子分母保留在 details。若某类在所选 domain 下 0 条：对应主指标键**不写入 `metrics_json`**，`details.scope.skipped_categories` 记 `{category, expected_total:12, selected:0, reason:"no samples for domain"}`。`total_cases = len(selected_samples)`。`details.quality_gates = {"precondition_block_rate": bool, "saga_rollback_rate": bool, "artifact_readback_accuracy": bool}`（缺类对应 gate 为 null）。

`details_json` 结构（固定 schema `stage6-eval-report/v1`）：

```
{
  "schema_version": "stage6-eval-report/v1",
  "run_id": "...", "domain_id": "all", "generated_at": "ISO8601 UTC",
  "dataset": {"sha256": "...", "total": 60, "selected": 60, "category_counts": {...}},
  "config": {"llm_model": "...", "embedding_model": "...", "compact_threshold_tokens": 800, "llm_concurrency": 4},
  "scope": {"executed_categories": [...], "skipped_categories": [...]},
  "supporting_metrics": {
    "artifact_readback_accuracy": 0.0, "token_compression_ratio": 0.0,
    "rag_claim_faithfulness": 0.0, "rag_key_clause_faithfulness": 0.0,
    "bitemp_samples": 12, "guard_samples": 12, "saga_compensated_steps": 17,
    "mcp_baseline_restored": true, "eval_rows_cleaned": {...}
  },
  "categories": {
    "bitemporal_conflict": {"metric_key":"conflict_qa_accuracy","num":0,"den":12,"formula":"...","samples":[{id,status,as_of_used,retrieved_memory_ids,answer,observed_mpa,error?,latency_ms}]},
    "precondition_guardrail": {... "samples":[{id,status,outcome_status,observation,mcp_calls,steps_rows,error?}]},
    "saga_rollback": {... "samples":[{id,status,rollback_status,steps,tx_db_status,steps_db,mcp_before,mcp_after,idempotent_probes,error?}]},
    "context_compaction": {... "samples":[{id,status,blob_id,raw_tokens,compressed_tokens,lines,readback:{matched_lines,line_numbers,bytes,status},error?}]},
    "rag_grounding": {... "samples":[{id,status,hits:[{filename,parent_index,score,parent_excerpt_hash}],gold_hits,recall,candidate_answer,judge:{claims,key_clause_verdict},error?}]}
  },
  "cleanup": {"removed": {...}, "deleted_redis_stream_keys": n, "stale_reaped": {...}},
  "duration_ms": 0, "errors": [...]
}
```

### 4.5 `eval_runs` 写入 SQL 与事务

```
INSERT INTO eval_runs (run_id, domain_id, total_cases, metrics_json, details_json, created_at)
VALUES (CAST(:run_id AS uuid), :domain_id, :total_cases,
        CAST(:metrics_json AS jsonb), CAST(:details_json AS jsonb), :now)
RETURNING run_id::text, created_at
```

`metrics_json`、`details_json` 用 `json.dumps(..., ensure_ascii=False, sort_keys=True)`（容器/JSONB 规范化）；单事务执行并提交后 `run_eval` 才返回；`run_id` 在返回前已落库，确保 `GET /latest` 立刻可读。API 只回传 `run_id` 与 `metrics`；CLI stdout 回传完整 report（含 details）。`eval_runs` 行永久保留（基线历史），清理不涉及该表。

### 4.6 清理策略与用户基线保护

- eval 自建行仅通过保留前缀 `evals6-` 识别。每个样本创建 `sessions(thread_id, domain_id, title='stage6-eval', status='COMPLETED'/'FAILED')`，其下 `saga_transactions`、`saga_steps`、`artifact_blobs`、`run_traces`（runner 不写 run_traces，但保留清理以防）全部只属于该线程。
- 清理顺序（`finally`，逐条参数化，禁止拼接与全表 DELETE；仅 `WHERE thread_id = ANY(:ids)` 或 `thread_id LIKE 'evals6-%'`）：`DELETE FROM saga_steps WHERE tx_id IN (SELECT tx_id FROM saga_transactions WHERE thread_id = ANY(:ids))` → `DELETE FROM saga_transactions WHERE thread_id = ANY(:ids)` → `DELETE FROM run_traces WHERE thread_id = ANY(:ids)` → `DELETE FROM artifact_blobs WHERE thread_id = ANY(:ids)` → `DELETE FROM sessions WHERE thread_id = ANY(:ids)`。Redis：`SCAN MATCH aegis:stream:evals6-*` + `DEL` 仅匹配的 key；不删除锁（锁已由 coordinator finally 释放；残留锁 TTL 30s 自动过期；绝不按通配符删 `aegis:lock:*` 或 `aegis:ver:*`）。
- 启动时（advisory lock 内）清理崩溃遗留：先 `SELECT thread_id FROM sessions WHERE thread_id LIKE 'evals6-%'`，再按上序删除，并记入 `cleanup.stale_reaped`；绝不触碰非 `evals6-` 的任何行。`memories`、`domains`、`knowledge_documents/knowledge_chunks`、`eval_runs` 不在任何清理语句中。
- MCP 内存态：runner 不调用重启/复位接口；每个 saga 样本自检前后快照与补偿幂等探针；compaction/guard 只读不改（guard 被拦截不调 MCP）。若补偿失败，metric 如实 <1，MCP 可能未恢复，details 明确记录 `mcp_baseline_restored=false` 与受影响样本；QA/lead 可按既有流程重启 MCP 容器复位（不属于 runner 行为）。基线快照在运行开始时读取，不假设固定值（当前 it_ops payment-svc replicas=4、industrial well-03 OPEN/ALARM 等只是当前环境读数，不写死进判定）。
- `eval_runs` 行不清理；`eval_runs` 的 `domain_id` 存请求范围名（`all` / 单域），`total_cases` 存实际样本数（60/34/26）。

### 4.7 `backend/app/api/evals.py` 的最小加固

1. `_load_eval_runner` 的 fallback 分支在 `exec_module` 前执行 `sys.modules[spec.name] = module`（避免模块内 dataclass/pydantic 在未注册模块下取 `__module__` 失败；exec 失败时移除），加载成功后返回函数并缓存？不强制缓存，保持每次请求按约定加载（可加 `functools.lru_cache` 仅按路径）。
2. `POST /evals/run`：保留现有加载/`to_thread`/返回结构；在通用异常分支之前捕获 `EvalRunBusyError`（按类名或 `getattr(exc,"code","")=="EVAL_RUNNER_BUSY"`，避免 backend 反向依赖 evals 模块）并返回 `error_response("EVAL_RUNNER_BUSY", "evaluation already running", {"stage":"Stage 6","domain_id":payload.domain_id}, status_code=409)`；通用异常保持 `AegisError("EVAL_RUNNER_FAILED", ...)`。lead 已批准在 `api/errors.py` 的 `_STATUS_BY_CODE` 增加 `"EVAL_RUNNER_FAILED": 502, "EVAL_RUNNER_BUSY": 409`（只增状态映射，不改已有响应字段/结构）。`NotImplementedError` 与无法加载仍返回 503 `EVAL_RUNNER_UNAVAILABLE`。
3. 不改任何既有成功/错误响应字段名；不新增 SSE；`GET /evals/latest` 保持原样。

## 5. 接口契约、前端表现与耗时

- `POST /api/v1/evals/run` 请求体不变（`domain_id` 默认 `all`，非法值由 pydantic 返回 422 `INVALID_ARGUMENTS`）；成功同步返回 `{"run_id":"uuid","metrics":{...}}`。同步耗时估计：确定性 36 条（guard/saga/compaction+12 embedding）约 10–30s；LLM 36 次调用在并发 4 下约 30–180s（取决于供应商），整轮预计 1–4 分钟。前端 `isRunningEvaluation` 期间按钮禁用并显示“评测运行中…”，无进度百分比（现有契约无进度事件）；`store` 未设 fetch 超时，Vite dev 代理与 Node 代理必须不设空闲超时以支持长请求。
- 客户端断开时 `to_thread` 线程仍会完成并写 `eval_runs`（成功后用户刷新 `/latest` 可见）；不要用请求取消去杀线程或留下未清理行。
- `GET /api/v1/evals/latest` 返回行内含 `details`（可能较大）；ContextEvalBoard 仅消费 `metrics` 键列表与历史表，不认识 `details` 不影响渲染。`metrics` 键均命中 `METRIC_LABELS`：5 键显示中文名与百分比/数值原样；单域缺类的键不出现，表格行数对应减少，不出现 null 行。
- 前端无需新增字段；只做浏览器验证（ContextEvalBoard 运行中态、结果表 5 行/4 行、历史表、刷新后 latest 持久化），不改组件业务。`runEvaluation` 在 503 时仍显示原“评测尚未接入”兜底（仅 runner 不可用时）。

## 6. Docker 打包与隔离验证

### 6.1 Compose 参数化与默认全栈（`docker-compose.yml`）

顶层 `name: ${COMPOSE_PROJECT_NAME:-aegisflow}`。各服务保持原 service 名（service DNS 不变：`postgres/redis/mcp-it-ops/mcp-industrial/backend`），以下改为带默认值的插值，默认值与当前文件逐字相同：

| 项目 | 写法（默认不变） |
|---|---|
| 容器名 | `container_name: ${CONTAINER_PREFIX:-aegisflow}-postgres`（redis/mcp-it-ops/mcp-industrial/backend/web 同理） |
| 宿主端口 | `${POSTGRES_PORT:-5432}:5432`、`${REDIS_PORT:-6379}:6379`、`${MCP_IT_OPS_PORT:-8101}:8101`、`${MCP_INDUSTRIAL_PORT:-8102}:8102`、`${BACKEND_PORT:-8000}:8000`、`${WEB_PORT:-5173}:5173` |
| 卷名 | `postgres_data.name: ${VOLUME_PREFIX:-aegisflow}_postgres_data`；`redis_data.name: ${VOLUME_PREFIX:-aegisflow}_redis_data` |
| 镜像 | postgres `${POSTGRES_IMAGE:-pgvector/pgvector:pg16}`；redis `${REDIS_IMAGE:-redis:7-alpine}` |
| profiles | 删除 `backend` / `web` 的 `profiles` 字段；`web.depends_on.backend.condition: service_healthy`；默认 `docker compose up -d` 启动 6 容器 |
| backend 挂载与环境 | 保留 `./backend:/app`；新增 `./evals:/app/evals:ro`；`environment` 新增 `PYTHONPATH: "/app"`，保证容器内 `import evals.runner` 稳定（不依赖隐含 cwd） |
| web 构建 | `context: .`、`dockerfile: apps/web/Dockerfile`（需要 pnpm workspace 的 packages/agent-sdk 与根 lock）；内部端口固定 5173，宿主 `${WEB_PORT}`；根新增 `.dockerignore` 控制 context=repo root 的构建上下文（排除 `.git`、`.env*`、`.agents`、`docs`、`.venv`、`node_modules`、`apps/web/node_modules`、`packages/*/node_modules`、`apps/web/dist`、`packages/agent-sdk/dist`、`__pycache__`、`*.log`、证据目录等；保留根 `package.json/pnpm-lock.yaml/pnpm-workspace.yaml`、`apps/web`、`packages/agent-sdk` 所需源码） |
| web healthcheck | `node -e "fetch('http://127.0.0.1:5173/').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"`，`depends_on.backend` healthy |

不再给 backend/web 依赖 `--profile`；README 与证据命令统一改为默认 `docker compose up -d` / `docker compose up --build`（不写 `--profile`）。默认参数下仍是原容器名/端口/卷，当前共享栈可原地 `docker compose up -d --build --no-deps backend` 仅重建 backend 加载新代码与 evals 挂载（见 §7.2）。

### 6.2 Web 镜像与零依赖服务

- 新增 `apps/web/server.mjs`：只用 Node 内置 `http/https/net/fs/path/url`。读取 `PORT`（默认 5173）与 `BACKEND_URL`（默认 `http://backend:8000`）；静态托管 `./dist`（`index.html`、assets 长缓存，其余 SPA fallback 到 index）；`/api/*` 用 `http.request` 反向代理到 `BACKEND_URL`，完整转发 method/headers/body，**响应流式 `pipe` 且 `server.requestTimeout=0` / `proxyReq.setTimeout(0)`**，不缓冲 SSE；上游错误返回 502 JSON。不新增 npm 依赖。
- 默认 `apps/web/Dockerfile`（多阶段、唯一构建路径，无 offline 变体）：
  - build 阶段 `node:24-bookworm-slim`：`corepack enable && corepack prepare pnpm@9.15.4 --activate`；拷贝根 `package.json/pnpm-lock.yaml/pnpm-workspace.yaml`、`apps/web/package.json`、`packages/agent-sdk/package.json`，`pnpm install --frozen-lockfile`；拷贝 `apps/web` 与 `packages/agent-sdk` 源码；`pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`。
  - runtime 阶段 `node:24-bookworm-slim`：拷贝 `apps/web/dist` 与 `apps/web/server.mjs`，`EXPOSE 5173`，`CMD ["node","/app/server.mjs"]`。不依赖 nginx 镜像、不增加依赖。
- 联网边界：默认构建需要拉取 pnpm（corepack）与 npm 包（`pnpm install`）；后端/两套 MCP 默认构建依赖 pip 安装依赖包。镜像基础层已本机缓存（node/python/pgvector/redis）。lead 已确认本机 node 镜像内 npm registry 可达；后端 pip 若遇网络失败按 §6.3 上报，不得改走离线产物。

### 6.3 默认构建门禁与网络失败上报

- 门禁只接受默认 `docker-compose.yml` + `apps/web/Dockerfile` + `apps/web/server.mjs` 在隔离 project/端口/卷下执行默认 `docker compose ... up --build -d` 的结果；不提交、不使用 `docker-compose.offline.yml` / `docker/Dockerfile.offline` / `apps/web/Dockerfile.offline` / `pull_policy: never` 等替代方案。
- 实现时若某服务默认构建出现网络失败（npm registry、PyPI、corepack、基础镜像等），工程师**必须保留原始失败输出**（命令、完整报错、时间、镜像/服务名）写入证据并立即报告 lead，由 lead 决定重试、修复网络或调整方案；不得静默切换离线覆盖或把宿主预构建产物冒充分容器构建结果。
- 构建成功证据需包含隔离 project 的 `docker compose ... build --progress=plain`（或 `up --build`）日志与 `docker compose ... ps` 健康状态，证明 6 个服务均从默认路径构建/启动。

### 6.4 精确隔离验证命令（不触碰当前库）

当前共享库/卷/容器全部保留，绝不对默认 project 运行 `down -v`。隔离验证创建一次性 env（不写入仓库、不记录密钥值）：

```bash
cd /Users/zhutongqing/Workspace/Agents/Aegisflow
export COMPOSE_PROJECT_NAME=aegisflow-s6
export CONTAINER_PREFIX=aegisflow-s6
export VOLUME_PREFIX=aegisflow-s6
export POSTGRES_PORT=15432 REDIS_PORT=16379 MCP_IT_OPS_PORT=18101 MCP_INDUSTRIAL_PORT=18102
export BACKEND_PORT=18000 WEB_PORT=15173
# 默认路径隔离冷启动（唯一门禁路径；不得附加 offline 覆盖）
docker compose -p aegisflow-s6 down -v
docker compose -p aegisflow-s6 up --build -d 2>&1 | tee /tmp/aegis-s6-build.log
# 等 6 容器 healthy（postgres/redis/mcp-it-ops/mcp-industrial/backend/web）
docker compose -p aegisflow-s6 ps
curl -fsS http://127.0.0.1:18000/api/v1/health
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:15173/
```

隔离数据断言：`docker exec aegisflow-s6-postgres psql -U aegis -d aegisflow -Atc "select count(*) from domains; select count(*) from memories; select count(*) from knowledge_documents; select count(*) from knowledge_chunks;"` 应为 `2/3/2/14`（全新卷 10 张 public 表 + langgraph 4 张表）；`eval_runs` 初始 0。隔离栈结束后只执行 `docker compose -p aegisflow-s6 down -v`，确认 `aegisflow-s6_postgres_data/redis_data` 卷被移除；当前 `aegisflow-*` 容器、`aegisflow_postgres_data/redis_data` 全程不动。

### 6.5 容器内运行评测

容器内调用 `POST http://127.0.0.1:18000/api/v1/evals/run`，backend 进程已由 compose 注入 env（`PYTHONPATH=/app`、DATABASE_URL/REDIS_URL/MCP_* 指向服务名）；`/app/evals` 来自只读挂载，`/app` 在 `sys.path`，`import evals.runner` 成功。runner 在 to_thread 的新 loop 中直连 compose 服务名（postgres/redis/mcp-it-ops/mcp-industrial）。宿主 CLI 运行隔离栈时显式传：

```bash
cd /Users/zhutongqing/Workspace/Agents/Aegisflow
env DATABASE_URL='postgresql+asyncpg://aegis:aegis_pass@127.0.0.1:15432/aegisflow' \
    REDIS_URL='redis://127.0.0.1:16379/0' \
    MCP_IT_OPS_URL='http://127.0.0.1:18101/mcp' \
    MCP_INDUSTRIAL_URL='http://127.0.0.1:18102/mcp' \
    backend/.venv/bin/python evals/runner.py --domain all --output /tmp/aegis-s6-cli-report.json
```

CLI 的 `Settings(_env_file=repo/.env)` 仍读取模型/Embedding 配置与密钥（不打印），只把未被进程 env 覆盖的 compose 服务名宿主化为 127.0.0.1。

## 7. 测试矩阵与门禁

### 7.1 新增/修改测试

| 测试文件 | 默认 pytest 是否执行 | 覆盖 |
|---|---|---|
| `backend/tests/test_stage6_evals.py`（新增） | 是，纯内存/纯函数，全部通过、零 skip | dataset 校验（60/5×12/唯一 id/域分布/字段/锚点合法）；bitemp 数值判定器（12.0 MPa/12MPa/错误多值/缺值/中文兆帕）；RAG recall 锚点匹配（正确块命中、错误块不命中、空白归一、父块缺失）；RAG judge JSON 解析失败/异常计 0；compression 聚合（主指标 `1 - Σcompressed/Σraw` 节省率、supporting `token_compression_ratio`、未压缩样本按 raw 计）；域过滤缺键（it_ops 无 bitemp 键、industrial 无 compaction 键、all 5 键）与 `total_cases`；报告 schema 基本键；`_resolve_as_of` 对真实时间窗形状的纯函数（用假 timeline）。 |
| `backend/tests/test_stage3_api.py`（修改 `TestEvals`） | 是，本地 ASGI + monkeypatch | 保留 GET latest 插入行契约断言；**新增**：真实 `evals.runner` 可被 `_load_eval_runner()` 加载且返回同步 callable；monkeypatch `_load_eval_runner` 为同步 stub → POST 200 严格 `{"run_id","metrics"}` 且传入 domain；async stub → 同样 200；stub 抛 `RuntimeError` → 502 `EVAL_RUNNER_FAILED` 且不伪造 metrics；`_load_eval_runner -> None` 与 `NotImplementedError` → 原 503 `EVAL_RUNNER_UNAVAILABLE` + `detail.stage=="Stage 6"`；非法 domain → 422 `INVALID_ARGUMENTS`。不再断言“新 runner 存在时还 503”。 |
| `evals/live_check.py`（新增，非 pytest 文件，不在 `backend/tests/` 下） | 否，pytest 永不收集 | QA/工程师可复现真实验证脚本：参数 `--base-url`、`--domain all|it_ops|industrial_scada`、`--trigger-api`（POST，timeout 600s）、`--mode shared|isolated`、PG/Redis 连接参数（env，默认当前栈/隔离端口）、`--out PATH`。执行并断言：POST 200、`run_id` 存在、`metrics` 主键集合（all 5 键 / it_ops 4 键缺 `conflict_qa_accuracy` / industrial 4 键缺 `token_compression_rate`）、值域 0..1、guard==1.0、saga==1.0、readback supporting==1.0；SQL 查该 `eval_runs` 行 `domain_id`、`total_cases`（60/34/26）、`metrics_json` 与 POST 响应一致、`details_json` 含对应样本数与 `scope.skipped_categories`；`GET /latest` 含该 run 且 metrics/details 一致；旧 `eval_runs` 行未被删；本次 `evals6-%` sessions/saga/traces/blobs 清理后为 0、Redis `aegis:stream:evals6-*` 为 0；`memories=3`、`knowledge_documents=2`、`knowledge_chunks=14` 相对运行前快照不变；MCP 只读快照恢复。输出 JSON 证据，不通过时非零退出。 |
| Node 测试（可选，`apps/web/tests/evalMetrics.test.ts`，使用 `node --test` 原生 TS strip，不改依赖） | 否（由前端门禁命令跑） | `metricLabel` 对 5 键返回预期中文；`formatMetricValue` 对 0..1 比率展示；null/缺键不补值。 |

默认 `cd backend && .venv/bin/pytest tests -q` 只包含纯单测与 stub API 契约，不增加真实 LLM 调用、零 skipped；实际真实 LLM/API/引擎验证由 `evals/live_check.py` 在共享栈（仅 `all` 一次）与隔离栈（冷启动、CLI/API、域过滤）显式执行并留证。旧 `test_e2e_workflows.py` 不动逻辑，仅确认继续通过（它连当前宿主 stack；按 Stage 5 既有方式确认测试自清理）。

### 7.2 门禁命令（实现/QA 阶段执行，本设计轮不执行）

1. `cd backend && .venv/bin/ruff check app/api/evals.py app/api/errors.py tests/test_stage3_api.py tests/test_stage6_evals.py ../evals/runner.py ../evals/live_check.py` + `ruff format --check` 同文件。
2. `cd backend && .venv/bin/pytest tests/test_stage6_evals.py tests/test_stage3_api.py -q`（快速回归）。
3. `cd backend && .venv/bin/pytest tests -q`（含 e2e，全量通过）。
4. SDK/Web：`pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`（本机用 pnpm.cjs）；`node --test apps/web/tests packages/agent-sdk/tests`（当前 Node v26 原生 strip；若 CI Node 20 则按 Stage 5 做法 tsc 编译后测试）。
5. **当前共享栈真实基线（先做，恰好一次 `all`）**：数据卷保留，只重建/重启 backend 以加载新代码与 evals 挂载/PYTHONPATH：`docker compose up -d --build --no-deps backend`；等 `/api/v1/health` 200。对 `http://127.0.0.1:8000` 执行 `backend/.venv/bin/python evals/live_check.py --mode shared --base-url http://127.0.0.1:8000 --domain all --trigger-api --out docs/stage6-evidence/shared-baseline/live-check.json`（内部调用 POST `/api/v1/evals/run {"domain_id":"all"}` 一次，timeout 600s），保存 POST 响应、`/api/v1/evals/latest` 响应、SQL `eval_runs` 行、种子计数与清理清单。刷新当前 Web（`http://127.0.0.1:5173`）进入“上下文与评测”，核验 ContextEvalBoard 历史表/指标表显示该 run 的真实中文指标与数值，截图留证。当前库只留这一条真实 `eval_runs` 基线；**不得**在当前库跑 `it_ops`/`industrial_scada` 域过滤（不写多行），**不得**对共享栈执行 `down -v` 或修改数据卷/种子。
6. **隔离全新栈**：按 §6.4 用默认路径 `docker compose -p aegisflow-s6 up --build -d` 冷启动 6 容器并验证 health/seed/HTTP/Web 代理（`15173`）。先跑宿主 CLI `--domain all` 写入 `docs/stage6-evidence/isolated/cli-report.json`（显式 env 指向隔离端口 15432/16379/18101/18102），再经隔离 backend `POST all` 并用 `live_check.py --mode isolated --base-url http://127.0.0.1:18000 --domain all --trigger-api --out ...` 核验；随后对隔离栈分别执行 `--domain it_ops` 与 `--domain industrial_scada`（`live_check.py --trigger-api`），断言 `total_cases` 34/26、缺键集合与 `skipped_categories`，证据存 `docs/stage6-evidence/isolated/domain-scope/`。浏览器真实验证隔离 Web：打开 `http://127.0.0.1:15173` 的 ContextEvalBoard，断言 latest 历史表显示中文指标与真实数值，点击“运行离线评测”观察运行中态/完成态、结果表（all 5 行；单域 4 行无缺键补值）与刷新持久化，真实截图留证。演示 GIF 在本隔离栈录制。
7. 写 README（基线表引用共享栈真实 all run 与隔离栈 CLI report 的 run_id/数值，写明 `token_compression_rate = 1 - Σcompressed/Σraw`）与证据报告；销毁隔离栈：`docker compose -p aegisflow-s6 down -v`，确认隔离卷已删；核对当前共享栈仍运行、当前库 `eval_runs` 仅新增一条 all 基线且种子/其他用户数据未被破坏。
8. 收口：`git status`/`git diff --check`，向 lead 展示 diff 与证据，等待用户确认后再 commit/tag，不自行 commit/push；共享栈 `eval_runs` 基线行保留作为真实基线。

## 8. 证据、README 与 GIF 交付

- 证据目录 `docs/stage6-evidence/`（全部真实输出，不编造；不得包含 `.env`、API Key、token）：
  - `REPORT.md`：分“当前共享栈真实基线（all，仅一次 POST）”与“隔离全新栈冷启动/CLI/域过滤/演示”两段；记录提交 SHA、隔离端口、默认 `up --build` 构建日志位置、执行命令、run_id、主指标与 supporting metrics（含 `token_compression_ratio`）表、门禁结论、清理前后计数、已知风险。
  - `shared-baseline/`：`api-run-response.json`、`api-latest-response.json`、`eval-runs-rows.json`（或 SQL 文本 + JSON）、`live-check.json`、`cleanup-manifest.json`、`screenshots/eval-board-*.png` —— 当前共享栈 POST/GET/latest/DB/ContextEvalBoard 的真实基线证据。
  - `isolated/`：`cli-report.json`（宿主 CLI 完整 JSON 报告，含 details、run_id、duration）、`api-run-response.json`、`api-latest-response.json`、`eval-runs-rows.json`、`domain-scope/{it_ops,industrial_scada}.json`（缺键与 total_cases 证据）、`live-check-*.json`、`screenshots/eval-board-*.png`（隔离 Web 运行中/结果表/历史表/刷新）、gif 截图来源。
  - `gates/*.log`：pytest（快速/全量，无 live skip）、ruff、SDK/Web build、node tests、默认隔离 `docker compose up --build` 构建日志、compose config/ps、seed 查询。
  - `cleanup/eval-cleanup-manifest.json`：共享栈与隔离栈各自的 eval 行清理前后计数、Redis 键、种子与 MCP 基线对比、隔离卷删除确认。
  - `gif-notes.md`：GIF 录制时间、视口、场景顺序、帧率/时长/大小与截图来源。
- 根 `README.md`（面向 GitHub 开源展示）：项目简介与架构 Mermaid 图（Web/SDK → FastAPI → LangGraph → MemoryEngine/KnowledgeRetriever/ContextCompactor/SagaCoordinator → PostgreSQL(pgvector)/Redis/两套 MCP；LLM/Embedding 走 OpenAI 兼容 endpoint）；核心特性（双时态冲突与历史回溯、确定性前置护栏 + Saga LIFO 补偿、HITL 影响面预演、KV-Cache 可逆指针压缩与关键字回读、父子 RAG、SDK/Web 看板）；一键启动（`cp .env.example .env` 填 `OPENAI_API_KEY/OPENAI_BASE_URL/LLM_MODEL/EMBEDDING_MODEL`，`docker compose up --build`，访问 `http://localhost:5173`，健康检查 `/api/v1/health`，停止 `docker compose down -v`）；真实评测基准表（命令 `python evals/runner.py`、run 日期/模型名、5 主指标 + supporting readback/faithfulness 真实数值、要求门槛、来源链接到 `docs/stage6-evidence/shared-baseline/` 与 `isolated/cli-report.json`；未跑之前不填数字；**明确写出 `token_compression_rate = 1 - Σ compressed_tokens / Σ raw_tokens`（Token 节省率，越高越好），`token_compression_ratio = Σ compressed / Σ raw` 仅作 supporting**）；30s 演示 GIF 嵌入；目录结构；测试与门禁命令；文档索引（SPEC/WORKFLOW/ADR/设计）。不写虚假 CI 徽章/许可证。
- `docs/assets/demo-30s.gif`：真实隔离栈录制，30s ±2s、宽度约 960px（≤1280）、10fps、体积尽量 <8MB；场景脚本：Saga 自动回滚与 LIFO 高亮 → 双时态记忆时间线/历史查询 → 可逆指针弹窗与回读 → ContextEvalBoard 真实指标表；用现有 Headless Chrome/CDP 截图序列 + 本机可用编码器（优先 `ffmpeg`，若无则用 PNG 序列由实现任务记录采用的已有工具；不新增项目依赖、不编造画面）。采集脚本放 `/tmp` 不入库（与 Stage 5 约定一致），保留 GIF 与说明。

## 9. 风险、未决项与默认假设

| 风险/未决 | 影响 | 默认处理/待 lead 确认 |
|---|---|---|
| 真实 LLM 波动：bitemp 可能多写数值或漏单位，RAG 答案/评审 JSON 可能不合法 | 影响 `conflict_qa_accuracy`、supporting faithfulness | 不重试刷分、失败如实计 0；prompt 固定约束 + temperature 0；details 保留原文/错误；README 标注为真实单次基线并给出模型名与日期。若某次失败导致基线偏低，由 lead 决定是否重跑新一轮并保留两轮证据（不得只手挑好结果）。 |
| 共享栈真实基线与当前用户数据 | 需在当前库留下真实 `eval_runs` 基线并核验看板 | 按评审结论：数据卷保留，仅重建/重启 backend 加载新代码与 evals 挂载；对当前共享栈只跑一次 `all`（POST），留下一条真实 `eval_runs` 基线并核验 POST/GET/latest/DB/ContextEvalBoard；当前库不跑域过滤写多行、不 `down -v`、不动种子与其他用户数据；域过滤只在隔离全新栈执行。全量 pytest 的 e2e 沿用 Stage 5 方式并确认测试自清理。 |
| Docker 默认构建联网 | 默认 multi-stage pnpm/pip 构建可能受网络影响 | 默认 compose/Dockerfile 是唯一门禁路径；lead 已实测 node 镜像内 npm registry 可达。若实现期默认构建网络失败，工程师保留原始失败日志并立即报告 lead，不得静默切换离线覆盖；隔离冷启动失败不得以本地镜像替代冒充通过。 |
| 新错误码 `EVAL_RUNNER_BUSY` 与 `EVAL_RUNNER_FAILED` 状态码 | 新增映射不改变既有字段 | 已获 lead 批准：`EVAL_RUNNER_BUSY=409`、`EVAL_RUNNER_FAILED=502`，只增 `_STATUS_BY_CODE` 映射，不改既有成功响应/SSE 字段结构。 |
| 压缩主指标口径 | 节省率与压缩比方向相反，易误读 | 已按评审结论定稿：主指标 `token_compression_rate = 1 - Σcompressed/Σraw`（Token 节省率，越高越好）；`token_compression_ratio = Σcompressed/Σraw` 仅作 supporting；README 明确公式。 |
| 真实评测时用户同时在当前/隔离栈操作同一服务 | MCP 内存态竞争 | runner 只依赖本 run 的串行 saga 与锁；建议评测窗口无并发演示；diff 快照会如实报告 `mcp_baseline_restored`。 |

## 10. 任务分解（≤5，按依赖排序，供 lead 派工）

> 写范围互斥、均为建议；所有任务不 commit/tag/push，不触碰 Stage 1–5 锁定源码（除 T02 明确列出的 evals.py/errors.py 增量）。

| Task | 名称 | 依赖 | 写范围（source files） | 交付/验收 |
|---|---|---|---|---|
| T01 | 评测数据集与契约单元测试 | 无 | `evals/__init__.py`、`evals/dataset.json`、`evals/dataset.schema.json`、`backend/tests/test_stage6_evals.py`（数据集/judges 纯函数部分） | 60 条按 §3 表逐条落地；schema 校验通过；纯函数判定器单测绿。 |
| T02 | Runner 引擎集成、持久化、并发与清理 + API 最小加固 | T01 | `evals/runner.py`、`backend/app/api/evals.py`、`backend/app/api/errors.py`、`backend/tests/test_stage6_evals.py`（runner 聚合/stub 测试补全） | 同步 `run_eval` 独立 loop/客户端；5 类真实执行与判定；写 `eval_runs`、JSON 报告、清理/单飞；旧 API 契约不破坏；ruff 通过。 |
| T03 | 真实 live 校验脚本与旧 eval 用例更新 | T02 | `backend/tests/test_stage3_api.py`、`evals/live_check.py`、`apps/web/tests/evalMetrics.test.ts`（可选） | 旧 503 用例改为“真实 runner 可加载 + 同步/异步 stub 200 + RuntimeError（502 EVAL_RUNNER_FAILED）/None/NotImplementedError（503）+ 非法 domain 422”；`evals/live_check.py` 提供共享栈 all 与隔离栈 CLI/API/域过滤的可复现校验（不在 `backend/tests/` 下，不被 pytest 收集）；默认 pytest 全绿无 skip。 |
| T04 | Compose/Web 容器化与隔离全栈冷启动 | T02 | `docker-compose.yml`、`.dockerignore`、`apps/web/Dockerfile`、`apps/web/server.mjs` | 默认值不变、profiles 移除、backend 挂载 evals 且 `PYTHONPATH=/app`、Web 静态+流式代理；在隔离 project/端口/卷下用默认 `up --build` 冷启动 6 容器全健康、种子正确、Web/API 代理可达；若默认构建网络失败保留原始日志报 lead，不换离线覆盖；当前栈除后续 T05 的 backend 重建外不被触碰。 |
| T05 | 共享栈基线与隔离演示、README/GIF/证据 | T03, T04 | `README.md`、`docs/assets/demo-30s.gif`、`docs/stage6-evidence/**`（运行产物/报告/截图/日志） | 先在当前共享栈（保留卷，仅重建 backend）跑一次 `all` 真实 POST 基线并核验 POST/GET/latest/DB/ContextEvalBoard；再隔离全新栈默认 `up --build` 冷启动 + CLI/API all + it_ops/industrial_scada 域过滤 + 浏览器/GIF 证据；README 架构图/特性/一键启动/真实基准（节省率公式）/GIF；隔离栈销毁、共享库仅留一条基线；交 lead 收口确认（不 commit/tag）。 |

## 待明确 / 假设

（评审已拍板并已落入正文：① 主指标采用 Token 节省率口径，压缩比仅 supporting；② 不提交/不使用 offline compose/Dockerfile，默认构建为唯一门禁路径；③ saga it_ops 只用 payment-svc；④ 共享栈先跑一次 all 留真实基线，隔离栈再冷启动+域过滤；⑤ 不在 `backend/tests/` 放可收集但 skip 的 live 测试，改 `evals/live_check.py`；⑥ 批准 `EVAL_RUNNER_BUSY=409` / `EVAL_RUNNER_FAILED=502` 映射。）

1. 假设真实基线运行使用当前 `.env` 配置的真实 OpenAI 兼容 LLM/Embedding；若调用失败/额度不可用，runner 如实返回低分与错误，不 fallback 到 mock 分数；届时由 lead 决定环境修复后重跑。共享栈若首轮 `all` 调用失败且未产生有效 `eval_runs`，重试前报告 lead 并保留失败原始输出。
2. 假设 `docs/stage6-evidence/` 与 `docs/assets/` 属于 Stage 6 可新增交付目录；当前工作树未提交的 `.agents/` 记忆与 Stage 5 文件不属于本阶段改动，收口时按 lead 指示处理。
3. 假设默认 compose 删除了 `backend`/`web` profiles 后，README 与验证命令统一使用不带 `--profile` 的 `docker compose up -d` / `up --build`；如现有脚本仍带 `--profile`，由 T04/T05 在文档命令中更新并在证据记录实际命令，不修改 Stage 1–5 锁定代码。
