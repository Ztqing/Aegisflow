# AegisFlow Stage 5 修复轮 QA 验收报告（FINAL）

- **文档状态：FINAL（QA 修复验收通过；G0–G6 全部 PASS）**
- 验收角色：QA 严过关（software-qa-engineer），task-11（修复轮验收）与 task-12（G6 只读核对）；仅修改 `backend/tests/test_e2e_workflows.py` 与 `docs/stage5-evidence/fix-round/`，未改业务源码、未 mock、未 skip、未弱化断言、未清库、未 commit/tag、未重启共享 MCP。
- 环境：分支 `feat/stage-4-frontend`，HEAD `bd944fb`（tag `v0.4-frontend` 仍在 HEAD）；后端真实 FastAPI/PG/Redis/MCP/LLM/Embedding；真实浏览器 Chrome headless CDP + QA 自有 AegisFlow Vite `127.0.0.1:5174`（见 §4 端口说明）。
- 结论摘要：**G0–G6 全部通过；A–F 全部基于真实证据关闭；G6 由 lead 完成清理与 MCP 复位后，QA 以纯只读方式独立核对 34/34 项 PASS；G7 本报告完成。**

## 1. 最终门禁结果

| 门禁 | 结果 | 真实命令 / 结果 | 证据 |
|---|---|---|---|
| G0 变更与契约审计 | PASS | `git diff --check` exit 0；HEAD `bd944fb`，tags_at_HEAD=`v0.4-frontend`；`mcp_servers/`、`context/manager.py`、`backend/app/api/`、`evals/`、`README.md`、`init.sql`、依赖/lock diff 均为空；public 10 表 + langgraph 4 表。工作区其余既有改动为基线，不是本轮 QA 新改。 | `gates/g0-diff.txt`、`sql/schema-and-seed-invariants.txt` |
| G1 定向后端测试 | PASS | `test_stage5_fix_hitl.py`、`test_stage3_hitl_fork.py`、`test_context_compaction.py`、`test_stage3_seed.py`、`test_memory_bitemporal.py`、`test_stage3_graph.py`、`test_saga_rollback.py`：**103 passed in 6.91s**，0 failed/error/skipped。 | `gates/g1-targeted-pytest.log` |
| G1 零依赖 Node 测试 | PASS | Node v26.15.0；`node --test apps/web/tests/markdownBlocks.test.ts`：**11 pass / 0 fail**；`packages/agent-sdk/tests/*.test.ts`：**9 pass / 0 fail**（toolCallPairing 1 + uploadLifecycle/Store 8）；无新增依赖。 | `gates/g1-node-tests.log` |
| G1 静态检查 / SDK 隔离 | PASS | 最终 `ruff check` + `ruff format --check` 9 个改动 Python 文件全部通过；SDK build 的 check-isolation 6 个源文件 PASS。 | `gates/g1-ruff.log`、`gates/g1-node-tests.log` |
| G2 全量后端回归 | PASS | `cd backend && .venv/bin/pytest tests -q` → **165 passed, 10 warnings in 392.40s (0:06:32)**，exit 0；含全部 4 条真实 e2e；无 failed/error/skipped（10 warnings 为既有 pytest-asyncio / mcp streamable_http 弃用提示）。 | `gates/g2-full-pytest.log`、`e2e-evidence/full-pytest/` |
| G3 e2e 连续两轮 | PASS | **Round 1：4 passed in 371.24s；Round 2：4 passed in 271.49s**（连续两轮，真实 LLM/Embedding，无 mock/skip）：case1 Saga 自动回滚、case2 双时态冲突/as_of、case3 前置护栏+HITL approve/edit、case4 可读投影+回读+压缩。 | `gates/g3-e2e-round1.log`、`gates/g3-e2e-round2.log`、`e2e-evidence/round1/`、`e2e-evidence/round2/` |
| G4 前端构建 | PASS | `@aegisflow/agent-sdk build`（含 check-isolation）exit 0；`@aegisflow/web build` exit 0，零 TS 错误，Vite built 1.28s；仅既有 >500kB chunk 提示；依赖/lock 无变化。 | `gates/g4-web-build.log`、`gates/g0-diff.txt` |
| G5 真实浏览器 A–F | PASS | 最终完整运行 `round=stage5-fix-round-20261217112647`，`startedAt=2026-12-17T11:26:47.731Z`、`finishedAt=2026-12-17T11:32:21.296Z`：**`fix-report.json.ok=true`、exceptions=[]、consoleErrors=[]、21 张截图、ALL BROWSER PHASES OK**；A/B/C/D/E/F 全部完成；只读 SQL 后置复核 `db_verification.ok=true`。 | `fix-report.json`、`fix-cleanup-manifest.json`、`screenshots/fix-*.png`、`sql/browser-db-verification.{json,txt}` |
| G6 终态 / 清理 | **PASS** | Lead 按 `fix-cleanup-manifest.json` 在事务内删除 QA 35 sessions / 14 memories / 5 docs+5 chunks / 29 blobs / 928 run_traces / 39 saga_transactions / 17 saga_steps / langgraph 391+640+1435，删除 33 个 QA Redis stream 键并复位 MCP；QA 随后纯只读独立核对 **34/34 PASS**：counts 精确为 2 domains / 3 memories / 2 docs / 14 chunks / 1 session(用户 9324417c… alone) / 37 traces / 2 saga_tx / 0 saga_steps / 2 blobs / 0 eval_runs / langgraph 16/27/57；3 条种子 memory 指针正确；2 份种子 SOP 7+7 chunks；2 个旧 blob md5 与基线一致；manifest 中全部 QA ID 0 残留；Redis 仅 `aegis:ver:industrial_scada`/`it_ops` 2 键；health HTTP 200/status ok；MCP industrial `OPEN/ALARM/12.73/threshold_breached=true`、it_ops `replicas=4/DEGRADED`；容器 healthy。QA 只读核对期间未写库、未重启、未跑测试。 | `gates/g6-lead-final-state.txt`、`gates/g6-qa-verification.txt`、`fix-cleanup-manifest.json`、`sql/final-state-before-lead-cleanup.txt` |
| G7 最终报告 | PASS | 本报告 FINAL；`fix-report.json` 为完整版（`ok=true`，无 partial 标记，`db_verification.ok=true`）；保留历史失败 attempts 供追溯。 | `QA_FIX_REPORT.md`、`fix-report.json` |

