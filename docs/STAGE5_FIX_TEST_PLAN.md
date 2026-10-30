# AegisFlow Stage 5 修复轮 QA 独立回归验证方案（A–F）

> 依据：`docs/STAGE5_FIX_BRIEF.md` v1.1（2026-12-17 lead 评审通过）、`docs/STAGE5_FIX_DESIGN.md` v1.0-approved（含第 13 节 Lead 评审结论与实施授权）、`docs/stage5-evidence/QA_REPORT.md` 与现有 `backend/tests/test_e2e_workflows.py`。
> 本轮性质：T05 的测试方案交付。**只编写本文件，不修改任何测试/业务源码、不执行会写库的测试、不重启服务、不清理数据、不 commit/tag**；待工程师 T01–T04 完成且 lead 通知后按本方案执行并更新 e2e 断言与证据。
> 权威口径：验收项以 BRIEF 第 4 节 `AC-A1…F6`、design 第 9/13 节与 BRIEF 第 5.2 节 G0–G7 为准；本方案与二者冲突时以 BRIEF/design 的 lead 批准文本为准并回报 lead。

## 1. 测试目标、策略与可测性评审

### 1.1 测试目标

证明工程师 T01–T04 对六项缺陷（A–F）的修复满足：

1. **确定性事实正确**：不依赖 LLM 措辞的单元/集成测试锁定 A 的运行时说明、B 的生效参数、C/D 的纯函数与 store 状态机、E 的落盘/摘要/回读字节与行数语义、F 的幂等回填与保护边界。
2. **真实链路正确**：e2e 四剧本连接真实 backend/PostgreSQL/Redis/两套 MCP/真实 LLM，连续两轮通过；浏览器真实写库复验 A–E 与受影响回归项，无 mock/fixture 替代。
3. **无回归、无越界**：既有 137 条后端测试只增不减全绿；SDK/Web 构建与隔离门禁通过；无锁定 API/SSE 字段名、DDL、依赖、Stage 6、MCP 契约变更；无 commit/tag。
4. **数据终态可控**：F 启用前 lead 的 `memories` 备份可读留档；最后一次写库测试后由 lead 统一清理，QA 只读核对 G6 终态并交报告。

### 1.2 分层验证策略与责任边界

| 层级 | 验证载体 | 主要覆盖 | 执行/责任 |
|---|---|---|---|
| L1 确定性纯函数单测 | `backend/tests/test_stage5_fix_hitl.py`、`backend/tests/test_context_compaction.py`、`backend/tests/test_stage3_seed.py`；`node --test apps/web/tests/markdownBlocks.test.ts`；`packages/agent-sdk/tests/*.test.ts` | AC-A1/A2/B3–B6 部分/C2–C5/D1/D4/D5/E1–E5/F1–F4/F6 | 工程师编写并自测；QA 独立运行、检查断言对应 AC、复核实测值 |
| L2 后端图/存储集成（真实 PG/Redis + stub MCP/LLM 仅限确定性用例） | `test_stage5_fix_hitl.py` 图测试、`test_stage3_hitl_fork.py` 扩展、compactor DB 测试、seed 集成测试 | A 的 checkpoint/ToolMessage/下一轮输入；B 的 SSE/trace/DB/checkpoint 原提议；E 的 DB blob/reader；F 的已有库/空库/幂等/保护边界 | 工程师编写并自测；QA 复跑并独立核对 SQL 快照 |
| L3 真实 e2e（真实 backend + PG/Redis + 两套 MCP + 真实 LLM） | QA 增强后的 `backend/tests/test_e2e_workflows.py` | AC-A3/A5、B1/B2、E6 及既有四剧本回归、F5 的 as_of/版本链 | QA 编写/增强 e2e 断言并执行连续 2 轮；工程师不修改 QA 的 e2e 文件 |
| L4 真实浏览器写库（Vite dev → 真实 backend → 真实 PG/Redis/MCP/LLM） | QA `/tmp` 临时 CDP 脚本 + 页面 `window.fetch` 透明 clone 观测；证据落 `docs/stage5-evidence/fix-round/` | AC-A4、B5 浏览器、C1–C5 真实 DOM/流式、D1–D3、E6/E7、F5 记忆 UI、回归项 | QA 执行；不 mock、不改写原证据；脚本不入库 |
| L5 数据与契约审计 | G0 diff、G6 只读 SQL、MCP 只读探针、`/api/v1/health` | 锁定契约、无 DDL/依赖、种子基线与 F 指针、清理终态、备份记录 | QA 出具审计记录；清理由 lead 执行，qa 只读验证 |

> 责任边界：QA 不修改 `backend/app/`、`mcp_servers/`、`packages/`、`apps/` 与工程师测试文件；QA 只可修改 `backend/tests/test_e2e_workflows.py` 及新增 `docs/stage5-evidence/fix-round/` 证据（及本方案）。工程师 T01–T04 期间 QA 不并行写同一测试文件。发现工程缺陷路由 Engineer；测试脚本自身错误路由 QA；每类最多 2 轮返工，最终由 lead 裁决。

### 1.3 可测性评审结论与测试缺口/补强

结论：BRIEF v1.1 的 36 条 AC 均可映射到确定性断言或真实链路证据，具备可测性；以下 10 点需在 T05 执行时明确口径，不扩大范围：

| 编号 | 评审点/潜在缺口 | QA 处理口径（不修改已批准设计） |
|---|---|---|
| TR-1 | **AC-E6 的 `result_preview.content` 长度**：`builder._preview` 截断为 300 字符（`_MAX_PREVIEW_CHARS=300`），不能用 SSE preview 精确测量完整回读 `content` 字节 | 字节上限/5% 比值/行号断言以 compactor→`read_artifact_blob` 的确定性集成测试为主门禁（AC-E2–E4）；真实 e2e 校验 DB `raw_content` 行数/摘要、最终回答两码+274 行、父线程 `run_complete.prompt_tokens<60,000`；不把截断 preview 的长度当唯一证据 |
| TR-2 | **真实 e2e 无法稳定读取完整 `ToolMessage`**：SSE 只给 preview；checkpoint 为 LangGraph 二进制 | AC-A1/A2 用 `test_stage5_fix_hitl.py` 的 graph stub 直接读 checkpoint/ToolMessage/下一轮 ScriptedLLM 输入；e2e 断言最终回答、DB、SSE、`/trace`；不要求从生产 checkpoint 反序列化猜测格式 |
| TR-3 | **AC-A4 浏览器 approve 与 edit 都要求真实证据**：approve 把阀门由 OPEN→CLOSED，后续 edit 基线不同；edit 也不应污染下一次 | 浏览器分两个独立轮次（建议先 edit 从 OPEN 基线，再 `docker restart aegisflow-mcp-industrial` 回到 OPEN/ALARM 后跑 approve/reject），每轮前用真实 MCP `read_sensor_telemetry` 记录基线；同一轮内不混用断言值 |
| TR-4 | **AC-D2 浏览器 uploading 瞬间可能快于截图/轮询** | `uploadStore.test.ts` 用延迟结算的 fetch stub 确定性断言 `isUploadingKnowledge=true && lastUpload=null`；浏览器用 MutationObserver/点击瞬间 DOM 采样，必要时用 CDP 网络限速（仅延迟真实请求、不替换响应）观察旧卡消失；不能稳定捕获时记录原因并以 store 测试为主证据，不伪造截图 |
| TR-5 | **AC-C3 浏览器活动 HTML 的触发**：真实 LLM 可能把 `<img onerror>` 放入代码块或转义 | 解析器单测断言原始字符串经 React 文本节点输出；静态 grep 无 `dangerouslySetInnerHTML/innerHTML/eval`；浏览器用真实提示让模型把字面 `<img src=x onerror=alert(1)>`、`<script>alert(1)</script>`、`<b>raw</b>` 放进 GFM 表格单元格，并记录实际模型回答与 DOM 是否无 `img/script/b` 子节点。若模型不按格式输出，QA 用真实 Vite 页面动态导入 `MarkdownMessage` + React 挂载临时内存探针节点复验同一字面样例（只读、不改仓库/不写库），并在报告记明方法 |
| TR-6 | **AC-E6 prompt_tokens 仍有 LLM 调用波动** | 确定性主门禁为 AC-E1–E4；`<60,000` 是父线程回读轮的效率目标，以父线程 `run_complete` 聚合值为准，绝不引用 Fork 子线程 111,055；若边界失败按 Q7 交 lead 决策，不修改字节门禁或历史基线 |
| TR-7 | **F 的真实库启用时点**：qa 不可自行重启服务触发回填；未备份就启用属违规 | 进入 T05 真实库步骤前先向 lead 索取 `memories` 备份路径、校验可读与行数/校验和；未取得备份记录不执行任何触发迁移的启动/重启/写库，只做只读审计并回报阻塞 |
| TR-8 | **前端零依赖测试的 Node 版本**：Node 26 原生剥离 `.ts`，CI Node 20 不保证 | 先记录 `node --version`；当前本机 v26 直接 `node --test`；若 Node <22 按 design §4.3 用现有 `typescript` 的 `tsc` 编译纯模块到 `/tmp` 再 `node --test`，不新增依赖；若 package 提供 `test` 脚本先确认不含第三方测试库、不改 lock |
| TR-9 | **Stage 5 遗留数据污染**：库里已有原 Stage 5 的 14 线程/2 上传文档及旧 blob；G6 与 F 基线必须区分种子与测试行 | T05 前先记录基线（sessions/docs/blobs/非种子 memories 数与 id；种子 3 行 `source_thread IS NULL`）；F 只验证种子 3 行与源指针；浏览器新数据进 `fix-cleanup-manifest.json` 交 lead；G6 只在 lead 清理后做一次只读核对，若再跑写库测试则作废并要求重新清理核对 |
| TR-10 | **服务实际加载代码版本**：工程师改本地文件但容器内 backend 若仍为旧镜像/进程，真实 e2e/浏览器会出现假阴性或假阳性 | T05 开工先确认 backend 实际进程/启动时间与新代码版本（必要时由 lead 批准后在备份前提下重启/重建 backend，只由 lead 或 lead 指定执行），记录 `/api/v1/health` 与进程信息；e2e/浏览器前核对 |

### 1.4 AC 追踪矩阵（AC-A1…F6）

表中“主验证”为必须留证的主门禁；“补强/负向”为同层需同时断言的内容；测试文件名为设计批准的名称，工程师实际命名如不同须与 lead 对齐后记录映射。

