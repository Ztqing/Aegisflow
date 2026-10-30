# AegisFlow Stage 5 复盘：真实端到端验收与缺陷记录

> 范围：仅 Stage 5（`docs/SPEC.md` 第 12 节 Phase 5 与 `docs/WORKFLOW.md` Stage 5）。
> 状态：真实链路验收通过（e2e 4/4 两轮、全量 `137 passed`、浏览器 7 项 DoD 全部 PASS）；以下缺陷均为**已复现、未修复、待用户授权**。QA 未修改任何业务源码。
>
> **2026-12-17 后续更新**：用户已授权修复 A–F，团队完成 [修复说明书](/Users/zhutongqing/Workspace/Agents/Aegisflow/docs/STAGE5_FIX_BRIEF.md)、[架构设计](/Users/zhutongqing/Workspace/Agents/Aegisflow/docs/STAGE5_FIX_DESIGN.md) 与全部代码修改；修复轮 QA 已基于真实证据关闭 A–F，G0–G6 全部 PASS（全量 `165 passed`、e2e 连续两轮 4/4、真实浏览器 A–F、清理后 QA 只读核对 34/34），无 commit/tag。详见 [QA_FIX_REPORT](/Users/zhutongqing/Workspace/Agents/Aegisflow/docs/stage5-evidence/fix-round/QA_FIX_REPORT.md)。以下内容保留为修复前复盘基线，“未修复”表述不再代表当前代码状态。

## 1. 验收结论

### 1.1 总览

| 验收层 | 执行方式 | 结果 | 原始记录位置 |
|---|---|---|---|
| 后端 e2e 四剧本 | `cd backend && .venv/bin/pytest tests/test_e2e_workflows.py -v` | 第 1 轮 `4 passed in 171.28s`；第 2 轮 `4 passed in 177.80s`（均 exit 0） | 测试文件 `backend/tests/test_e2e_workflows.py`；运行期日志 `/tmp/aegis-e2e/round1-pytest.log`、`round2-pytest.log`（临时目录已不在磁盘，结果见 task-2 交付 note） |
| 全量回归 | `cd backend && .venv/bin/pytest tests -q` | `137 passed, 10 warnings in 167.81s`（exit 0，内含 e2e 第 3 轮通过） | `/tmp/aegis-e2e/full-pytest.log`（同上）；测试文件 |
| 测试代码质量 | `ruff check tests/test_e2e_workflows.py` / `ruff format --check` | All checks passed / already formatted | task-2 交付 note |
| 浏览器真实写库 | 真实 Vite dev `http://127.0.0.1:5173` → 代理真实 backend `127.0.0.1:8000` → 真实 PostgreSQL/Redis/两套 MCP/LLM/Embedding | 7 项 DoD 全部 PASS；`report.json` 六阶段 `ok=true`、`failures=[]`、`exceptions=[]`、`consoleErrors=[]`；20 张截图 | `docs/stage5-evidence/report.json`、`QA_REPORT.md`、`cleanup-manifest.json` 与 20 张 PNG |

### 1.2 e2e 四剧本断言与实测结果

| 剧本 | 关键断言 | 真实结果 |
|---|---|---|
| [1] it_ops Saga 自动回滚（`e2e-saga-auto-rollback`） | `saga_transactions.status='ROLLED_BACK'`；`cancel_incident_ticket` 与 `scale_deployment` 均补偿成功；失败 patch 不入栈；真实 MCP 副本与工单状态复位 | 单轮 `get_service_metrics → fetch_service_logs → create_incident_ticket(P2) → scale_deployment(replicas=6) → apply_config_patch(patch={timeout_ms:1200,bad_timeout:50}, simulate_failure=true)`；SSE `apply_config_patch` `started→failed`（重试 3 次 `TOOL_EXECUTION_FAILED`）；恰 1 次 `saga_rollback`，steps LIFO=`[scale_deployment→scale_deployment COMPENSATED, create_incident_ticket→cancel_incident_ticket COMPENSATED]`；DB tx `10a3cd88-43b3-4a84-b04a-474afb8aa646` `ROLLED_BACK`；`saga_steps` 恰 2 行 step_order `[1,2]`：create_incident_ticket `COMPENSATED`（ticket `INC-20261216-0010`）、scale_deployment `COMPENSATED`（args replicas=6，compensate args replicas=4）；真实 MCP replicas `4→4` 已恢复、重复取消返回 `ALREADY_CANCELLED`；`run_complete` prompt=25865 / completion=1781 / total=32697ms |
| [2] industrial_scada 双时态与 as_of（`e2e-bitemp-current` / `e2e-bitemp-history`） | `as_of=None` 命中 12.0 与 15.0 MPa；`as_of=7 天前` 命中 10.0 与 15.0 MPa；`PERSISTENT` 15.0 保留；版本链 `valid_to`/`superseded_by` | 请求 as_of=`2026-12-09T15:10:48Z`；现行回答命中 12.0+15.0（不含 10.0），历史回答命中 10.0+15.0（不含 12.0），两轮均无 tool_call、tx COMMITTED；`context_loader`：现行 `memories=3, as_of=null, errors=[]`，历史 `memories=2, as_of=2026-12-09T15:10:48+00:00, errors=[]`；旧版 `71ee041a…` valid_from=2026-12-02T12:42:05.730769Z / valid_to=2026-12-15T12:42:05.730769Z / `superseded_by=NULL`，新版 `3684fddb…` valid_to NULL；PERSISTENT `well_03_max_design_limit` 1 条且 15.0 MPa；用例前后种子 3 条逐字段相等、无新 memories |
| [3] 确定性前置拦截 + HITL 批准与改参（`e2e-hitl-approve` / `e2e-hitl-edit`） | 直调 `set_well_valve_state` 被硬拦截且不触发 HITL；补齐只读前置后 `hitl_interrupt`，`/resume` approve/edit 生效并核对真实遥测 | 拦截轮 `set_well_valve_state started→failed`，preview 精确含 `PRECONDITION_VIOLATION: Must execute read_sensor_telemetry, check_safety_interlock before calling set_well_valve_state`；无 hitl、steps 0、遥测不变。补齐轮 `read_sensor_telemetry`/`check_safety_interlock` 成功后末事件 `hitl_interrupt`（`editable_args={node_id:well-03,target_state:CLOSED,reason:3号井口超压应急演练关阀}`，`current_value=OPEN`）；挂起时 sessions `INTERRUPTED`、tx `RUNNING`、steps 0。approve：SSE started/succeeded args=原参数 CLOSED，tx COMMITTED、step `EXECUTED`、result previous OPEN/current CLOSED/post CLOSED NORMAL 1.86MPa，真实遥测 CLOSED。edit（新线程）：SSE `started.args` 与 `saga_steps.args_json` 均人工值 `THROTTLED_50`，result current `THROTTLED_50`/previous CLOSED/post THROTTLED_50 NORMAL 1.12MPa，真实遥测 `THROTTLED_50`。finally 重启 mcp-industrial 并核对复位 `OPEN/ALARM/pressure_max≈12.73` |
| [4] 可逆指针压缩与回读（`e2e-compaction-readback`） | `fetch_service_logs` 生成 `artifact_blobs`；`compressed_tokens < raw_tokens*0.25`；`read_artifact_blob` 能精确提取两类错误码；DB/Trace/清理一致 | `fetch_service_logs` 返回 `ARTIFACT_REF`（`blob_eb337dc5`）；`context_compact` raw_tokens=23445、compressed_tokens=86（86 < 5861.25，压缩比约 0.37%）；两次 `read_artifact_blob(blob_id, keyword)` 均 `started→succeeded`，preview 含对应报错码；最终回答逐字含 `ERR_OOM_HEAP_512MB` 与 `ERR_TIMEOUT_UPSTREAM_504`；DB `artifact_blobs.raw_content` 长度 65827、原始 `line_count=274`、`lines≥250`（**但摘要 `lines=1`，见 2.3**）；`run_traces` 与 `/trace.blobs` 一致；tx COMMITTED、steps 0；`run_complete` prompt=93085 / completion=679 / total=32466ms；清理后 e2e-% 各表 0 行、Redis e2e 键 0 |

