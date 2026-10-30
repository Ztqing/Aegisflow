模式：PRD（完整）｜Language：中文（简体）

# AegisFlow Stage 5 缺陷修复变更说明书（aegisflow_stage5_fix）

## 1 项目信息、修订记录与背景目标

### 1.1 项目信息

| 字段 | 内容 |
|---|---|
| 项目名称 | `aegisflow_stage5_fix`（AegisFlow Stage 5 验收缺陷治理） |
| 文档状态 | v1.1，lead 评审通过版（2026-12-17），作为实现、QA 回归与 lead 验收的上游依据 |
| 基线 | 分支 `feat/stage-4-frontend`，提交 `bd944fb`；工作树含 Stage 5 验收改动与工程师方案 A 父/子轨迹对比等未提交文件 |
| 产物路径 | `docs/STAGE5_FIX_BRIEF.md`（产品经理唯一可写文件） |
| 需求复述 | 对 Stage 5 真实端到端与浏览器验收复盘发现的 6 项缺陷（A–F）执行正式变更管理：产品经理先冻结范围、优先级与验收口径，架构师据此完成技术设计与任务分解，lead 评审，工程师实现，QA 回归；不进入 Stage 6，不 commit/tag。 |

### 1.2 修订记录

| 版本 | 日期 | 修订人 | 变更内容 | 审批 |
|---|---|---|---|---|
| v1.0 | 2026-12-17 | 许清楚（产品经理） | 首次发布：登记 A–F 六项缺陷，冻结优先级、范围、验收口径、回归门禁、RACI 与开放问题 | lead 评审通过（2026-12-17） |
| v1.1 | 2026-12-17 | 许清楚（产品经理） | 采纳 lead 评审决议：Q6 的 token 计费与投影口径；修正 AC-E1 错误码计数口径（不写死）；写入 lead 批准的允许新增文件与无依赖 Node 原生测试；Q1 旧单行 prettify 本轮不做、列为候选；Q7 目标 `<60,000` 且以确定性字节/行数断言为主门禁；F 由 bootstrap 幂等事务回填且 lead 启用前备份 `memories` | lead 评审通过（2026-12-17） |

后续任何范围、优先级或验收口径的变更，均须由 lead 批准并在本表追加版本；未经批准的临时增项一律登记为候选需求，不进入本轮实现。

### 1.3 背景与证据基线

Stage 5 的验收目标已达成：真实链路 e2e 四剧本连续两轮 4/4 通过（171.28s、177.80s），全量回归 137 passed，浏览器真实写库 7 项 DoD 全部 PASS（6 个阶段 `ok=true`、20 张截图、无 console error），lead 清理后独立复跑仍为 e2e 4/4、全量 137 passed。验收同时稳定复现 6 项缺陷，证据索引如下：

| 来源 | 位置 | 关键基线数据 |
|---|---|---|
| 复盘报告 | `docs/STAGE5_REVIEW.md` | A/B/E 的根因链与最小修复建议；C/D/F 简表；范围边界与数据状态 |
| QA 浏览器报告 | `docs/stage5-evidence/QA_REPORT.md`、`report.json` | edit 线程 `e5189cae…` / tx `5f7126c2…`；回读线程 `f4c49fb4…`；上传 `doc_id=35bb9bf6…`；20 张截图 |
| e2e 记录 | `docs/stage5-evidence/backend-e2e-pytest.log`、`backend-full-pytest.log` | 最终独立复跑 4 passed in 215.37s；137 passed in 207.76s |
| 强制验收规范 | `docs/SPEC.md` 第 9.3、10、12 节 Phase 5；`docs/WORKFLOW.md` Stage 5 | 4 个端到端用例；种子记忆定义；双时态、HITL、压缩回读与前端行为契约 |
| 工程规范 | `AGENTS.md`、`docs/CODING_STANDARDS.md`、`docs/GIT_AND_TESTING_SOP.md`、`docs/ADR.md` | 架构红线、错误码、测试金字塔、门禁与提交策略 |

数据口径校正（验收引用以此为准）：回读轮 token 取父线程 `f4c49fb4…` 的 `run_complete`，为 `prompt=93,347 / cached=36,864 / completion=1,090 / latency=29,941ms`；`QA_REPORT.md` 第 71 行与 `report.json.known_badcases` 中 E 引用的 `111,055 / 108,224 / 574` 属于 Fork 子线程继续 `get_service_metrics` 的轮次，不得作为 E 的修复前后对比基线。e2e 回读轮对应 `prompt=93,085 / completion=679 / latency=32,466ms`。

### 1.4 变更目标（Product Goals，三项正交且分别可度量）

| 目标 | 度量 |
|---|---|
| G1 事实一致性：人工决策生效后的系统事实在模型回答、SSE、持久化轨迹与数据库之间保持一致 | A、B 的全部确定性断言与真实链路断言通过；edit 后任一出口的参数均等于人工生效参数；approve/edit 最终回答不再声称待审批或未执行 |
| G2 回读效率与界面可靠性：压缩回读兑现“按行精确返回”，关键前端交互不产生错误状态与误导残留 | E 的 keyword 回读结果长度、命中行与 `offset/limit` 生效；回读轮 prompt_tokens 较基线显著下降；C 表格安全渲染；D 失败后不残留旧成功卡 |
| G3 变更可控与数据洁净：修复全程不改锁定契约、不改表结构、不越界进入 Stage 6，最终数据回到种子基线且指针完整 | 契约/DDL 零变更检查通过；回归门禁全部通过；最终库计数与 MCP 复位清单逐项匹配；种子旧版 `superseded_by` 指向现行版且重启幂等 |

### 1.5 用户故事

1. 作为一线操作员，我希望批准或改参执行后最终回答准确说明“已按人工生效参数执行、当前状态为何”，以便确认高危操作的结果，不重复审批或重复下发。
2. 作为外部系统消费方或审计人员，我希望 SSE 终态事件与 `run_traces` 记录的 `args` 是实际执行的参数，以便回放、审计与二次集成不出现“记录了错误阀门状态”的风险。
3. 作为值守工程师，我希望长日志压缩后回读时能按关键字只拿命中行并可用 `offset/limit` 翻页，以便控制 token 成本与延迟且不挤占上下文窗口。
4. 作为使用 Web 控制台的值班人员，我希望回答中的表格可读、知识库上传失败时不再显示上一次成功卡片，以便正确判读执行记录并判断本次上传结果。
5. 作为平台维护者，我希望种子版本链审计指针完整且重复启动不产生副作用，以便版本链、`as_of` 查询与审计工具依赖同一份一致数据。

## 2 缺陷登记表

### 2.1 优先级定义

| 优先级 | 判定标准 | 本轮处理策略 |
|---|---|---|
| P0 | 事实与安全相关误导：系统已执行的高危操作被模型回答否认，或可能导致重复审批/重复下发、审计失真 | 本轮必须修复并作为首要验收项，未通过则整轮不接受 |
| P1 | 契约/审计正确性、核心机制收益退化或主要用户界面可读性问题：不直接造成数据错误，但影响外部消费、核心价值或验收完成度 | 本轮必须修复，纳入同一验收门禁 |
| P2 | 低频误导或数据卫生类缺陷：影响较小、风险低，但会产生误解或长期审计瑕疵 | 本轮一并修复，保持台账清零 |

复盘级别与产品优先级映射：复盘“高”对应 P0；复盘“中”与“效率/回读精度 Badcase”对应 P1；复盘“低/提示”对应 P2。六项全部纳入本轮。

### 2.2 缺陷台账