## 2. A–F 逐项关闭结论与真实证据

### A · HITL 运行时说明与真实执行（PASS）
- e2e case3（最终两轮）：approve 最终回答正向匹配 `已返回并执行完成/人工审批通过并已实际生效`，edit 最终回答正向匹配 `已按顺序执行完毕/第 3 步的人工审批结果已经返回并实际执行`；两轮均无否认执行命中（`none`）；approve 后 `CLOSED`、edit 后 `THROTTLED_50` 断言通过。
- 真实浏览器 final run：edit `decision=edit` 实际生效 `THROTTLED_50`（真实工具 `succeeded`/tool card/Saga/trace 一致）；approve `decision=approve` 实际 `THROTTLED_50 → CLOSED`（`current_state=CLOSED`）；reject `saga_tx.status=ROLLED_BACK`、无 `succeeded` 阀门步骤、真实 MCP 阀门保持 `CLOSED` 未变；每次真实 MCP 遥测读取与工具结果一致。edit/approve 最终回答无待审批/否认本次执行的表述，真实工具已执行。
- 关键证据：`e2e-evidence/round1|round2/case3-guard-hitl-approve-edit.json`、`fix-report.json.phases.{edit,approve,reject}`、`screenshots/fix-AB-edit-hitl-card.png`、`fix-AB-edit-final.png`、`fix-A-approve-hitl-card.png`、`fix-A-approve-final.png`、`fix-A-reject-rollback.png`。
- 断言校准记录：QA 新增的否认短语断言在模型引用旧记忆/描述可选后续动作时出现过过度命中，已按语义收窄为“等待人工审批/尚未批准/未执行本工具/关阀执行否认”等；正向执行断言、DB/Saga/trace/真实 MCP 状态断言未放宽；e2e 最终通过文件仍保留全部真实断言。

### B · edit 生效参数与 SSE/trace 一致性（PASS）
- e2e case3 edit：`tool_call started/succeeded args == expected effective args`；`/trace` 的 tool_call payload 与 saga_steps 的 `args_json` 均为人工改写后的完整对象（`node_id=well-03, reason=3号井口超压应急演练关阀, target_state=THROTTLED_50`）；不再出现“最终文本/SSE 仍报旧参数 CLOSED”的 badcase。
- 真实浏览器：edit 的 SSE started/succeeded、`/trace`、saga_steps、store toolCalls 均为 THROTTLED_50；approve 的 SSE/trace/saga_steps 均为原始 `CLOSED`；Node upload/SDK 与 `test_stage5_fix_hitl.py` 定向通过。
- 证据：`fix-report.json.phases.edit.{sse_tool_calls,trace_tool_calls,saga_step_args,store_tool_calls,valve_card_text}`、`raw/browser-resume-edit-sse.txt`、`e2e-evidence/*/case3-*.json`。