### 1.3 浏览器真实写库 7 项 DoD 证据索引

所有截图位于 `docs/stage5-evidence/`；机器可读断言与数据在 `docs/stage5-evidence/report.json` 的 `phases.*`。

| # | DoD 项 | 关键实测 | 证据文件 |
|---|---|---|---|
| 1 | 流式 Markdown、折叠工具调用卡、动态 UI 卡 | 真实 it_ops 单轮（线程 `f6b42995…`，tx `822a072e…`）5 个工具调用、14 个 Trace 节点；工具卡默认 `aria-expanded=false`，展开后显示 args `simulate_failure:true`/`bad_timeout:50` 与 `failed after 3 attempts`；回答渲染出 `<strong>`/标题/代码/列表语义标签；`metric_chart` 渲染 Recharts SVG（3 条折线）；SSE 统计 `session_init1/node_update28/token_delta200/tool_call10/context_compact2/ui_block1/saga_rollback1/run_complete1` | `01-saga-rollback-chat.png`、`03-saga-toolcard-expanded.png`、`04-context-compaction-kv.png`、`07-compaction-readback.png`；`report.json.phases.itops_saga_ui_compaction` |
| 2 | HITL 改参批准 + 拒绝回滚 | edit（线程 `e5189cae…`，tx `5f7126c2…`）：卡内改 `target_state=THROTTLED_50`，按钮变“批准执行 edit”；SSE `/resume` `tool_call.started.args=THROTTLED_50`、preview current `THROTTLED_50`；DB COMMITTED、`saga_steps` args/result current=`THROTTLED_50`、prev OPEN、post `{valve_state:THROTTLED_50,status:ALARM,pressure_mpa:7.44}`；UI 工具卡/Saga 栈正确显示 `THROTTLED_50` 与已提交；真实 MCP 重置前遥测 `THROTTLED_50/ALARM/7.77MPa`。reject（线程 `9d512b6a…`，tx `565812c6…`）：挂起前 `log_inspection_event EXECUTED`；拒绝后 SSE `saga_rollback`（reason `HITL_REJECTED: 参数超出安全阈值，先拒绝并回滚（QA 真实拒绝演练）`，steps=`[log_inspection_event→delete_inspection_event COMPENSATED]`）；DB ROLLED_BACK/COMPLETED、补偿 args `event_id=INS-20261216-0002` 与 result 一致、无 `set_well_valve_state` 步骤；UI 回滚卡与 Saga 栈 `data-rollback=true`、LIFO/已回滚/已补偿高亮；最终回答正确 | `14-hitl-edit-card.png`、`15-hitl-edit-toolcard-approved.png`、`16-hitl-edit-approved-final.png`、`17-hitl-reject-card.png`、`18-hitl-reject-rollback-chat.png`、`19-hitl-reject-saga-stack.png`；`report.json.phases.industrial_hitl_edit` / `industrial_hitl_reject` |
| 3 | Saga 回滚高亮与 LIFO 逆序补偿链（it_ops） | 聊天回滚卡步骤 `#1 scale_deployment→scale_deployment`、`#2 create_incident_ticket→cancel_incident_ticket` 均“已补偿”；右侧 Saga 栈 `data-rollback=true`、标题“逆序补偿链路（LIFO）”、状态“已回滚”，按 step_order 降序展示 step #2 再 step #1；DB tx `ROLLED_BACK`、steps step_order1/2 均 COMPENSATED；失败 patch 不入栈；真实 MCP payment-svc replicas 回 4 | `01-saga-rollback-chat.png`、`02-saga-stack-lifo.png`、`03-saga-toolcard-expanded.png`；`report.json.phases.itops_saga_ui_compaction.trace` |
| 4 | 记忆徽章、版本链 Diff、时间点回溯、as_of 历史查询 | 记忆 Tab：`well_03_pressure_threshold` 旧版 `Superseded` + 删除线（10.0 MPa）、新版 `Active`（12.0 MPa），`well_03_max_design_limit` `Persistent`+`Active`（15.0 MPa）；点击“查看版本链”显示权威版本链与 Diff（10.0→12.0 MPa）；时间点输入 `2026-12-09T23:00` 显示时间点有效版本 `v1=10.0 MPa` 与 `v1=15.0 MPa`。聊天现行（`1999dd1b…`）答 12.0+15.0 MPa；历史 as_of=`2026-12-09T00:00:00Z`（`5d719592…`）答 10.0+15.0 MPa，顶栏/气泡显示 `本轮 as_of`；Trace 无 tool_call，context_loader 现行 memories=3/as_of null，历史 memories=2/as_of `2026-12-09T00:00:00+00:00`/errors=[]；两轮 COMMITTED | `10-memory-timeline-badges-diff.png`、`12-bitemp-current-answer.png`、`13-bitemp-history-asof-answer.png`；`report.json.phases.industrial_memory_bitemporal` |
| 5 | 压缩柱状图、KV-Cache 估算、指针徽章原文与错误码 | `context-compaction-section` 渲染 Recharts 柱状图 2 blobs（`get_service_metrics 1787→77`、`fetch_service_logs 23445→86`；RAW 25,232 / COMPRESSED 163 / SAVINGS 99.4%）；`kv-cache-section` prompt_tokens 25,505 / cached 14,848 / completion 1,712 / latency 41.71s / 估算命中率 58.2%；评测行“查看原文”与聊天 `blob-badge` 两个入口打开 modal，DOM 断言含 `ERR_OOM_HEAP_512MB`、`ERR_TIMEOUT_UPSTREAM_504` 原文（`blob_4efb964a`，23,445 → 86 tokens）；回读轮（`f4c49fb4…`）真实模型逐字给出两码与 274 行并引用 OOM/超时堆栈行 | `04-context-compaction-kv.png`、`05-artifact-modal-eval.png`、`06-artifact-modal-pointer-badge.png`、`07-compaction-readback.png`；`report.json.phases.itops_saga_ui_compaction.compaction` / `itops_readback_and_fork.readback_final_answer` |
| 6 | 方案 A Fork 后继续对话与父子轨迹对比 | 父 `f4c49fb4…` 末节点 `memory_writer` 锚点 `1f1f964a-…` → `POST /fork` 返回子 `fork-a010a9f9…`；初始 `data-has-child-steps=false`、`fork-child-empty`、同源前缀 9 节点/3 工具、顶栏“分叉自 f4c49fb4b905”；`refresh-parent` 观测到 `GET /trace` 200 且 synced；DB fork 后子 `ACTIVE`、checkpoints 10 全为父 11 的子集、锚点存在、blob/write 各 17/37 复制、子 run_traces=0、父=26。子线程继续 `get_service_metrics(order-svc)` 后 `has-child-steps=true`、child-empty 消失、子节点 5/工具 1、diff 5 行 `child_only`、indicator 保留；DB 子 COMPLETED、checkpoints 17（+7）、run_traces 15 仅子新 tx `f7d97338…` COMMITTED，父 run_traces 仍 26 仅父 tx `06ff1dd3…`；新建会话清空面板/父指示 | `08-fork-initial.png`、`09-fork-after-child-run.png`；`report.json.phases.itops_readback_and_fork` |
| 7 | 知识库上传成功返回 `doc_id`/`chunks_count` 与错误展示 | 真实上传 `aegis-stage5-qa-knowledge.md`（it_ops）：UI/HTTP 200/DB 一致，`doc_id=35bb9bf6-f144-46d6-96c6-bc1890905212`、`chunks_count=5`（`knowledge_chunks` 实测 5 行）；非法 UTF-8 文件：HTTP 400 `INVALID_ARGUMENTS`，“file must be UTF-8 encoded markdown/text”，全局 `error-banner` 与内联 `knowledge-upload-error` 正确展示，DB 0 行新增 | `20-knowledge-upload-success.png`、`21-knowledge-upload-error.png`；`report.json.phases.knowledge_upload` |