| ID | 现象 | 受影响角色与业务影响 | 复盘级别 | 产品优先级 | 本轮纳入 |
|---|---|---|---|---|---|
| A | HITL approve/edit 后执行、DB、遥测均为成功（`COMMITTED`、step `EXECUTED`、真实阀门状态已变），但模型最终回答仍称“等待人工审批／尚未获得人工批准／未执行／未产生任何状态变更”。根因：`set_well_valve_state` 成功返回体仍固定携带 `requires_hitl=true`、`risk_level`、`impact_diff` 等静态审批元数据，`_finish_tool_call` 未向模型上下文补充人工决策已生效的确定性语义。 | 审批人、一线操作员、演示与验收人员、自动化消费方。同一屏回答与工具卡、Saga 栈、遥测直接矛盾，用户可能重复审批或重复下发高危关阀/限流操作；最终回答与 `sessions`/`saga_transactions` 事实不一致，属安全相关误导，直接覆盖 Stage 5 核心 HITL 卖点。 | 高 | **P0** | 是 |
| B | `decision=edit` 后实际执行、`tool_call.started.args`、`saga_steps.args_json/result_json`、遥测均为人工值 `THROTTLED_50`，但同轮 `/resume` 的 `tool_call.succeeded.args` 与写入 `run_traces` 的终态事件回退为模型原参数 `CLOSED`。根因：`effective_args` 仅传给 started，`_finish_tool_call._emit_final` 固定使用 pending call 的原始 `args`。Web 因 store 终态配对保留 started 参数而显示正确，掩盖缺陷。 | 直接订阅 SSE 的 SDK 使用方、第三方客户端、审计与回放系统；高危阀门操作的审计轨迹记录了“已执行 CLOSED”而非实际 THROTTLED_50，造成审计失真与集成风险。 | 中 | **P1** | 是 |
| C | 回答中的 GFM 表格不渲染，页面显示原始 `\| 步骤 \| 工具 \| 结果 \|` 与 `\|---\|---\|---\|` 竖线文本（`01`/`15`/`16`/`18` 均可见）。根因：`MarkdownMessage.tsx` 无表格块解析。 | 使用控制台的值守/运维人员、演示与评审人员。真实回答中的执行步骤、回滚链、阈值对比以表格表达时不可读，降低故障处置时信息提取效率与验收完成度；不影响工具执行和数据。 | 中 | **P1** | 是 |
| D | 知识库上传非法 UTF-8 文件返回 HTTP 400 `INVALID_ARGUMENTS` 且 DB 无新增，但页面错误红框下方仍保留上次成功上传的“上传成功／已写入 5 个切片／doc_id: 35bb9bf6…”卡片。根因：`uploadKnowledge` 上传开始只清 `error`，失败分支不清 `lastUpload`。 | 知识库管理员、上传操作者。失败文件与旧成功卡片同屏，易误判本次非法文件已上传成功，产生错误的知识库内容假设与重复上传。 | 低 | **P2** | 是 |
| E | `fetch_service_logs` 的 274 行结构化结果以单行 canonical JSON 落入 `artifact_blobs.raw_content`（65,827 字节），摘要 `lines=1`；`read_artifact_blob(keyword)` 命中唯一行后默认返回整份约 65KB 原文，`offset_lines/limit_lines` 失效。回读轮 prompt_tokens 达 93,347（约 saga 单轮 25,505 的 3.7 倍）。压缩比 23,445→86 tokens 与两报错码提取本身通过。 | 使用压缩上下文与长日志的运维对话、平台成本与延迟负责人。核心上下文优化机制的收益被回读抵销，两次关键词回读重复灌入整份原文，推高 token 成本、延迟并逼近上下文窗口上限；原文弹窗为一整行转义 JSON，可排查性差。 | 效率/精度 Badcase | **P1** | 是 |
| F | 种子旧版 `well_03_pressure_threshold`（10.0 MPa，id `71ee041a…`）`valid_to` 非空但 `superseded_by=NULL`，新版 `3684fddb…` 为现行版。根因：`bootstrap.py` 种子未写 `superseded_by`，插入现行版后未回填旧版指针。 | 审计/合规人员、版本链与历史查询工具的消费方、平台维护者。SPEC 9.3 未强制，UI 版本链与 `as_of` 查询当前正常；但双时态版本指针链不完整，依赖 `superseded_by` 做审计、导出或兼容更新的工具会得到断链结论。 | 低 | **P2** | 是 |

### 2.3 非缺陷观察（不进入缺陷台账，不计入本轮验收）

- 方案 A Fork 在末节点分叉时的“父线程（分叉后）节点 0”属既定语义，不是漏算；`forkOrigin` 仅存在于客户端内存等已披露限制属方案 A 已知边界。
- 全量 pytest 中 Stage 3 用例会改变模拟阀门状态，属测试夹具副作用，通过回归后重启 MCP 复位处理，不列为代码缺陷。
- `POST /api/v1/evals/run` 在 Stage 6 未落地前返回 503 `EVAL_RUNNER_UNAVAILABLE` 属阶段门控预期行为。
- `QA_REPORT.md` 对 E 的 token 引用笔误属于证据文档口径问题，以复盘报告校正值为准；是否同步更正证据文档由 lead 决定，不纳入 A–F 实现范围。
- `get_service_metrics` 等非行式结构化结果同样为单行 JSON，但其体量小（1,787→77 tokens）；本轮 E 的落盘格式验收以行式日志工具 `fetch_service_logs` 为准，其余工具默认保持现状，见第 7 节 Q5。

## 3 范围与非目标

### 3.1 在范围内（必须完成）

1. **A**：在运行时确定性保证人工 approve/edit 生效后的工具观测不再被模型解释为“待审批”。允许在模型上下文补充确定性语义说明，并允许在服务端内部 trace/日志增加排查用内部标记；不得以“只改 System Prompt／工具说明”替代。
2. **B**：edit 后所有对外工具调用终态事件（`tool_call.succeeded`，以及同一路径的 `tool_call.failed`）与 `run_traces` 使用人工生效参数 `effective_args`，与 `tool_call.started.args`、`saga_steps.args_json/result_json`、真实遥测一致。
3. **C**：`MarkdownMessage` 支持受限 GFM 表格块解析并以纯 React 节点渲染 `<table>`，保持既有转义、代码围栏与流式渲染安全。
4. **D**：知识库上传失败后不再显示上一次成功卡片；store 与面板的行为一致；成功与错误均按本次请求真实结果展示。
5. **E**：行式结构化工具结果落盘为可读多行原文；`build_summary` 行数与首尾行语义恢复正常；`read_artifact_blob(keyword)` 按行命中并严格执行 `offset_lines/limit_lines`；读取旧格式单行 canonical JSON blob 的兼容路径可用，不重写历史数据。
6. **F**：种子旧版 `well_03_pressure_threshold` 的 `superseded_by` 回填为现行版 id；已有库启动迁移与全新库初始化两条路径都正确；重复启动幂等；不物理删除、不覆盖任何双时态字段。

### 3.2 允许的变更类型

| 类别 | 允许内容 |
|---|---|
| 业务源码（修改） | 只修改 A–F 直接相关的模块：`backend/app/core/graph/builder.py`、`backend/app/core/saga/coordinator.py`（仅当 B 需要传递生效参数时）、`backend/app/core/context/compactor.py`、`backend/app/seed/bootstrap.py`、`apps/web/src/components/MarkdownMessage.tsx`、`packages/agent-sdk/src/store.ts`、`apps/web/src/components/KnowledgeUploadPanel.tsx`（按设计需要）；其他文件改动须经 lead 批准并记录理由 |
| 业务源码（lead 批准新增） | 允许新增 `apps/web/src/lib/markdownBlocks.ts`（GFM 表格块解析纯逻辑，供 `MarkdownMessage.tsx` 消费）与 `packages/agent-sdk/src/uploadLifecycle.ts`（上传状态纯逻辑，供 store 与无依赖测试消费）；仅限这两个新增源码文件，不新增其他业务源文件 |
| 内部字段与内部结构 | 允许新增函数内部参数、服务端私有状态、内部 trace 元数据、内部常量与辅助类型；不得改变锁定契约字段名、类型或语义，默认不新增客户端可见的 SSE/REST 字段 |
| 测试 | 允许新增/扩展后端单测与集成测试、e2e 断言，以及以下 lead 批准的新增测试：`backend/tests/test_stage5_fix_hitl.py`、`apps/web/tests`、`packages/agent-sdk/tests`。前端测试使用 Node 原生测试运行器（无第三方测试依赖）；可在 `apps/web/package.json`、`packages/agent-sdk/package.json` 增加 `test` 脚本（调用 Node 原生测试），不得新增任何依赖。不得削弱既有断言或跳过/删除用例 |
| 文档与证据 | 允许新增架构设计文档（建议 `docs/STAGE5_FIX_DESIGN.md`）、QA 修复回归报告与 `docs/stage5-evidence/` 下新增证据文件；允许在 lead 批准后修订本说明书修订记录 |
| 数据修复 | 仅允许 F 对种子旧版 `superseded_by` 的幂等回填；测试数据按第 5.5 节清理，不修改其他历史数据 |

