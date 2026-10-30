# Stage 5 浏览器真实写库 QA 验收报告（task-3）

- 执行人：严过关（software-qa-engineer）
- 执行时间：2026-12-16 23:18–23:28（Asia/Shanghai）
- 结论：**7 项 DoD 全部在真实浏览器中通过**（真实 Vite dev → 真实 backend → 真实 LLM/Embedding + PostgreSQL + Redis + 两套 MCP；无任何 mock/fixture）。发现 6 个 Badcase/缺陷（1 高、2 中、3 低/提示），均只回报未改源码。
- 机器可读证据：`report.json`（各阶段 DOM/网络/DB/Trace 快照、SSE 事件统计、已知 Badcase 列表）、`cleanup-manifest.json`（留给 lead 最终统一清理的完整清单）。

## 1. 环境与执行方式

| 项 | 实测 |
|---|---|
| 前端 | QA 启动的 Vite dev：`http://127.0.0.1:5173/`（IPv4 0.0.0.0:5173；避开 `[::1]:5173` 无关旧进程），`VITE_API_PROXY_TARGET=http://127.0.0.1:8000` |
| 浏览器 | Headless Chrome 159.0.8154.108（CDP，1440×1000） |
| 后端 | 容器 `aegisflow-backend` 8000，`/api/v1/health` = ok（database/redis/it_ops/industrial_scada/seed 全 true） |
| 真实依赖 | PostgreSQL/Redis/两套 MCP；LLM 每轮 `run_complete` 的 token 用量非零；强制上传走真实 1536 维 Embedding |
| 自动化脚本 | `/tmp/aegis-stage5-browser.mjs`（临时，不入库）；只在页面内透明包装 `window.fetch` 克隆真实响应留证（不改请求/响应、不拦截、不 mock）；Network 域仅被动记录 |
| 运行说明 | 第 1 轮脚本因 CDP 对 SSE 流 `loadingFinished` 不触发而取不到响应体（UI 实际完成，属 QA 脚本观测问题）；改为页面 fetch tee 后第 2 轮真实跑通 5/6 阶段；唯一失败是脚本断言 raw_tokens 期待未格式化 `23445`，而 UI 按 `formatTokens` 显示 `23,445`。仅重跑 saga 阶段（修正断言）并合并证据；最终 `report.json` 六阶段全 `ok=true`、`failures=[]`、`exceptions=[]`、`consoleErrors=[]` |
| 证据目录 | `docs/stage5-evidence/`（21 张截图，其中 1 张重复视图已删→20 张；`report.json`、`cleanup-manifest.json`、本报告）；原始 SSE/响应体存 `/tmp/aegis-stage5-evidence/raw/`；运行日志 `/tmp/aegis-stage5-browser.log`、`/tmp/aegis-stage5-console.log`、`/tmp/aegis-stage5-console-saga-recheck.log` |

## 2. DoD 逐项实测

### 2.1 流式 Markdown、折叠工具调用卡、动态 UI 卡 — PASS

- 证据：`01-saga-rollback-chat.png`、`03-saga-toolcard-expanded.png`、`04-context-compaction-kv.png`、`07-compaction-readback.png`
- 真实 it_ops 单轮（线程 `f6b42995...`）依次执行 `get_service_metrics → fetch_service_logs → create_incident_ticket → scale_deployment → apply_config_patch(失败)`：14 个 trace 节点；工具卡默认 `aria-expanded=false`（折叠），点击后展开显示 args（`simulate_failure: true`、`bad_timeout: 50`）与 result_preview（`failed after 3 attempts`）。
- 最终回答经 MarkdownMessage 渲染出 `<strong>`/标题/代码/列表等语义标签（`report.json.phases.itops_saga_ui_compaction.markdown_has_semantic_tags=true`）。
- 动态 UI 卡：`[data-testid="ui-block-card"][data-block-type="metric_chart"]` 真实渲染 Recharts SVG（折线 `.recharts-line` 存在），见 `01`/`04`。
- 流式证据：页面 fetch tee 捕获 SSE 事件统计 `session_init 1, node_update 28, token_delta 200, tool_call 10, context_compact 2, ui_block 1, saga_rollback 1, run_complete 1`（真实响应体，见 `report.json.pageCapturedSse`）。