### 1.4 运行环境与留证说明

- 浏览器验收使用 Headless Chrome 159.0.8154.108（CDP，1440×1000），真实 Vite dev 监听 IPv4 `127.0.0.1:5173`，Vite 代理到真实 backend 8000；自动驱动脚本仅作为 QA 临时工具（`/tmp/aegis-stage5-browser.mjs`，不入库）。为留存 SSE 原文，页面内对 `window.fetch` 做了透明包装并 `clone()` 真实响应，请求与响应均未被修改或替换，无任何 mock/fixture。
- 浏览器脚本共经历三次真实运行：第 1 轮因 CDP 对 SSE 流不触发 `loadingFinished` 取不到响应体而中止（UI 实际完成，属 QA 观测问题，留下 6 个非种子线程与 1 条上传文档）；第 2 轮改页面 fetch tee 后跑通 5/6 阶段，saga 阶段仅因 QA 脚本断言 `raw_tokens` 期待未格式化 `23445` 而 UI `formatTokens` 显示 `23,445` 失败；修正断言后单独重跑 saga 阶段并合并证据。最终 `report.json` 内六个阶段全部为真实运行结果，`failures=[]`。中止尝试留下的真实 DB 行未删除，全部列入清理清单。
- 证据目录 `docs/stage5-evidence/` 现有：`QA_REPORT.md`、`report.json`、`cleanup-manifest.json` 与 20 张 PNG（原 `11-memory-persistent-and-point.png` 与 `10-*` 为同一视口重复图，已从报告删除）。`report.json` 的 `pageCapturedSse` 保存每轮真实 SSE 的事件计数与最终回答摘要（原始大响应体曾存 `/tmp/aegis-stage5-evidence/raw/`，现已不在磁盘）。
- 数据校正：第 2.3 节回读轮 token 以父线程 `f4c49fb4…` 的 `run_traces` `run_complete` 为准（prompt 93,347 / cached 36,864 / completion 1,090 / latency 29,941ms）；`report.json` 中 Fork 子线程继续轮出现的 `111,055 / 108,224 / 574` 是子线程从克隆状态继续 `get_service_metrics` 那一轮的数据，不是回读轮本身。

## 2. 三个真实 Bug / Badcase 深入复盘

> 以下三项均在真实运行中复现，**源码未修改，等待用户授权后由工程师按最小改动修复并回归**。A、B 在 task-2 e2e 与 task-3 浏览器中均有证据；E 在 task-2 e2e（`blob_eb337dc5`）与 task-3 浏览器（`blob_be6ba32b`）中均复现，为同一根因。

### 2.1 案例 A：HITL 审批已生效，模型最终回答仍报告“等待人工审批 / 未执行”

**级别**：高（正确性感知与演示可信度，直接覆盖 Stage 5 核心 HITL 剧本）

#### 现象与用户影响

人工在审批卡上批准（approve）或改参后批准（edit），后端已经恢复执行 `set_well_valve_state`、写库 `COMMITTED`、真实 MCP 遥测也已改变；但模型在最终回答中仍称“收到 `requires_hitl=true` 的挂起结果后立即停止”“当前状态：尚未获得人工批准……未执行任何其他工具”“操作仍挂在人工审批/尚未执行/未产生任何状态变更”。浏览器同一屏上左侧回答与右侧“工具卡成功、Saga 已提交、step args=THROTTLED_50”直接矛盾，用户会误以为审批没有生效、操作没有执行，进而重复审批或重复下发高危操作；对自动化消费者，最终回答与 `sessions`/`saga_transactions` 事实不一致，属于安全相关的高危误导。

#### 证据与数据点

- 浏览器（最终证据，`report.json.phases.industrial_hitl_edit`，线程 `e5189cae43c94391acdbc21f13d64ba0`，tx `5f7126c2-7522-4bcf-940d-d9dbd35662f6`）：
  - 人工把 `target_state` 从 `CLOSED` 改为 `THROTTLED_50` 后点击“批准执行 edit”。
  - SSE `/resume`：`tool_call.started.args = {node_id:well-03, reason:3号井口超压应急演练关阀, target_state:THROTTLED_50}`，`result_preview` 中 `current_state=THROTTLED_50`。
  - DB：`sessions.status=COMPLETED`、`saga_transactions.status=COMMITTED`、`saga_steps` 1 行 `set_well_valve_state / EXECUTED`，`args_json.target_state=THROTTLED_50`，`result_json.current_state=THROTTLED_50`、`previous_state=OPEN`、`post_state={valve_state:THROTTLED_50,status:ALARM,pressure_mpa:7.44}`。
  - 真实 MCP 遥测（复位前）：`valve_state=THROTTLED_50, status=ALARM, pressure_max≈7.77 MPa`。
  - 同轮最终回答尾部原文：“……第 3 步…… | 挂起，等待人工审批（requires_hitl=true，risk_level=IRREVERSIBLE） | …… 当前状态：尚未获得人工批准，我不假定已批准，因此未重复调用，也未执行任何其他工具……请人工在影响面预演卡片上给出审批决定后再继续……”。`report.json.phases.industrial_hitl_edit.badcase_final_answer_claims_pending=true`。
  - 截图 `15-hitl-edit-toolcard-approved.png`：工具卡“成功”，调用参数 `THROTTLED_50`，结果预览 `current_state: THROTTLED_50`；`16-hitl-edit-approved-final.png`：右侧“已完成 / Saga 事务栈 已提交 / step #1 已执行 `args target_state:THROTTLED_50`”，左侧最终回答仍称尚未批准、未执行任何工具。