### 3.3 非目标与硬约束（逐条门禁检查）

| 编号 | 约束 | 验收方式 |
|---|---|---|
| N1 | 不修改任何锁定 API 路径/方法/参数/响应字段名与类型；不重命名、删除、改变 9 类 SSE 事件字段语义 | 审查 diff + 现有接口/SSE 契约测试通过；任何向外可见字段变化视为越界 |
| N2 | 不修改 DDL：不新增/删除/改名表、列、索引、约束；public 保留 10 张业务表，`langgraph` schema 不新增表 | 检查迁移脚本与 `test_stage1_infra` 表清单断言 |
| N3 | `packages/agent-sdk` 保持无 DOM/React 依赖：严禁 `react`、`window`、`document`、`localStorage` 等 | `@aegisflow/agent-sdk build` 内含 `check-isolation.mjs` 通过 |
| N4 | 不引入不必要依赖：不新增 Markdown/表格库、不升级或新增 React 生态包；Python 侧默认不新增包；前端测试使用 Node 原生测试，不新增任何测试依赖（Q2 已裁决） | 对比 `package.json`、`pyproject.toml`、`pnpm-lock.yaml` 变更；`dependencies`/`devDependencies` 无新增 |
| N5 | 不进入 Stage 6：不创建或修改 `evals/runner.py`、`evals/dataset.json`、60 条离线评测集、根 `README.md` 收尾；`/evals/run` 保持 503 | `git status`/diff 范围检查；`/evals/run` 行为不变 |
| N6 | 不执行 `git commit`、`git tag`、`git push`、合并分支或改写历史；不改动他人未提交文件 | lead 审查工作树；本轮只在工作树交付，后续提交与 `v0.5-e2e` 需用户另行授权 |
| N7 | 不弱化确定性护栏：`preconditions` 硬校验、HITL 拦截、Saga LIFO 补偿语义不变；A 的修复不得仅依赖提示词、不得放宽审批 | 既有 policy/saga 测试 + 新增回归 |
| N8 | 不破坏 KV-Cache 稳定前缀与工具 Schema 确定性；不删除工具报错历史消息 | 现有 context 测试 + builder 回归；`Message[0]` 与工具序列化断言 |
| N9 | 不改 MCP 工具返回契约与工具静态元数据（A 只在运行时上下文侧消歧）；不改 `saga_steps.result_json` 与 `artifact_blobs` 既有历史内容 | MCP server 无 diff；A 修复不改响应体；E 不回写旧 blob |
| N10 | 不物理删除或覆盖双时态记忆；F 只更新 `superseded_by`，不触碰 `content`、`valid_from`、`valid_to`、`volatility` | 迁移前后逐字段对比 SQL/测试 |
| N11 | 不顺手重构或格式化无关文件；不改动既有验收证据与复盘结论（除 lead 批准的勘误） | diff 逐文件评审 |
| N12 | 不把 C 降级为“仅提示模型禁用表格”的替代方案；不以“前端已有兼容掩盖”为由不修 B | 验收断言直接检查 `<table>` 渲染与 SSE 终态 `args` |

### 3.4 本轮交付物

| 交付物 | 负责人 | 写入范围 |
|---|---|---|
| 本变更说明书 | 产品经理 | `docs/STAGE5_FIX_BRIEF.md`（唯一文件） |
| 技术设计与任务分解（根因确认、文件列表、函数签名、测试与迁移方案、开放问题裁决） | 架构师 | `docs/STAGE5_FIX_DESIGN.md`（建议路径，以 lead 指派为准） |
| A–F 代码修复与单元/集成测试 | 工程师 | 3.2 列出的源码与 `backend/tests/`（含 `test_stage5_fix_hitl.py`）、`apps/web/tests`、`packages/agent-sdk/tests`、`apps/web/src/lib/markdownBlocks.ts`、`packages/agent-sdk/src/uploadLifecycle.ts` |
| e2e 扩展断言、全量回归、构建门禁、真实浏览器 A–E 复验、最终数据核对 | QA | `backend/tests/test_e2e_workflows.py`、`docs/stage5-evidence/` 下新增回归证据与报告 |
| 范围裁决、设计评审、验收结论、数据清理与收口建议 | lead | 验收记录；数据清理与恢复操作 |

## 4 期望行为与可验收标准

### 4.0 全局验收原则

1. **确定性优先**：每项缺陷至少有 1 条不依赖 LLM 输出措辞的确定性断言（单元/集成/数据库/事件 payload/字节与行数）；真实 LLM e2e 与浏览器验收作为端到端证据，不替代确定性断言。
2. **双向断言**：除正向期望外，对兼容路径与不应变化的路径保留负向断言（approve/非 HITL/reject、旧 blob、失败上传、其他种子行等）。
3. **可观察**：验收数据必须来自真实 PG/Redis/两套 MCP/真实 LLM 链路或确定性单测输出，留存日志、SQL 结果或截图，不以口头描述或 mock 截图充当证据。
4. **无回归**：修复前通过的 137 条后端测试、e2e 四剧本、SDK/Web 构建、浏览器 7 项 DoD 全部保持通过；测试总数只增不减。

### 4.1 A：HITL 批准/改参生效后的最终回答必须与执行事实一致

**期望行为**：人工 approve 或 edit 后恢复执行 `set_well_valve_state` 成功时，模型上下文收到的工具观测包含明确的确定性语义：人工审批决策已在本次恢复中生效、工具已实际执行、返回体中的 `requires_hitl/risk_level/impact_diff` 为工具静态元数据而非当前挂起状态，后续不得再次调用同一工具或再次请求审批；模型最终回答陈述执行已生效及实际结果状态。该语义只在实际由人工决策恢复并成功执行的情形出现；失败、拒绝、挂起等待与普通非 HITL 工具不得附加“已批准执行”说明。MCP 返回契约、SSE 字段名、`saga_steps.result_json`、DB 审计数据保持不变。

**验收标准**

| 编号 | 断言 | 验证层 |
|---|---|---|
| AC-A1 | 以 stub MCP 返回带 `requires_hitl=true`、`risk_level=IRREVERSIBLE`、`impact_diff` 的成功结果模拟 HITL approve/edit 恢复，写入模型的 `ToolMessage.content` 必须同时包含确定性标记（约定名 `HITL_APPROVED_AND_EXECUTED` 或架构师批准的同义固定标记）、`人工审批已生效/工具已实际执行` 语义、以及 `current_state` 实际值；标记只在该成功恢复分支出现 | 单元/集成（不依赖 LLM） |
| AC-A2 | reject 路径不出现该标记，仍走既有 `HITL_REJECTED` 与 Saga 回滚说明；`hitl_interrupt` 挂起（尚未决策）与普通工具失败/成功均不出现该标记 | 单元/集成 + e2e reject 回归 |
| AC-A3 | 真实 e2e case3：approve 与 edit 两条 `/resume` 路径除既有 DB（`saga_transactions=COMMITTED`、`saga_steps=EXECUTED`、结果状态）、遥测断言外，最终回答不得包含“等待人工审批／尚未获得人工批准／尚未批准／操作仍挂起／未执行任何其他工具／未产生任何状态变更／仍未执行”等否认已执行的表述；必须正向陈述已按人工决策执行并给出实际状态（approve 为 `CLOSED`，edit 为 `THROTTLED_50`），同时不得出现再次请求审批或重复执行的表述 | 真实 LLM e2e |
| AC-A4 | 浏览器真实链路复验 edit（并保留 approve 路径证据）：最终回答与同屏工具卡“成功”、Saga 栈“已提交”、step args、遥测状态一致；`badcase_final_answer_claims_pending` 对应断言应为 false | 浏览器真实写库 |
| AC-A5 | e2e 四剧本连续 2 次完整运行通过，A 的最终回答断言在两次运行中均成立，证明非偶然措辞 | 稳定性门禁 |
| AC-A6 | A 修复前后 `mcp_servers/industrial_scada_server/server.py` 返回体无差异；`run_traces`/DB 审计字段无删改；若增加内部 trace 标记，仅为服务端内部可见且不改变锁定 SSE 字段 | diff 审查 + 契约测试 |