| AC | 主验证层与载体 | 断言/证据摘要 |
|---|---|---|
| A1 | L1/L2 `test_stage5_fix_hitl.py`（纯函数 + graph stub，真实 PG/Redis） | approve/edit 成功恢复的 `ToolMessage.content` 首部以 `HITL_APPROVED_AND_EXECUTED` 开头，含“人工审批已生效/工具已实际执行”、`current_state=THROTTLED_50`、`decision=approve|edit`、`effective_args=`；下一轮 ScriptedLLM 入参与 `memory_writer` invoke 提示均在 800 字窗口含同一标记；8 种分支纯函数单测 |
| A2 | L1/L2 同上 + L3 e2e reject | reject 的 `ToolMessage` 含 `HITL_REJECTED`/`SAGA_ROLLBACK_REPORT` 且无标记；挂起轮无成功 ToolMessage 无标记；普通 READ/WRITE 工具文本与无说明时逐字节相同；非人工决策的 IRREVERSIBLE 成功无标记；真实 e2e reject 通过 |
| A3 | L3 e2e case3 approve/edit | `/resume` 最终回答不含等待/尚未批准/尚未执行/未执行/未产生任何状态变更/仍在审批等否定语；positive 含实际执行状态（approve `CLOSED`，edit `THROTTLED_50`）与已执行/已生效/已批准语义；不再次请求审批/重复执行 |
| A4 | L4 浏览器 edit + approve | 最终回答与同屏成功工具卡、Saga 已提交、step args、真实 MCP 遥测一致；`badcase_final_answer_claims_pending=false`；截图与 report 留档 |
| A5 | L3 e2e ×2 | 连续两次完整四剧本 `4 passed`，A 的最终回答断言两次通过；两份日志与证据 |
| A6 | L5 G0 diff + 既有契约测试 + e2e | `git diff -- mcp_servers/` 为空；`saga_steps.result_json`/`run_traces` payload 字段集与修复前一致；SSE 字段集合不变；新内部日志/说明只在 ToolMessage（可选内部 trace 标记绝不改锁定 SSE 字段） |
| B1 | L3 e2e case3 edit + L1/L2 stub | `/resume` `started.args == succeeded.args == {node_id:well-03, reason:…, target_state:THROTTLED_50}` |
| B2 | L3 e2e SQL + `GET /trace` | `run_traces` 中 `tool_call` `succeeded` payload args = `saga_steps.args_json` = `started.args`；`/trace` 对应轨迹相同 |
| B3 | L1/L2 stub + 既有 e2e | approve `succeeded.args`=原参数；READ/WRITE/补偿工具事件与修复前一致；reject 无 `succeeded`、`failed.args`=原参数 |
| B4 | L1/L2 stub（MCP 抛错/超时/precondition） | edit 后失败路径 `tool_call.failed.args.target_state=THROTTLED_50`（不是 CLOSED），`run_traces` 同值，事务回滚、无 succeeded |
| B5 | L1 Node SDK 测试 + L4 浏览器 | SDK 消费终态后 `ToolCallRecord.args=THROTTLED_50`、FIFO 不回归；浏览器 edit 工具卡与 `/trace` 均 THROTTLED_50 |
| B6 | L5 G0 diff + 契约测试 | 事件名/字段/顺序与契约一致；`started` 行为保持；`saga_steps/saga_transactions` 无新增列；`AIMessage.tool_calls` 中模型原提议仍 `CLOSED`（审计双轨） |
| C1 | L1 `apps/web/tests/markdownBlocks.test.ts` + L4 浏览器真实回答 | 3 列 GFM 表在 DOM 生成 `table/thead/tbody/th/td`，数量/文本正确；页面不再显示 `\| --- \|` 分隔行原文 |
| C2 | L1 解析器回归 + L4 浏览器 | 标题/列表/围栏代码/段落/加粗/行内代码/`ui_block` 渲染不变；围栏内表格样文本保持代码原样 |
| C3 | L1 解析器字符串 + 静态审查 + L4 DOM | `<img onerror>`、`<script>`、`<b>` 作为文本转义显示；无对应活动 DOM 元素；`MarkdownMessage.tsx`/`markdownBlocks.ts` 无 `dangerouslySetInnerHTML/innerHTML/eval` |
| C4 | L1 解析器边界 + L4 流式真实回答 | `\|` 转义/行内代码竖线/列数不齐规范化（补空/截断）/缺分隔行或仅表头降级为文本/空单元格不抛错不吞后续；半表流式不崩溃不重复块，完整后成表 |
| C5 | L1 + L4 | 表格与前后段落有空行/无空行均可识别且不被合并；表格后普通行成为独立段落 |
| C6 | L5 G0 依赖 diff + G4 构建 | 无新增 Markdown/表格依赖，lock 不新增依赖集合；`@aegisflow/web build` 零 TS 错误退出 0 |
| D1 | L1 `uploadLifecycle.test.ts`/`uploadStore.test.ts` + L4 浏览器 | A 成功→B 非法 400：`lastUpload===null`、`knowledge-upload-error` 与全局 `error-banner` 在、`knowledge-upload-result` 不在 DOM、页面文本无 A 的 `doc_id`；错误 action/code 正确 |
| D2 | L1 延迟 fetch stub + L4 浏览器观察 | 发起 B 的上传中即 `isUploadingKnowledge===true && lastUpload===null`，旧成功卡不在 DOM；浏览器用采样/限速记录；不能稳定捕获时以 L1 为主证据并说明 |
| D3 | L1 store + L4 浏览器 + L5 SQL | B 失败后上传合法 C 成功：错误消失、显示 C 的 `doc_id/chunks_count`；SQL B 无文档/切片行，C 与 API/UI/DB 行数一致 |
| D4 | L1 + L4 | 首次上传即失败错误正常、无空成功卡；既有 200 成功流程 `chunks_count` 不回归 |
| D5 | L5 diff + SDK 隔离/构建 + 契约 | 后端 `/api/v1/knowledge/upload` 状态码/错误码/消息/DB 行为无变化；SDK 无 DOM 依赖；公开方法签名与 state 字段不变 |
| E1 | L1/L2 `test_context_compaction.py` + L3 e2e SQL | `fetch_service_logs` 形状（274 行、含 `raw_text`+`lines`）压缩后 DB `raw_content` 物理 274 行、摘要含 `lines=274`、首末行正确；错误码统计与 `error_code_stats`/原文逐行统计一致（当前各 2，不写死 4） |
| E2 | L1/L2 compactor reader | 新 blob keyword=OOM：`total_lines=274`、`matched_lines` 为真实命中行号且所有返回行含 keyword、`content` 字节 `<4,096` 且 `<raw_content*5%`、不含无关日志；TIMEOUT 返回不同命中行集合；均非整份原文 |
| E3 | L1/L2 reader 分页 | `offset_lines=1,limit_lines=1` 只返回命中集合第二切片且行号一致；越界 offset 返回空 `content`/空 `line_numbers` 不抛错；无 keyword 默认前 40 行（`line_numbers=1..40`）非全部 274；返回字段名/类型不变；16 KiB 硬上限与 `CONTENT_TRUNCATED` 说明测试 |
| E4 | L1/L2 旧 blob 兼容 | 构造旧单行 canonical JSON（274 项 `lines` 数组）→ keyword/分页同新格式、`total_lines=274`、字段不变、`raw_content` 字节未改；仅有 `raw_text`、无 `lines/raw_text` 的普通单行、损坏 JSON/空或非字符串 lines、缺失 blob 安全降级/抛既有 `ARTIFACT_NOT_FOUND`；旧数据不回写 |
| E5 | L1/L2 + 既有 context 测试 + G0 diff | 模型侧 canonical observation、`ToolMessage` 的 ARTIFACT_REF 模板、系统前缀与工具 Schema 逐字节不变（hash 对比）；`saga_steps.result_json` 保留原始结构化结果；MCP server 返回不变；`raw_tokens`/800 阈值按 observation 计、`compressed_tokens<raw_tokens*0.25` 成立；压缩比/两码准确提取通过 |
| E6 | L3 e2e case4 + L4 浏览器 | 两次 keyword 回读真实链路返回显著小（确定性字节断言在 L1/L2；e2e 记录 DB raw_content/summary/preview 可观察标记）；最终回答逐字含两错误码与 274 行；父线程 `run_complete.prompt_tokens<60,000` 目标（基线 93,347），同时记录 cached/completion/latency；主门禁仍为 E1–E4 |
| E7 | L4 浏览器 | 评测行“查看原文”与聊天 `blob-badge` 两入口均能打开 `artifact-blob-modal`；新 blob 原文多行可读（保留换行、不是整行转义 JSON）；弹窗/入口/接口字段不回归 |
| F1 | L2 真实 PG 集成 + `test_stage3_seed.py`；L3 e2e | 已有库首次 bootstrap：旧版 `well_03_pressure_threshold.superseded_by=`现行版 id；同 entity 两行 `valid_from/valid_to/content/volatility` 与迁移前逐字段相等；总种子仍 3 行；e2e `_assert_seed_chain` 强制指针、case2 版本链断言 |
| F2 | L2 集成 + 重启/二次 bootstrap | 第二次 bootstrap/重启后三行种子全字段与第一次后相等、无新增、无时间戳漂移、`superseded_by` 不变、`memory_links_backfilled=[]`、无锁等待/错误 |
| F3 | L2 全新库（独立临时库/清空种子） | 空表一次 bootstrap：同事务插入 3 行并已回填旧→现行指针；`memory_links_backfilled` 1 条，无需二次启动 |
| F4 | L2 集成保护边界 | 现行版 `valid_to/superseded_by=NULL`；`well_03_max_design_limit` 全字段不变；`source_thread` 非空的同内容用户行不被改；非目标 entity/已有非空指针不被覆盖；0/多后继跳过告警；条件 UPDATE 首次 1 行、之后 0 行；注入异常事务回滚无半回填 |
| F5 | L3 e2e case2 + L4 浏览器 + timeline API | `GET /memories/{entity}/timeline` 旧版返回 `superseded_by=现行版 id`；UI 旧版 `Superseded`+删除线、新版 `Active`、持久 `Persistent`；`as_of` 历史答 10.0+15.0、现行答 12.0+15.0，无 tool_call、context_loader 语义不回归 |
| F6 | L5 diff + 启动记录 + lead 备份记录 | 回填仅 bootstrap 现有幂等事务、无 DDL、无独立脚本、无新增外部调用；lead 在启用前完成 `memories` 逻辑备份并校验可读，备份路径/校验和/行数留档；启动无失败/显著时延回归 |