- task-2 e2e（`e2e-hitl-approve` 与 `e2e-hitl-edit` 两线程均复现）：approve 后 DB 为 `COMMITTED`、step `EXECUTED`、result `current_state=CLOSED`、post `CLOSED/NORMAL/1.86MPa`、真实遥测 `CLOSED/NORMAL`，最终回答仍称等待人工审批；edit 后同样 DB/遥测 `THROTTLED_50`、最终回答仍称挂起。证据文件曾为 `/tmp/aegis-e2e-evidence/case3-guard-hitl-approve-edit.json` 的 `approve_resume_final_text`/`edit_resume_final_text`（临时目录已清理，task-2 交付 note 保留了原始结论）。
- 对照：同一套系统的 reject 路径最终回答正确说明“HITL_REJECTED、未获批、Saga 回滚”（`18-hitl-reject-rollback-chat.png`），说明问题集中在“成功执行后返回体仍含审批元数据”的语义冲突，而非模型完全不理解 HITL。

#### 根因链

1. `mcp_servers/industrial_scada_server/server.py:488-505`：`set_well_valve_state` 真正执行后返回体**固定携带** `"requires_hitl": True`、`"risk_level": "IRREVERSIBLE"`、`"impact_diff"`、`"compensate_tool": None`（该工具设计上仅提供审批卡素材，本身不实现审批；这些字段是静态元数据，不代表执行后仍在等待审批）。返回同时含 `previous_state/current_state/post_state/executed_at`。
2. `backend/app/core/saga/coordinator.py:477,525-533`：`resume_hitl` 调用真实 MCP 工具成功，`observation = canonical_json(result)` 原样包含上述全部字段，`ToolStatus.SUCCEEDED`。
3. `backend/app/core/graph/builder.py:757-826`（`_finish_tool_call`）：`observation` 经压缩（未达阈值时原样）作为 `ToolMessage(content=content, ...)` 注入模型上下文，**没有追加任何“人工决策已生效、工具已执行”的确定性说明**。模型看到的最后一个工具观测仍含 `requires_hitl=true`、`risk_level=IRREVERSIBLE`、`impact_diff`、`compensate_tool=null` 等强烈“待审批”信号，而 `current_state: THROTTLED_50` 只是其中一个普通字段。
4. 真实 LLM 按字面把 `requires_hitl=true` 当作“仍在挂起”，于是输出等待审批/未执行的结论；后端事实链（DB、MCP、SSE started/result）均正确但未被模型正确叙述。该缺陷与具体模型无关地在 approve 与 edit 两条路径稳定复现，属于运行时上下文语义供给不足，而不是 LLM 随机幻觉。

#### 最小修复方案（未修复，待用户授权）

- 保持 MCP 返回契约与 SSE 字段名不变（SPEC 锁定），只在 `backend/app/core/graph/builder.py` 的 `_finish_tool_call` 中处理：当 `status is ToolStatus.SUCCEEDED` 且 `policy.risk_level is RiskLevel.IRREVERSIBLE` 时，在写入 `ToolMessage` 的 content 末尾（或开头）追加确定性语义说明，例如：
  `HITL_APPROVED_AND_EXECUTED: 人工审批决策已在本次恢复执行中生效，工具已实际执行；requires_hitl/risk_level/impact_diff 是工具静态元数据，不代表仍待审批。请以 current_state、previous_state、post_state 与 executed_at 为准。`
- 说明中应显式提醒不要再次调用/重复审批，且只在真正 `SUCCEEDED` 分支追加；`FAILED/REJECTED` 仍走回滚报告路径，保持 reject 现有正确行为。
- 不改 `artifact_blobs` 落盘内容、不改 `saga_steps.result_json`，不影响数据库审计；追加说明只进入模型上下文，必要时同步记录一条 trace 便于排查，但不要新增/更名锁定 SSE 字段。
- 备选补充：在 system prompt / 工具规范写明 `requires_hitl` 为静态标注（仅作说明，非确定性兜底，不能替代上述运行时说明）。

#### 防回归验证建议

1. **确定性单元/集成断言**（不依赖 LLM 稳定性）：在 Stage 3 graph 测试或新增 unittest 中，用 stub MCP 返回带 `requires_hitl=true` 的成功结果，断言 `_finish_tool_call` 生成的 `ToolMessage.content` 同时含 `HITL_APPROVED_AND_EXECUTED`（或约定标记）与 `current_state`；并断言 reject 分支不包含该标记。
2. **扩展 e2e case3**（approve 与 edit 两条路径）：除现有 DB/遥测断言外，对 `/resume` 最终回答增加否定词断言（不得含“等待人工审批/尚未获得人工批准/未执行/未产生任何状态变更/尚未执行”等），并正向断言包含执行生效语义或 `current_state`/`CLOSED`/`THROTTLED_50`；建议对同一提示词跑 2 次以上确认稳定。
3. **浏览器烟测**：`16-hitl-edit-approved-final.png` 对应场景的 DOM 断言，确保最终回答不再与右侧“已提交 / 工具成功”矛盾；保留 approve 与 edit 两条真实链路。
4. 修复后回归 `pytest tests/test_e2e_workflows.py -v`、`pytest tests -q`、`pnpm --filter @aegisflow/web build`（若改到前端展示逻辑则加跑 SDK 构建）。

### 2.2 案例 B：`decision=edit` 后 SSE / 轨迹 `tool_call.succeeded.args` 回退为模型原参数

**级别**：中（外部消费方与审计轨迹错误；前端因保留 `started` 参数暂时掩盖）

#### 现象与用户影响

人工把 `target_state` 改为 `THROTTLED_50` 并批准后，后端**实际执行**、`saga_steps.args_json/result_json`、真实遥测与 `tool_call.started.args` 都是 `THROTTLED_50`；但同一轮 `/resume` 流里的 `tool_call.succeeded.args` 仍是模型原参数 `CLOSED`，并原样写入 `run_traces` 的 `tool_call` 事件。当前 Web 控制台因 `store.ts` 终态配对时只更新状态与预览、保留 `started` 的生效参数，所以工具卡显示正确（截图中为 `THROTTLED_50`）；但直接订阅 SSE 的 SDK/第三方客户端、审计与回放、后续任何从 `run_traces` 重建工具调用参数的逻辑都会得到错误值（think `CLOSED` 已执行），对高危阀门操作尤其危险。`docs/STAGE4_DESIGN.md:17` 已记录“终态事件回传模型原始 args、只有 started 带生效参数”的兼容处理，这意味着前端靠绕过 SSE 契约不一致来显示正确，问题本身仍在后端。

#### 证据与数据点

- 浏览器（`report.json.phases.industrial_hitl_edit.resume_sse_tool_calls`，线程 `e5189cae…`，tx `5f7126c2…`）真实 `/resume` SSE `set_well_valve_state` 两条事件：
  - `started.args = {"node_id":"well-03","reason":"3号井口超压应急演练关阀","target_state":"THROTTLED_50"}`
  - `succeeded.args = {"node_id":"well-03","reason":"3号井口超压应急演练关阀","target_state":"CLOSED"}`（错误回退）
  - 同时 `succeeded.result_preview` 含 `"current_state": "THROTTLED_50"`，与实际执行一致。
- 真实 DB/遥测（同轮）：`saga_steps.args_json.target_state=THROTTLED_50`，`saga_transactions.status=COMMITTED`，真实 MCP `valve_state=THROTTLED_50`。UI `15-hitl-edit-toolcard-approved.png` 工具卡 args 显示 `THROTTLED_50`，`badcase_resume_succeeded_args_stale=true`。
- `run_traces` 同样记录 `tool_executor/tool_call` 事件为 `_emit_final` 发布的同一 payload；因此 `/api/v1/threads/{id}/trace` 的轨迹记录同样携带原参数（后端 trace 直接复制事件 payload）。
- task-2 e2e case3 已先复现：`e2e-hitl-edit` 的 `/resume` `started.args` 与 `saga_steps.args_json/result_json` 为 `THROTTLED_50`，而 `succeeded.args` 仍为 `CLOSED`（task-2 交付 note 缺陷 B）。