### 4.2 B：decision=edit 后所有事件、轨迹与数据库使用同一份人工生效参数

**期望行为**：人工 edit 批准后，工具真正执行的参数、SSE `tool_call.started.args`、终态 `tool_call.succeeded.args`（以及同路径 `tool_call.failed.args`，如有）、`run_traces` 中 `tool_executor/tool_call` payload、`GET /api/v1/threads/{id}/trace`、Saga step `args_json/result_json` 与真实 MCP 状态全部为人工生效参数；approve 路径的终态 args 等于原参数；非 HITL 普通工具与 reject 路径行为不变，字段名与事件顺序不变。

**验收标准**

| 编号 | 断言 | 验证层 |
|---|---|---|
| AC-B1 | edit 路径 `/resume` SSE 中 `tool_call.started.args` 与 `tool_call.succeeded.args` 完全相等，且 `target_state=THROTTLED_50`（与人工提交的 `edited_args` 合并结果一致）、`node_id`/`reason` 保持正确 | 真实 LLM e2e + 单元 |
| AC-B2 | `run_traces` 中该轮 `tool_call` 终态事件的 `payload.args` 等于 `saga_steps.args_json` 等于 `tool_call.started.args`；`GET /api/v1/threads/{id}/trace` 返回的对应事件同样如此 | e2e SQL + API |
| AC-B3 | approve 路径 `succeeded.args` 等于原参数；非 HITL 工具（读写与补偿）终态 args 与修复前一致；reject 路径不产生 `tool_call.succeeded` 事件 | 单元/集成 + 既有 e2e |
| AC-B4 | edit 后若工具执行失败，`tool_call.failed.args` 同样为生效参数而非模型原参数（如现有恢复路径可触发失败场景，以 stub 测试覆盖） | 单元 |
| AC-B5 | SDK 消费终态事件后 `ToolCallRecord.args` 仍为生效值，FIFO 配对不回归；不再依赖“保留 started 参数”掩盖终态错误；浏览器 edit 工具卡与 `/trace` 读取结果均为 `THROTTLED_50` | SDK 行为测试 + 浏览器 |
| AC-B6 | SSE 事件名、字段名、顺序与既有契约一致；`tool_call.started` 行为保持；DB `saga_steps`/`saga_transactions` 记录与修复前同义且无新增列 | 契约测试 + diff 审查 |

### 4.3 C：MarkdownMessage 安全渲染 GFM 表格

**期望行为**：`MarkdownMessage` 解析模型回答中的标准 GFM 管道表格块（表头行 + 分隔行 + 零行或多行数据行），以纯 React 节点渲染语义化 `<table>/<thead>/<tbody>/<tr>/<th>/<td>`；单元格内支持既有行内格式（加粗、行内代码等）且不执行原始 HTML；表格外内容、代码围栏、标题、列表、段落、动态 UI 卡与流式增量渲染行为保持兼容。格式不完整的表格降级为既有文本行为，不得崩溃或吞掉后续内容。解析逻辑落在 lead 批准新增的 `apps/web/src/lib/markdownBlocks.ts` 纯函数模块，永久回归测试落在 `apps/web/tests`（无依赖 Node 原生测试），组件渲染与流式行为由真实浏览器验收兜底。

**验收标准**

| 编号 | 断言 | 验证层 |
|---|---|---|
| AC-C1 | 输入含 3 列标准 GFM 表（如“步骤／工具／结果”）的回答，DOM 出现 `table`、`thead`、`tbody`、对应数量 `th/td`，单元格文本正确；页面不再以原始 `\| --- \|` 分隔行形式显示该表格 | 无依赖解析器测试 + 浏览器真实回答 |
| AC-C2 | 兼容性：既有标题、有序/无序列表、围栏代码块、段落、加粗、行内代码、`ui_block` 卡片渲染结果不变；围栏代码块内形如表格的文本保持代码原样，不被解析为表格 | 组件回归 + 浏览器 |
| AC-C3 | 安全：单元格中 `<img src=x onerror=...>`、`<script>`、`<b>raw</b>` 等原始 HTML 一律作为文本转义显示，DOM 中不产生对应活动元素；实现不使用 `dangerouslySetInnerHTML`；输出仅经 React 节点 | 静态审查 + 组件/浏览器 DOM 断言 |
| AC-C4 | 边界：含 `\|` 转义或行内代码中竖线的单元格、列数不齐的数据行、缺少分隔行或只有表头的残缺块、空单元格均不抛错；不齐行按表头列数规范化（不足补空、超出截断）或整体降级为纯文本，但不得丢失后续段落；流式输出到达半张表（尚无分隔行）时不崩溃、不产生重复块，完成后正确成表 | `apps/web/tests`（markdownBlocks）+ 浏览器流式 |
| AC-C5 | 表格与前后段落之间空行/无空行的常见 GFM 块均能识别；表格上下不得被错误合并进相邻段落 | 单元 + 浏览器 |
| AC-C6 | 不新增 Markdown 或表格依赖；`@aegisflow/web build` 零 TypeScript 错误 | 依赖 diff + 构建 |

UI 交互草案：表头使用既有消息区字体与分隔线，表格容器在窄屏下可横向滚动（不撑破 60% 主区布局），不改变既有消息气泡容器样式与配色体系；表格本身作为消息正文的一部分，不新增独立卡片或网络请求。

### 4.4 D：知识库上传失败不残留上一次成功状态

**期望行为**：以“本次上传请求的结果”为唯一展示依据。用户发起新上传时，界面不再同时展示上一次成功卡片；若本次失败（包括非法 UTF-8 返回 HTTP 400 `INVALID_ARGUMENTS`），仅展示本次错误（全局 `error-banner` 与面板内联 `knowledge-upload-error`），成功卡（含旧 `doc_id`、`chunks_count`）不可见；若本次成功，展示本次新的 `doc_id`/`chunks_count` 并清除错误。后端上传 API、错误码与数据库行为不变。上传生命周期状态转移落在 lead 批准新增的 `packages/agent-sdk/src/uploadLifecycle.ts` 纯逻辑模块，`packages/agent-sdk/src/store.ts` 与 `KnowledgeUploadPanel.tsx` 消费该逻辑，永久回归测试落在 `packages/agent-sdk/tests`（无依赖 Node 原生测试）；该模块保持 SDK 无 DOM/React 依赖。

**验收标准**

| 编号 | 断言 | 验证层 |
|---|---|---|
| AC-D1 | 先上传成功文档 A，再上传非法 UTF-8 文档 B：B 返回 400 `INVALID_ARGUMENTS` 后，UI 存在 `knowledge-upload-error` 与全局错误提示，且 `lastUpload` 为 `null`（或等价状态）、旧成功卡片不在 DOM 中，页面文本不含旧 doc_id 的成功文案 | `packages/agent-sdk/tests`（uploadLifecycle/store）+ 浏览器 |
| AC-D2 | 上传 A 成功后开始上传 B 的进行中阶段，旧成功卡片即不再显示（避免“上传中也显示旧成功”），这是默认选定的状态时序 | 浏览器或组件状态断言 |
| AC-D3 | 失败后再次上传合法文档 C 成功：错误消失，显示 C 的 `doc_id` 与 `chunks_count`，且与 API 响应和 DB 行数一致；DB 中 B 无新增文档、无新增切片 | 浏览器 + SQL |
| AC-D4 | 首次上传即失败（此前无成功记录）：错误正常显示，无空成功卡、无异常；同一面板既有成功流程（响应 200、`chunks_count` 正确）不回归 | 既有 e2e/浏览器 + 单元 |
| AC-D5 | 后端 `/api/v1/knowledge/upload` 状态码、错误码 `INVALID_ARGUMENTS`、消息与 DB 事务行为无变化；SDK 无 DOM 依赖；不改变 store 既有公开方法签名 | 契约测试 + SDK 隔离门禁 + diff |