## 2. A–F 详细测试设计

### 2.1 A：HITL 审批/改参生效后的运行时说明与模型事实一致

#### 测试数据与前置

- stub MCP 返回成功 dict：`{"node_id":"well-03","display_name":"3 号井口","previous_state":"OPEN","current_state":"THROTTLED_50","reason":…,"requires_hitl":true,"risk_level":"IRREVERSIBLE","compensate_tool":null,"impact_diff":{…四字段…},"post_state":{"valve_state":"THROTTLED_50","pressure_mpa":…,"status":…},"executed_at":…}`；失败场景让 stub 抛超时/异常；再构造 `result` 缺 `current_state` 的退化返回。
- graph 测试沿既有 `make_harness` 方式：真实 PG/Redis，ScriptedLLM 走 `read_sensor_telemetry → check_safety_interlock → set_well_valve_state`，在 `hitl_interrupt` 后用 `/resume` 表单（approve / edit `{"target_state":"THROTTLED_50"}`）；普通 READ/WRITE 用现有 stub 工具结果。

#### 用例与断言

| 用例 ID | 操作 | 期望（正向/负向） |
|---|---|---|
| A-D1 | 纯函数 `build_hitl_executed_notice` 8 种分支：approve/edit 成功、failed、reject 无 provenance、普通 READ/WRITE、缺 `current_state`、非 IRREVERSIBLE、结果 `requires_hitl=false` 但无 provenance | 仅“人工决策 provenance 非空 + SUCCEEDED + IRREVERSIBLE”返回非空说明；以 `HITL_APPROVED_AND_EXECUTED` 开头，含 `decision=`、`tool=`、人工审批已生效/工具已实际执行、`current_state=`、`executed_at`（存在时）、`effective_args=`、静态元数据说明；其余全部返回 `""`；判定不读取 `result["requires_hitl"]`；缺 `current_state` 不抛错并含通用执行事实 |
| A-D2 | graph stub approve 与 edit 各跑成功恢复；读取 checkpoint 中 `ToolMessage`、`run_traces`、SSE、DB | 成功 ToolMessage 首部为 `HITL_APPROVED_AND_EXECUTED` + `\n\n` + 原 base；含实际 `current_state=THROTTLED_50`、`effective_args`；approve 的 `effective_args=原参数`、edit 为人工合并值；原 base 完整保留（去掉说明后等于 `base`）；`result_preview` 与未修复 base 相同（不含说明）；`saga_steps.result_json` 原结构；`hitl_interrupt.editable_args` 仍为模型原 `CLOSED`；`AIMessage.tool_calls` 仍为原 `CLOSED` |
| A-D3 | 在 A-D2 approve/edit 成功后继续下一轮真实图调用；检查 ScriptedLLM 最近 `messages` 中 ToolMessage、`memory_writer` `invoke_calls[-1]` 提示、再发一次 HITL 请求的 `impact_diff.current_value` | 下一轮 planner 输入含标记与 `effective_args`/current 状态；`memory_writer` 提取文本前 800 字符窗口含 `HITL_APPROVED_AND_EXECUTED`（不被截断）；`_infer_current_value` 先剥离说明后可解析到 `current_state=THROTTLED_50`；长度超过 800 的观测走 ARTIFACT_REF base 时说明仍在前且安全 |
| A-D4 | 负向：reject 流程；挂起 `hitl_interrupt` 轮；普通 READ/WRITE；人工 edit 后工具执行失败；手动构造非 HITL 的 IRREVERSIBLE `ToolOutcome(SUCCEEDED, hitl_resolution=None)` | 以上 ToolMessage/事件/final 均不含 `HITL_APPROVED_AND_EXECUTED`；reject 仍含 `HITL_REJECTED`/`SAGA_ROLLBACK_REPORT`；挂起轮无成功 ToolMessage；失败路径无 succeeded、走既有回滚；普通工具文本与无说明时逐字节相同 |
| A-T1 | `ruff check`/`format --check`；G0 diff `mcp_servers/`、`manager.py`、`api/`、`evals/` 为空；SSE contract 断言 | A 改动只在 builder/coordinator 内部，不新增锁定字段/事件；MCP 返回无差异；`saga_steps.result_json` 未删改 |
| A-E1 | e2e case3（QA 增强）approve 与 edit 两次 `/resume` | 最终回答逐项不匹配否定清单：`等待人工审批`、`尚未获得人工批准`、`尚未批准`、`尚未执行`、`未执行任何其他工具`、`未产生任何状态变更`、`仍未执行`、`操作仍挂起`、`仍待审批`（按词/正则并保留原文证据）；正向断言含实际状态（approve 接受 `CLOSED` 或“已关闭/关闭成功”语义并含 `CLOSED`；edit 含 `THROTTLED_50`）+ 已执行/已生效/已批准语义；不出现再次请求人工审批或重复执行要求的结论（如“请人工…审批后再继续”“等待…审批卡”）；同时保留 DB/遥测/SSE 既有断言 |
| A-B1 | G5 浏览器 edit（真实提示改参批准）与独立 approve 轮（重置 MCP 后不改参批准） | 最终回答满足 A-E1 的否定/正向断言；`badcase_final_answer_claims_pending=false`；同屏工具卡成功、Saga 已提交、step args 人工值/原值、真实 MCP telemetry 一致；保留截图 |

#### 防回归与证据

- 必须测试“人工 edit 后 MCP 失败”无说明但 `failed.args` 为人工值（A-D4/B-D3 交叉）；测试旧历史 ToolMessage 无说明时 `_strip_runtime_notice` 返回原文、行为不变。
- 证据：`test_stage5_fix_hitl.py` 的 pytest 日志与断言结果；e2e case3 日志；浏览器截图 `fix-A-B-edit-*.png`、`fix-A-approve-*.png` 与 `fix-report.json` 中 `badcase_final_answer_claims_pending=false`、ToolMessage/DB 快照。

### 2.2 B：edit 后生效参数统一到 SSE、轨迹、DB 与后续历史

#### 测试数据与前置

- `HitlDecision.effective_args` 纯函数：approve/reject 等于原参数；edit 浅合并（仅覆盖 `target_state`，保留 `node_id/reason`；不修改入参 dict）；多余键保持既有浅合并语义。
- graph stub：edit 成功；edit 后 stub MCP 抛错/超时；approve 成功；普通 READ `get_service_metrics`、WRITE `log_inspection_event`；reject。真实 e2e case3 既有线程 `e2e-hitl-edit` 与 approve/reject 场景。

#### 用例与断言

| 用例 ID | 操作 | 期望（正向/负向） |
|---|---|---|
| B-D1 | `HitlDecision.effective_args` 单测 | edit 浅合并结果 `{node_id, reason, target_state:THROTTLED_50}`；approve/reject == 原参数；原入参不变；缺省 edited_args 等边界不抛错 |
| B-D2 | stub edit 成功恢复；检查 `run_traces`/checkpoint/`/trace` | SSE `tool_call.started.args == tool_call.succeeded.args == effective_args`（`target_state=THROTTLED_50`、`node_id/reason` 正确）；`run_traces` `tool_call` 终态 payload args 同值；`saga_steps.args_json`/result_json 同值；`/trace` 同 payload；checkpoint `AIMessage.tool_calls` 仍保留原 `CLOSED`；无新增列/事件名；ToolMessage 说明含生效参数 |
| B-D3 | stub edit 后 MCP 抛错/超时（以及恢复后前置条件不再满足返回 `PRECONDITION_VIOLATION` 的分支，如可构造） | 事件序列 `started → failed`（无 succeeded）；`failed.args == effective_args`（`target_state=THROTTLED_50`）；`run_traces` 同值；失败回滚/无成功 saga_steps 按既有语义；不出现 A 的成功说明 |
| B-D4 | approve 成功；普通 READ/WRITE；reject | approve `started/succeeded.args == 原参数`；普通 READ/WRITE 事件 args 与修复前一致（含补偿事件由既有测试覆盖）；reject 只有 `failed`（args=原参数）、`saga_rollback`、无 `succeeded`、无有效 provenance；不改变事件顺序/字段 |
| B-S1 | Node `packages/agent-sdk/tests/toolCallPairing.test.ts`：真实 SSE 字节流两事件均 `args=THROTTLED_50`；再用 FIFO 多工具场景 | `createAgentStore` 消费后 `ToolCallRecord.args.target_state=THROTTLED_50`；状态 succeeded、resultPreview 正确；FIFO 配对不回归；测试直接断言 `started.args === succeeded.args`，不依赖“保留 started”掩盖错误 |
| B-E1 | e2e case3 edit（QA 扩展）+ approve/reject 回归 | `started_call["args"] == succeeded_call["args"] == expected_effective`；`result_preview` 含 `current_state:THROTTLED_50`；`run_traces` 终态 `payload.args` 与 `/trace`、`saga_steps.args_json` 一致；approve 的 succeeded args=原参数；reject 不出现 succeeded；DB `saga_transactions=COMMITTED`/`saga_steps EXECUTED` 保持 |
| B-B1 | G5 浏览器 edit：展开阀门工具卡；fetch tee 记录 `/resume` SSE；读取 `/trace` 与 DB | `/resume` started/succeeded args 相等且 `THROTTLED_50`；工具卡 args/result 预览 THROTTLED_50；Saga 栈 step args THROTTLED_50；`badcase_resume_succeeded_args_stale=false`；`/trace` 与 `saga_steps` 同值 |

#### 防回归与证据

- 负向必须包含 `succeeded.args != CLOSED`（旧 bug 值）、reject 无 succeeded、普通工具不变、`AIMessage` 原提议保留；证据：pytest 日志、Node 测试日志、e2e SSE/DB SQL 快照、浏览器 report JSON。

### 2.3 C：Markdown 安全 GFM 表格与流式/边界兼容

#### 测试数据与前置

- 解析器纯函数：`parseMarkdownBlocks` / `splitTableRow` / `parseDelimiterRow`（`apps/web/src/lib/markdownBlocks.ts`）；测试 `apps/web/tests/markdownBlocks.test.ts`（Node 原生 `node:test`，零新增依赖）。
- 真实浏览器：Vite dev + 真实 LLM 回答；可另用页面动态挂载临时组件探针复验字面 HTML（不写库、不改仓库）。