#### 根因链

1. `backend/app/core/graph/builder.py:664-666`：`_tool_executor` 取 pending call，`args = dict(call["args"])` 是模型原始参数（含 `target_state=CLOSED`）。
2. 恢复执行时（`builder.py:738-750`）：`coordinator.resume_hitl(...)` 使用人工决策执行，之后才计算 `effective_args = dict(args); if decision.decision == "edit": effective_args.update(decision.edited_args)`，并仅把 `effective_args` 传给 `_emit_tool("started", "", event_args=effective_args)`。实际 DB 写入在 `coordinator.resume_hitl` 内已使用合并后参数，因此 started/DB/产物正确。
3. `builder.py:755`：`return await self._finish_tool_call(state, runtime, started, call, outcome, executed)` **没有传递 `effective_args`**，`call` 仍是原 AI ToolCall（`args.target_state=CLOSED`）。
4. `builder.py:777-786`：`_emit_final` 构造终态 payload 时固定 `"args": dict(call["args"])`，`succeeded`（821 行）与 `failed`（843 行）都走该函数；`_trace_event` 原样落库。于是 SSE 与 `run_traces` 的终态 args 回退为原参数。
5. `packages/agent-sdk/src/store.ts:495-503`：`tool_call` 终态按 `(tool, txId)` FIFO 找到 `started` 条目后只更新 `status` 与 `resultPreview`，`...c` 保留 `started` 的 args，因此 Web 卡片显示 `THROTTLED_50`，掩盖了 SSE 终态字段错误；其它消费者不享有这一层兼容，于是暴露。

#### 最小修复方案（未修复，待用户授权）

- 在 `builder.py` 内传递生效参数，不改 API/SSE 字段名：
  - 在 `_tool_executor` 中保留 `effective_args`（非 HITL 或 approve 时等于 `args`，edit 时为合并后参数；reject 分支按现有语义不产 succeeded 事件）。
  - 将 `effective_args` 作为参数传给 `_finish_tool_call(..., effective_args=effective_args)`（或在 HITL 恢复分支把 `call` 复制并覆盖 `args` 后传入）。
  - `_finish_tool_call._emit_final` 使用 `"args": dict(effective_args if effective_args is not None else call["args"])`；成功/失败终态统一使用生效参数，`run_traces` 自动得到正确值。
- 回归 `saga_steps`、`saga_transactions`、真实 MCP 遥测无需改动（已正确）；`tool_call.started` 行为保持。
- 兼容性检查：对非 edit 的普通工具、approve 路径（effective_args==args）与 reject 路径（不发 succeeded）保持原字段与事件序列不变；不改变 `ToolCallRecord` 在前端的配对策略（仍保留 started 生效参数，必要时可改为与终态一致但非必需）。

#### 防回归验证建议

1. **e2e case3 edit 断言扩展**：从 `/resume` SSE 的同时检查 `started.args` **与** `succeeded.args` 均等于 `{node_id:well-03, target_state:THROTTLED_50, reason:...}`；同时断言 `GET /api/v1/threads/{id}/trace` 中 `tool_executor/tool_call` 的 `status=succeeded` 事件 `payload.args.target_state=THROTTLED_50`，且与 `saga_steps.args_json` 一致。
2. **Stage 3 后端单元/接口测试**：增加 `decision=edit` 的 graph 测试，断言成功终态事件、trace 记录与 checkpoint 状态中的 args 都为人工值；approve 路径断言终态 args 等于原参数；reject 路径断言不出现 succeeded 事件。
3. **SDK 兼容性测试**：验证终态 args 修正后 `ToolCallRecord.args` 仍为生效值、FIFO 配对不回归；若有第三方直接消费 SSE 的契约测试，断言 succeeded.args 与执行一致。
4. 浏览器复测 `15-hitl-edit-toolcard-approved.png` 场景，并加入一个读取 `/trace` 的断言（不只依赖 store 保留 started 参数）。

### 2.3 案例 E：可逆指针压缩把原文落成单行 JSON，`keyword` 回读退化为整份 65KB 原文

**级别**：效率/回读精度 Badcase（功能正确性通过：压缩比与报错码提取均达标；但回读机制在真实日志工具上几乎失效，推高 token/延迟并逼近上下文上限）

#### 现象与用户影响

`fetch_service_logs` 原始输出是含 274 行日志的结构化对象，压缩后摘要只有 86 tokens，但 `artifact_blobs.raw_content` 被写成**一整行 canonical JSON**（长度 65,827 字节），压缩摘要显示 `lines=1`。模型用 `read_artifact_blob(blob_id, keyword="ERR_OOM_HEAP_512MB")` 或 `ERR_TIMEOUT_UPSTREAM_504` 精确定位时，reader 按换行切分只能看到 1 行，`keyword` 命中这唯一一行后，在默认 `limit_lines=40` 下返回的是**整份约 65KB 原文**（包在 JSON 字符串再转义的返回体里），`offset_lines`/`limit_lines` 失去意义。结果是每次 keyword 回读都把整份日志重新灌入上下文：浏览器回读轮真实 `run_complete` 为 `prompt_tokens=93,347`（cached 36,864、completion 1,090、latency 29,941ms）；task-2 e2e 同剧本为 `prompt_tokens=93,085`（completion 679、latency 32,466ms）。对比同环境 saga 单轮 prompt 25,505，回读导致 prompt 约 3.7 倍膨胀；一次回读两次 keyword 调用即重复塞入约两遍 23,445-token 的原文。对生产化而言，压缩指针带来的成本/窗口收益被回读抵销，`read_artifact_blob` 的“精确回读”承诺未兑现；同时弹窗原文是一整行转义 JSON，排查可读性差。需要强调：压缩比断言 `86 < 23445*0.25`、最终回答逐字给出两码与 274 行均通过，本项不是数据错误或功能失败，而是核心上下文优化机制的退化。

#### 证据与数据点