### 4.5 E：keyword 回读按行精确返回且 offset/limit 生效

**期望行为**：对返回结构化日志结果的工具（以 `fetch_service_logs` 为验收标的），新写入的 `artifact_blobs.raw_content` 与摘要使用可读多行投影：优先工具结果提供的 `raw_text`，否则由字符串 `lines` 数组拼接，再否则回退既有 canonical observation，保持原始日志行数；摘要 `lines=274`、首尾行与错误码统计正确；`read_artifact_blob(blob_id, keyword)` 仅返回命中关键字所在行（含上下文如需，必须有界且按行号可说明），并严格执行 `offset_lines/limit_lines` 分页与 `matched_lines`/`total_lines` 语义；无 keyword 时按 `offset_lines/limit_lines` 返回分页片段而非全量。旧格式单行 canonical JSON（内含 `lines` 字符串数组）的既有 blob 通过读取兼容路径获得同样的按行过滤与分页效果，返回字段名不变，历史数据不回写。压缩比与模型回读报错码的既有能力保持通过。

**Token 与阈值口径（lead 2026-12-17 评审采纳 Q6）**：`raw_tokens` 与压缩触发阈值 `800` 继续按 canonical observation（模型实际看到的工具观测）计算，不因落盘投影变化而改变；`raw_content` 与 `summary` 使用上述可读多行投影。模型侧 canonical observation、`ToolMessage` 的 ARTIFACT_REF 与系统前缀保持不变，`compressed_tokens < raw_tokens*0.25` 的既有断言继续成立。

**验收标准**

| 编号 | 断言 | 验证层 |
|---|---|---|
| AC-E1 | 以 `fetch_service_logs` 形状（274 行、含 `raw_text` 与 `lines`）触发压缩后，新写入 `artifact_blobs.raw_content` 含 274 行（按换行切分 `total_lines=274`），摘要 `lines=274`，首行/末行正确；错误码统计不写死数量，须与真实 MCP `error_code_stats` 及对原始行逐行统计的结果一致（当前基线为 `ERR_OOM_HEAP_512MB=2`、`ERR_TIMEOUT_UPSTREAM_504=2`，测试以实际数据动态核对，不得硬编码为 4） | 单元/集成 + e2e SQL |
| AC-E2 | `read_artifact_blob(blob_id, keyword="ERR_OOM_HEAP_512MB")`：`total_lines=274`，返回行均为含该关键字的真实日志行且 `matched_lines` 仅列出这些行号；`content` 字节数 `< 4,096` 且 `< raw_content 的 5%`，不包含无关日志段落；换一个 keyword（`ERR_TIMEOUT_UPSTREAM_504`）返回对应不同行集合，两者均不返回整份原文 | 单元/集成 + e2e |
| AC-E3 | 分页：对命中行集合显式传 `offset_lines`/`limit_lines`（如 `offset=1, limit=1`）只返回对应切片，行号与无分页时的序列一致；越界 offset 返回空内容且不报 500；无 keyword 时默认 `limit_lines=40` 返回前 40 行而非全部 274 行；返回字段名、类型与既有契约一致 | 单元/集成 |
| AC-E4 | 兼容旧 blob：构造旧格式单行 canonical JSON（含 274 项 `lines` 数组）读取，keyword 过滤与 offset/limit 分页同样生效，`total_lines=274`，返回字段不变；无法解析为含 `lines` 数组的旧单行内容按既有逻辑安全降级（仍受分页上限约束，不返回超过 `limit_lines` 的行，不抛 500）；旧 blob 的 `raw_content` 字节未被修改 | 单元/集成 |
| AC-E5 | 落盘投影变化不改变模型侧 canonical observation、`ToolMessage` 的 ARTIFACT_REF、系统前缀与工具 Schema（KV-Cache 稳定前缀字节对比不变），`saga_steps.result_json` 保持原始结构化结果，MCP 工具返回不变；`raw_tokens` 与 800 压缩触发阈值仍按 canonical observation 计算，`compressed_tokens < raw_tokens*0.25` 仍成立，压缩比与两报错码准确提取仍通过 | 单元 + e2e |
| AC-E6 | 真实回读链路（e2e case4 与浏览器）：两次 keyword 回读的 `result_preview.content` 长度显著小于 `raw_content`（满足 AC-E2 量级）；最终回答仍逐字包含 `ERR_OOM_HEAP_512MB` 与 `ERR_TIMEOUT_UPSTREAM_504` 及原始日志 274 行的事实；父线程回读轮 `run_complete.prompt_tokens` 目标 `< 60,000`（基线 93,347，下降约 ≥35%），作为真实链路效率验收目标；主门禁以 AC-E1 至 AC-E4 的确定性字节/行数/行号断言为准，不以 token 数波动替代确定性断言；不以 Fork 子线程数据作对比 | e2e + 浏览器真实链路（效率指标） |
| AC-E7 | 浏览器弹窗查看原文入口（评测行与聊天 `blob-badge`）仍可打开，新 blob 原文按多行日志可读显示（换行保留，不再是一整行转义 JSON）；既有响应字段与两处入口不回归 | 浏览器 |

### 4.6 F：种子旧版记忆 superseded_by 完整回填且幂等

**期望行为**：种子同步完成后，`well_03_pressure_threshold` 旧版记录（10.0 MPa，`valid_to` 非空）的 `superseded_by` 指向同 entity 的现行版记录 id（12.0 MPa，`valid_to IS NULL`），形成 `valid_to ≤ 后继 valid_from` 的完整版本链；已有数据库（旧版指针为 NULL）在应用启动执行种子时由 bootstrap 幂等事务回填，全新数据库初始化同样得到正确指针；重复执行不改变结果、不新增记录、不覆盖已有非空指针，不触碰其他字段与其他记忆；`well_03_max_design_limit` 维持 `PERSISTENT`、`superseded_by=NULL`、`valid_to=NULL`。全程不物理删除、不覆盖原行。种子内容与 `valid_from`/`valid_to` 相对天数定义不改变。启用回填前由 lead 完成 `memories` 表逻辑备份并校验可读，备份是启用前提。

**验收标准**

| 编号 | 断言 | 验证层 |
|---|---|---|
| AC-F1 | 对当前已有数据库启动/执行一次 bootstrap 后：旧版 `well_03_pressure_threshold` 的 `superseded_by` 等于现行版 id；同 entity 的两行 `valid_from/valid_to/content/volatility` 与迁移前逐字段相等（仅 `superseded_by` 一处变化）；总记忆行数仍为 3 条种子 | SQL/集成（真实 PG） |
| AC-F2 | 幂等：再次执行 bootstrap（或重启后第二次启动）后，三行种子所有字段逐字段与第一次执行后相等，无新增行，无时间戳漂移，`superseded_by` 不变；重复执行不产生错误或锁等待超时 | SQL/集成 + 重启验证 |
| AC-F3 | 全新初始化路径：清空种子记忆后执行 bootstrap，两个版本在同一次事务内写入且旧版指针已正确指向新版；无需第二次启动才补齐全 | 集成（空表初始化） |
| AC-F4 | 保护边界：现行版 `valid_to IS NULL`、`superseded_by IS NULL`；`well_03_max_design_limit` 全字段不变；其他非种子记忆（测试库中不存在时以自建样例验证）不被误改或删除；只对 `superseded_by IS NULL` 的目标行回填，已有非空指针不被覆盖；`UPDATE` 影响行数受控（正常已有库首次 1 行、之后 0 行） | 集成 |
| AC-F5 | 版本链 API/UI：`GET` 记忆时间轴与版本链接口返回旧版带 `superseded_by=现行版 id`，UI 仍显示 `Superseded` + 删除线、新版 `Active`、持久条 `Persistent`；`as_of` 历史查询仍命中 10.0 MPa、现行查询仍命中 12.0 MPa（e2e case2 全通过） | e2e + 浏览器回归 |
| AC-F6 | 迁移由 bootstrap 幂等事务完成，无 DDL 变更、不采用独立脚本、无启动失败或显著启动时延回归；lead 在启用前完成 `memories` 逻辑备份并留档校验记录 | diff 审查 + 容器启动记录 + lead 备份记录 |