### 2.2 HITL 改参 approve + 拒绝路径回滚 — PASS

**edit 改参批准（线程 `e5189cae...`，tx `5f7126c2-7522-4bcf-940d-d9dbd35662f6`）**
- 证据：`14-hitl-edit-card.png`、`15-hitl-edit-toolcard-approved.png`、`16-hitl-edit-approved-final.png`
- HITL 卡：`高危操作人工审批 IRREVERSIBLE`，展示 current_value=OPEN / proposed_value / risk_description；在 `hitl-args-editor` 把完整 JSON 改为 `{"node_id":"well-03","reason":"3号井口超压应急演练关阀","target_state":"THROTTLED_50"}` 后，出现“将按修改后参数执行（edit）”，按钮文本“批准执行 edit”（`14`）。
- 点击后真实 SSE `/api/v1/chat/e5189cae.../resume`：`tool_call.started.args` = 人工值 THROTTLED_50；`result_preview` 含 `current_state: THROTTLED_50`（`report.json.phases.industrial_hitl_edit.resume_sse_tool_calls`）。
- DB：`saga_transactions.status=COMMITTED`、`sessions.status=COMPLETED`；`saga_steps` 1 行 `set_well_valve_state EXECUTED`，`args_json.target_state=THROTTLED_50`，`result_json.current_state=THROTTLED_50`、`previous_state=OPEN`、`post_state={valve_state:THROTTLED_50,status:ALARM,pressure_mpa:7.44}`。
- UI：展开阀门工具卡显示人工值 THROTTLED_50 与结果预览 current_state THROTTLED_50；Saga 事务栈 `已提交` 且 step #1 args 显示 target_state THROTTLED_50（`15`）。
- 真实 MCP 最终遥测（重置前）：`valve_state=THROTTLED_50, status=ALARM, pressure_max≈7.77 MPa`。

**拒绝路径（线程 `9d512b6a...`，tx `565812c6-d53c-4b59-85f8-b2b48a5e9f72`）**
- 证据：`17-hitl-reject-card.png`、`18-hitl-reject-rollback-chat.png`、`19-hitl-reject-saga-stack.png`
- 挂起前真实完成 `read_sensor_telemetry → log_inspection_event → check_safety_interlock`，`set_well_valve_state` 挂起等待；在拒绝原因输入“参数超出安全阈值，先拒绝并回滚（QA 真实拒绝演练）”后点击“拒绝并回滚”。
- SSE `/resume`：`saga_rollback` 1 次，reason `HITL_REJECTED: 参数超出安全阈值，先拒绝并回滚（QA 真实拒绝演练）`，steps=[`log_inspection_event → delete_inspection_event, COMPENSATED`]；随后 `run_complete`。
- DB：`saga_transactions.status=ROLLED_BACK`、`sessions=COMPLETED`；`saga_steps` 1 行 `log_inspection_event COMPENSATED`，`compensate_tool=delete_inspection_event`，`compensate_args.event_id=INS-20261216-0002` 与 `result_json.event_id` 一致；`set_well_valve_state` 未进入 saga_steps（未执行）。
- UI：聊天内 `rollback-feed-card` “Saga 逆序回滚 LIFO”与补偿行；右侧 `saga-stack data-rollback=true`、“逆序补偿链路（LIFO）”、`已回滚`、HITL_REJECTED 原因、step #1 已补偿并显示 `delete_inspection_event`（`18`/`19`）。最终回答正确说明拒绝与回滚（与 approve 后的矛盾回答不同）。

### 2.3 Saga 回滚高亮与 LIFO 逆序补偿链（it_ops）— PASS