- 浏览器回读轮（`report.json.phases.itops_readback_and_fork`，线程 `f4c49fb4b905460b946bf75ec2c4e4aa`，tx `06ff1dd3-5a15-4db0-9abd-0339e773f368`）：
  - DB `artifact_blobs`：`blob_be6ba32b`，source_tool=`fetch_service_logs`，`raw_tokens=23445`，`compressed_tokens=86`，`length(raw_content)=65827`，`summary_text` 开头为 `lines=1; codes=ERR_OOM_HEAP_512MB=4,ERR_TIMEOUT_UPSTREAM_504=4; first={'display_name': '支付服务', ...`。
  - `run_traces`：两次 `read_artifact_blob` 的 `args` 分别带 `keyword=ERR_OOM_HEAP_512MB` 与 `ERR_TIMEOUT_UPSTREAM_504`（均无 `limit_lines`，走默认 40）；`succeeded.result_preview` 的 `content` 从整个 `{"display_name": "支付服务", "error_code_stats": ..., "first_line": ...` JSON 开头开始，证明返回整份原文。
  - `run_complete`：`prompt_tokens=93347, cached_tokens=36864, completion_tokens=1090, total_latency_ms=29941`（`run_traces.payload_json`，DB 复核）。
  - 真实回答仍正确逐字给出 `ERR_OOM_HEAP_512MB`（`container_mem_limit=512Mi used=511.4Mi gc_pause_ms=2418` 等）与 `ERR_TIMEOUT_UPSTREAM_504`（`attempt=3/3 elapsed_ms=2412 timeout_ms=800` 等）以及原始日志 274 行（`07-compaction-readback.png`、`report.json.phases.itops_readback_and_fork.readback_final_answer`）；用户可在 `05-artifact-modal-eval.png` / `06-artifact-modal-pointer-badge.png` 看到单行原始 JSON 与 `23,445 → 86 tokens`。
  - `report.json.phases.itops_saga_ui_compaction.compaction.badgeRows` 同样显示 `fetch_service_logs blob_4efb964a 23445 → 86 tokens` 且摘要 `lines=1`（该轮另一 blob `get_service_metrics` 1787→77 亦为 `lines=1`）。
  - **数据校正**：`111,055 / 108,224 / 574` 来自 Fork 子线程继续 `get_service_metrics(order-svc)` 的 `run_complete`（`fork-a010a9f9…`），不是回读轮；`report.json` 的 Fork 子摘要正确记录该值，但 `QA_REPORT.md` 第 71 行的括号及 `known_badcases` E 文案误把它附在回读轮，回读轮应取父线程 `f4c49fb4…` 的 `93,347 / 36,864 / 1,090`（DB `run_traces` 已核）。本复盘按正确归属引用。
- task-2 e2e case4（`blob_eb337dc5`，同一份 `fetch_service_logs` 输出）：`raw_tokens=23445`、`compressed_tokens=86`（0.37%）、DB `raw_content` 长度 65,827、含两报错码，解析对象 `line_count=274`、`lines≥250`；但 summary 由 `raw_content` 切行得 1 行；`run_complete` `prompt_tokens=93085 / completion=679 / total_latency=32466ms`（task-2 交付 note 与运行期 `/tmp/aegis-e2e-evidence/case4-compaction-readback.json` 的原始数据点）。

#### 根因链

1. `mcp_servers/it_ops_server/server.py:394-429`：`fetch_service_logs` 返回结构化 dict，明确包含逐行 `lines`（250+ 条）与已拼接多行原文 `raw_text`（`"\n".join(lines)`），并含 `line_count/error_code_stats/first_line/last_line` 等摘要字段。
2. `backend/app/core/saga/coordinator.py:443-451,477`：MCP 返回 dict 后，`observation = canonical_json(result)`。`backend/app/core/ports.py:44-47` 的 `canonical_json` 是 `json.dumps(value, ensure_ascii=False, sort_keys=True)`，没有 `indent`，JSON 字符串内的日志换行全部转义为 `\n` 两字符，整个对象成为**单行**。
3. `backend/app/core/graph/builder.py:790-793`：把 `observation` 作为 `raw_content` 传给 `compactor.compact_tool_output`；`backend/app/core/context/compactor.py:236-271` 计算 token、生成摘要并把 `raw_content` 原样写入 `artifact_blobs.raw_content`（267 行）。摘要 `build_summary`（`compactor.py:158-217`）用 `raw_text.splitlines()`，对单行 canonical JSON 得到 `total_lines=1`，`first/last` 变成整串 JSON 的两端截断，`lines=1` 的摘要本身也失去了对 274 行日志的行数语义。
4. `backend/app/core/context/compactor.py:295-337` `read_artifact_blob`：`lines = str(row[0]).splitlines()` 得到 `[整份 JSON]`（1 行，`total_lines=1`）；`keyword` 非空时按行做 `folded in line.casefold()`，唯一一行命中 → `matched_indices=[0]`、`matched_lines=[1]`；默认 `offset=0, limit=40`，`candidates[offset:offset+limit]` 选中这唯一一行，`content = "\n".join(...)` 就是完整的 65,827 字节字符串；再包装成 `json.dumps(payload)` 返回，反而再增加一层转义。因此 `keyword`、`offset_lines`、`limit_lines` 对结构化日志完全无法裁剪，每次回读全量返料。
5. 产品/模型层将其读回后的上下文直接累计：两次 keyword 回读各返回整份日志 → 回读轮 prompt 93,347 tokens；而压缩摘要/指针本身 86 tokens 的价值被回读环节抵消。task-2 与浏览器均证实该链路是确定性的工程问题，不是 LLM 偶发。

#### 最小修复方案（未修复，待用户授权）

推荐采用“**落盘原文保持多行，canonical observation 与 KV 前缀不变**”的最小改动，避免破坏 SPEC 的 KV-Cache 字节稳定与工具观测契约：

- 在 `backend/app/core/graph/builder.py:788-793` 调用压缩前，针对结构化工具结果提取人类可读多行原文作为落盘原料：优先使用 `result["raw_text"]`（`fetch_service_logs` 已提供，等于 `"\n".join(lines)`，274 行），或当 `raw_text` 缺失而 `lines` 为非空字符串列表时用 `"\n".join(lines)`；否则退回当前 `observation`。传给 `compact_tool_output(raw_content=<多行原文>)`；`outcome.observation` 仍保持 canonical JSON 用于非压缩工具观测，不改变 `ToolMessage` 的 ARTIFACT_REF 或系统前缀，`saga_steps.result_json` 也保持原始结构化结果。
- 该改动使新写入 `artifact_blobs.raw_content` 天然多行：`build_summary` 的 `lines=274`、首尾关键行、错误码统计恢复正常，`read_artifact_blob` 的 `keyword` 只匹配含关键字的日志行，按默认 `limit_lines=40` 真正只返回少量上下文；`artifact-blob-modal` 原文也变为可读多行日志。
- 兼容旧数据（可选但建议）：`read_artifact_blob` 读取到单行 canonical JSON 且能解析出 `lines` 字符串数组时，将该数组作为候选行进行 keyword 匹配与分页（或回退时至少截断 `content` 长度/提示），保证已落盘 blob 也能精确回读；该解析不应改变返回字段名。
- 若坚持只修 reader 而不改落盘格式：可在 `read_artifact_blob` 解析 `content` 内 JSON 的 `lines` 数组做过滤，同时修 `build_summary` 以识别 `lines`/`raw_text`，但 `artifact_blobs.raw_content` 与弹窗仍为单行 JSON，收益不完整，故推荐前述落盘修复 + reader 兼容兜底。
- 注意回归 Stage 2 compactor 单测对 raw_content 的预期（现有多行纯文本用例）、token 阈值判断（raw_text 23445 tokens 与 raw_text 转义差异很小，仍远超阈值，压缩比仍满足 `< 0.25`）、KV-Cache 稳定前缀不受影响（仅落盘原料变化，不写入 messages 摘要/前缀）。

#### 防回归验证建议