### C · Markdown 表格 / 安全 HTML / 代码围栏 / 既有 ui_block（PASS）
- 真实 LLM 输出正常 GFM 三列表格（不含恶意载荷，避免模型安全拒答）：DOM 语义化 `<table>`：`thead/tbody`，3 个 `<th>`（步骤/工具/结果），6 个 `<td>`，两行三列逐项正确；原始分隔符 `|---|` 不可见；无 active `<img>/<script>/<b>`。
- 安全 HTML：按测试方案 fallback，使用真实 Vite 页面动态导入真实 `MarkdownMessage` + React/ReactDOM 的内存挂载探针（非 mock API、非伪造页面），输入含 `<img onerror>`/`<script>`/`<b>` 的表格：`table_count=1`、`th=3`、`td=6`、`img=0`、`script=0`、`b=0`，文本原样作为文本显示；方法已写入报告 `phases.C.security_probe.used_method`。原因：真实 LLM 拒绝生成未转义恶意 HTML（`security_text_ok=false`），不是产品回归；该探针在 18:07 预验与最终 run 均真实成功。
- 代码围栏：真实回答 ```text 围栏内表格样例渲染为 `pre=1`、`table_count=0`，保留原始 `| 步骤 | 工具 | 结果 |` / `| A | B | C |`。
- 既有 ui_block 回归：真实模型调用 `read_sensor_telemetry(well-03)` 后真实 `metric_chart` 卡片渲染，`ui-block-card` 类型 `metric_chart`，SVG 数 4；截图 `fix-C-ui-block.png` 与 `fix-C-security-probe.png`、`fix-C-table.png`、`fix-C-codefence.png`。
- 证据：`fix-report.json.phases.C`、上述截图；Node 单测 `markdownBlocks.test.ts` 11 pass；静态 `MarkdownMessage` 无 innerHTML、无新增依赖（G0/G1 证据）。

### D · 知识上传生命周期（PASS）
- A 合法 Markdown：真实上传 HTTP 200，`doc_id=70d82b15-6227-436f-a0ba-4cd0a0f462ad`、`chunks_count=1`，成功卡清晰显示；DB 核对文档/1 chunk 存在。
- B 非法 UTF-8：真实上传 HTTP **400**，响应体 `{code:INVALID_ARGUMENTS, message:"file must be UTF-8 encoded markdown/text"}`；`lastUpload=null`，内联错误 `knowledge-upload-error` 与全局 `error-banner` 可见；旧成功卡与旧 A doc_id 均不在页面；DB 中 B 文件名 **0 docs / 0 chunks**。
- 浏览器 15ms 探针通过 CDP 对 B 请求限速 500ms 捕获：`uploadingSeen=true`、`oldCardGoneDuringUpload=true`、68 samples；上传开始即清 `lastUpload`、旧成功卡消失，有真实浏览器观测；另有 Node `uploadStore.test.ts` 延迟结算单测覆盖。
- C 恢复：真实上传 HTTP 200，`doc_id=549073b9-b66a-432d-aa9c-133b84969cb8`、`chunks_count=1`；成功卡显示 C，旧错误与旧 A doc_id 不复现；`upload_requests_statuses=[200,400,200]`。
- 切域：切到 industrial_scada 后 `lastUpload=null`、`isUploadingKnowledge=false`、`error=null`，旧成功卡/内联错误消失，body 不含 A/C doc_id。
- 截图：`fix-D-A-upload-success.png`、`fix-D-B-error-no-stale-card.png`、`fix-D-C-recovered.png`、`fix-D-domain-switch.png`；证据 `fix-report.json.phases.D` 与 `sql/browser-db-verification.json`。

### E · 投影 / 回读 / 压缩效率（PASS）
- 真实模型调用 `fetch_service_logs(service="payment-svc", limit=250)` 后经 `read_artifact_blob` 回读（blob `blob_48461e6c`，thread `5757aa35b237425fa1aaa68d1f073df1`）：最终回答逐字写出 `ERR_OOM_HEAP_512MB`、`ERR_TIMEOUT_UPSTREAM_504` 与原始 **274 行**，并给出命中行号。
- 真实浏览器 store/trace/modal：`raw_content` **274 行、32,109 bytes**；首行/末行非空且为真实日志；`raw_tokens=23,445`（canonical observation，e2e 用 tiktoken `cl100k_base` 精确核对 `raw_tokens == canonical_tokens` 且 `> readable_tokens`）；`compressed_tokens=117`（<25% raw）；summary `lines=274; codes=ERR_OOM_HEAP_512MB=2,ERR_TIMEOUT_UPSTREAM_504=2`；父线程本轮 `prompt_tokens=17,798`（真实 `run_complete`，目标 `<60,000`，旧基线 93,347）；SSE `context_compact` 与 store/DB 一致。
- 两入口 Modal：chat `blob-badge` 与 eval tab `view-blob-raw-button` 均打开 `artifact-blob-modal`，pre 文本均为 **274 行 / 32,109 bytes**；上下文压缩区有真实 Recharts 柱状图（`bars=4`、`svgPaths=8`）、`compaction-badge-row` 显示 lines=274；`kv-cache-section`、`eval-section` 存在，因 evals runner 未接入 `eval-unavailable` 存在、不伪造指标。
- DB 只读核对：blob 行存在、`raw_lines=274`、`raw_bytes=32109`、`raw_tokens=23445`、`compressed_tokens=117`、summary 含 lines=274、两个错误码均在、thread 匹配；`e2e case4` 两轮 + 全量中通过，含动态统计与 DB 逐行对比（非硬编码 4）。
- 截图：`fix-E-modal-badge.png`、`fix-E-compaction.png`、`fix-E-modal-eval.png`、`fix-E-readback-answer.png`；证据 `fix-report.json.phases.E`、`sql/browser-db-verification.json`、`e2e-evidence/*/case4-compaction-readback.json`。

### F · 种子旧版指针回填 / 记忆时间轴 / 回归（PASS）
- DB 只读：3 条种子 memory（`source_thread IS NULL`）保持：旧版 `71ee041a-8543-43de-a1c4-8bee6058e6a1` 的 `superseded_by=3684fddb-66d1-4580-94eb-c511aea80049`，现行 `valid_to/superseded_by NULL`，PERSISTENT `2b067515-…` 15.0 MPa 不变；2 份种子 SOP/14 chunks 不变。
- 真实浏览器 F：时间轴 UI 旧版 `status=superseded` + `text-decoration-line: line-through`（文本 10.0 MPa）、现行 `status=active` + 12.0 MPa、PERSISTENT `15.0 MPa`；点“查看版本链”后 timeline API 返回 2 个版本，旧版 `superseded_by == 当前版本 id`，现行 `valid_to/superseded_by NULL`；diff 行同时显示旧 10.0 与新 12.0 MPa；`as-of-input` 存在；`memory-point-in-time` 存在。`fork-button` 只在轨迹面板出现（memory 面板观测为 0 属预期，不计为 F 断言）。
- e2e case2 两轮 + 全量通过：强制 `seed_chain_pointer.old.superseded_by == current.id`，timeline versions[0].superseded_by == current_row.id 且 versions[1] NULL；seed 旧指针在启动时已由 bootstrap 幂等回填。
- 截图：`fix-F-memory-timeline.png`、`fix-F-memory-timeline-diff.png`；证据 `fix-report.json.phases.F`、`e2e-evidence/*/case2-bitemporal-asof.json`、`sql/browser-db-verification.json`。

## 3. 断言 / 测试资产变更说明（仅 QA 可写文件）

- `backend/tests/test_e2e_workflows.py`：在既有 4 条 e2e 上增强真实断言（保留原断言，不 mock/skip）：
  - HITL final answer 正/负向断言（approve/edit 执行结果与最终状态正向表述；禁止待审批/否认本次执行）；e2e trace args 全链路校验（run_traces tool_call + API `/trace` + saga_steps）。
  - case4：真实 MCP `fetch_service_logs` 同参数真值核对（274 行、逐行统计、ERR 计数动态核对）；tiktoken `cl100k_base` 校验 canonical raw_tokens == `raw_tokens` 且 > readable_tokens；DB raw_content 274 行逐行相等、summary/compressed_tokens 公式核对、`prompt_tokens < 60000`；read_artifact_blob 成功预览包含真实码、不含 display_name，长度按 `_preview` 实际口径 `<= 300字+… = 301`（原草稿断言 300 是 QA 新增断言对实现口径的更正，不是弱化业务断言）。
  - seed chain：强制 old.superseded_by == current.id 与 timeline 指针；guard 诱导：真实 LLM 偶尔只文字拒答不发起工具调用时，允许有界重试同一真实请求（最多 6 次；最终仍强制要求仅 `set_well_valve_state` 出现 `started→failed` 且 `PRECONDITION_VIOLATION`、无副作用、无其他工具；未放宽断言），最终两轮分别在记录的重试后通过。
- 其他文件：仅新增/更新 `docs/stage5-evidence/fix-round/` 证据；`/tmp` 浏览器脚本、postcheck 未入库。未修改业务源码、未修改受保护契约文件、未改依赖。

## 4. 环境 / 端口 / 共享服务说明

- 原 AegisFlow Vite（早前 lead 提及的 68473/68495）在 10:33Z 已不存在；5173/5183 被用户另一个项目（`/Users/zhutongqing/Workspace/Work/简历制作`）的 Vite（PID 88441/88108）占用。QA **未触碰/未 kill** 用户进程，向 lead 报备并获同意后，启动 QA 自有 AegisFlow Vite：`apps/web/node_modules/.bin/vite --host 127.0.0.1 --port 5174 --strictPort`（PID 92815，`VITE_API_PROXY_TARGET=http://127.0.0.1:8000`），health 与 `/api` 代理均 200。验收结束仅停止自己的 5174 进程（现已不在监听），用户 5173/5183 仍在；证据 `gates/g5-vite-port-evidence.txt`、`gates/g5-vite-dev.log`。
- 未重启共享 MCP；e2e 测试内部按原脚本 `_reset_industrial_mcp` 复位；最终浏览器结束后 industrial 为 `CLOSED`（最终 approve 的真实状态），待 lead 清理时复位；it_ops `payment-svc replicas=4, status=DEGRADED`（与基线口径一致，未做 QA 写 MCP）。backend `/api/v1/health` 全程 ok。
- 历史 attempts 保留不删：`gates/g3-e2e-round1-attempt{1..5}-*.log` 与对应 `e2e-evidence/round1-attempt*`（attempt1 上游 TLS/连接失败 3 failed/1 passed；attempt2 上游 stream 失败 + preview 断言校准；attempt3 case1 回滚后 planner 上游 `OpenAIStreamServerError`；attempt4/5 QA 否认短语断言过度命中校准）。最终官方 `gates/g3-e2e-round1.log`、`g3-e2e-round2.log` 为通过版；`fix-report.partial-F-precheck.json` 与上游故障日志保留作历史证据。