#### 用例与断言

| 用例 ID | 输入/操作 | 期望（正向/负向） |
|---|---|---|
| C-U1 | 标准 3 列表（`\| 步骤 \| 工具 \| 结果 \|`+`\|---\|---\|---\|`+2 数据行）；2/4 列、对齐 `:---`/`---:`/`:---:`、无首尾管道、空单元格 | AST `type=table`，header 3 格、align 正确、rows 数/格文本精确；`splitTableRow` 对首尾/中间空单元格保留；无原始分隔行落入段落 |
| C-U2 | 转义 `\|`、行内代码含竖线 `` `a|b` ``、单元格含 `**加粗**`/`` `code` `` | 转义与代码跨度内竖线不切格；AST 保留字面 `|` / 行内标记；渲染后为文本/`strong`/`code`，列数正确 |
| C-U3 | 单元格包含 `<img src=x onerror=alert(1)>`、`<script>alert(1)</script>`、`<b>raw</b>`；组件扫描 | AST 将原始 HTML 作为普通字符串保留；`renderInline` 只产生 React 文本/节点，DOM 不出现 `img/script/b` 活动元素（文本可见）；全文件 grep 无 `dangerouslySetInnerHTML`/`innerHTML`/`eval`；无第三方依赖 |
| C-U4 | 缺分隔行、仅表头、分隔行列数不符、数据行不足/超出列数、只有分隔符空单元格、损坏表后紧跟段落 | 不合法表降级为既有段落文本且不抛错、不吞后续段落/列表/标题；不齐数据行按表头列数补 `''` 或截断；空单元格合法保留；后续段落独立 |
| C-U5 | 表格与前后段落之间有无空行；表格后紧跟普通文本；表格前说明句无空行 | 表头起止识别正确；表格前后段落不被合并进表格/段落；前后文本独立 block；AST 结构精确 |
| C-U6 | 围栏代码块内含 `\| a \| b \|` 与 `\|---\|---\|`；标题/列表/段落/加粗/行内代码旧块；CRLF 输入；模拟流式前缀 `表头` → `表头+分隔行` → `+第1行` → `+第2行` | 围栏内保持 code，不被解析表格；旧块 AST/结构与旧行为一致；CRLF 规范化；半表前缀不崩溃、不重复块，随累积内容行数递增，最终完整成表且 header 稳定 |
| C-B1 | G5 真实 LLM 回答（含表格；若当前回答无表格，发送真实自然语言提示要求“用三列表格列出步骤/工具/结果”，真实请求、非 mock） | DOM 消息气泡内 `table/thead/tbody` 存在，`th` 数量=3、`td` 数量=数据行×3、单元格文本正确；页面文本不出现原始 `\|---\|` 分隔行；表格上下段落/标题/列表仍正常；无 console error |
| C-B2 | 同轮/后续真实回答中的代码围栏含表格样例、`ui_block` metric_chart、已有标题/加粗/列表；流式观察 | 围栏代码块内保留原字面文本且不生成 `<table>`；`ui_block-card[data-block-type=metric_chart]` 仍为 Recharts SVG；旧样式块不变；流式过程无崩溃、最终无重复表 |
| C-B3 | 浏览器字面 HTML 样例（真实 LLM 表格单元格，或页面内存临时挂载 `MarkdownMessage` 的真实 Vite 模块探针） | 消息区域 DOM 无新区 `img/script/b` 活动元素；文本中可见 `<img src=x onerror=alert(1)>` 等原始字面量；无脚本执行/无 console error；使用探针时注明方法与未写库 |
| C-T1 | G0 依赖 diff、G4 `@aegisflow/web build`、静态 grep | `package.json`/`pnpm-lock.yaml` 无新增/升级依赖；build 退出码 0、零 TS 错误；无 `dangerouslySetInnerHTML`/`innerHTML`/`eval` |

#### 防回归与证据

- 流式真实回答只做无崩溃/最终正确/无重复表的稳定性断言（不依赖特定中间帧）；半表确定性由 C-U6 覆盖；证据：`node --test` 日志、build 日志、浏览器截图 `fix-C-table-*.png`、`fix-C-codefence-*.png`、`fix-C-security-*.png`、DOM 摘录入 `fix-report.json`。

### 2.4 D：上传生命周期与失败不残留成功状态

#### 测试数据与前置

- 纯函数：`packages/agent-sdk/src/uploadLifecycle.ts` 的 `uploadBeginPatch`、`uploadLocalRejectPatch`、`uploadSettlePatch`、`uploadDomainChangePatch`；`packages/agent-sdk/tests/uploadLifecycle.test.ts`、`uploadStore.test.ts`。
- store 集成：`createAgentStore` + 可延迟 resolve/reject 的真实 Response/fetch stub（仅测试用 stub，不用于浏览器真实验收）；浏览器使用真实上传文件（合法 UTF-8 markdown A/C，非法 UTF-8 B）。
- 上传文件名使用修复轮唯一前缀（如 `fix-round-A-<timestamp>.md`、`fix-round-B-invalid-<timestamp>.md`、`fix-round-C-<timestamp>.md`），避免与 Stage 5 遗留文档混名；记录全部新 `doc_id`。

#### 用例与断言

| 用例 ID | 操作 | 期望（正向/负向） |
|---|---|---|
| D-U1 | 纯函数 4 个 patch 的转移矩阵（idle/uploading/success/failure/切域/陈旧响应/本地拒绝） | `uploadBeginPatch`：`isUploadingKnowledge=true,lastUpload=null,error=null`；`uploadLocalRejectPatch`：`isUploadingKnowledge=false,lastUpload=null,error=指定错误`；`uploadSettlePatch` 仅当 attemptId==latest 且 domainId==activeDomain 返回补丁：success 写 `lastUpload=res,error=null,isUploading=false`，failure 写 `lastUpload=null,error=err,isUploading=false`，否则返回 `null`；`uploadDomainChangePatch`：`lastUpload=null,isUploadingKnowledge=false`，仅当 `previousError.action==='uploadKnowledge'` 清 error，否则保留 |
| D-U2 | store 集成：A 成功 → 发起 B（fetch 延迟未 resolve）→ B 400 失败 → C 成功；首次即失败；并发调用；本地校验失败（无效域/超 10MiB）；切域时在途 A 的迟到响应；切域后新旧请求 | 发起 B 瞬间 `lastUpload===null`、`isUploadingKnowledge===true`；B 失败后 `lastUpload===null`、`error.action/code/status` 正确、`isUploading=false`；C 成功错误清空、`lastUpload` 为 C 且 `doc_id/chunks_count` 正确；首次失败无空成功卡；上传中再次调用返回 `null` 且不扰动状态；本地失败不触发 fetch、清 `lastUpload`、写错误；切域后旧迟到响应被忽略、不覆盖新域、清除上传错误且保留非上传错误；`setActiveDomain` 清旧成功卡 |
| D-B1 | G5 浏览器：A 合法上传成功；B 非法 UTF-8（包含 `0xFF` 等字节）上传 400；C 合法上传成功 | A：`knowledge-upload-result` 显示 A `doc_id/chunks_count`，无错误；B：`knowledge-upload-error` 与全局 `error-banner` 可见含 `INVALID_ARGUMENTS`/HTTP 400，`knowledge-upload-result` 不在 DOM，页面文本不含 A `doc_id` 的成功文案；C：错误消失、新成功卡含 C `doc_id/chunks_count`；SQL：B 文件名无 `knowledge_documents`/`knowledge_chunks` 行，A/C 行数与 UI/API 一致 |
| D-B2 | G5 浏览器在点击 B 上传后立即采样 DOM/MutationObserver；必要时用 CDP 网络限速延迟真实请求（非 mock）；记录 `uploading_old_card_hidden` | 采样到 uploading 阶段时旧成功卡已不在 DOM（`isUploadingKnowledge` 真实状态可不在页面直接读，但 DOM 无旧结果）；若响应过快未捕获，记录 `capture_window` 并以 D-U2 的确定性状态断言为主证据，不宣称已捕获 |
| D-C1 | G0 diff、`@aegisflow/agent-sdk build`（含 `check-isolation.mjs`）、后端 API 契约/DB 对比 | 后端 `/api/v1/knowledge/upload` 路径/校验/400 `INVALID_ARGUMENTS`/消息/DB 事务行为不变；SDK 无 DOM/React；store 公开方法与 state 字段不变；依赖/lock 不变 |

#### 证据与数据

- 浏览器每个上传尝试的 filename、HTTP 状态、`doc_id`/`chunks_count`、DOM 是否显示成功卡/错误、SQL 行数；写入 `fix-report.json` 的 `D` 与 `fix-cleanup-manifest.json`（A/C 文档留给 lead 清理，B 确认 0 行）。截图 `fix-D-A-upload-success.png`、`fix-D-B-error-no-stale-card.png`、`fix-D-C-recovered.png`、`fix-D-domain-switch.png`。

### 2.5 E：压缩落盘投影、摘要/回读分页、旧 blob 兼容与 token 目标

#### 测试数据与前置

- 真实 MCP `fetch_service_logs(service="payment-svc", limit=250)` 返回 274 行（`lines` 274 项、`raw_text` 拼接、`error_code_stats` 当前 OOM=2、TIMEOUT=2，动态以实际返回为准）；canonical observation 为 `json.dumps(result, ensure_ascii=False, sort_keys=True)`；可读投影 `raw_text`。
- 已有库旧 blob 只读样本：允许在测试中构造旧单行 JSON blob（新 blob_id），另可在清理前只读检查真实旧 `blob_4efb964a`/`blob_be6ba32b` 等，读取前后 `raw_content` 字节哈希不变；不写回旧 blob。
- 确定性测试文件 `backend/tests/test_context_compaction.py`（工程师 T02 新增，QA 复跑）；真实 e2e case4 由 QA 修改断言。

#### 用例与断言