1. **Stage 2 compactor 单元测试**：新增/扩展现有用例，使用 `fetch_service_logs` 形状的结构化结果（含 `lines` 274 项与 `raw_text`）触发压缩，断言 `artifact_blobs.raw_content` 为新行分隔多行、`build_summary` 含 `lines=274`、`read_artifact_blob(keyword="ERR_OOM_HEAP_512MB")` 的 `total_lines=274`、`matched_lines` 只含真实匹配行（1–2 行）、`content` 长度远小于整份原文（如 `< 4096` 字节）且只包含 OOM 相关行，不同 keyword 返回不同行；默认 `limit_lines` 生效。
2. **兼容性测试**：构造旧格式单行 canonical JSON blob，断言 reader 兼容路径仍能按 `lines` 数组过滤且返回字段名不变；`total_lines` 语义正确；无 keyword 时的分页截断可用。
3. **Stage 5 e2e case4 扩展**：保留 `compressed_tokens < raw_tokens*0.25` 与两报错码断言，额外断言 `read_artifact_blob` 结果 `total_lines≥250`、`content` 长度显著小于 `raw_content`（或返回的 `line_numbers`/`matched_lines` 只有命中行），并可对 `run_complete.prompt_tokens` 设合理上界（避免把整份日志重复灌入）；真实 LLM 仍能逐字给出两错误码与 274 行。
4. **浏览器复测**：`05/06` 弹窗原文变为多行日志、`07` 回读轮 prompt/cached 明显下降、回答仍包含两错误码；`report.json` 新增/更新断言 `readback_result_preview_bytes << raw_content_bytes`。

## 3. 其余 Badcase 简表

> 以下均**未修复，等待用户授权**；QA 只记录与最小修复建议，不改源码。A（高）、B（中）、E（效率/精度）的详细复盘见第 2 节；下表列出其余独立问题以保持 Stage 5 缺陷台账完整。

| ID | 级别 | 现象与用户影响 | 证据 | 根因（简述） | 最小修复建议 | 状态 |
|---|---|---|---|---|---|---|
| C | 中 | Markdown 气泡不渲染 GFM 表格：真实 LLM 在执行记录/回滚步骤/工况阈值处输出表格，页面显示原始 `\| 步骤 \| 工具 \| 结果 \|` 与 `\|---\|---\|---\|` 竖线文本，降低可读性与演示完成度（不影响数据/工具执行） | `01-saga-rollback-chat.png`、`15-hitl-edit-toolcard-approved.png`、`16-hitl-edit-approved-final.png`、`18-hitl-reject-rollback-chat.png`；`report.json` 各 phase 的 `final_answer` 含原始表格行 | `apps/web/src/components/MarkdownMessage.tsx` 仅支持围栏代码块/标题/列表/段落，无表格块解析（文件内无 table/thead 处理）；表格语法落为普通段落文本 | 在 `MarkdownMessage.tsx` 增加受限 GFM 表格块解析（识别表头/分隔行/数据行，纯 React 节点渲染 `<table>`，不使用 `dangerouslySetInnerHTML`）；或临时在系统提示要求禁用表格改用列表（前者体验更完整，仍不新增依赖） | 未修复，待用户授权 |
| D | 低 | 知识库上传失败后，页面仍保留上一次成功上传的“上传成功/已写入 5 个知识切片/doc_id…”卡片，位于本次错误红框下方，易让用户误以为失败的非法 UTF-8 文件已上传成功 | `21-knowledge-upload-error.png`；`report.json.phases.knowledge_upload.upload_error`（错误正确为 HTTP 400 `INVALID_ARGUMENTS`，DB 0 行新增） | `packages/agent-sdk/src/store.ts:1249-1264` 上传开始只清 `error`，成功才写 `lastUpload`，失败分支仅写 `error` 与 `isUploadingKnowledge:false`，不清除旧的 `lastUpload`；`KnowledgeUploadPanel.tsx:195-235` 同时渲染 `uploadError` 与 `lastUpload` | 在 `uploadKnowledge` 开始新上传时 `set({lastUpload:null})`，或失败分支同时清 `lastUpload`；面板层也可在 `uploadError !== null` 时不渲染成功卡片（二选一，优先 store 清状态） | 未修复，待用户授权 |
| F | 低 | 种子旧版 `well_03_pressure_threshold`（10.0 MPa，id `71ee041a…`）`valid_to` 非空但 `superseded_by=NULL`；版本链 UI 与 as_of 查询正常，但审计/版本指针不完整（SPEC 9.3 未强制，不阻塞 SPEC 12） | task-2 SQL/HTTP timeline 实测（旧版 valid_from 2026-12-02T12:42:05.730769Z、valid_to 2026-12-15T12:42:05.730769Z、superseded_by NULL；新版 `3684fddb…` valid_to NULL）；浏览器 `report.json.phases.industrial_memory_bitemporal.memory_groups`；`10-memory-timeline-badges-diff.png` | `backend/app/seed/bootstrap.py:131-149` 种子仅声明两版本及 `valid_from/valid_to_days_ago`，`_INSERT_MEMORY_SQL` 未写 `superseded_by`；插入循环（`bootstrap.py:357-390`）按内容逐条 insert，未在插入现行版后回填旧版指针 | 在 bootstrap 种子事务内，插入现行版后执行 `UPDATE memories SET superseded_by=:new_id WHERE id=:old_id AND superseded_by IS NULL`（幂等）；或新增一次性迁移回填同 entity 的有效衔接版本；不要用物理删除 | 未修复，待用户授权 |

补充说明（非缺陷、纳入验收口径）：方案 A Fork 在末节点 `memory_writer` 处分叉时，父线程锚点后无新步骤，首页对比为“父线程（分叉后）节点 0/工具 0、差异 5 行 child_only”，这是“仅克隆检查点+子线程继续发送”的真实语义（`08-fork-initial.png`、`09-fork-after-child-run.png`），不是 UI 漏算；`refresh-parent` 已证明能回取父轨迹并显示 synced。`forkOrigin` 仅存在客户端内存、刷新丢失、子线程再 Fork 覆盖父快照是方案 A 已披露风险（见 Stage 4 设计/交付 note），本轮不重复列为 Bug。

## 4. 范围边界、数据状态与收口建议

### 4.1 范围边界

- **未进入 Stage 6**：未实现/未触碰 `evals/runner.py`、60 条离线评测集与 README 收尾；`POST /api/v1/evals/run` 仍返回 `503 EVAL_RUNNER_UNAVAILABLE`，前端显示“评测尚未接入”且不伪造指标（Stage 4 既有行为，本轮未改）。浏览器 7 项 DoD 不含离线评测执行。
- **未 commit / 未 tag**：Stage 5 期间未做任何 git commit、未打 `v0.5-e2e` 或其它 tag；`v0.4-frontend` 仍指向 Stage 4 提交 `bd944fb`；Stage 5 产物（`backend/tests/test_e2e_workflows.py`、`docs/stage5-evidence/`、`docs/STAGE5_REVIEW.md`）以及工程师并发改动仍在工作树，等待用户 review 与后续收口指令。
- **源码改动范围**：QA 仅编写 `backend/tests/test_e2e_workflows.py`（task-2，唯一测试文件新增）、`docs/stage5-evidence/*`（task-3 证据）与 `docs/STAGE5_REVIEW.md`（task-4 复盘）；未修改 `backend/app/`、`mcp_servers/`、`evals/`、`README*` 或锁定 API/SSE/DDL 字段名。工作树中 `packages/agent-sdk/src/types.ts`、`store.ts`、`apps/web/src/components/TraceSagaPanel.tsx`、`ChatWorkspace.tsx` 及新增 `ForkComparePanel.tsx`、`lib/forkCompare.ts` 为工程师 task-1 按用户确认的方案 A 所做的父/子轨迹对比改动；本复盘列出的缺陷均未由任何人修复，等待用户授权。
- **未新增依赖/未更换技术栈**：仍为 Stage 4 基线 React/Vite/Recharts/Zustand 与 Stage 3 FastAPI/LangGraph/PostgreSQL/Redis/MCP；Fork 采用用户拍板的方案 A（只克隆 checkpoint，不新增自动重放接口）。