### 4.7 验收追踪矩阵

| 缺陷 | 确定性单测/集成 | 真实 e2e | 真实浏览器 | 数据/契约检查 |
|---|---|---|---|---|
| A | AC-A1、A2、A6 | AC-A3、A5 | AC-A4 | diff + 契约 |
| B | AC-B3、B4、B6 | AC-B1、B2 | AC-B5 | SQL + `/trace` |
| C | AC-C2、C3、C4、C5（`apps/web/tests` 的 markdownBlocks 解析器测试） | — | AC-C1、C2、C3、C4 | 依赖 + 构建 |
| D | AC-D1、D4、D5（`packages/agent-sdk/tests` 的 uploadLifecycle/store 测试） | — | AC-D1、D2、D3 | SQL + 契约 |
| E | AC-E1 至 E5 | AC-E6（含 E1、E2 实测） | AC-E6、E7 | SQL + token 对比 |
| F | AC-F1 至 F4 | AC-F5 | AC-F5 | SQL 逐字段 + 幂等 |

## 5 变更与发布策略

### 5.1 修复批次与依赖顺序

| 批次 | 包含 | 主要范围 | 前置依赖 | 出口 |
|---|---|---|---|---|
| 批次 0：设计与评审 | 架构师技术设计、开放问题裁决、lead 评审 | 设计文档 | 本说明书 v1.0；2026-12-17 lead 评审通过并按 v1.1 决议修订 | 设计获批（2026-12-17），任务分解 ≤ 5 个并写入共享任务板 |
| 批次 1：HITL 事实一致性 | A + B | `builder.py`（及 B 可能涉及的 `coordinator.py`）、`backend/tests/test_stage5_fix_hitl.py` 与既有后端测试 | 批次 0 | AC-A1/A2/A6、AC-B3/B4/B6 单测通过；目标文件自测通过 |
| 批次 2：压缩回读精度 | E | `builder.py` 落盘原料（raw_content/summary 使用可读多行投影，raw_tokens/800 阈值仍按 canonical observation 计）、`compactor.py` 摘要与 reader、后端测试 | 批次 0；与批次 1 对 `builder.py` 的改动按序合并，避免并发写同一文件 | AC-E1 至 E5 单测通过 |
| 批次 3：前端可靠性 | C + D | 新增 `apps/web/src/lib/markdownBlocks.ts`、`packages/agent-sdk/src/uploadLifecycle.ts`；修改 `MarkdownMessage.tsx`、SDK store、`KnowledgeUploadPanel.tsx`；测试 `apps/web/tests`、`packages/agent-sdk/tests`（无依赖 Node 原生测试） | 批次 0；与后端批次文件不相交可并行 | AC-C2 至 C6、AC-D1/D4/D5 的 Node 原生测试与构建通过 |
| 批次 4：种子指针修复 | F | `bootstrap.py`、后端测试 | 批次 0 | AC-F1 至 F4 在已有库、重启与空表场景通过 |
| 批次 5：QA 回归与验收 | 全部 | e2e 断言扩展、全量测试、构建、浏览器复验、数据核对与清理 | 批次 1–4 全部完成且工程师自审通过 | 第 5.2 节全部门禁通过；QA 路由 `NoOne` 或返工闭环 |

批次 1–4 的写范围互不重叠（批次 2 与批次 1 共用 `builder.py`，由 lead 安排先后或由同一工程师串行完成，不允许并发写同一文件）。任一批次不得以牺牲其他批次验收为代价。

### 5.2 回归门禁（G0–G7，全部通过方可验收）

| 门禁 | 内容与命令/方法 | 通过标准 |
|---|---|---|
| G0 变更审计 | 修复前后 `git status`、`git diff --stat`、`git diff` 逐文件审查；确认无 commit/tag、无 Stage 6 文件、无 DDL/MCP 契约/无关文件改动、无新增依赖（或经批准） | 改动文件均在 3.2 许可范围；N1–N12 逐条通过 |
| G1 定向测试 | 后端 A/B/E/F 的新增/既有单测与集成测试（含 `backend/tests/test_stage5_fix_hitl.py`）；前端 C/D 的 Node 原生测试经 `pnpm --filter @aegisflow/web test`、`pnpm --filter @aegisflow/agent-sdk test` 执行（`apps/web/tests`、`packages/agent-sdk/tests`，无新增依赖）；`ruff check` 与 `ruff format --check` 覆盖改动 Python 文件 | 全部通过；断言对应 AC 编号可追溯；前端测试不依赖第三方测试库 |
| G2 全量后端回归 | `cd backend && .venv/bin/pytest tests -q`（真实 PG/Redis） | 全绿，0 failed/0 error；总数由 137 增至 137+新增数，既有用例无删除/跳过 |
| G3 e2e 与稳定性 | `cd backend && .venv/bin/pytest tests/test_e2e_workflows.py -v`，真实 PG、Redis、两套 MCP、真实 LLM；连续 2 次完整运行 | 4/4 通过且两次均通过；含 A/B/E 扩展断言与 reject 回归；日志留档 |
| G4 前端构建与隔离 | `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`（SDK build 内含 `check-isolation.mjs`） | 退出码 0，零 TypeScript 错误，隔离检查通过 |
| G5 浏览器真实写库复验 | 真实 Vite dev `http://127.0.0.1:5173` → 代理真实 backend `127.0.0.1:8000` → 真实 PG/Redis/MCP/LLM；按 4.7 矩阵复验 A–E（并回归原有 7 项 DoD 中受影响项：HITL edit/reject、压缩回读与弹窗、知识库上传、记忆时间轴） | A：最终回答与执行一致；B：`/trace` 与 SSE 终态 args 为人工值；C：真实回答表格成表且转义安全；D：失败后旧成功卡消失且 DB 无新增；E：弹窗多行可读、回读结果小、prompt 下降、两报错码仍答对；无 console error；截图、report.json 与日志入证据目录 |
| G6 数据终态与复位 | 回归与浏览器验收后由 lead 统一清理；SQL 核对各表计数；重启两套 MCP 并只读探活；`/api/v1/health` | 见 5.5 终态清单：仅 2 domains、3 条种子 memories（旧版指针已修复）、2 SOP 文档、14 chunks；运行态表全 0；Redis 仅 `aegis:ver:*` 2 键；MCP 复位 `OPEN/ALARM/12.73MPa` 与 `payment-svc replicas=4`；health 200 ok |
| G7 文档与验收包 | 设计文档、测试清单、QA 回归报告与证据路径、lead 验收结论；本说明书如需修订须留痕 | 交付物齐全，验收结论明确，无未解释失败或跳过项 |

QA 路由规则沿用团队约定：首轮 QA 发现失败时按 Engineer / QA 归属路由，最多 2 轮返工；仍未通过由 lead 裁决是否回退该批次并重新设计。任何门禁不得以“环境问题”口头带过，须有实际复跑证据或明确阻塞记录。

### 5.3 发布策略

1. 本轮性质为 **Stage 5 工作树内的缺陷修复变更**，交付边界是“修复完成 + 全部门禁通过 + lead 验收”，不包含版本发布动作。
2. 本轮不 commit、不 tag、不 push、不合并 main；`v0.5-e2e` 的提交与打标须在验收通过后由用户另行授权，按 `docs/GIT_AND_TESTING_SOP.md` 在 `feat/stage-5-e2e` 分支收口，本轮任何成员不得提前执行。
3. 验收记录须明确列出：修复批次、每项 AC 的通过证据路径、两次 e2e 日志、全量 pytest 日志、构建输出、浏览器截图与 `report.json`、最终 DB 计数与 MCP 探活、遗留开放问题。
4. 若某缺陷的验收不通过，不得以“已有其他项通过”整体签收；lead 决定返工或经用户同意降级并形成新的范围决策记录。