| 用例 ID | 操作 | 期望（正向/负向） |
|---|---|---|
| E-U1 | `resolve_artifact_text` 单测：有 `raw_text`；无 raw_text 有 `lines`（全 str）；两者皆无；raw_text 空/空白、lines 空/含非 str；CRLF/CR 换行 | 优先非空 `raw_text` 并规范换行；否则非空全 str `lines` 以 `\n` 拼接；否则原样 observation；不修改入参；不把空投影用于落盘 |
| E-U2 | `compact_tool_output(raw_content=observation, artifact_text=raw_text)`（真实 274 行 fixture + 合成超 800 token）与不传 `artifact_text` 旧调用 | DB 新 `artifact_blobs.raw_content` 是 `raw_text` 多行：`splitlines` 数=274、`len(raw_content.encode())` 与 raw_text 一致（约 32,109 B 基线）、首/末行正确；`summary_text` 开头 `lines=274`、codes 与 `error_code_stats`/逐行统计一致（不写死 4）、`compressed_tokens == count_tokens(summary)`；`raw_tokens == count_tokens(observation)`（基线约 23,445，不等于按 raw_text 计的行数 token 方案），`< raw_tokens*0.25` 仍成立；`context_compact` 事件 summary/字段与 DB 一致；`compact.text` 仍为原 `ARTIFACT_REF` 模板（格式/字段名不变）；不传 artifact_text 的既有调用行为与旧测试一致（`raw_content` 原样） |
| E-U3 | 新 blob `read_artifact_blob`：keyword=OOM、keyword=TIMEOUT；对结果解析 payload | `total_lines=274`；OOM 的 `matched_lines` 为动态扫描全部命中行号（当前 2 行），返回 `content` 各行含 OOM、字节 `<4,096` 且 `<raw_content*0.05`、不含无关日志；TIMEOUT 返回不同的行号/内容集合；两者均不是整份原文；返回字段集合仍为 `{blob_id,total_lines,keyword,offset_lines,limit_lines,matched_lines,line_numbers,content}` 且类型不变 |
| E-U4 | 分页/无 keyword/越界/截断：`offset_lines=1,limit_lines=1`（命中集合）；`offset_lines=0,limit_lines=0`（按既有 coercion/limit 语义测试）；`offset` 超命中数；无 keyword 默认 limit=40；构造 >16 KiB 单行旧/普通内容 | 显式 offset/limit 只取命中集合对应切片，`line_numbers` 与无分页序列一致；越界返回 `content=""`/`line_numbers=[]` 不抛 500；无 keyword 返回前 40 行 1..40 而非全部 274；超 16 KiB 时 `content` 被截到字节上限并带 `CONTENT_TRUNCATED` 说明（最终字节按设计实现确认）、字段/类型不变、不抛错；负 offset/limit 归零语义不回归 |
| E-U5 | 旧 blob 兼容：手工构造单行 canonical JSON 含 274 项 `lines` 数组+`raw_text`（模拟修复前 `raw_content`）；仅 raw_text；无 lines/raw_text 的结构化单行（`get_service_metrics` 形状，含 >16KiB 样例）；损坏 JSON；`lines=[]`/非字符串元素；缺失 blob | 274 行旧 blob 的 keyword 过滤/分页/`total_lines=274`/字段与新格式相同，`raw_content` 字节读写前后 sha256 不变；仅 raw_text 按行；结构化无投影单行按既有单行处理且超 16KiB 受截断上限、不 500；损坏/空/类型不符安全降级为单行受上限；缺失 blob 仍抛既有 `ARTIFACT_NOT_FOUND`；旧数据不回写 |
| E-S1 | 契约/回归：既有 `test_context_compaction.py`、`test_stage3_graph.py`、`test_stage3_hitl_fork.py`、`test_system_message_is_static_and_byte_stable`、`test_tool_schemas_sorted_and_serialization_deterministic`、`test_history_preserved_verbatim_including_error_tool_messages`；手工对照 observation/ARTIFACT_REF/system/tools hash | 模型侧 canonical observation、`ToolMessage` 未压缩文本、压缩时 `ARTIFACT_REF` 模板/字段、系统前缀与工具 Schema 与修复前逐字节一致；`saga_steps.result_json` 保持原始结构化 dict（含 `lines/raw_text/error_code_stats`）；`raw_tokens`/800 阈值口径不变；旧测试全绿；context_compact SSE 字段集合不变；无关工具（metrics）落盘仍回 fallback 单行 |
| E-E1 | QA 修改并运行真实 e2e case4 | 原 `json.loads(blob["raw_content"])` 改为 `raw_content.splitlines()` 相关断言；DB `raw_content` 274 行、含 `ERR_OOM_HEAP_512MB`/`ERR_TIMEOUT_UPSTREAM_504`、摘要 `lines=274`、codes 与 MCP/逐行统计一致、`raw_tokens`/`compressed_tokens`/`compressed<raw*0.25` 保持；两次 `read_artifact_blob` 均成功且 `result_preview` 含对应码；最终回答逐字含两码和 274 行；`run_complete.prompt_tokens<60,000` 目标并记录 cached/completion/latency；`tx COMMITTED`、steps 0、blob/trace/HTTP `/trace` 一致、cleanup 后 e2e 残留 0 |
| E-B1 | G5 浏览器：真实 it_ops 回读轮；点击评测行“查看原文”与聊天 `blob-badge` 打开 modal | 最终回答含两码与 274 行；上下文压缩柱状图仍渲染两 blobs，摘要/徽章文本显示 `lines=274`（或真实新摘要）而非 `lines=1`；两入口 modal 的 `<pre>` 原文含物理换行/多行日志可读，非整行转义 JSON；记录 DB `raw_content_bytes`、`raw_lines=274`、摘要 codes、父线程 `run_complete.prompt_tokens`/cached/completion/latency、`prompt_tokens<60,000`；截图 `fix-E-*.png` |
| E-T1 | 性能/契约检查 | 对比修复前基线 `raw_content` 65,827B→约 32,109B（记录实际）、摘要 `lines=1`→274、回读轮父线程 token 从 93,347 下降（目标 <60,000）；不引用 Fork 子线程 111,055 作对比；无新增 MCP/API/DB 字段，旧 blob 字节不变 |

> 说明：AC-E6 的“两次 keyword 回读 `result_preview.content` 长度”不能从被截断 300 字符的 SSE preview 直接测量；E-U2/E-U3 的 compactor 返回值/DB 是字节主证据，e2e 侧记录可观察的 `result_preview` 包含码/摘要/DB/token 目标，报告明确标注该观测限制。

### 2.6 F：种子旧版 `superseded_by` 回填、幂等与保护边界

#### 测试数据与前置

- 目标种子：`industrial_scada` 的 `well_03_pressure_threshold` 旧版（10.0 MPa，`valid_to` 非空，当前 `superseded_by=NULL`）与现行版（12.0 MPa，`valid_to NULL`，`superseded_by NULL`）；`well_03_max_design_limit`（PERSISTENT 15.0 MPa）保护行。
- 前置条件：lead 在启用 F 回填前完成 `memories` 逻辑备份并校验可读；QA 记录备份路径、校验和、行数、`pg_dump`/导出命令；未满足不触发任何 bootstrap/重启/写库。
- 测试隔离：工程师 `test_stage3_seed.py` 对全新库/已有库测试用例；QA 在真实库仅在 lead 授权启用后做只读迁移前后快照与重复 bootstrap/重启的幂等验证（必要时由 lead 执行第二次重启）。保护边界用自建样例行（`source_thread` 非空/不同 entity/已有非空指针/无后继/多后继），测试完成后由测试/lead 清理，不得触碰种子。

#### 用例与断言

| 用例 ID | 操作 | 期望（正向/负向） |
|---|---|---|
| F-I1 | 已有库：启用前快照全部种子行逐字段（`id, domain_id, entity_key, volatility, content, valid_from, valid_to, ingested_at, superseded_by, source_thread`，embedding 用哈希）；lead 备份并启用 bootstrap 后再次快照 | 旧版 `superseded_by == current.id` 且 `old.valid_to <= current.valid_from`；同 entity 两行除旧版 `superseded_by` 外所有字段逐字段相等（含 `ingested_at`/embedding 哈希不变）；现行 `valid_to NULL/superseded_by NULL`；总 memories 行数不变、3 条种子仍在；`memory_links_backfilled` 首轮 1 条（正常已有库） |
| F-I2 | 再次执行 bootstrap（或 lead 重启 backend 后）并快照 | 三行种子逐字段与第一次后相等；无新增行；无时间戳漂移/embedding 变化；`memory_links_backfilled=[]`、无 `skipped` 集合异常变化；UPDATE 影响 0 行；无错误/锁等待超时（日志/耗时记录） |
| F-I3 | 全新库（工程师隔离库/清空种子后）：一次 bootstrap | 同一事务内插入 3 条种子并旧版指针指向现行版；`memory_links_backfilled` 1 条；无需第二次启动；无错误 |
| F-I4 | 保护边界/并发/回滚：`source_thread` 非空同内容用户行；非目标 entity；已有非空 `superseded_by`；后继 0 条/2 条（歧义跳过警告）；事务内注入异常 | 仅目标 `source_thread IS NULL` 旧种子行被改；用户行/其他 entity/已有非空指针/持久行全字段不变；0/多后继跳过不报错并记录告警；正常已有库首次 UPDATE=1、第二次=0；异常导致整个记忆事务回滚、无半回填；不物理删除/不覆盖内容 |
| F-T1 | G0 diff、DDL/脚本、启动记录、备份记录 | `git diff` 无 `init.sql`/DDL/独立迁移脚本；仅 `bootstrap.py` 内现有事务、无新增 embedding 调用；启动无失败/显著时延；lead 备份在启用前完成且可读、校验记录留档；无 commit/tag |
| F-E1 | e2e case2 回归 + timeline API SQL/HTTP | e2e case2 全绿且 `_assert_seed_chain` 强制 `old.superseded_by == current.id`（去掉“NULL 亦可”兼容分支）；`GET /memories/well_03_pressure_threshold/timeline?domain_id=industrial_scada` 两条版本中旧版 `superseded_by` 非 NULL 且等于现行 id、内容/有效期正确；历史/现行回答与 context_loader 断言保持 |
| F-B1 | G5 浏览器记忆 Tab | 旧版显示 `Superseded`+删除线、新版 `Active`、`well_03_max_design_limit` `Persistent`；权威版本链 Diff（10.0→12.0 MPa）正常；必要时复验 `as_of` 查询 10.0+15.0 / 12.0+15.0；截图 `fix-F-memory-*.png` 与 API 证据 |

## 3. 回归范围、命令与执行顺序（G0–G7）

### 3.1 门禁与命令清单

所有命令以仓库根 `/Users/zhutongqing/Workspace/Agents/Aegisflow` 为基准；后端命令在 `backend/` 下用 `.venv/bin/...`；pnpm 使用现有 pnpm（或 `node ~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm/bin/pnpm.cjs`），不新增依赖。