### 4.2 数据库与模拟环境状态

- QA 在 task-3 后保留了全部浏览器新产生的非种子数据，交给 lead 统一清理；以下先记录清理前清单，再记录 lead 于 2026-12-17 的清理复核结果。完整清单见 `docs/stage5-evidence/cleanup-manifest.json`：
  - **14 个 `sessions`**：第 1 轮中止尝试 6 个（`9ec9a044…`、`6bf4befc…`、`fork-f9b3fc…`、`6b190f95…`、`6cf0343a…` INTERRUPTED 等审批无 steps、`57dcabf9…` INTERRUPTED 等审批且一条 `log_inspection_event EXECUTED` 未补偿）+ 第 2 轮 7 个（`d9e29ad0…`、`f4c49fb4…`、`fork-a010a9f9…`、`1999dd1b…`、`5d719592…`、`e5189cae…`、`9d512b6a…`）+ saga 复测 1 个（`f6b42995…`）；对应各表行数与 14 个 Redis `aegis:stream:<thread_id>` 均在清单中列出。
  - **2 条上传文档 / 10 个 `knowledge_chunks`**（均为 it_ops、filename `aegis-stage5-qa-knowledge.md`）：`47d98855-00d0-4a3d-bc30-ece5dc30ac04`（第 1 轮中止尝试，5 chunks）、`35bb9bf6-f144-46d6-96c6-bc1890905212`（final 证据，5 chunks）。
  - **`memories`**：浏览器线程未新增记忆（`source_thread` 为上述线程的行数 0），总数仍 4（3 条种子 + 既有旧会话 `hitl-1797428765` 对应的 `well_03_inspection_event_latest`）；3 条种子内容/有效期逐字段未变；既有旧会话 `demo-1797428704`、`hitl-1797428765` 与 2 条种子 SOP 未触碰。
  - `mcp-industrial` 在浏览器演练收尾时已 `docker restart` 复位并经真实 MCP 复核为 `OPEN/ALARM/pressure_max≈12.73 / avg 12.46 / alarm_threshold 12.0 / design_limit 15.0 / threshold_breached=true / sample_count=12`；`it_ops` `payment-svc` 复核 `replicas=4, status=DEGRADED`（补偿恢复副本基线，无配置改动）。task-4 期间未再调用/改变 MCP 或 DB 数据。
  - task-2 e2e 自建固定线程（`e2e-%`）已在各用例运行时自清理，最终 e2e-% 各表 0 行、Redis e2e 键 0；task-3 浏览器证据线程曾保留给统一清理。

**Lead 清理与最终回归复核（2026-12-17 15:01 CST，最终状态）**

- 清理前：`domains=2 / memories=4 / knowledge_documents=4 / knowledge_chunks=24 / sessions=16 / run_traces=399 / saga_transactions=16 / saga_steps=11 / artifact_blobs=16 / langgraph.checkpoints=186 / langgraph.checkpoint_blobs=306 / langgraph.checkpoint_writes=663`；Redis 仅有 2 个 `aegis:ver:*` 键（容器重启后已无 stream 键）。
- 清理动作：删除 QA 上传的 2 条 `aegis-stage5-qa-knowledge.md` 文档（级联 10 chunks）；删除既有非种子记忆 `well_03_inspection_event_latest`（`refs=0`）；删除全部 `saga_steps/saga_transactions/artifact_blobs/run_traces/sessions`；清空 `langgraph.checkpoint_writes/checkpoint_blobs/checkpoints`（保留 `checkpoint_migrations` 10 行）；清扫 `aegis:stream:*` 与 `aegis:rl:*`（实际均为 0 条，保留 `aegis:ver:*`）；随后重启 `mcp-industrial` 与 `mcp-it-ops` 复位内存态。
- 清理后：`domains=2 / memories=3 / knowledge_documents=2 / knowledge_chunks=14 / sessions=0 / run_traces=0 / saga_transactions=0 / saga_steps=0 / artifact_blobs=0 / eval_runs=0 / langgraph.checkpoints=0 / langgraph.checkpoint_blobs=0 / langgraph.checkpoint_writes=0`；Redis 仅 `aegis:ver:it_ops`、`aegis:ver:industrial_scada`。
- Lead 在容器重启后的环境独立复跑并留档：`cd backend && .venv/bin/pytest tests/test_e2e_workflows.py -v` → `4 passed in 215.37s`（exit 0，日志 `docs/stage5-evidence/backend-e2e-pytest.log`）；`cd backend && .venv/bin/pytest tests -q` → `137 passed, 10 warnings in 207.76s`（exit 0，日志 `docs/stage5-evidence/backend-full-pytest.log`）。两次运行后数据库仍为上述清理后计数（测试自清理未残留）。
- 保留种子逐项核对：`domains` = `it_ops`、`industrial_scada`；`memories` = `well_03_pressure_threshold` 两版（10.0 MPa valid_to 非空、12.0 MPa valid_to NULL）与 `well_03_max_design_limit` PERSISTENT 15.0 MPa；SOP 文档 = `it_ops_payment_oom_sop.md` 7 chunks、`industrial_scada_well_03_overpressure_sop.md` 7 chunks。种子旧版 `superseded_by=NULL` 的观察仍成立（见 Badcase F）。
- MCP 复位后真实只读探活：`mcp-industrial` well-03 = `OPEN/ALARM/pressure_max=12.73 MPa/pressure_avg=12.46 MPa/threshold_breached=true`；`mcp-it-ops` payment-svc = `replicas=4/status=DEGRADED`。backend `/api/v1/health` = HTTP 200 / `status=ok`，database/redis/it_ops/industrial_scada/seed 均正常。说明：全量 pytest 中 Stage 3 测试会再次改变模拟阀门（最后一次探活见 `THROTTLED_50`），因此 lead 在最终回归后再次重启两套 MCP，上述探活为最终复位后的真值。

### 4.3 后续建议

1. **先授权修复 A（高优先级）**，与 B 一并由工程师在 `backend/app/core/graph/builder.py` 做最小改动；这是 HITL 核心卖点与演示可信度问题，且修复面小、风险可控。
2. **E 与 D 可同批处理**：E 影响压缩回读的核心收益与 token/延迟，D 为知识库上传 UI 状态清理；C（Markdown 表格）如需最小依赖可最后处理或先在提示层约定表格禁用。
3. 每项修复均应带防回归测试（见第 2 节各案例与第 3 节表），修完统一重跑 `pytest tests/test_e2e_workflows.py -v`、`pytest tests -q`、`pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`；涉及真实写库的验收按 lead 统一清理前/后分别核对种子与数据清单。
4. 待用户确认修复范围后再按 `GIT_AND_TESTING_SOP.md` 完成 Stage 5 收口提交与 `v0.5-e2e` 标签；本轮不抢先 commit/tag，也不提前进入 Stage 6。