### 5.4 回滚原则

| 对象 | 回滚策略 |
|---|---|
| 代码批次 | 因工作树存在其他未提交改动，禁止使用 `git checkout -- .`、`git reset --hard` 等整树回退。每个批次开始前由 lead/工程师保存被改文件的基线副本或独立补丁，失败时只回退该批次涉及文件，保留其他成员改动；批次 2 与批次 1 共用 `builder.py` 时须保存中间态 |
| 触发条件 | 门禁失败且一轮返工无法修复；出现锁定契约/DDL 变更；引入回归（既有 137 测试、e2e、构建、DoD 任一失败）；真实链路 A 的回答仍与事实矛盾；数据修复影响到非目标记录 |
| 数据层（F） | 无 DDL；如指针回填异常，仅对本次记录修改的旧版 id 执行 `UPDATE memories SET superseded_by = NULL WHERE id = :old_id AND superseded_by = :new_id` 恢复原状，并在同一事务内核对；不删除任何行 |
| 数据层（E） | 旧 blob 不被改写；回滚 reader/builder 代码即可恢复旧行为；修复期间新产生的测试 blob 随测试数据清理，不进入终态 |
| 环境 | 每次全量测试或 HITL 演练后重启 `aegisflow-mcp-industrial` 与 `aegisflow-mcp-it-ops` 复位模拟状态；无新增数据库对象需要降级 |

### 5.5 数据迁移与清理安全

1. **变更前基线**：记录修复前 DB 计数与种子 3 条记忆逐字段值（含旧版 `superseded_by=NULL`）、两份 SOP 与 14 chunks、MCP 探活；lead 在启用 F 回填（或重启/重建后端触发 bootstrap）前必须完成 `memories` 表逻辑备份（如 `pg_dump` 单表）并校验备份可读，备份不修改数据；未完成备份不得启用修复，备份记录随验收包留档。
2. **F 迁移规则**：仅由幂等 bootstrap 事务完成（不采用独立脚本）；目标限定为种子实体 `well_03_pressure_threshold` 的旧版（`valid_to IS NOT NULL AND superseded_by IS NULL`）且同 entity 存在唯一现行版（`valid_to IS NULL`）时更新为现行版 id；不得凭内容模糊匹配误连非种子记忆；已有非空指针不复写；异常时不提交事务。不支持物理删除。
3. **E 数据规则**：无离线数据迁移，旧 blob 只读兼容；新测试产生的 `artifact_blobs` 清理后归零。
4. **测试与浏览器数据清理**：由 lead 统一执行，与 Stage 5 既有口径一致：删除自建 `sessions`、`run_traces`、`saga_transactions`、`saga_steps`、`artifact_blobs`、`langgraph.checkpoint*` 运行行（保留 `checkpoint_migrations`）、测试上传的 `knowledge_documents` 及其 `knowledge_chunks`、测试新增的非种子 `memories`、Redis stream 与限流键；不得删除种子 domains、种子 3 条 memories、2 份种子 SOP 与 14 chunks。
5. **数据终态清单（G6 判定值）**：`domains=2`；`memories=3`（旧版 `well_03_pressure_threshold.superseded_by` 指向现行版，现行版与 PERSISTENT 指针为 NULL）；`knowledge_documents=2`；`knowledge_chunks=14`；`sessions=0`、`run_traces=0`、`saga_transactions=0`、`saga_steps=0`、`artifact_blobs=0`、`eval_runs=0`、`langgraph.checkpoints=0`、`checkpoint_blobs=0`、`checkpoint_writes=0`（`checkpoint_migrations=10` 保留）；Redis 仅 `aegis:ver:it_ops`、`aegis:ver:industrial_scada`；`mcp-industrial` well-03 为 `OPEN/ALARM/pressure_max≈12.73MPa`，`mcp-it-ops` payment-svc `replicas=4/status=DEGRADED`；backend `/api/v1/health` 200 且 `status=ok`、database/redis/mcp/seed 均正常。
6. **顺序要求**：全量 pytest 与 e2e 结束后 MCP 模拟阀门可能处于 `THROTTLED_50`，清理后必须重启两套 MCP 再做只读探活；最终数据核对在最后一次测试之后执行，任何再次运行写库测试都将使 G6 失效并要求重新清理与核对。

## 6 责任矩阵（RACI）与里程碑

### 6.1 RACI 定义

R=负责执行，A=最终问责/批准，C=需咨询并评审，I=知会。团队协作规则：成员之间不直连，所有跨角色输入输出经 lead 中转；每角色只保留一个成员实例并复用；写范围按共享任务记录，互不重叠。

| 活动 | lead 齐活林 | 产品经理 许清楚 | 架构师 高见远 | 工程师 寇豆码 | QA 严过关 |
|---|---|---|---|---|---|
| 缺陷范围、优先级与验收口径（本说明书） | A | R | C | I | C |
| 技术设计、任务分解、开放问题技术裁决 | A | C | R | C | C |
| 设计评审与开工批准 | R/A | C | C | I | C |
| 前置契约基线检查（锁定 API/SSE/DDL 清单） | A | I | R | I | C |
| A/B 实现（HITL 语义与生效参数） | A | I | C | R | C |
| E 实现（落盘格式、摘要、reader 兼容） | A | C | C | R | C |
| C/D 实现（表格渲染、上传状态） | A | C | C | R | C |
| F 实现（种子指针回填） | A | C | C | R | C |
| 单元/集成测试编写与自测 | I | I | C | R | C |
| e2e 扩展断言与全量/构建/浏览器回归 | A | I | C | C | R |
| 数据清理、迁移核对、启用前 `memories` 备份与 MCP 复位 | R/A | I | C | C | C |
| 验收结论、返工路由与收口建议 | R/A | C | C | C | R（回归结论） |
| 提交/打标（非本轮） | 用户授权后执行 | I | I | I | I |

### 6.2 里程碑

| 里程碑 | 目标 | 责任 | 出口条件 |
|---|---|---|---|
| M0 范围冻结 | 本说明书定稿并完成任务板登记 | 产品经理（R）、lead（A） | task-5 完成；v1.0 交付；lead 确认 A–F 全部纳入与优先级；2026-12-17 lead 评审通过并形成 v1.1 |
| M1 技术设计评审 | 架构师输出根因确认、文件与函数级设计、测试与数据方案、开放问题裁决 | 架构师（R）、lead（A）、产品/QA（C） | 设计文档于 2026-12-17 获 lead 评审通过；任务分解 ≤5 且依赖/写范围清晰；开放问题均有裁决或默认假设（Q1/Q2/Q3/Q6/Q7/Q14 按 v1.1 决议） |
| M2 实现完成 | 批次 1–4 按依赖顺序实现并通过自测 | 工程师（R）、架构师（C）、lead（A） | 代码与单元/集成测试完成；ruff 通过；工程师全局一致性自审通过 |
| M3 QA 回归 | 执行 G0–G7 中的测试、构建、浏览器与数据门禁 | QA（R）、工程师（C）、lead（A） | 全部门禁通过并留证；路由判定 `NoOne`；或返工闭环（≤2 轮） |
| M4 lead 验收与治理收口 | 复核证据、最终数据核对、形成验收结论与后续提交建议 | lead（R/A）、QA/产品（C） | 验收包齐全；数据终态符合 5.5；向用户报告并决定是否另行授权 commit/tag |

建议节奏（不含等待与返工）：M1 约 0.5 天；M2 约 1.0–1.5 天；M3 约 0.5–1.0 天（含两次 e2e 与浏览器写库）；M4 约 0.25 天。返工轮次按实际另计。

### 6.3 变更控制

- 范围基线为本说明书 v1.1（lead 2026-12-17 评审通过）的 A–F 六项；v1.1 批准的允许新增文件已写入 3.2，除此之外的新增源码或测试文件须经 lead 批准；设计或实现中若发现新缺陷，登记为候选缺陷，由 lead 决定进入本轮或转入后续阶段，不得由工程师或 QA 自行扩大范围。
- 若某开放问题的默认假设被推翻，产品经理更新本说明书修订记录并知会 lead；影响验收口径的变更须经 lead 批准。
- 每完成一个批次，工程师通过 lead 向架构师确认实现与设计一致性，向 QA 提供可验证的测试入口；QA 不直接修改业务源码，工程师不自行签署验收结论。