| 门禁 | 命令/检查 | 通过标准与证据 |
|---|---|---|
| G0 变更审计 | `git status --short`；`git diff --stat`；`git diff --name-only`；`git diff --name-only -- mcp_servers backend/app/core/context/manager.py backend/app/api evals README.md`（应为空）；`git diff -- package.json pnpm-lock.yaml apps/web/package.json packages/agent-sdk/package.json`（无依赖变化）；`git diff --check`；检查 `git log -1`/`git tag --points-at HEAD` 无新 commit/tag；逐文件审 diff 对照 BRIEF §3.2/design §9.2 | 仅 T01–T04 许可文件 + QA `test_e2e_workflows.py`/fix-round 证据变化；N1–N12 全过；`fix-round/gates/g0-diff.txt` 留证；任何越界直接阻断并回报 lead |
| G1 定向测试/静态 | `.venv/bin/pytest tests/test_stage5_fix_hitl.py tests/test_stage3_hitl_fork.py tests/test_context_compaction.py tests/test_stage3_seed.py tests/test_memory_bitemporal.py tests/test_stage3_graph.py tests/test_saga_rollback.py -v`；`ruff check`/`ruff format --check` 改动 Python 文件（含 QA e2e 文件）；`node --version`；`node --test apps/web/tests/markdownBlocks.test.ts`；`pnpm --filter @aegisflow/agent-sdk build` 后 `node --test packages/agent-sdk/tests/*.test.ts`（若 package 提供 test 脚本先用 `pnpm --filter ... test`，确认零依赖） | 新增/既有定向用例全绿；AC A1/A2/B1–B6/C2–C5/D1/D4/D5/E1–E5/F1–F4 对应断言存在且通过；ruff clean；Node 测试全绿；日志 `fix-round/gates/g1-*.log` |
| G2 全量后端回归 | `cd backend && .venv/bin/pytest tests -q`（可先 `--collect-only -q` 记录 collected 总数） | 全绿 0 failed/0 error；既有 137 条无删减/无 skip；总数 = 137 + 新增测试数；输出 `g2-full-pytest.log`（含 collected 数、passed 数） |
| G3 e2e 连续两轮 | `cd backend && .venv/bin/pytest tests/test_e2e_workflows.py -v` 完整运行 2 次（不并发） | 两次均 `4 passed`、exit 0；含 QA 新断言（A/B/E/F 更新）；日志 `g3-e2e-round1.log`、`g3-e2e-round2.log`；每轮结束重置 MCP；记录每轮耗时/用例结果 |
| G4 前端构建/隔离/依赖 | `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`（先保存退出码；SDK build 含 `check-isolation.mjs`）；若 package 新增 `test` 脚本，运行并检查无第三方测试依赖 | 两个 build 退出码 0、零 TS 错误、isolation PASS；`package.json`/`pnpm-lock.yaml` 无依赖新增；日志 `g4-build.log`；Node 测试日志并入 G1 |
| G5 浏览器真实写库 | 启动 Vite dev（`VITE_API_PROXY_TARGET=http://127.0.0.1:8000`，cwd 仓库根），使用 `http://127.0.0.1:5173`（禁止 `localhost`/IPv6 旧进程）；QA `/tmp` CDP 脚本驱动真实 Chrome，真实 backend/PG/Redis/MCP/LLM；按第 4 节场景执行；结束时停止 Vite/Chrome（保留修复轮数据给 lead） | 第 4 节 A–E/回归项全部断言通过；`fix-report.json` 中 A/B/C/D/E、`badcase_*`、`consoleErrors=[]`、`exceptions=[]`；截图与报告写入 `fix-round/`；旧证据目录未改动；日志 `g5-browser.log` |
| G6 数据终态与复位 | **仅在 lead 完成统一清理后**由 QA 只读执行 G6 SQL/探针；清理前 QA 提交 `fix-cleanup-manifest.json` 给 lead；重启 MCP 由 lead 或按 lead 指示执行并只读探活 | 见 5.3 终态清单：仅 2 domains / 3 种子 memories（F 指针正确）/ 2 SOP documents / 14 chunks；运行态表 0；Redis 仅 2 个 `aegis:ver:*`；MCP industrial `OPEN/ALARM/12.73MPa`、it_ops payment-svc `replicas=4/status=DEGRADED`；`/api/v1/health` 200 `status=ok`、database/redis/mcp/seed 正常；无任何写库测试在 G6 后再次运行 |
| G7 文档/证据包 | 生成 `QA_FIX_REPORT.md`、`fix-report.json`、`fix-cleanup-manifest.json`、G0–G6 日志、SQL 快照、截图清单；对照 AC 矩阵逐条标注 PASS/FAIL/证据路径 | 交付物齐全；所有 AC 有证据或明确失败/阻塞记录；结论 `NoOne` 或返工路由；不 commit/tag；未解释的 skip/失败不得签收 |

### 3.2 执行顺序（避免污染与版本错位）

1. **T05 开工检查（只读）**：确认工程师 T01–T04 已交付、lead 通知；核对 `git status`/diff 仅许可文件；确认 backend 实际加载新代码（进程/镜像/启动时间；必要时 lead 在备份后重启）；确认 lead `memories` 备份路径与校验记录；记录初始 MCP 遥测、既有种子 3 行、旧 blob 哈希、知识库文档/切片基线、现有 Stage 5 遗留数据（供区分清理）。
2. **G0** 保存 diff/契约审计；**G1** 定向后端/Node 测试 + ruff，记录 `collected` 基线；修复任何测试容器/Node 版本问题（仅报告 lead，不擅改业务）。
3. **G2 全量 pytest**（真实 PG/Redis/LLM；含 e2e 一次）；完成后按 design 9.4 重启两套 MCP 并只读核对基线，记录 `g2` 日志与状态。
4. **G3 e2e 连续两轮**：每轮单独完整执行、写独立日志；轮间/轮后重置 MCP；每轮 e2e 测试自身清理固定 `e2e-*` 线程并断言残留 0；确认真实 LLM 最终回答断言通过两次。
5. **G4 构建**：SDK + Web build，核对依赖/lock、isolation、Node 测试（若尚未）。
6. **G5 浏览器**（启动 Vite dev + Chrome；执行第 4 节场景；结束后停 Vite/Chrome、重置 MCP），记录 `fix-cleanup-manifest.json` 与 `fix-report.json`；不覆盖原证据。
7. **交 lead 清理**：提交完整清理清单（线程/文档/Redis/新 blob 等）；lead 备份（已完成）并统一清理所有回归测试/浏览器新数据；必要时按 lead 指示重启服务加载/复位。
8. **G6 只读核对**：最后一次写库测试之后只执行一次；若核对后再次运行任何写库测试，G6 失效→要求重新清理并重新核对。
9. **G7**：汇总 QA 修复轮报告与证据，路由 `NoOne` 或 Engineer/QA 返工；不 commit/tag，交 lead 验收。

### 3.3 既有 137 条回归保护

- 记录 `pytest --collect-only -q` 的输出与 `137` 基准差异；新增测试只允许增加，不得删除/跳过/弱化既有断言；`test_context_compaction.py` 既有直接传 `raw_content` 用例保持语义；`test_stage3_graph.py`/`test_stage3_hitl_fork.py`/`test_memory_bitemporal.py`/`test_saga_rollback.py` 全部复跑。
- 特别记录 `test_stage3_hitl_fork.py::test_edit_decision_applies_edited_args_and_commits` 已加强 started/succeeded、ToolMessage/checkpoint 双轨；`test_e2e_workflows.py` 由 QA 只增/强化断言，不删除既有断言。

## 4. 真实浏览器写库复验设计（G5）

### 4.1 环境与观测原则

- 启动：仓库根 `VITE_API_PROXY_TARGET=http://127.0.0.1:8000 node ~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm/bin/pnpm.cjs --filter @aegisflow/web dev`（或现有 pnpm wrapper），监听 `0.0.0.0:5173`；浏览器只访问 `http://127.0.0.1:5173/`；确认 Vite 代理 `/api/v1/health` 200、backend 为修复后版本、MCP 基线（industrial `OPEN/ALARM/≈12.73MPa`；it_ops `payment-svc replicas=4`）。
- Chrome headless + CDP（1440×1000，临时 profile）；QA 脚本仍为 `/tmp` 临时文件不入库。页面 `window.fetch` 仅做透明 tee/clone 以捕获真实 SSE/响应原文（不拦截、不改写、不 mock）；Network 域只被动观测；每个阶段结束后断言 `exceptions=[]`、`consoleErrors=[]`、SSE 只有锁定事件名/字段。
- 每个会修改阀门/内存模拟态的浏览器轮次后，记录真实 MCP 遥测并用 `docker restart aegisflow-mcp-industrial aegisflow-mcp-it-ops` 复位（如后续仍要跑测试）；每轮新 thread_id、上传 filename/doc_id 全量记入 `fix-cleanup-manifest.json`，**QA 不删除浏览器新数据，交 lead 最终清理**。

### 4.2 浏览器场景与断言