- 证据：`01-saga-rollback-chat.png`、`02-saga-stack-lifo.png`、`03-saga-toolcard-expanded.png`
- UI 聊天回滚卡：步骤 #1 `scale_deployment → scale_deployment`、#2 `create_incident_ticket → cancel_incident_ticket`，均“已补偿”；右侧 Saga 事务栈 `data-rollback=true`，显示“逆序补偿链路（LIFO）”“已回滚”，按 step_order 降序：step #2 调整副本数 args replicas=6 → ↩ 调整副本数 scale_deployment；step #1 创建故障工单 → ↩ 撤销故障工单 cancel_incident_ticket（`02`）。
- Trace API：`saga_tx.status=ROLLED_BACK`；`saga_steps` step_order 1 create_incident_ticket COMPENSATED / step_order 2 scale_deployment COMPENSATED；失败 `apply_config_patch` 不进入成功步骤（`report.json.phases.itops_saga_ui_compaction.trace`）。
- 真实 MCP 端状态（task-2/浏览器线程复核）：payment-svc replicas 回 4、工单幂等撤销；`it_ops` 最终 metrics 仍 `replicas=4`（无残留扩容）。

### 2.4 记忆时间轴徽章、版本链 Diff、时间点回溯与 as_of 查询 — PASS

- 证据：`10-memory-timeline-badges-diff.png`、`12-bitemp-current-answer.png`、`13-bitemp-history-asof-answer.png`
- 记忆 Tab（industrial_scada，`report.json.phases.industrial_memory_bitemporal.memory_groups`）：
  - `well_03_pressure_threshold` 2 版本：v1 `Superseded`（内容 10.0 MPa，计算样式 `text-decoration-line: line-through`）、v2 `Active`（12.0 MPa，无删除线）；点击“查看版本链”后显示“权威版本链”+ `memory-diff-row`：旧版本→新版本差异为 10.0 → 12.0 MPa；
  - `well_03_max_design_limit` 1 版本：`Persistent` + `Active`，15.0 MPa；
  - 时间点输入 `2026-12-09T23:00`（本地）后：阈值组显示“时间点有效版本：v1 · 3 号井口安全告警阈值为 10.0 MPa”；极限组显示“时间点有效版本：v1 · …15.0 MPa…”。
- 左侧 as_of 查询（线程 `1999dd1b...` as_of=None；线程 `5d719592...` as_of=2026-12-09 UTC 00:00）：
  - 现行回答：“3 号井口当前的告警阈值为 12.0 MPa，硬件设计极限耐压为 15.0 MPa。”
  - 历史回答：“在该历史时间点，3 号井口适用的告警阈值是 10.0 MPa，硬件设计极限耐压是 15.0 MPa。”；聊天顶栏与用户气泡均显示 `本轮 as_of: 2026/12/09 08:00:00（UTC ISO: 2026-12-09T00:00:00.000Z）`（`12`/`13`）。
  - Trace：两轮均无 tool_call；`context_loader` 现行 `memories=3/as_of=null/errors=[]`，历史 `memories=2/as_of=2026-12-09T00:00:00+00:00/errors=[]`；两线程 tx 均 COMMITTED。

### 2.5 可逆指针压缩、压缩柱状图、KV-Cache 估算、指针徽章/原文弹窗与报错码 — PASS