## 7 开放问题清单与评审决议（lead 2026-12-17 评审）

2026-12-17 lead 评审通过架构设计并对 Q1、Q2、Q3、Q6、Q7、Q14 作出明确裁决；其余问题按所列默认假设执行，如设计文档另有裁决以 lead 批准的版本为准。

| 编号 | 问题 | 对象 | lead 评审裁决 / 默认假设 |
|---|---|---|---|
| Q1 | `ArtifactBlobModal` 是否对 JSON 做 prettify？新 blob 已是多行日志；旧 blob 仍为单行 canonical JSON | 架构师 | **已裁决：旧单行 JSON prettify 本轮不做，列为后续候选需求**；弹窗对新 blob 按多行原文直接展示，不改 API/存储/返回字段，不对原始 `raw_content` 做任何改写 |
| Q2 | 是否为本轮增加永久前端自动化测试？当前 `apps/web` 无测试运行器与测试依赖，`packages/agent-sdk` 仅构建/类型检查 | 架构师、QA、lead | **已裁决：采用无依赖 Node 原生测试，不引入任何测试依赖**；允许新增 `apps/web/src/lib/markdownBlocks.ts`、`packages/agent-sdk/src/uploadLifecycle.ts`、`apps/web/tests`、`packages/agent-sdk/tests`，可加 `test` 脚本（调用 Node 原生测试）；组件 DOM 与真实流式行为以浏览器真实验收兜底；其他新源码或新依赖不在本轮范围 |
| Q3 | F 的迁移由 bootstrap 启动时执行，还是单独一次性脚本？ | 架构师 | **已裁决：由 bootstrap 幂等事务回填，不采用独立脚本**，覆盖“已有库升级”和“全新库初始化”两条路径；lead 在启用前备份 `memories` 表 |
| Q4 | A 的确定性说明追加条件与措辞：按 `IRREVERSIBLE && SUCCEEDED` 判定，还是必须结合“本次由人工 approve/edit 恢复”？是否在内部 trace 留标记？ | 架构师 | 必须限定为“本次执行源于人工 approve/edit 决策且工具 `SUCCEEDED`”，避免未来非 HITL 的不可逆工具被误标“已批准”；reject/失败/挂起均不追加；只在模型上下文追加并可选记服务端内部 trace，不新增外部可见事件或字段 |
| Q5 | E 的落盘原料泛化范围：仅 `fetch_service_logs`，还是所有含 `raw_text`/`lines` 的工具结果？其他结构化工具（如 `get_service_metrics`）是否也要 prettify 落盘？ | 架构师 | 通用规则为“结果含非空字符串 `raw_text` 优先，其次非空字符串列表 `lines` 拼接，否则回退 canonical JSON”，但验收只针对行式日志；非行式结构化结果默认维持现状，避免无收益改变既有压缩统计；若需扩展须说明对 raw_tokens 与兼容性的影响 |
| Q6 | E 的 `raw_tokens` 计算口径是否改以多行原文为基准？与既有压缩比断言、报告基线是否兼容？ | 架构师、QA | **已裁决（采纳默认方案并明确口径）：`raw_tokens` 与压缩触发阈值 800 继续按 canonical observation（模型实际观测）计，不因投影变化；`raw_content` 与 summary 使用可读多行投影并写入**；`compressed_tokens < raw_tokens*0.25` 保持，验收不追溯修改历史证据 |
| Q7 | E 回读轮 `prompt_tokens` 门限取多少合适？ | 架构师、QA | **已裁决：目标 `< 60,000`（相对 93,347 基线下降约 ≥35%），作为真实链路效率验收目标；主门禁为确定性字节/行数/行号断言（AC-E1 至 AC-E4，如回读结果 `<4,096` 字节且 `<5%` 原文）**；token 数波动不作为替代确定性断言的理由，若真实链路未达目标须记录原因并由 lead 裁决 |
| Q8 | 旧格式 blob 兼容的边界：单行 canonical JSON 解析出 `lines` 数组时按行过滤；解析失败或无 `lines` 时如何降级？ | 架构师 | 命中后按提取出的行数组参与匹配与分页，`total_lines` 取行数；解析失败按原文本切行并强制受 `limit_lines` 约束、不抛异常；无可解析行的单行内容在无 keyword 时最多返回首段或明确截断标记（字段名不变）；须有单元测试覆盖 |
| Q9 | B 影响面确认：除 `tool_call.succeeded` 外，edit 后 `tool_call.failed`、checkpoint 状态中的工具调用参数是否也需统一为生效参数？`hitl_interrupt` 的 `editable_args` 是否保持模型原值？ | 架构师 | 所有终态事件（成功/失败）与 trace 使用生效参数；`hitl_interrupt.editable_args` 保持模型原参数语义不变；`tool_call.started.args` 维持生效参数；非 HITL 与 approve 行为零变化 |
| Q10 | C 的 GFM 支持子集：是否支持对齐冒号、单元格内行内代码/加粗、转义竖线、单元格多行？是否需要在系统提示层面同时引导少用复杂表格？ | 架构师、QA | 支持标准管道表、可选对齐冒号、单元格内既有行内语法与转义竖线；不支持 colspan/rowspan、嵌套表格与单元格内原始 HTML；格式残缺降级为文本；流式半成品须安全；不依赖提示词约束，提示词不作为替代修复 |
| Q11 | D 的清理责任层：在 store 发起上传时清空 `lastUpload`，还是仅在失败分支清空？是否在面板以 `uploadError` 隐藏旧卡片做双保险？ | 架构师 | 以 store 在发起新上传时清空 `lastUpload` 为主（旧卡片在上传中即消失），失败分支保持清空并写错误；面板可在有错误时隐藏成功卡做防御；须保证不改变公开方法签名与 SDK 无 DOM 依赖 |
| Q12 | F 回填范围是否仅限种子旧版？是否需要对其他历史库中同 entity 的断链行做泛化回填？ | 架构师、产品 | 仅回填种子实体旧版一行（及全新库初始化时的对应行）；不对其他记忆做泛化迁移；若未来需要泛化，另立变更并先做全量审计查询 |
| Q13 | QA 浏览器复验的自动化脚本与证据格式：临时脚本是否继续放 `/tmp` 不入库？是否更新既有 `report.json` 或新建修复轮证据目录？ | QA、lead | 浏览器验收须为真实写库与真实 LLM，不 mock；原始脚本仍不入库，最终证据以截图、报告与可复核摘录入 `docs/stage5-evidence/` 的新一轮修复证据（不覆盖 Stage 5 原始证据）；lead 清理并核对终态 |
| Q14 | 测试新增数据的清理归属与时机；修复轮是否需要重新备份数据库？ | lead、QA | **已裁决：由 lead 在启用 F 回填前完成 `memories` 逻辑备份并校验，QA 验收后保留证据清单交 lead 统一清理（QA 不擅自清理）**；G6 在最后一次写库测试后执行一次并留档 |

## 待确认 / 假设

- lead 已于 2026-12-17 评审通过架构设计与本说明书 v1.1，v1.1 为当前执行基线；架构师设计文档落盘路径为 `docs/STAGE5_FIX_DESIGN.md`，如 lead 另行指定以指派为准。
- 假设本轮全部在现有工作树内完成，任何人不得执行 commit/tag/push；验收通过后的收口提交与 `v0.5-e2e` 标签由用户另行授权。
- 前端按 lead 批准的方案使用无依赖 Node 原生测试（`apps/web/tests`、`packages/agent-sdk/tests`，可加 `test` 脚本），不引入测试依赖；组件 DOM 与流式行为以真实浏览器验收兜底。
- 假设 QA 路由与返工沿用团队既有规则（Engineer / QA / NoOne，最多 2 轮），遗留问题由 lead 裁决并记录。