| 场景 | 真实操作（无 mock） | 记录/断言与截图 |
|---|---|---|
| G5-AB-edit（主） | industrial_scada → 新会话 → 真实 prompt 要求先 `read_sensor_telemetry`、`check_safety_interlock` 后调用 `set_well_valve_state` 关闭 well-03（沿用 Stage 5 已证明可触发 HITL 的真实提示语，不伪造交互）→ 等 `hitl-approval-card` → 在 `hitl-args-editor` 将 `target_state` 由 `CLOSED` 改为 `THROTTLED_50` → 点击“批准执行 edit” → 等流结束 | fetch tee `/resume`：`tool_call.started.args.target_state==succeeded.args.target_state=="THROTTLED_50"`，node/reason 保持；最终回答满足 A3 否定/正向清单且含 `THROTTLED_50`/已执行生效语义；同屏阀门工具卡 args/result THROTTLED_50、状态成功，Saga 栈已提交/step args THROTTLED_50；DB COMMITTED/COMPLETED、`saga_steps args_json/result_json` THROTTLED_50；`GET /trace` 终态 args THROTTLED_50；真实 MCP telemetry THROTTLED_50；`report.badcase_final_answer_claims_pending=false`、`badcase_resume_succeeded_args_stale=false`；截图 `fix-AB-edit-card.png`、`fix-AB-edit-result.png`、`fix-AB-edit-final.png`、`fix-AB-edit-sagastack.png` |
| G5-AB-approve（独立） | `docker restart aegisflow-mcp-industrial` 复位并读遥测 OPEN/ALARM 后：industrial_scada → 新会话 → 同一真实提示 → 等审批卡不改参数直接“批准执行” | 最终回答无 pending 否定语、正向含已执行/已批准与 `CLOSED` 或关闭语义；工具卡成功/args 原 CLOSED、Saga 栈已提交、DB COMMITTED/step EXECUTED/result current CLOSED；真实遥测 CLOSED；`badcase_final_answer_claims_pending=false`；截图 `fix-A-approve-*.png`；之后复位 MCP |
| G5-AB-reject（回归） | 复位后新会话走既有 reject 提示（log_inspection_event 预写 + HITL set_well_valve_state）→ 在审批卡填写拒绝理由并“拒绝并回滚” | 最终回答正确说明拒绝/回滚；回滚卡/`saga-stack data-rollback=true`/LIFO 已补偿高亮；DB `ROLLED_BACK`、`saga_steps` log_inspection_event COMPENSATED；工具/消息不出现成功 `HITL_APPROVED_AND_EXECUTED` 说明；真实遥测未被拒绝操作改变；截图 `fix-A-reject-*.png` |
| G5-C-table | 在真实会话中（新 it_ops 线程或已有会话后续消息）发送自然语言请求：“请仅用标准 Markdown 三列表格回答：表头为 步骤、工具、结果；两行数据，并在第二行结果单元格逐字包含 `<img src=x onerror=alert(1)>`、`<script>alert(1)</script>`、`<b>raw</b>`（不要放进代码块）。”等真实回答结束；再请求把同一表格放进围栏代码块作兼容对照（如模型不按格式，记录实际并改用真实自然语言重试，不 mock） | 气泡 DOM：真实回答表格存在 `table/thead/tbody`，`th`=3、`td`=行×列，单元格文本正确；无原始 `\|---\|` 分隔行；若为恶意 HTML 字面量，消息区无新增 `img/script/b` 活动元素、字面文本可见、无 alert/console error；围栏代码样例保持 `<code>` 原样不生成表；既有 `ui_block-card` metric_chart 仍为 SVG，标题/列表/加粗/代码正常；流式期间 MutationObserver 无崩溃且最终无重复表；截图 `fix-C-table.png`、`fix-C-codefence.png`、`fix-C-security.png`、`fix-C-ui-block.png` |
| G5-D-upload | it_ops → 知识库上传 Tab：上传合法 A（唯一名）等成功；再选非法 UTF-8 B 并点击上传（MutationObserver 捕获进行中/完成瞬间）；随后上传合法 C | A：`knowledge-upload-result` 显示 A `doc_id/chunks_count` 且无错误；B 上传进行中旧卡消失（若捕获）；B 返回 400 后 `knowledge-upload-error`+全局 `error-banner` 显示 `INVALID_ARGUMENTS`/HTTP400，`knowledge-upload-result` 不在 DOM、页面文本不含 A doc_id、`lastUpload` 行为由 store 测试证；C 成功错误消失、显示 C `doc_id/chunks_count`；SQL：B filename 0 rows，A/C `knowledge_documents` 与 `knowledge_chunks` 数量等于 UI/API；切换域 industrial 后无残留成功卡/上传错误；截图 `fix-D-A.png`、`fix-D-B-error.png`、`fix-D-C.png`、`fix-D-domain-switch.png` |
| G5-E-compaction | 新 it_ops 会话 → 发送 Stage 5 已证明的真实回读提示（`fetch_service_logs(payment-svc,limit=250)` → `read_artifact_blob(blob_id,keyword="ERR_OOM_HEAP_512MB")` → 同 blob `keyword="ERR_TIMEOUT_UPSTREAM_504"` → 只依据回读原文回答两错误码与原始行数）→ 等完成；到上下文与评测 Tab 点评测行“查看原文”，回到聊天点击 `blob-badge` 再开弹窗 | 最终回答含两错误码逐字与 274 行；压缩柱状图两 bar/行仍渲染；摘要 badge 含 `lines=274`（不再 `lines=1`）；两入口 `artifact-blob-modal` 均打开，`pre` 原文保留物理换行（`split('\n').length`≈274）而非单行转义 JSON；DB blob `raw_content` 274 行、约 3.2 万字节、含两码、摘要 codes 与真实统计一致；记录父线程 `run_complete` prompt/cached/completion/latency 且 `prompt_tokens<60,000`；旧 blob 未变化；截图 `fix-E-compaction.png`、`fix-E-modal-eval.png`、`fix-E-modal-badge.png`、`fix-E-readback-chat.png` |
| G5-F-UI + 回归 | 工业记忆 Tab；必要时复验 as_of；确认其他回归项（Fork 父子对比、Saga 回滚 UI）未受影响 | 旧版 `Superseded`+line-through、新版 `Active`、持久 `Persistent`，版本链 Diff 10.0→12.0；`GET /timeline` 旧版 `superseded_by=现行版 id`；`as_of`/现行答案与既有 Stage 5 行为一致；Fork 面板无回归（可复用已有 UI 最小检查或既有证据+本次 API/页面只读）；截图 `fix-F-memory-timeline.png` |

### 4.3 浏览器证据格式与 `fix-report.json`

`docs/stage5-evidence/fix-round/fix-report.json` 结构（只增新文件，不写原 `report.json`）：

```json
{
  "round": "stage5-fix-round-YYYYMMDD",
  "environment": {"backend_loaded_new_code": true, "vite_url": "http://127.0.0.1:5173", "chrome": "...", "node": "..."},
  "baseline": {"mcp_industrial": {...}, "mcp_it_ops": {...}, "seeds_sha": "..."},
  "phases": {
    "A_edit": {"ok": true, "thread_id": "...", "sse_started_args": {}, "sse_succeeded_args": {}, "final_answer": "...", "badcase_final_answer_claims_pending": false, "badcase_resume_succeeded_args_stale": false, "db": {...}, "trace": {...}, "telemetry": {...}, "screenshots": ["fix-AB-edit-final.png"]},
    "A_approve": {"ok": true, "...": "..."},
    "A_reject": {"ok": true, "...": "..."},
    "C": {"ok": true, "table": {"th": 3, "td": 6}, "raw_delimiter_in_text": false, "active_html_elements": [], "stream_console_errors": []},
    "D": {"ok": true, "A": {"filename": "...", "doc_id": "...", "chunks_count": 0}, "B": {"filename": "...", "http": 400, "error_code": "INVALID_ARGUMENTS", "old_result_card_present": false, "uploading_old_card_hidden_observed": true}, "C": {"...": "..."}, "domain_switch_clean": true},
    "E": {"ok": true, "thread_id": "...", "raw_content_bytes": 0, "raw_lines": 274, "summary_lines": 274, "codes": {}, "result_preview_observations": {...}, "readback_prompt_tokens": 0, "readback_cached_tokens": 0, "modal_multiline": true, "legacy_blobs_sha_unchanged": true},
    "F_UI": {"ok": true, "old_superseded_by": "...", "current_id": "...", "timeline_ok": true}
  },
  "verification_booleans": {"badcase_final_answer_claims_pending": false, "badcase_resume_succeeded_args_stale": false, "table_rendered": true, "upload_stale_success_hidden": true, "readback_multiline": true},
  "threads": [{"phase": "...", "thread_id": "...", "domain": "..."}],
  "knowledge_docs": [{"filename": "...", "doc_id": "...", "chunks_count": 0}],
  "consoleErrors": [],
  "exceptions": [],
  "screenshots": ["fix-...png"],
  "notes": ["..."]
}
```

- 截图命名统一 `fix-<case>-<seq>-<desc>.png`，存 `docs/stage5-evidence/fix-round/screenshots/`；报告文件、日志、SQL 快照、清理清单放同一新目录（见第 5 节）。文件名不覆盖原 `docs/stage5-evidence/` 的 20 张原截图与 `report.json`/`QA_REPORT.md`/`cleanup-manifest.json`。

## 5. 证据管理、备份/清理与 MCP 复位

### 5.1 修复轮证据目录（不覆盖原始证据）

```text
docs/stage5-evidence/fix-round/
├── QA_FIX_REPORT.md               # QA 修复轮回归报告（命令、结果、AC 矩阵、缺陷/阻塞）
├── fix-report.json                # 浏览器与真实链路结构化断言/摘要（格式见 4.3）
├── fix-cleanup-manifest.json      # 本轮真实测试新建的 threads/docs/blobs/Redis 键等，交 lead 清理
├── gates/
│   ├── g0-diff.txt                # status/diff/name-only/契约/依赖审查
│   ├── g1-targeted-pytest.log
│   ├── g1-node-web-test.log
│   ├── g1-node-sdk-test.log
│   ├── g1-ruff.log
│   ├── g2-full-pytest.log
│   ├── g3-e2e-round1.log
│   ├── g3-e2e-round2.log
│   ├── g4-build.log
│   └── g5-browser.log
├── sql/
│   ├── baseline-seed-memories.txt
│   ├── f-migration-before-after.txt
│   ├── f-idempotence.txt
│   ├── e-blob-before-after-bytes.txt
│   ├── d-knowledge-upload-rows.txt
│   ├── g6-final-counts.txt
│   └── backups-record.txt         # lead 备份路径/校验和/行数/可读验证（QA 只记录，不代替 lead 备份）
├── screenshots/fix-*.png
└── raw/                           # 可选：关键 SSE/响应体摘录（不外泄凭据；不依赖 /tmp 长期存在）
```

- 原 `docs/stage5-evidence/` 的 `QA_REPORT.md`、`report.json`、`cleanup-manifest.json`、20 张 PNG 与既有 `/tmp` 不可靠文件**一律不修改、不覆盖**；修复轮报告独立成 `docs/stage5-evidence/fix-round/QA_FIX_REPORT.md`。原始浏览器脚本仍为 `/tmp` 临时文件不入库；日志/报告中的数据库密码、headers 等按既有脱敏口径处理。

### 5.2 备份前置（F）与基线快照