- 证据：`04-context-compaction-kv.png`、`05-artifact-modal-eval.png`、`06-artifact-modal-pointer-badge.png`、`07-compaction-readback.png`
- 上下文与评测 Tab（saga 线程）：`context-compaction-section` 渲染 Recharts 柱状图（两 blobs：get_service_metrics `1787 → 77 tokens`、fetch_service_logs `23445 → 86 tokens`，合计 RAW 25,232 / COMPRESSED 163 / SAVINGS 99.4%）；`kv-cache-section` 显示 prompt_tokens 25,505 / cached_tokens 14,848 / completion_tokens 1,712 / total_latency 41.71s，估算 KV-Cache 命中率 **58.2%**。
- 两处入口都能打开 `artifact-blob-modal` 并展示真实 `raw_content`：评测行“查看原文”按钮，以及聊天内指针徽章 `blob-badge`（`05`/`06` 均显示 blob_4efb964a 的 `拉取服务日志 | 23,445 → 86 tokens` 原文；DOM 断言弹窗文本含 `ERR_OOM_HEAP_512MB` 与 `ERR_TIMEOUT_UPSTREAM_504`）。
- 回读轮（线程 `f4c49fb4...`，真实 LLM）：`fetch_service_logs` → `context_compact`（`blob_be6ba32b`, raw 23445 → 86，压缩比 0.4%）→ 两次 `read_artifact_blob(blob_id, keyword)` 均成功；最终回答逐字给出 `ERR_OOM_HEAP_512MB`（含原文行 `container_mem_limit=512Mi used=511.4Mi…`）、`ERR_TIMEOUT_UPSTREAM_504`（含 `attempt=3/3 elapsed_ms=2412 timeout_ms=800`）并说明原始日志 274 行（`07`）。本轮 prompt_tokens 111,055 / cached 108,224 / completion 574。

### 2.6 方案 A Fork 后子线程继续对话 + 父子轨迹对比 — PASS

- 证据：`08-fork-initial.png`、`09-fork-after-child-run.png`；`report.json.phases.itops_readback_and_fork`
- 父线程 `f4c49fb4b905460b946bf75ec2c4e4aa`（完成回读轮）→ 在轨迹节点卡片点 `fork-button`（最后一个节点 `memory_writer` 的 checkpoint `1f1f964a-fe3e-6735-8008-d75cece6ddd5`）→ `fork-confirm-button` → `POST /api/v1/chat/f4c49.../fork` 返回 `new_thread_id=fork-a010a9f9050446b7bc1d6e61291d61d1`。
- Fork 初始：`fork-compare-panel` 出现，标题“Fork 父子轨迹对比”、徽章“方案 A · 克隆后继续”，`data-parent-thread=父`、`data-child-thread=fork-a010...`、`data-has-child-steps=false`；`fork-child-empty` 可见；同源前缀 9 个节点/3 个工具调用；顶栏 `fork-parent-indicator` 显示“分叉自 f4c49fb4b905”；子线程初始无节点轨迹（`08`）。
- 点击 `fork-refresh-parent`：观测到 `GET /api/v1/threads/f4c49.../trace` 200，`fork-parent-synced` 出现、无 `fork-parent-error`。
- 子线程继续发送真实消息（`get_service_metrics(service="order-svc", window_minutes=12)`）：完成后 `data-has-child-steps=true`、`fork-child-empty` 消失；子栏 `data-node-count=5`、`data-tool-count=1`、工具 `get_service_metrics succeeded`、`已完成`、Saga 已提交（0 步）；`fork-diff-row` 5 行均为“仅子线程”（context_loader/agent_planner/tool_executor/agent_planner/memory_writer）；父栏（分叉后）无新增步骤；`fork-parent-indicator` 仍显示“分叉自 f4c49fb4b905”（`09`）。
- DB 实测（`db_before_fork` / `db_after_fork` / `db_after_child`）：
  - fork 后：父 sessions=`COMPLETED|it_ops`，子 sessions=`ACTIVE|it_ops`；父 checkpoints=11，子=10 且全部为父 checkpoint 的子集（`childCheckpointsNotInParent=0`），锚点 checkpoint 存在于子线程，checkpoint_blobs/writes 各 17/37 被复制；父 run_traces=26，子 run_traces=0（后端不自动重放、不复制轨迹）。
  - 子线程继续一轮后：子 sessions=`COMPLETED|it_ops`，子 checkpoints=17（新增 7），子 run_traces=15 且 tx_id 全部为子新事务 `f7d97338-621c-45e2-8df7-a71554bf7578`（`childSagaTx.status=COMMITTED`）；父 run_traces 仍为 26、tx_id 仍为 `06ff1dd3-5a15-4db0-9abd-0339e773f368`，父线程无变化/无重放。