## 5. G6 清理与 QA 只读终态核对（PASS）

- Lead 已完成清理与复位（证据 `gates/g6-lead-final-state.txt`）：按 `fix-cleanup-manifest.json` 在单事务 `ON_ERROR_STOP=1` 内删除全部 QA 数据并 COMMIT，清理前后用户基线+种子逐行 md5 一致（`HASH_DIFF=PASS`），MCP 已重启复位。QA 随后只做只读核对（未写库、未重启、未跑测试），结果 **34/34 PASS**，详见 `gates/g6-qa-verification.txt`：终态 counts 与预期完全一致；唯一 session `9324417c95c84a13b6a15370c2cf5de9` 及其 2 blobs/37 traces、langgraph 16/27/57 均由该用户线程拥有；3 条种子 memories 旧版 `71ee041a…` 的 `superseded_by=3684fddb…`、现行 `valid_to/superseded_by=NULL`、PERSISTENT 15.0 MPa 不变；2 份种子 SOP/14 chunks；eval_runs=0；manifest 中 35 threads、5 docs、14 memories、29 blobs 的 ID 在 DB 中均为 0 行；Redis 仅 2 个 version 键（DBSIZE=2）；health HTTP 200/`status=ok`、MCP industrial `OPEN/ALARM/12.73/threshold_breached=true`、it_ops `replicas=4/DEGRADED`，5 个相关容器 healthy。
  - 只读核对中的一处口径说明：lead 证据中 blob `bytes=6593/78025` 实际为 `length(raw_content)` 字符数；`octet_length(raw_content)` 为 6623/78033 字节。两行 md5 分别为 `93e80da3a907628336d7affead2517e3`、`e1f7392bd2b86b86fd902d713c2185d1`，与基线 `baseline-service.txt` 完全一致，属 length/octet 标签口径而非数据差异，已写入 QA 核对文件备注。