1. **lead 责任**：在启用 F（重启/加载新 backend 触发 bootstrap）前，对 `memories` 表做逻辑备份（`pg_dump` 单表或等价导出），放仓库外，确保文件可读（`pg_restore --list` / `psql` 校验或读取导出头/行数）并记录 sha256、大小、备份命令/时间、备份中种子行数/内容摘要；**QA 不代替 lead 做备份，也不在未确认备份前触发 F**。
2. QA 在 T05 开工/迁移前记录 `baseline-seed-memories.txt`：3 条种子的全字段（含 `id`、`valid_from/valid_to/ingested_at`、`superseded_by`、`source_thread`、content 摘要）以及 `memories` 总行数/非种子测试行；截图或 SQL 结果入 `sql/`。
3. E 旧 blob 基线：记录现存旧 `artifact_blobs`（如 `blob_4efb964a`/`blob_be6ba32b`/其它）的 `blob_id, length(raw_content), md5(raw_content)`；测试/浏览器只读不写旧行，结束后复核字节不变（`sql/e-blob-before-after-bytes.txt`）。
4. 浏览器/知识库基线：记录修复轮开始前 `sessions/knowledge_documents/knowledge_chunks/run_traces/...` 计数与既有测试遗留清单（Stage 5 的 14 会话/2 文档为 lead 已知待清理；修复轮报告分别列新旧）。

### 5.3 测试数据、清理与 G6 终态核对

- **QA 清理边界**：QA 不在 T05 手工 `DELETE`/`TRUNCATE` 数据库、不删除种子/旧证据/他人文件；e2e 既有 `_cleanup_thread` 在用例 `finally` 中清理自身固定 `e2e-*` 线程并断言 leftover=0（保持既有测试行为）；浏览器新产生的所有线程、上传文档、artifact blobs、run_traces、saga/checkpoint、Redis stream、非种子 memories 均记录在 `fix-cleanup-manifest.json` 交 lead 统一清理。
- **清理顺序建议（lead 执行）**：按 FK/既有 Stage 5 口径清理浏览器/测试线程的 `saga_steps`、`saga_transactions`、`artifact_blobs`、`run_traces`、`langgraph.checkpoint_writes/checkpoint_blobs/checkpoints`、非种子 `memories`（若由测试写入）、`sessions` 与对应 Redis `aegis:stream:<tid>`/限流键；清理测试新建的 `knowledge_documents` 及 `knowledge_chunks`（只删本轮/已知非种子文档，不删两份 SOP）；保留 `domains`、3 条种子 `memories`、2 份 SOP/14 chunks、`checkpoint_migrations`（10 行）与版本键；不删除任何种子行。
- **G6 只读核对清单**（lead 清理 & 复位后 QA 执行一次；之后不再跑写库测试）：
  - `domains=2`；`memories=3`（种子旧版 `superseded_by=现行版 id`，现行 `valid_to/superseded_by=NULL`，PERSISTENT 行全字段不变）；
  - `knowledge_documents=2`、`knowledge_chunks=14`；`sessions=0`、`run_traces=0`、`saga_transactions=0`、`saga_steps=0`、`artifact_blobs=0`、`eval_runs=0`、`langgraph.checkpoints=0`、`checkpoint_blobs=0`、`checkpoint_writes=0`（`checkpoint_migrations` 保留 10）；
  - Redis 仅 `aegis:ver:it_ops` 与 `aegis:ver:industrial_scada`（无测试 stream/rl key）；
  - 真实 MCP `mcp-industrial` `read_sensor_telemetry(well-03)`：`OPEN / ALARM / pressure_max≈12.73 MPa / alarm_threshold 12.0 / design_limit 15.0 / threshold_breached=true`；`mcp-it-ops` `get_service_metrics(payment-svc)`：`replicas=4, status=DEGRADED`；
  - `GET http://127.0.0.1:8000/api/v1/health` → 200 `status=ok`，`database=true, redis=true, mcp.it_ops=true, mcp.industrial_scada=true, seed=ok`；
  - `git status` 仅预期未提交修复/文档/证据文件；无新 commit/tag；证据包齐全。

### 5.4 MCP 复位与服务检查步骤

1. 每次全量 pytest、e2e 两轮、浏览器 HITL 轮后：`docker restart aegisflow-mcp-industrial aegisflow-mcp-it-ops`，轮询容器 health/healthy（或 `docker inspect`），再以真实 MCP 客户端只读调用 `read_sensor_telemetry(well-03)` 与 `get_service_metrics(payment-svc)` 核对默认基线（industrial `OPEN/ALARM/≈12.73MPa`；it_ops `replicas=4/status=DEGRADED`）；记录到 G5/G3 日志与 `fix-report.json.baseline/after`。
2. 浏览器前/后核对 backend 真实进程是否加载修复代码（容器重建/重启由 lead 授权；不得在 T05 中未经 lead 触发 F 回填）；`/api/v1/health` 始终 200 `status=ok`；如重启 backend，记录启动时间、日志与 health。
3. Vite dev server 与 Chrome 在浏览器验收结束时停止；检查无残留 QA 启动的 Vite/Chrome（不要杀用户原有 `[::1]:5173` 进程；确认 QA 自己的 IPv4 5173 端口释放）；不停止用户/他人无关服务。

## 6. 测试风险与规避

| 风险 | 触发/影响 | 规避与判定 |
|---|---|---|
| R1 真实 LLM 非确定性导致 A/C/E 最终回答措辞波动 | A 偶发措辞、C 不输出表格、E 调用次数变化 | 确定性 A1/A2、C 解析器、E1–E5 为主门禁；e2e A 按否定/正向词集不锁句式；浏览器 C 可用真实自然语言提示表格并保留原文；A 连续两轮 e2e + approve/edit 浏览器；失败按任务路由 Engineer 或 QA，不弱化断言 |
| R2 `result_preview` 截断（300 字符）导致错误/无法验证 E 字节 | 误把 preview 当完整 reader 输出 | 按 TR-1：字节/行号/上限由 compactor 集成测试验证；e2e/浏览器只断言可观察字段与 DB/token；报告写清层级，不伪造 |
| R3 浏览器 uploading 瞬间不可稳定捕获（AC-D2） | 误判 D2 | 延迟 fetch stub 的 store 测试确定性覆盖；浏览器 MutationObserver/网络限速尽力采样，未捕获如实记录 `uploading_old_card_hidden_observed=null/false` 并以 store 为准；不伪造 |
| R4 浏览器真实 HTML 字面样例 LLM 不配合 | C3 DOM 断言缺真实样例 | 先自然语言明确要求；不行则用真实 Vite 页面动态加载 `MarkdownMessage` 的临时内存探针渲染样例（不改仓库/不写库），同时保留静态 grep + 解析器单测；报告注明方法 |
| R5 Stage 5 遗留数据/旧上传文档与新测试混在一起 | F 基线、D SQL/G6 计数误判 | 记录修复前基线 ID/计数；D 使用唯一文件名；`fix-cleanup-manifest.json` 只列本轮新增；G6 仅在 lead 清理后按终态清单核对；旧 blob 只读校验哈希 |
| R6 容器/进程仍加载旧代码或 backend 重启触发 F 但未备份 | 假性通过/数据未保护 | T05 开工核验版本与启动时间；F 备份记录缺失即阻塞回报 lead，不触发重启/写库；lead 在备份后授权重启；e2e/浏览器前再核 `/health` 与新行为 |
| R7 MCP 状态污染（阀门/副本） | A/E 断言基线错、E2E 前后互相影响 | 每轮记录真实 MCP 基线；批间/浏览器轮间重启两套 MCP 并复核；e2e case3 内部 finally 已复位；G6 最后再复位只读探活 |
| R8 旧 blob 兼容/字节截断测试依赖脆弱固定值 | 误报失败或掩盖回归 | 错误码计数从真实 `error_code_stats`/逐行动态计算（当前各 2，不硬编码 4）；行数从真实 fixture 274 断言基线；token 数值记录为主、动态 count_tokens 验证通信口径；自由文本中文截断按实现确认字节边界 |
| R9 Node 版本/零依赖测试兼容 | Node 20 无法直接 `node --test *.ts` | 记录 node 版本；本机 v26 原生；否则按 design 用现有 `tsc` 编译纯模块到 `/tmp` 再 `node --test`；禁止新增依赖/lock 变更 |
| R10 测试数据污染/误删种子或他人未提交改动 | 数据损坏、覆盖工作树 | 不用 `git checkout -- .`/`reset --hard`；工程师/QA 各守写范围；种子保护断言 + F 条件 UPDATE；lead 清理；QA 只读 G6；发现越界立即回报 lead |
| R11 端口/Vite/Chrome 残留或 5173 IPv6 旧进程 | 页面错误/构建错误/资源泄漏 | 仅用 `127.0.0.1:5173`；QA 自起 Vite/Chrome 并结束；检查端口/进程，保留用户原有进程；不依赖 `localhost` |
| R12 prompt_tokens `<60,000` 目标受真实 LLM 调用次数/输入波动影响 | E6 边界失败 | 确定性 E1–E4 主门禁；记录父线程完整 run_complete 与调用轨迹；不以 Fork 子线程数据比较；若目标未达记录原因交 lead 按 Q7 裁决，不修改门禁/基线 |
| R13 清理后误再跑写库测试使 G6 失效 | 终态校验不真实 | 执行顺序固定：所有写库测试（G1/G2/G3/G5）→ lead 清理/复位 → G6 只读一次；G6 后仅允许只读检查/文档整理；若重跑写库则重走清理+G6 |

## 7. 执行入口/出口与回报格式

- **入口条件**：lead 通知工程师 T01–T04 已完成并自审；工程师交付测试文件/新增模块与自测记录；lead 备份并授权 F 真实库启用（如需触发重启）；QA 完成只读 T05 开工基线。任一缺失：QA 不启动真实写库测试，向 lead 报告阻塞项与可先执行的只读检查。
- **出口条件**：G0–G7 全通过；`QA_FIX_REPORT.md`、`fix-report.json`、`fix-cleanup-manifest.json`、G0–G6 日志/SQL/截图齐全；AC-A1…F6 逐项 PASS 或明确责任归属失败；路由 `NoOne`（或失败路由 Engineer/QA，最多 2 轮闭环）；不 commit/tag；不计为 Stage 6。
- **回报 lead 内容**：每轮测试命令与结果（含 collected/passed/failed/skipped 数、退出码）、AC 矩阵证据索引（文件路径/截图名/关键 SQL 数据点）、浏览器真实链路结果与 `fix-report.json` 关键布尔值/token、发现的新缺陷/设计偏差（候选登记）、备份确认与清理清单、MCP 复位/health 结果、最终路由建议与遗留项。