- 新建会话后 `fork-compare-panel` 与 `fork-parent-indicator` 均消失（`cleared_on_new_session=true`）。

### 2.7 知识库上传成功 + 错误展示 — PASS

- 证据：`20-knowledge-upload-success.png`、`21-knowledge-upload-error.png`；`report.json.phases.knowledge_upload`
- 通过真实 `[data-testid="knowledge-file-input"]` 选择 `/tmp/aegis-stage5-qa-knowledge.md`（it_ops）并点击上传：UI 显示“上传成功 已写入 5 个知识切片 / doc_id: 35bb9bf6-f144-46d6-96c6-bc1890905212 / chunks_count: 5”；`POST /api/v1/knowledge/upload` 200 响应体一致；DB `knowledge_documents` 有 `it_ops|aegis-stage5-qa-knowledge.md`，`knowledge_chunks` 实际 5 行（`20`）。
- 选择非法 UTF-8 文件 `/tmp/aegis-stage5-qa-knowledge-invalid-utf8.md` 上传：后端 HTTP 400 `INVALID_ARGUMENTS`，`file must be UTF-8 encoded markdown/text`；页面全局 `error-banner`（动作“上传知识库失败”、code、HTTP 400、hint）与面板内联 `knowledge-upload-error` 都正确显示；DB `knowledge_documents` 未新增该文件记录（`21`）。
- 注：截图 `21` 中错误下方仍显示上一次成功卡片（见 Badcase D）。

## 3. 发现的 Badcase / 源码缺陷（未改源码，仅回报 lead）

| ID | 级别 | 现象与根因 | 最小修复建议 |
|---|---|---|---|
| A | 高 | **HITL approve/edit 后最终回答与真实执行结果矛盾**：DB/真实遥测/tool_card/Saga 栈均为 `THROTTLED_50` 且 `COMMITTED`，但最终回答仍说“收到 requires_hitl=true 的挂起结果后立即停止 / 尚未获得人工批准 / 操作仍挂在人工审批 / 未产生任何状态变更”（`16-hitl-edit-approved-final.png` 一屏同时呈现矛盾；task-2 的 approve 场景也复现）。根因：MCP `set_well_valve_state` 成功返回固定带 `requires_hitl=true`、`risk_level`、`impact_diff` 等审批元数据，resume 后 ToolMessage 仍含这些字段，LLM 误读为仍待审批。 | `builder._finish_tool_call` 对 IRREVERSIBLE 且 SUCCEEDED 的 ToolMessage observation 追加确定性说明（如 `HITL_APPROVED_AND_EXECUTED`：人工决策已生效，以 `current_state`/`post_state` 为准，`requires_hitl` 是静态元数据）；或在 ContextManager 工具规范明确该语义，不改 MCP 契约。 |
| B | 中 | **edit 后 SSE/轨迹 `tool_call.succeeded.args` 仍是原始 CLOSED**（started.args、saga_steps.args_json/result_json、真实遥测均为 THROTTLED_50）。前端因 ToolCallRecord 保留 started 生效参数而显示正确，但直接消费 SSE/run_traces 的客户端会拿到错误参数。根因同 task-2：`_tool_executor` 仅将 `effective_args` 用于 started，`_finish_tool_call._emit_final` 用 pending `call["args"]`。 | 把 effective_args 传入 `_finish_tool_call` 并在 succeeded 事件/轨迹使用（或同步覆盖 call["args"]），Stage 3 测试补 succeeded.args 断言。 |
| C | 中 | **Markdown 表格未渲染**：真实 LLM 常输出 GFM 表格，`MarkdownMessage.tsx` 仅解析围栏代码/标题/列表/段落，表格语法被当普通段落显示为 `| 步骤 | 工具 | 结果 |` / `|---|---|---|`（`01`/`15`/`16`/`18` 均可见），影响可读性与演示观感。 | MarkdownMessage 增加 GFM 表格块解析并渲染 `<table>`；或临时在系统提示禁用表格改用列表。 |
| D | 低 | **知识库上传失败后仍保留上次成功结果卡**：非法 UTF-8 上传正确报 400/INVALID_ARGUMENTS，但下方仍显示上一次成功 `doc_id: 35bb9bf6…`，易误以为失败文件已上传（`21`）。 | `KnowledgeUploadPanel` 开始新上传或 `uploadKnowledge` 失败时清空 `lastUpload`（store 失败分支置 null，或面板在存在 uploadError 时隐藏成功卡）。 |
| E | 提示 | **指针回读粒度过粗**（与 task-2 C 同根因）：`artifact_blobs.raw_content` 单行 canonical JSON（摘要 `lines=1`），`read_artifact_blob(keyword)` 返回整份 65,827 字节原文，回读轮 prompt_tokens 111,055（cached 108,224）膨胀明显；压缩比与错误码准确性不受影响。 | 落盘保留多行结构（fetch_service_logs 用 raw_text 或展开 lines），或 reader 识别 lines 数组按 keyword 过滤后按 limit_lines 截断；回归 compactor 单测。 |
| F | 低 | 种子旧版 `well_03_pressure_threshold` 的 `valid_to` 非空但 `superseded_by=NULL`（bootstrap 未回填），UI 版本链与 Diff 正常（line-through/Active/Persistent 均正确）。 | bootstrap 插入现行版后回填 `old.superseded_by=new.id`。 |