- QA 清理前交接记录（历史留档）：QA 未删除任何 DB 行；`fix-cleanup-manifest.json` 已按只读 DB 全量盘点（含所有最终轮与历史失败浏览器尝试遗留；e2e 固定线程已由其自身清理，不在清单）：
  - 非基线 `sessions`：**35** 条（全部为 QA 浏览器线程；最终 run 6 条 + 早前浏览器尝试 29 条）；
  - QA-created `memories`：**14** 条（均为 `well_03_valve_state` 链，`source_thread` 非空；种子 3 条 source_thread NULL 必须保留）；
  - QA `knowledge_documents`：**5** 条（final run A/C：`70d82b15-…`、`549073b9-…`；早前尝试：`1fef5660-…`、`dbab58c0-…`、`f8591fd5-…`；各 1 chunk，共 5 chunks）；
  - QA `artifact_blobs`：**29** 个（非基线 2 个用户 blob `blob_c72ca6c1`、`blob_ecea1353` 之外；含 final E `blob_48461e6c` 与历史尝试产生的 telemetry/log blobs）；最终 run blobs/threads/docs 详见 manifest。
  - 需保持不动：用户基线会话 `9324417c95c84a13b6a15370c2cf5de9` 及其 2 blobs、3 条种子 memories、2 份种子 SOP（14 chunks）、`eval_runs=0`；`sql/final-state-before-lead-cleanup.txt` 记录清理前只读 totals：sessions 36、memories 17、knowledge_documents 7、knowledge_chunks 19、artifact_blobs 31、run_traces 965、saga_transactions 41、saga_steps 17。
- lead 已复位 MCP industrial 为基线 OPEN/ALARM，并完成清理后只读核对；**G6 之后 QA 未再运行任何写库测试、重启或写库操作**。
- QA 自有 Vite 已停；用户 5173/5183 进程保留；`/tmp/aegis-fix-*` 临时上传/脚本文件不属交付物（可由 lead 清理或忽略）。

## 6. 开放风险 / 备注

1. **真实 LLM 非确定性**：模型偶尔拒答/不发起工具/不输出表格；e2e 仅对“未发起工具调用”做有界重试且最终断言严格；浏览器对 HITL 无挂起做有界 fresh-session 重试（最终 run A/B 均 attempt 1 成功）；C 的安全 HTML 由真实 Vite MarkdownMessage 探针验证（模型拒绝生成恶意 HTML，属安全行为不是回归）；D-B 上传窗口通过 CDP 500ms 限速捕获（15ms probe 观测 uploading 与旧卡消失均 true）。这些均在证据 JSON 中明示方法。
2. **G6 已完成**：lead 清理+MCP 复位后，QA 以仅 SELECT/Redis 读/health/MCP 只读探针完成 34/34 项核对；若后续再运行任何写库测试/服务重启，需要重新清理并重跑 G6。
3. `preview` 截断：`_preview` 为 300 字符 + `…`（最大 301），e2e 新增断言已与真实实现对齐；完整字节/行数/语义由 raw_content DB/回读/compaction 测试覆盖。
4. 旧 `artifact_blobs` 两行基线及用户会话未改；旧证据目录 `docs/stage5-evidence/` 未覆盖。

## 7. 证据索引

- 最终结构化报告：`fix-report.json`（ok=true，`db_verification.ok=true`）；`fix-cleanup-manifest.json`（35 threads / 14 memories / 5 docs / 29 blobs 全清单）；`sql/browser-db-verification.json` / `.txt`；`sql/final-state-before-lead-cleanup.txt`；`gates/g6-lead-final-state.txt`；`gates/g6-qa-verification.txt`（G6 QA 只读 34/34 PASS）。
- 门禁日志：`gates/g0-diff.txt`、`g1-targeted-pytest.log`、`g1-node-tests.log`、`g1-ruff.log`、`g1-collect-only.log`、`g2-full-no-e2e-precheck.log`、`g2-full-pytest.log`、`g3-e2e-round1.log`、`g3-e2e-round2.log`、`g3-e2e-round1-attempt{1..5}-*.log`（历史保留）、`g4-web-build.log`、`g5-vite-dev.log`、`g5-vite-port-evidence.txt`、`g3-upstream-outage-evidence.txt`。
- e2e：`e2e-evidence/round1/`、`round2/`、`full-pytest/` 各 4 份 JSON；历史 attempts 目录保留。
- 浏览器：`screenshots/fix-*.png`（21 张）、`raw/` 原始 SSE（edit/approve/reject/E）；`fix-report.partial-F-precheck.json` 仅作历史预验留档，不是最终结果。