## 4. 数据清理与复位（按 lead 指示保留线程数据，清单交 lead 统一清理）

- 详表见 `cleanup-manifest.json`：**14 个 sessions**（run1 中止尝试 6 + run2 全量 7 + saga 复测 1）、**2 条上传文档 / 10 个 knowledge_chunks**（`47d98855-00d0-4a3d-bc30-ece5dc30ac04` run1 中止尝试；`35bb9bf6-f144-46d6-96c6-bc1890905212` final 使用）、对应 `run_traces / artifact_blobs / saga_transactions / saga_steps / langgraph.checkpoint*` 与 14 个 Redis `aegis:stream:<thread_id>` 全部保留，未擅自删除。
- `memories` 未新增（`source_thread` 为这些线程的行 = 0）；总行数仍 4（3 条种子 + 既有 `well_03_inspection_event_latest` 来源旧会话 `hitl-1797428765`）；种子 3 条内容/有效期/替代指针未变。既有旧会话 `demo-1797428704`、`hitl-1797428765` 与 2 条种子 SOP 未触碰。
- 注意：`57dcabf9c3a04657a08e5bee4f4b81e0` 为 run1 中止留下的 INTERRUPTED 会话，含一条未补偿的 `log_inspection_event EXECUTED`（因未点拒绝即中止）；属非种子测试数据，可随统一清理删除。`6cf0343ad00f40f3b07c4c3bc2157948` 同样为中止的 INTERRUPTED（无 saga_steps）。
- MCP 模拟状态复位：浏览器演练结束前真实工业遥测为 `THROTTLED_50/ALARM/pressure_max≈7.77 MPa`；QA 已 `docker restart aegisflow-mcp-industrial` 并等 healthy，用真实 MCP `read_sensor_telemetry` 复核复位为默认 `OPEN/ALARM/pressure_max≈12.73 / avg 12.46 / alarm_threshold 12.0 / design_limit 15.0 / threshold_breached=true / sample_count=12`。it_ops payment-svc metrics 复核 `replicas=4, status=DEGRADED`（补偿已恢复副本基线，无配置改动）。
- 临时 Vite dev server（QA 启动的后台 job）与本轮 Chrome 进程在收尾时停止；未 git commit/tag，未修改任何业务源码（本任务仅新增 `docs/stage5-evidence/` 下证据文件；`backend/tests/test_e2e_workflows.py` 为 task-2 产出）。
