# AegisFlow Stage 5 缺陷修复技术设计（STAGE5_FIX_DESIGN）

## 0. 文档控制

| 项 | 内容 |
|---|---|
| 文档编号 | `aegisflow_stage5_fix_design` |
| 版本 / 状态 | v1.0 / 待 lead 评审（评审通过前不派工、不实施） |
| 上游依据 | `docs/STAGE5_FIX_BRIEF.md` v1.0（范围冻结版）；`docs/STAGE5_REVIEW.md`；`docs/stage5-evidence/QA_REPORT.md`、`report.json` |
| 工程事实源 | `AGENTS.md`、`CLAUDE.md`、`docs/SPEC.md`（6.2、6.3、7.2、8.2、9.3、12）、`docs/WORKFLOW.md` Stage 5、`docs/ADR.md`、`docs/CODING_STANDARDS.md` |
| 代码基线 | 分支 `feat/stage-4-frontend` @ `bd944fb`；工作树含 Stage 5 验收产物、方案 A Fork 改动与 `.agents/` 记忆，均未提交 |
| 作者 / 唯一写入 | 高见远（software-architect）；本任务只写 `docs/STAGE5_FIX_DESIGN.md` |
| 本轮边界 | 仅修复 A–F；不进入 Stage 6（`evals/runner.py`、60 条离线评测集、README 收尾不触碰）；不执行 commit / tag / push |

本设计只回答一件事：A–F 各自为什么发生、由哪一层修、修成什么契约、如何证明修好了、失败时如何退回。所有新增内部字段与标记均为服务端内部或已锁定的同名同型字段取值修正，不新增客户端可见的 REST/SSE 字段名，不改任何表结构。

---

## 1. 背景、目标、约束与证据基线

### 1.1 背景与目标

Stage 5 的端到端与浏览器验收已通过（e2e 4/4 两轮、全量 137 passed、浏览器 7 项 DoD），同时稳定复现六项缺陷。用户已确认修复，但要求按公司级变更管理推进：先做系统性技术分析，再实施，不做只覆盖表象的最小补丁。设计对应 PRD 的三个正交目标：

| 目标 | 本设计承担的机制 |
|---|---|
| G1 事实一致性 | A：控制面 provenance 与数据面静态元数据分离，运行时唯一结果视图注入人工生效事实；B：coordinator 持有生效参数解析权，经 `ToolOutcome` 流向 SSE、`run_traces`、ToolMessage 与后续 LLM 历史 |
| G2 回读效率与界面可靠性 | E：落盘/摘要用可读投影、阈值与 `raw_tokens` 用模型观测口径，reader 按行过滤分页并兼容旧 blob；C：纯函数块级解析 + React 节点渲染受限 GFM 表；D：以上传尝试为单位的生命周期状态机 |
| G3 变更可控与数据洁净 | F：bootstrap 同事务幂等回填种子指针；全量方案遵守 N1–N12，无 DDL、无新依赖、无越界文件 |

### 1.2 约束（逐条映射到设计动作）

| 编号 | 设计动作 |
|---|---|
| N1 锁定契约 | 9 类 SSE 事件名与字段名、REST 路径/请求/响应结构全部不变；B 只修正 `args` 取值，A 不改 `tool_call` payload，E/C/D 不改 API |
| N2 不改 DDL | 不新增表/列/索引；F 只 `UPDATE memories.superseded_by`；E 不改 `artifact_blobs` 结构，只改新写入内容的格式 |
| N3 SDK 无 DOM | D 新增的 `uploadLifecycle.ts` 只依赖类型与纯函数，不引用 `window`/`document`；`check-isolation.mjs` 的门禁继续生效 |
| N4 不增依赖 | C 用自研纯解析器，不引入 markdown/表格库；D/E/F/A/B 不新增 Python/JS 包；前端零依赖测试使用 Node 内置 `node:test` |
| N5 不进入 Stage 6 | `evals/` 与根 `README.md` 不在任何任务的写范围 |
| N6 不 commit/tag | 交付留在工作树；每批开工前保存被改文件基线副本用于按文件回退 |
| N7 不弱化护栏 | A 只做执行后语义供给，不参与审批判定、不放宽 preconditions 或 HITL；F 不改记忆检索条件 |
| N8 KV-Cache 稳定前缀 | 不改 `ContextManager`、`TOOL_USAGE_RULES`、工具 Schema 序列化；A 的说明只进入对应调用的 `ToolMessage`；E 不改模型观测文本与 `ARTIFACT_REF` 格式 |
| N9 MCP 契约与历史数据 | MCP Server 无 diff；`saga_steps.result_json` 保持原始结构化结果；旧 `artifact_blobs` 不回写 |
| N10 不删除/覆盖双时态 | F 只填 `superseded_by`，不碰 `content`、`valid_from`、`valid_to`、`volatility`、`ingested_at`、`source_thread` |
| N11 不顺手重构 | 改动文件严格限定在第 9.2 节清单；新增的是两个可测纯逻辑模块及其测试目录 |
| N12 不以提示词或前端掩盖 | C 真实渲染 `<table>`；B 断言直接检查 SSE 终态 `args` 与 `/trace`；A 断言不依赖 LLM 措辞的确定性单测 + 真实 LLM 端到端双向断言 |

### 1.3 证据基线（含口径校正与本地确定性复算）

**验收证据（只读引用，不改原证据文件）**

| 项 | 基线值 | 来源 |
|---|---|---|
| e2e 四剧本 | 两轮 4/4（171.28s、177.80s）；lead 清理后复跑 `4 passed in 215.37s` | `STAGE5_REVIEW.md` 1.1/1.2、`backend-e2e-pytest.log` |
| 全量回归 | `137 passed, 10 warnings in 207.76s` | `backend-full-pytest.log` |
| A 现场 | 线程 `e5189cae…`、tx `5f7126c2…`；DB `COMMITTED`、step `EXECUTED`、`current_state=THROTTLED_50`、真实遥测 `THROTTLED_50`；最终回答称尚未批准、未执行；`badcase_final_answer_claims_pending=true` | `report.json.phases.industrial_hitl_edit`、截图 15/16 |
| B 现场 | 同一轮 `/resume`：`started.args.target_state=THROTTLED_50`、`succeeded.args.target_state=CLOSED`、`saga_steps.args_json=THROTTLED_50`；`run_traces` 同 payload | `report.json.phases.industrial_hitl_edit.resume_sse_tool_calls`、`STAGE5_REVIEW.md` 2.2 |
| E 回读轮（校正后） | 父线程 `f4c49fb4…`、tx `06ff1dd3…`：`prompt=93,347 / cached=36,864 / completion=1,090 / latency=29,941ms`；e2e case4：`prompt=93,085 / completion=679 / latency=32,466ms` | `STAGE5_REVIEW.md` 2.3、1.2、1.4 |
| E 错误归属排除 | `111,055 / 108,224 / 574` 属于 Fork 子线程 `fork-a010a9f9…` 继续 `get_service_metrics` 的轮次，不得作为 E 基线 | `STAGE5_REVIEW.md` 1.4、`QA_REPORT.md` 第 71 行勘误 |
| 旧 blob | `artifact_blobs.raw_content` 单行 canonical JSON；验收记录长度 65,827 B，`raw_tokens=23,445`、`compressed_tokens=86`、摘要 `lines=1`；274 行日志 | `QA_REPORT.md` 2.5、`STAGE5_REVIEW.md` 2.3 |
| F 现场 | 旧版 `well_03_pressure_threshold`（10.0 MPa，id `71ee041a…`）`valid_to` 非空、`superseded_by=NULL`；新版 `3684fddb…` 为唯一现行版 | `STAGE5_REVIEW.md` 3、`report.json` |
| 数据终态 | `domains=2 / memories=3 / knowledge_documents=2 / knowledge_chunks=14`；运行态表全 0；MCP `OPEN/ALARM/12.73MPa`、`replicas=4/DEGRADED`；health 200 ok | `STAGE5_REVIEW.md` 4.2 |

**本设计新增的确定性复算（只读调用现有 `fetch_service_logs(service="payment-svc", limit=250)` 与 `ContextCompactor.build_summary/count_tokens`，cl100k_base；未改任何文件）**

| 指标 | 现状：canonical observation（模型原本将收到的文本） | 修复后落盘/摘要：可读投影 `raw_text` |
|---|---|---|
| 物理行数 | 1（换行被 JSON 转义为两字符 `\n`） | 274 |
| 字节数 | 65,835（验收记录 65,827，8 字节差异来自运行时序列化细节，不影响结论） | 32,109 |
| cl100k_base tokens | 23,445 | 11,488 |
| 错误码出现次数（`\bERR_[A-Z0-9_]+\b`） | 含 `raw_text`、`lines`、`error_code_stats` 键的重复计数（旧摘要显示重复计数） | `ERR_OOM_HEAP_512MB=2`、`ERR_TIMEOUT_UPSTREAM_504=2`，与工具返回的 `error_code_stats` 一致 |
| 摘要 | `lines=1; …first={` 开头整串 JSON 截断片段 | `lines=274; codes=ERR_OOM_HEAP_512MB=2,ERR_TIMEOUT_UPSTREAM_504=2; first=2025-03-18T02:00:00.000Z INFO …; last=2025-03-18T02:04:09.249Z INFO …` |
| 摘要 tokens（`compressed_tokens`） | 86（验收记录） | 117（≤150 预算） |
| 命中行 | 唯一一行 = 整份原文；`content` 约 65.8 KB | OOM 2 行共 261 B；TIMEOUT 2 行共 281 B；默认无 keyword 前 40 行共 4,786 B |

**基线勘误项（需 lead 交产品在说明书修订记录登记）**：说明书 AC-E1 写的 `ERR_OOM_HEAP_512MB=4、ERR_TIMEOUT_UPSTREAM_504=4` 与当前 MCP 模拟日志不一致——当前 `fetch_service_logs` 返回 `error_code_stats={ERR_OOM_HEAP_512MB: 2, ERR_TIMEOUT_UPSTREAM_504: 2}`，可读原文逐行统计同为 2。E 的验收断言应改为“摘要 `codes=` 与工具返回的 `error_code_stats`、可读原文逐行统计三者一致（当前=2）”，不得硬编码 4；这是口径修正，不降低验收强度。另外，说明书的 65,827 B 与本地复算 65,835 B 属同一量级，无需修改。

### 1.4 设计原则

1. **控制面事实不由数据面推断**：是否经过人工审批、是否执行成功，以 `SagaCoordinator`/LangGraph 控制流的运行时证据为准，绝不解析 MCP 返回体里的 `requires_hitl`、`risk_level` 来判断状态。
2. **单一事实源**：生效参数只在 coordinator 合并一次；展示、SSE、trace、Saga、模型上下文全部取自同一结果对象。
3. **投影分离**：同一次工具结果有三个消费面——模型观测（canonical observation / `ARTIFACT_REF`）、持久化原文（`artifact_blobs.raw_content`）、审计结构（`saga_steps.result_json`）。三者用途不同，允许表示不同，但语义必须互相一致。
4. **纯逻辑可测**：前端解析与状态机、后端结果视图组装、原文投影、旧 blob 解码都实现为无 I/O 的纯函数，可用零依赖断言覆盖；LLM 行为只作端到端证据，不替代确定性断言。
5. **向后兼容只读**：旧 checkpoint、旧 `run_traces`、旧 blob、旧记忆行不被改写；新代码对旧数据只读兼容。

---

## 2. 缺陷 A：HITL 执行结果与静态审批元数据的语义分离

### 2.1 现象与影响面

人工 approve 或 edit 后，工具已真实执行，DB 事务 `COMMITTED`、step `EXECUTED`、真实阀门遥测已变更、SSE `tool_call.succeeded` 与结果预览均显示 `current_state=THROTTLED_50/CLOSED`；但模型在收到工具结果后的下一轮 `agent_planner` 仍输出“收到 requires_hitl=true 的挂起结果后立即停止 / 尚未获得人工批准 / 未执行任何其他工具 / 未产生任何状态变更”。同一屏的回答与工具卡、Saga 栈、遥测直接矛盾。对操作员是安全相关误导（可能重复审批或重复下发高危关阀/限流），对自动化消费方是事实不一致，对 `memory_writer` 是潜在污染源：它从最终 `ToolMessage` 文本抽取“写操作结果确认的状态变更”，如果看到 `requires_hitl=true` 与“未执行”，可能不记录已发生的状态变更，甚至记录错误结论。

### 2.2 完整根因链

1. **工具数据面**：`mcp_servers/industrial_scada_server/server.py` 中 `set_well_valve_state` 在执行后返回 `previous_state / current_state / post_state / executed_at`，同时**固定**携带 `requires_hitl: True`、`risk_level: "IRREVERSIBLE"`、`compensate_tool: None`、`impact_diff`。这些字段是该工具固有风险属性的静态元数据，设计上供审批卡素材与策略描述使用，不代表调用处于挂起态。
2. **协调器**：`backend/app/core/saga/coordinator.py:443-451,477` 在 `_attempt_execution` 中把工具结果 `canonical_json(result)` 原样放进 `ToolOutcome.observation`，成功时 `ToolStatus.SUCCEEDED`；`resume_hitl`（`582-650`）执行人工决策后返回该 `ToolOutcome`，没有任何“本次由人工决策恢复”的结构化证据字段。
3. **图编排**：`backend/app/core/graph/builder.py:733-750` 在 `interrupt()` 恢复后调用 `resume_hitl`，仅把 `started` 事件带上 `effective_args`，随后 `755` 行 `_finish_tool_call(state, runtime, started, call, outcome, executed)` 没有任何 provenance 入参。
4. **模型上下文组装**：`_finish_tool_call` 的 `SUCCEEDED` 分支（`788-841`）把 `observation`（或压缩后的 `ARTIFACT_REF`）直接作为 `ToolMessage.content`（`824` 行），不附加任何运行时语义。模型最后看到的工具消息因此是“包含 `requires_hitl: true`、`risk_level: IRREVERSIBLE`、`current_state: THROTTLED_50`”的一串 JSON，而没有一句话说明前两者是静态属性、本次已经人工批准并执行完毕。
5. **后续消费者**：下一轮 `agent_planner` 通过 `_to_openai_message` 原样携带该 `ToolMessage`（`208-239`）；`memory_writer` 的 `_extract_candidates`（`1234-1314`）把 `ToolMessage` 文本按 `text_value[:800]` 写入抽取提示（`1268` 行），后续轮次与记忆抽取都继承同一个歧义。
6. **为什么不是模型偶发**：reject 路径由 `saga_rollback_node` 写入 `HITL_REJECTED: …` 与 `SAGA_ROLLBACK_REPORT`，语义明确，模型回答正确；问题只在“成功执行后的返回体自带审批元数据”这一确定性输入冲突上，approve 与 edit 两条路径稳定复现。

### 2.3 备选方案对比

| 方案 | 做法 | 评估与不选理由 |
|---|---|---|
| A-1 改 MCP 返回值 | 执行成功后删去或改写 `requires_hitl` 等字段 | 违反 N9 与 SPEC 9.2 工具返回契约；改变 `saga_steps.result_json` 的历史对照基线；字段是工具固有元数据，删掉会让其他消费者失去风险描述。不选 |
| A-2 在 builder 里按 `IRREVERSIBLE && SUCCEEDED` 直接追加说明 | 仅在 `_finish_tool_call` 依据策略风险与状态追加一段固定文字 | 能缓解本场景，但判定依据是“工具类型 + 成功”而非“本次由人工决策恢复”：未来任何非 HITL 路径调用不可逆工具、或回放/补偿场景，都可能被误标“已批准”。不选为唯一机制（本设计保留为“附加条件”之一） |
| A-3 清洗 observation | 成功后从结果 JSON 里移除 `requires_hitl`、`risk_level`、`impact_diff` 再写入 `ToolMessage` | 篡改了工具观测与 `result_preview` 的对照关系；靠字段黑名单维护，工具新增审批字段即失效；仍然没有告诉模型“已经执行完毕”。不选 |
| A-4 系统提示词 / 工具说明补充 | 在 `TOOL_USAGE_RULES` 或 system prefix 写“requires_hitl 是静态标注” | 属于 Prompt 软约束，ADR-003 明确安全相关语义不得只靠软约束；且改动 `Message[0]` 字节会改变所有会话的静态前缀。可作为长期文档化补充，但不能作为修复。不选 |
| **A-5（推荐）控制面 provenance + 运行时结果视图** | coordinator 在人工 approve/edit 恢复时把决策证据写入 `ToolOutcome`；builder 在模型可见内容的唯一组装点按 provenance 生成确定性说明并置于 `ToolMessage` 首部；观测原文、`result_preview`、`saga_steps.result_json` 不动 | 判定来自控制流事实而非数据字段；只在实际人工决定且成功时出现；对后续 planner 与 memory_writer 同时可见；可纯函数单测；不改 MCP/SSE/DDL/静态前缀。推荐 |

### 2.4 推荐方案

**语义分层**

```
控制面（是否人工审批、是否成功）       数据面（工具返回了什么）
SagaCoordinator.resume_hitl            MCP result: requires_hitl=true,
  └─ HitlResolution(decision, ...)       risk_level=IRREVERSIBLE, impact_diff,
       ↓                                 current_state=THROTTLED_50, ...
ToolOutcome.hitl_resolution            ToolOutcome.result / observation（不变）
       ↓                                        ↓
       └──────── builder._compose_tool_result_for_model ────────┘
                         ↓
       ToolMessage.content = notice（仅人工批准且成功时） + "\n\n" + base（observation 或 ARTIFACT_REF）
       SSE result_preview / run_traces 记 base 预览（不变）
       saga_steps.result_json / artifact_blobs.raw_content（不变）
```

**数据结构（`backend/app/core/saga/coordinator.py`）**

```python
class HitlResolution(BaseModel):
    """人工审批决定在运行时生效的 provenance；仅 resume_hitl 的 approve/edit 路径写入。"""
    decision: Literal["approve", "edit"]
    edited_args: dict[str, Any] = Field(default_factory=dict)   # approve 时为空 dict


class ToolOutcome(BaseModel):
    # …现有字段不变…
    effective_args: dict[str, Any] | None = None   # 实际用于执行/报告的生效参数（所有已进入执行的结果）
    hitl_resolution: HitlResolution | None = None  # 仅 approve/edit 恢复路径非空；reject/普通调用为 None


class HitlDecision(BaseModel):
    # …现有字段不变…
    def effective_args(self, original: Mapping[str, Any]) -> dict[str, Any]:
        """唯一的生效参数解析：approve/reject 等于原参数；edit 在原参数上浅合并 edited_args。"""
        merged = dict(original)
        if self.decision == "edit":
            merged.update(self.edited_args)
        return merged
```

`ToolOutcome.hitl_resolution` 是 A 与 B 共用的证据：A 读它决定是否注入说明，B 读 `effective_args` 决定事件参数，两个职责互不耦合。

**运行时结果视图（`backend/app/core/graph/builder.py`）**

```python
HITL_EXECUTED_MARKER = "HITL_APPROVED_AND_EXECUTED"


def build_hitl_executed_notice(
    tool_name: str, outcome: ToolOutcome, policy: ToolPolicy
) -> str:
    """仅当「本次由人工 approve/edit 恢复」且「工具 SUCCEEDED」且「策略 IRREVERSIBLE」时返回确定性说明，否则返回 ""。

    判定只读控制面证据 outcome.hitl_resolution 与 outcome.status，
    绝不读取 result 里的 requires_hitl/risk_level 字段。
    """


def _strip_runtime_notice(content: str) -> str:
    """把 ToolMessage.content 剥离前置运行时说明，还原供解析的 observation/ARTIFACT_REF。"""
```

固定说明文本（单行，确定性拼接，可带来自 `outcome.result` 的事实）：

```
HITL_APPROVED_AND_EXECUTED: decision={approve|edit}; tool={tool_name}; 人工审批已生效，工具已实际执行成功；current_state={值}; previous_state={值}; executed_at={值}; effective_args={canonical_json(effective_args)}；返回体中的 requires_hitl、risk_level、impact_diff、compensate_tool 是工具的静态审批元数据，不代表当前仍在等待审批，请以 current_state、previous_state、post_state、executed_at 为准。本次调用已完成，不得再次调用同一工具或再次请求人工审批，不得声称操作仍待审批或未执行。
```

- `current_state` 取 `outcome.result["current_state"]`（缺失时回退 `_state_from_payload(result)` 得到的值并显式写 `current_state={value}`；stub 返回 `current_state=THROTTLED_50` 时字面量出现）。
- `previous_state`、`executed_at` 仅在存在时拼接对应 `key=value`，缺省不写空键；`effective_args` 始终写出，用于 edit 审计可见。
- 说明文本以 `HITL_EXECUTED_MARKER` 开头，后随 `\n\n` 与原 `base` 拼接；无说明时 `ToolMessage.content == base` 逐字节不变。

**置于首部而不是尾部的原因**

1. `memory_writer` 的 `_extract_candidates` 对每条 `ToolMessage` 取 `text_value[:800]`（`builder.py:1268`）。`set_well_valve_state` 的 canonical JSON 观测约 900–1,200 字符，尾部追加的说明会被截掉，记忆抽取仍会看到被截断的含 `requires_hitl` 的 JSON 头部；放首部保证 planner 与 memory_writer 都先读到认证事实。
2. 原观测文本在说明之后完整保留，`saga_steps.result_json`、`artifact_blobs`、`result_preview` 均未改动。
3. 唯一需要适配的解析器是 `builder._infer_current_value`（`952-977`），它把 `ToolMessage.content` 当 JSON 或 `ARTIFACT_REF` 解析；改为先 `_strip_runtime_notice(raw)` 再解析，使后续 HITL 影响面的 `current_value` 推断仍取到本次成功后的状态，而不是跳过或误取更早的只读观测。

**各分支行为矩阵（A）**

| 场景 | `hitl_resolution` | `ToolMessage.content` | `tool_call` 终态 | `result_preview` / `run_traces` | `saga_steps.result_json` | UI 预览 |
|---|---|---|---|---|---|---|
| 挂起等待（`hitl_interrupt`） | 无（未进入 `_finish_tool_call`） | 不写 ToolMessage | 无终态事件 | 无 | 无 step | 审批卡阻塞 |
| 人工 approve 后成功 | `decision=approve, edited_args={}` | 说明 + `\n\n` + base；含标记、`current_state` 实际值、`effective_args=原参数` | `started`（原参数）→`succeeded`（原参数，同上） | preview 为 base 前 300 字符（与修复前同一 base） | 原始结果不变（`current_state` 已生效后值） | 成功，参数原值，结果 `current_state` |
| 人工 edit 后成功 | `decision=edit, edited_args={...}` | 说明（含 `effective_args` 人工值）+ base | `started`/`succeeded` 均为 `effective_args`（见 B） | preview 为 base（不改） | `args_json`/`result_json` 为生效值（现状已正确） | 成功，参数人工值 |
| 人工 approve/edit 后工具失败 | 非空，但 `status=FAILED` | 不写成功 ToolMessage；由 `saga_rollback_node` 写 `SAGA_ROLLBACK_REPORT`（无标记） | `started`（生效参数）→`failed`（生效参数） | preview 为失败观测（无标记） | 无成功 step，回滚报告不变 | 失败/已回滚 |
| 人工 reject | None | 由 `saga_rollback_node` 写 `HITL_REJECTED: …` 与 `SAGA_ROLLBACK_REPORT`（无标记） | 只有 `failed`（原参数，保持现状），无 `succeeded` | 同左 | 未执行，不入栈；既有补偿不变 | 回滚卡 |
| 普通 READ（遥测、联锁、指标、日志、`read_artifact_blob`） | None | 与修复前逐字节一致 | 不变 | 不变 | 不压栈 | 不变 |
| 普通 WRITE_REVERSIBLE（工单、扩缩容、补丁、巡检留痕） | None | 与修复前逐字节一致 | 不变 | 不变 | 不变 | 不变 |
| 前置护栏拦截 `PRECONDITION_VIOLATION` | None | 确定性拦截文案，无标记 | `started`→`failed`，args 原参数 | 不变 | 无 step | 失败 |
| 未来非 HITL 路径调用 IRREVERSIBLE | None | 无标记（即使 `SUCCEEDED`） | 不变 | 不变 | 不变 | 不变 |

**可观测性**：在 `_finish_tool_call` 发出说明的分支增加一条结构化日志 `log_event(logger, "hitl_approved_executed", thread_id=…, tx_id=…, node="tool_executor", tool=…, decision=…, effective_args=effective_args)`。不新增 `run_traces` 行、不向 `run_traces` payload 增键、不发新 SSE 事件，避免 `/trace` 与前端轨迹树出现未知事件类型；排查证据来自结构化日志、checkpoint 中的 `ToolMessage` 说明以及既有 `tool_call.succeeded`/`saga_steps`。

**兼容旧数据与失败模式**：旧线程的 checkpoint `ToolMessage` 没有说明，不影响新轮次读取历史（历史事实仍是旧的原始观测）；新代码不回写旧 checkpoint。若某工具结果缺 `current_state`，说明仍包含标记与“已人工批准并实际执行成功”的通用事实，并写出 `effective_args`，不会因取值为空而抛异常。若 `_strip_runtime_notice` 遇到无说明的历史文本，原样返回，行为不变。若说明文本生成中出现不可序列化的参数（实际不会：args 来自 JSON），`canonical_json` 已按现有方式工作，失败将显式抛出而不是静默省略。

### 2.5 缺陷 A 文件级改动点

| 文件 | 改动 |
|---|---|
| `backend/app/core/saga/coordinator.py` | 新增 `HitlResolution`；`ToolOutcome` 增 `effective_args`、`hitl_resolution`；`HitlDecision.effective_args()`；`resume_hitl` 在 approve/edit 路径写两者（含 precondition-violation 返回分支）；`reject` 分支返回的 `ToolOutcome` 不带两者 |
| `backend/app/core/graph/builder.py` | 新增 `HITL_EXECUTED_MARKER`、`build_hitl_executed_notice`、`_strip_runtime_notice`；`_finish_tool_call` 成功分支组装 `notice + base` 写入 `ToolMessage`、`_emit_final` 仍用 `_preview(base)`、记录 `hitl_approved_executed` 日志；`_infer_current_value` 解析前剥离说明 |
| 测试 | 新增 `backend/tests/test_stage5_fix_hitl.py`（A/B 确定性测试，含 stub MCP caller 返回带 `requires_hitl=true` 的成功结果）；扩展 `backend/tests/test_stage3_hitl_fork.py` 现有 approve/edit 测试的 ToolMessage 断言；`backend/tests/test_e2e_workflows.py` 由 QA 在 T05 增加真实 LLM 断言 |
| 不改 | `mcp_servers/**`、`backend/app/core/context/manager.py`、`backend/app/core/stream.py`、`backend/app/api/**`、`packages/**`、`apps/**` |

### 2.6 缺陷 A 验收矩阵

| AC | 测试层与断言 |
|---|---|
| AC-A1 | `test_stage5_fix_hitl.py`：真实 PG/Redis + 图编排 + stub `McpCaller`（`set_well_valve_state` 返回含 `requires_hitl=true`、`risk_level=IRREVERSIBLE`、`impact_diff`、`current_state=THROTTLED_50` 的成功 dict），approve 与 edit 各跑一遍：恢复后的 `ToolMessage.content` 以 `HITL_APPROVED_AND_EXECUTED` 开头，含“人工审批已生效”“工具已实际执行”、`current_state=THROTTLED_50`、`decision=approve|edit`、`effective_args=`；下一轮 `ScriptedLLM.stream_calls[-1].messages` 的工具消息含同一标记；`memory_writer` 的 `invoke_calls[-1]` 提示词含同一标记且位于 800 字窗口内；对 `build_hitl_executed_notice` 做纯函数单测覆盖 8 种分支（成功 approve/edit、失败、reject 无 provenance、普通工具、缺 current_state、非 IRREVERSIBLE、结果含 `requires_hitl=false` 不会被当判定依据） |
| AC-A2 | 同文件：reject 恢复后 ToolMessage 含 `HITL_REJECTED` 与 `SAGA_ROLLBACK_REPORT`、不含标记；挂起轮无该工具 ToolMessage；普通 READ `get_service_metrics`、普通 WRITE `log_inspection_event` 的 ToolMessage 与无说明时逐字节相同；真实 e2e reject 回归保持通过 |
| AC-A3 | `test_e2e_workflows.py::test_case3…` 在 approve 与 edit 两次 `/resume` 最终回答上断言：不含 `等待人工审批`、`尚未获得人工批准`、`尚未批准`、`尚未执行`、`未执行任何其他工具`、`未产生任何状态变更`、`仍未执行`、`操作仍挂起`；正向含实际状态 `CLOSED`（approve）或 `THROTTLED_50`（edit）与“已执行/已生效/已批准”语义；不含再次请求审批的表述（如同时含“请人工…审批”与“尚未”）。两次完整 e2e 均成立 |
| AC-A4 | 浏览器真实链路 edit（保留 approve 证据）：最终回答无待在审批措辞、含 `THROTTLED_50` 与执行生效语义；同屏工具卡“成功”、Saga“已提交”、step args 人工值、遥测一致；`badcase_final_answer_claims_pending=false` |
| AC-A5 | T05 连续两次 e2e 全绿且 A 的最终回答断言两次通过，日志留档 |
| AC-A6 | `git diff --stat mcp_servers/` 为空；`saga_steps.result_json` 字段与修复前同义、无删改；SSE 字段集合与 `assert_event_contract` 全过；`run_traces` 的 `tool_call` payload 键集合不变（A 只改 ToolMessage 与结构化日志） |

---

## 3. 缺陷 B：最终生效参数 single source of truth

### 3.1 现象与根因链

人工 `decision=edit` 把 `target_state` 从 `CLOSED` 改为 `THROTTLED_50` 后，真实执行、`tool_call.started.args`、`saga_steps.args_json/result_json`、`saga_transactions`、真实 MCP 遥测全部为 `THROTTLED_50`，但同轮 `/resume` 的 `tool_call.succeeded.args` 与 `run_traces` 的 `tool_call` 终态 payload 为模型原参数 `CLOSED`。

1. `builder.py:664-666`：`_tool_executor` 从最后一条 `AIMessage.tool_calls` 取 `call`，`args = dict(call["args"])` 是模型原始提议。
2. `builder.py:738-745`：`resume_hitl` 在 coordinator 内部自行合并 `edited_args` 并实际执行；`builder.py:746-748` 又**重复实现**一次合并 `effective_args = dict(args); if decision == "edit": effective_args.update(decision.edited_args)`——同一个语义两处实现，已经有漂移风险。
3. `builder.py:750`：`effective_args` 只用于 `_emit_tool("started", …)`；`755` 行 `_finish_tool_call` 不接收它。
4. `builder.py:777-786`：`_finish_tool_call._emit_final` 固定 `"args": dict(call["args"])`；`821` 行成功、`843` 行失败都调用它；`_trace_event`（`483-500`）把同一 payload 写入 `run_traces`，因此 `/api/v1/threads/{id}/trace` 也回退为原参数。
5. `packages/agent-sdk/src/store.ts:494-503`：终态事件按 `(tool, txId)` FIFO 找到 `started` 记录后只更新 `status` 与 `resultPreview`，保留 `started.args`，所以 Web 工具卡显示正确并掩盖了 SSE 终态字段错误。修复后 SDK 不应再依赖这一巧合。

### 3.2 备选方案对比

| 方案 | 做法 | 评估 |
|---|---|---|
| B-1 仅改 `_emit_final` 回退读取 `started.args` 或查缓存 | 在 builder 内保存上一次 started 的参数给终态用 | 仍是两处状态，同一轮多工具/重放/异常路径下容易错配；cooridnator 与 builder 各自合并的问题仍在。不选 |
| B-2 在恢复分支复制 `call` 并覆盖 `args = effective_args` 后传入 `_finish_tool_call` | 最小改动，终止值正确 | `call` 是 AI 消息的模型提议，把它改写为生效值会让 builder 内部“模型提议”与“实际执行”混为一体，后续若有人用该 `call` 写回 checkpoint 或审计会伪造历史；且合并逻辑仍在 builder 与 coordinator 两处。不选 |
| B-3 把 `AIMessage.tool_calls` 的 arguments 改成生效参数持久化 | 让后续历史也“看起来”是人工参数 | 破坏 OpenAI `tool_calls`/`tool` 协议语义：assistant 消息代表模型当时输出，人工改参是运行时决定；悄悄改写 checkpoint 历史既伪造审计，又改变已生成消息的字节。禁止。不选 |
| **B-4（推荐）coordinator 独占解析权 + ToolOutcome 携带结果 + builder 只消费** | `HitlDecision.effective_args()` 作为唯一合并函数；`ToolOutcome.effective_args` 由执行层盖章；`resume_hitl` 记录 `hitl_resolution`；builder 删除本地合并，`started`/终态事件、`run_traces`、模型上下文统一取 `outcome.effective_args`；`AIMessage.tool_calls` 保持模型原提议，人工生效事实经 ToolMessage 说明（含 `effective_args`）进入后续 LLM 历史 | 事实源唯一、协议不伪造、审计双轨（提议=模型原参数，生效=人工合并参数）清晰可测。推荐 |

### 3.3 推荐方案：数据流与签名

```
POST /resume {decision: edit, edited_args: {target_state: THROTTLED_50}}
  └─ chat.py → AgentGraph._tool_executor
       ├─ HitlDecision.model_validate(payload)
       ├─ coordinator.resume_hitl(tx_id, tool_name, args, decision, executed_tools, current_value)
       │     ├─ effective = decision.effective_args(args)          # 唯一合并点（浅合并，保留未修改键）
       │     ├─ outcome = _execute_with_guards(..., args=effective)
       │     │     └─ MCP call_tool(..., effective) → _attempt_execution → _append_step(args=effective, result=原始结果)
       │     │     └─ outcome.effective_args = dict(effective)       # 所有已进入执行的结果统一盖章
       │     ├─ outcome.hitl_resolution = HitlResolution(decision, edited_args)
       │     └─ return outcome
       ├─ if outcome.status is not REJECTED:
       │     _emit_tool("started", "", event_args=outcome.effective_args or args)   # SSE + run_traces
       └─ _finish_tool_call(state, runtime, started, call, outcome, executed,
                            effective_args=outcome.effective_args)                    # 新关键字参数
             ├─ _emit_final(status, preview)：payload["args"] = dict(effective_args if effective_args is not None else call["args"])
             │     ├─ event_publisher.publish(thread_id, "tool_call", payload)        # SSE succeeded / failed
             │     └─ _trace_event(..., EVENT_TOOL_CALL, payload)                     # run_traces 同一 payload
             ├─ ToolMessage(content=notice + base 或 base)                             # 模型后续历史（含 effective_args 于说明中）
             └─ _complete_node(...)
```

**具体签名**

```python
# backend/app/core/saga/coordinator.py
class HitlDecision(BaseModel):
    def effective_args(self, original: Mapping[str, Any]) -> dict[str, Any]: ...

class ToolOutcome(BaseModel):
    effective_args: dict[str, Any] | None = None
    hitl_resolution: HitlResolution | None = None

class SagaCoordinator:
    async def execute_tool(self, *, tx_id: str, tool_name: str, args: Mapping[str, Any] | None = None,
                           executed_tools: Collection[str] = (), current_value: Any = None) -> ToolOutcome:
        """非 HITL 路径：签名不变；_execute_with_guards 返回前为 outcome.effective_args 赋值。"""

    async def resume_hitl(self, *, tx_id: str, tool_name: str, args: Mapping[str, Any],
                          decision: HitlDecision | Mapping[str, Any],
                          executed_tools: Collection[str] = (), current_value: Any = None) -> ToolOutcome:
        """approve/edit：effective = parsed.effective_args(args_dict)；
        以 effective 调 _execute_with_guards；结果带 effective_args 与 hitl_resolution。
        reject：不变（返回 REJECTED，无 effective_args / hitl_resolution）。"""

    async def _execute_with_guards(self, *, tx_id: str, domain_id: str, policy: ToolPolicy,
                                   tool_name: str, args: dict[str, Any]) -> ToolOutcome:
        """加锁（非 READ）→ _attempt_execution → 释放锁；所有返回分支（含 LOCK_CONFLICT）都写
        outcome.effective_args = dict(args)。"""

# backend/app/core/graph/builder.py
async def _finish_tool_call(self, state: AgentState, runtime: Runtime[GraphContext], started: float,
                            call: dict[str, Any], outcome: ToolOutcome, executed: list[str],
                            *, effective_args: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """_emit_final 使用 effective_args（None 时回退 call["args"]）。"""

# _tool_executor 内（替换 746-755 的本地合并与调用）
if outcome.status is not ToolStatus.REJECTED:
    await _emit_tool("started", "", event_args=outcome.effective_args or args)
...
return await self._finish_tool_call(
    state, runtime, started, call, outcome, executed, effective_args=outcome.effective_args
)
```

**约束与语义**

- 浅合并语义保持现状：`edit` 时 `effective = {**original, **edited_args}`，只覆盖提交的键，不删除未提交的键，不校验未知键（与既有行为一致，不在本缺陷扩大安全校验）。
- `approve` 时 `effective == original`，所有事件取值与修复前相等；非 HITL 工具的 `outcome.effective_args == args`，终态取值不变；`reject` 的 `ToolOutcome` 无 `effective_args`，`failed` 事件回退 `call["args"]`（原参数），无 `succeeded`，与修复前一致。
- `_execute_builtin_artifact_read` 自带 `_emit`，参数不经人工编辑，不改。
- **审计双轨**：模型原提议（`CLOSED`）保留在 `AIMessage.tool_calls`（checkpoint 中的 assistant 消息与 `hitl_interrupt.editable_args`）；人工生效参数（`THROTTLED_50`）保留在 `ToolMessage` 的 `HITL_APPROVED_AND_EXECUTED … effective_args={...}` 说明、`tool_call.started/succeeded/failed.args`、`run_traces`、`saga_steps.args_json`、`saga_steps.compensate_args`（由生效结果解析）与真实 MCP 状态。OpenAI 协议只要求 assistant `tool_calls` 与 `tool` 消息按 `tool_call_id` 对应，`tool` 消息内容可自由为文本，因此不破坏历史合法性；`ScriptedLLM` 的 `validate_openai_history` 在每个单测中持续校验。
- **checkpoint 后续 LLM 历史**：下一轮 `agent_planner` 读到的 `AIMessage.tool_calls` 仍是模型原提议，紧随其后的 `ToolMessage` 首部说明写明 `decision=approve|edit` 与 `effective_args=…`，观测结果里 `current_state/previous_state/post_state` 也是生效后的状态；`memory_writer` 的抽取提示包含同一说明。历史不伪造，事实不丢失。
- **SDK**：`store.ts` 终态配对逻辑保持“保留 started 参数”，但新增的零依赖测试直接断言 `started.args === succeeded.args === THROTTLED_50`，使正确性不再依赖该保留行为；`ToolCallRecord.args` 仍为生效值，FIFO 配对不回归。

### 3.4 边界与失败模式

| 情形 | 行为 |
|---|---|
| edit 后成功 | `started.args = succeeded.args = effective_args`；`saga_steps.args_json` 同值；`run_traces`/`/trace` 同 payload 的 `args` 同值 |
| edit 后 MCP 持续失败（stub 触发） | `started.args = failed.args = effective_args`；失败观测 `TOOL_EXECUTION_FAILED`；触发既有回滚；`saga_steps` 不新增成功步骤；不出现 `succeeded` 事件 |
| approve 后成功/失败 | 生效参数等于原参数，事件与修复前等值（失败同 B-4 路径） |
| reject | 仅 `failed`（原参数）、`saga_rollback`、`SAGA_ROLLBACK_REPORT`；无 `succeeded`、无 `hitl_resolution` |
| 编辑后 `edited_args` 改 `node_id` 等任意键 | 沿用浅合并；`saga_steps.args_json`、事件、MCP 实参一致；补偿参数由生效结果与生效参数解析（现状如此，不新增变化） |
| 恢复时前置条件不再满足（异常状态） | 返回 `PRECONDITION_VIOLATION`，`started` 与 `failed` 的 `args` 仍取 `effective_args`，无成功说明（A 条件要求 SUCCEEDED） |
| 并发 | 同一线程同一时刻仅一个 `/resume` 流（既有 API 约束），`effective_args` 为 `ToolOutcome` 实例字段，随单次调用流转，无共享可变状态 |
| 重放（LangGraph interrupt 恢复） | 恢复后的代码只在 `interrupt()` 之后运行一次；`_finish_tool_call` 用传入的 `effective_args` 纯函数式构造 payload，不读全局状态 |

### 3.5 缺陷 B 文件级改动点与验收矩阵

| 文件 | 改动 |
|---|---|
| `backend/app/core/saga/coordinator.py` | `HitlDecision.effective_args()`；`ToolOutcome.effective_args/hitl_resolution`；`_execute_with_guards` 盖章；`resume_hitl` 用统一函数并写 provenance；`_append_step` 已在用生效参数，不动 |
| `backend/app/core/graph/builder.py` | `_tool_executor` 删除本地 `effective_args` 合并，改用 `outcome.effective_args`；`_finish_tool_call` 增 `effective_args` 关键字参数；`_emit_final` 使用它；`saga_rollback_node`、`_execute_builtin_artifact_read` 不改 |
| 测试 | `backend/tests/test_stage5_fix_hitl.py`：B 矩阵全部确定性用例（edit 成功/失败、approve、reject、非 HITL read/write）；扩展 `backend/tests/test_stage3_hitl_fork.py::test_edit_decision_applies_edited_args_and_commits` 断言 `started.args == succeeded.args == {…THROTTLED_50…}` 与 checkpoint 中 AIMessage 仍为 `CLOSED`、ToolMessage 含 `effective_args` 与 `THROTTLED_50`；`backend/tests/test_e2e_workflows.py` 由 QA 增强 |

| AC | 测试层与断言 |
|---|---|
| AC-B1 | 真实 e2e case3 edit：`/resume` SSE `tool_call.started.args == tool_call.succeeded.args == {node_id:well-03,reason:…,target_state:THROTTLED_50}`，`node_id/reason` 保留 |
| AC-B2 | e2e SQL：`run_traces` 中 `event_type='tool_call'` 且 `payload->>'status'='succeeded'` 的 `payload->'args'->>'target_state'='THROTTLED_50'`；`saga_steps.args_json.target_state='THROTTLED_50'`；`GET /threads/{id}/trace` 的对应 `tool_call` 轨迹 payload 同值；三者相等 |
| AC-B3 | `test_stage5_fix_hitl.py`：approve 成功 `succeeded.args == 原参数`；普通 `get_service_metrics`、`log_inspection_event` 的 started/succeeded args 与修复前一致；reject 事件序列无 `succeeded`、`failed.args == 原参数` |
| AC-B4 | stub MCP 对 `set_well_valve_state` 抛错/超时：edit 后 `tool_call.failed.args.target_state == 'THROTTLED_50'`，`run_traces` 同值；事务回滚路径既有测试全绿 |
| AC-B5 | 零依赖 Node 测试（`packages/agent-sdk/tests/toolCallPairing.test.ts`）：用 `createAgentStore` 注入 `fetchImpl` 返回真实 SSE 字节流（`tool_call started args=THROTTLED_50` → `succeeded args=THROTTLED_50`），断言 `ToolCallRecord.args` 为人工值、FIFO 配对不回归；浏览器 edit 工具卡与 `/trace` 读取均为 `THROTTLED_50` |
| AC-B6 | `assert_events_contract` 全过；事件顺序为 `started → (succeeded|failed)`；`saga_steps`/`saga_transactions` 列与写法无变化；diff 审查 |

---

## 4. 缺陷 C：MarkdownMessage 安全 GFM 表格块解析

### 4.1 现状与根因

`apps/web/src/components/MarkdownMessage.tsx`（174 行）只在组件内部实现 `renderMarkdown(content)`：逐行识别围栏代码块（`51-81`）、ATX 标题（`84-102`）、无序列表（`105-120`）、有序列表（`123-138`），其余连续非空行合并为 `<p>`（`141-161`）；`renderInline`（`4-34`）只识别行内代码与 `**加粗**`。表格语法没有块级识别，`| 步骤 | 工具 | 结果 |`、`|---|---|---|` 与数据行落入段落，被 `<p>` 原样显示。真实 LLM 回答中执行记录、回滚链、阈值对比大量使用 GFM 表格（证据 01/15/16/18 截图与 `report.json` 各轮 `final_answer`），可读性受损。

### 4.2 备选方案对比

| 方案 | 做法 | 评估 |
|---|---|---|
| C-1 引入 `remark-gfm` / `marked` / `markdown-it` 等 | 替换或并行解析 | 违反 N4；整树依赖与构建产物体积变化；现有围栏/标题/列表/`ui_block` 拼接协议需要重建，回归面大。不选 |
| C-2 在组件内用正则直接替换表格为 JSX | 小改，在 `renderMarkdown` 里加分支 | 逻辑与 JSX 耦合，无法零依赖单测；转义竖线、行内代码中的竖线、列数不齐、流式半表等边界难以在正则里严谨处理。不选 |
| C-3 提示词要求模型禁用表格 | 系统提示添加“不要输出表格” | 被 N12 明确禁止，且改变静态前缀字节；用户仍会粘贴或模型仍会输出表格，渲染层缺陷未修。不选 |
| **C-4（推荐）纯函数块解析器 + 组件只做 AST→React 映射** | 新增 `apps/web/src/lib/markdownBlocks.ts` 导出 `parseMarkdownBlocks(content): MarkdownBlock[]` 与单元格切分；`MarkdownMessage.tsx` 保留 `renderInline` 不变，按块类型渲染，新增表格的纯 React 语义节点 | 零依赖、解析规则可单测到每条 AC、安全边界由 React 文本节点天然保证、旧块渲染 JSX 与类名保持逐字面一致。推荐 |

### 4.3 推荐方案

**模块与类型（`apps/web/src/lib/markdownBlocks.ts`，无 import，仅纯函数）**

```ts
export type TableAlign = 'left' | 'center' | 'right' | null;

export type MarkdownBlock =
  | { type: 'code'; lang: string; lines: string[] }
  | { type: 'heading'; level: number; text: string }
  | { type: 'ul'; items: string[] }
  | { type: 'ol'; items: string[] }
  | { type: 'paragraph'; text: string }          // 多行以 "\n" 连接，与现行为一致
  | { type: 'table'; header: string[]; align: TableAlign[]; rows: string[][] };

export function parseMarkdownBlocks(content: string): MarkdownBlock[];

/** 把一行表格文本切成单元格：处理 `\|` 转义、反引号代码跨度内的竖线、可选首尾管道。 */
export function splitTableRow(line: string): string[] | null;

/** 判断一行是否为合法分隔行；返回对齐数组（列数不符或存在非法字符时返回 null）。 */
export function parseDelimiterRow(line: string): TableAlign[] | null;
```

**块级识别优先级与终止条件**

1. 行规范化：`\r\n`/`\r` → `\n`，按 `\n` 切分；空行跳过。
2. 主循环优先级：**围栏代码块 > 标题 > 列表 > 表格起点 > 段落**。围栏内文本永不参与表格识别（`AC-C2`）。
3. 围栏：`trimStart().startsWith('```')` 起，到下一个围栏止；语言标签、内容、无闭合时的收集方式与现实现一致。
4. 标题：`/^(#{1,6})\s+(.*)$/`。
5. 列表：无序列 `/^\s*[-*+]\s+/`、有序 `/^\s*\d+[.)]\s+/`，连续同类项合并；与现实现一致。
6. 表格起点判定 `isTableStart(lines, i)`：`lines[i]` 含至少一个未转义管道 `|`，且 `parseDelimiterRow(lines[i+1])` 非 `null`，且分隔行列数等于 `splitTableRow(lines[i]).length`。不满足时该行按原优先级落入段落或列表（残缺表降级为文本）。
7. 表格消费：读取表头 → 分隔行 → 连续的数据行，直到出现空行、围栏、标题、列表项或不含未转义管道的行。每行数据经 `splitTableRow` 后按表头列数规范化：不足补 `''`，超出截断；至少保留表头列数。
8. 段落收集器遇到空行、围栏、标题、列表或 `isTableStart(lines, i)` 即停；因此表格前无空行的说明句会成为独立段落，不会与表头合并；表格结束后无非空行间隔的普通文字作为新段落，不会并入表格（`AC-C5`）。

**单元格切分算法（`splitTableRow`）**

- 去掉首尾空白；扫描字符：
  - 反引号：统计连续反引号个数 `n`，向后寻找等长闭合反引号串；找到则把从开到闭的整段视为代码跨度原样保留（跨度内 `\|` 按 GFM 解为 `|`，其余字符不参与分隔）。
  - `\` 后紧跟 `|`：输出字面 `|`，不切分；其他 `\x` 原样保留。
  - 未转义的 `|`（不在代码跨度内）：单元格边界。
  - 其余字符原样写入。
- 行首若为未转义 `|`，丢弃空的首格；行尾若为未转义 `|` 且产生了末尾空串，丢弃该空串。结果可为空字符串单元格；无法切分（例如不含未转义 `|`）时返回 `null`。
- 不展开其他 Markdown 转义、不解析 HTML 实体、不生成链接/图片。

**分隔行（`parseDelimiterRow`）**

- 整行只能由 `|`、`-`、`:`、空格/制表符组成，且至少含一个 `-`；按管道切成单元格后每格非空且匹配 `/^:?-+:?$/`；否则返回 `null`。
- 对齐：`:---:` → `center`；`---:` → `right`；`:---` → `left`；`---` → `null`。分隔行列数必须与表头一致，否则不识别为表格。
- 数据行不做分隔符校验；整行是 `|---|---|` 的后续行按普通数据单元格保留。

**组件渲染（`MarkdownMessage.tsx`）**

- `renderInline(text, keyPrefix)` 保持现有实现不变（行内 `code`、`**bold**` 递归、文本节点），对表格单元格 `renderInline(cell, …)` 复用；原始 `<img onerror>`、`<script>`、`<b>` 在 `renderInline` 中只是普通文本，由 React 转义为文本节点。全文件不使用 `dangerouslySetInnerHTML`、`innerHTML`、`eval`。
- 表格 JSX（纯 React，新增节点）：

```tsx
<div className="scrollbar-thin -mx-1 overflow-x-auto px-1">
  <table className="w-full border-collapse text-left text-xs">
    <thead>
      <tr>{header.map((cell, i) => <th key={i} className={`border-b border-slate-700 px-2 py-1.5 font-semibold text-slate-100 ${alignClass(align[i])}`}>{renderInline(cell, `th-${key}-${i}`)}</th>)}</tr>
    </thead>
    <tbody>
      {rows.map((row, r) => (
        <tr key={r}>{row.map((cell, c) => <td key={c} className={`border-b border-slate-800 px-2 py-1.5 align-top text-slate-200 ${alignClass(align[c])}`}>{renderInline(cell, `td-${key}-${r}-${c}`)}</td>)}</tr>
      ))}
    </tbody>
  </table>
</div>
```

- `alignClass`: `'left' → 'text-left'`，`'center' → 'text-center'`，`'right' → 'text-right'`，`null → ''`。宽度由外层 `overflow-x-auto` 兜底，窄屏横向滚动不撑破 60% 主区；不改消息气泡容器、字体、配色与 `ui_block` 卡片逻辑。
- 其他块类型（`code/heading/ul/ol/paragraph`）的 className、元素结构与文本拼接规则与现状逐字面一致，仅把块识别搬到 lib 并通过 AST 驱动映射。
- 流式：`MarkdownMessage` 每次以当前累计 `content` 全量调用 `parseMarkdownBlocks`。半表阶段（仅有表头、无分隔行）→ 段落原样显示；分隔行到达 → 整体变成表格；数据行增量到达 → 每次生成新的 `rows` 数组，无追加式状态、无重复块。`key` 以块序号与单元格坐标确定，React 重渲染稳定。

**边界与降级规则（对应 AC-C4/C5）**

| 输入 | 输出 |
|---|---|
| `\| a \| b \|` + `\|---\|---:\|` + 数据行 | 2 列表格，第二列右对齐 |
| `a \| b` 无首尾管道 | 仍识别（表头含未转义管道且下一行分隔行合法） |
| 缺分隔行 / 分隔行少列 / 只有表头 | 不识别为表格，整块按段落原样文本显示，不吞后续块 |
| 数据行列数不足/超出 | 补空 / 截断到表头列数 |
| 行内代码 `` `a|b` `` 或转义 `a \| b` | 不切分；单元格文字分别为 `` `a|b` `` 与 `a | b`，后续 `renderInline` 渲染 code / 文本 |
| 空单元格、只有分隔符 `\|---\|\|---\|` 且列数匹配 | 正常表格，空单元格渲染为空 `<td>` |
| 表格后紧跟无管道普通行 | 该行成为独立段落 |
| 围栏代码块内含表格 | 代码块内容原样，不解析 |
| 超长表格/宽表 | 外层横向滚动；不限制行数 |
| 表头单元格含 `**加粗**`、行内代码 | 解析器保留原标记，`renderInline` 渲染 `<strong>`/`<code>` |

**零依赖测试（`apps/web/tests/markdownBlocks.test.ts`，放在 `apps/web/src` 之外，不进入 `tsconfig.json` 的 `include`）**

- 运行方式（本机 Node v26.15.0 已探针验证原生剥离 TS 类型）：`node --test apps/web/tests/*.test.ts`；测试文件以显式 `../src/lib/markdownBlocks.ts` 导入。若 CI 使用 Node 20，则用现有 `typescript` 二进制 `tsc --outDir <tmp> --module nodenext --target es2022` 只编译该纯模块后用 `node --test` 运行，不新增依赖。
- 用例：标准 3 列表格；2–4 列与四种对齐；无首尾管道；空单元格；不足/超出列；转义管道；代码跨度内管道；行内 code/加粗保留在单元格字符串；原始 HTML 文本原样（`<img src=x onerror=...>`、`<script>`、`<b>raw</b>`）；缺分隔行/列数不符降级为段落；表格前后无空行；表格后紧跟段落；围栏内表格文本不被解析；标题/列表/段落/围栏 AST 与旧行为结构一致；流式序列：仅表头 → 段落，表头+分隔行 → 表格，增加数据行 → rows 增长且 header 不变；CRLF。
- 静态检查：`grep -n "dangerouslySetInnerHTML\|innerHTML" apps/web/src/components/MarkdownMessage.tsx apps/web/src/lib/markdownBlocks.ts` 为空；`pnpm --filter @aegisflow/web build` 零 TS 错误；浏览器用含 `<img src=x onerror=...>` 的单元测试样例渲染断言 DOM 仅有文本、无 `img` 元素。

### 4.4 缺陷 C 文件级改动点与验收矩阵

| 文件 | 改动 |
|---|---|
| `apps/web/src/lib/markdownBlocks.ts` | 新增（纯函数、零 import）：类型、`parseMarkdownBlocks`、`splitTableRow`、`parseDelimiterRow` |
| `apps/web/src/components/MarkdownMessage.tsx` | 删除内嵌块识别循环，改为调用 `parseMarkdownBlocks` 并把 AST 映射为既有 JSX；新增表格 JSX 与 `alignClass`；`renderInline` 原样保留 |
| `apps/web/tests/markdownBlocks.test.ts` | 新增零依赖测试（Node 内置 test runner） |
| 不改 | `package.json` 依赖、`vite.config.ts`、其他组件、`ui_block` 渲染、后端、系统提示词 |

| AC | 验证 |
|---|---|
| AC-C1 | `markdownBlocks.test.ts` 表格 AST 用例；真实 LLM 回答 DOM 出现 `table/thead/tbody`、`th/td` 数量与文本正确，页面文本不再出现 `\|---\|` 行 |
| AC-C2 | 解析器回归用例 + 浏览器复验既有标题/列表/代码/加粗/`ui_block`；JSX 对非表格块与旧实现一致 |
| AC-C3 | 静态审查无 innerHTML；解析输出中原始 HTML 为普通字符串；浏览器以含 `<img onerror>`、`<script>`、`<b>` 的内容渲染断言无对应活动元素、文本可见 |
| AC-C4 | 解析器边界用例 + 浏览器真实流式回答（半表阶段不崩溃、最终成表、无重复表） |
| AC-C5 | 有/无空行前后段落用例 + 浏览器真实多表回答 |
| AC-C6 | 依赖 diff 为空；`@aegisflow/web build` 退出码 0 |

---

## 5. 缺陷 D：上传生命周期状态机

### 5.1 现状与根因链

`packages/agent-sdk/src/store.ts` 的 `uploadKnowledge`（`1226-1266`）：

1. 进入时做域检查（`1230-1234`）、大小检查（`1235-1244`）、并发检查（`1245`）。
2. `const uploadSeq = ++uploadCounter` 后 `set({ isUploadingKnowledge: true, error: null })`（`1248-1249`）——**没有清 `lastUpload`**。
3. 成功分支（`1252-1257`）：域或序号失效则放弃；否则 `set({ lastUpload: res, isUploadingKnowledge: false })`。
4. 失败分支（`1258-1265`）：域或序号失效则放弃；否则 `set({ isUploadingKnowledge: false, error: toStoreError(...) })`——**也没有清 `lastUpload`**。
5. 面板 `KnowledgeUploadPanel.tsx:80-81` 以 `error.action === 'uploadKnowledge'` 过滤出 `uploadError`；`195-217` 渲染错误框，`219-238` 独立条件 `lastUpload !== null` 渲染成功卡，两者可同屏。
6. `setActiveDomain`（`742-784`）清空了 `lastUpload`，但**没有重置 `isUploadingKnowledge`、没有作废 `uploadCounter`、没有清理 `action='uploadKnowledge'` 的旧错误**；切域后旧上传完成时只按 `uploadSeq === uploadCounter` 清 loading（`1252-1254`），旧域错误横幅仍会跟随到新域。`resetThread`（`786-814`）不触碰上传状态（上传按域而非按线程归属，保持此语义）。

因此非法 UTF-8 上传返回 400 `INVALID_ARGUMENTS` 时，本次错误框与原成功卡（`doc_id: 35bb9bf6…`、`chunks_count: 5`）同屏，用户易误判非法文件已入库。

### 5.2 方案对比

| 方案 | 做法 | 评估 |
|---|---|---|
| D-1 仅在失败分支 `lastUpload: null` | 失败后清旧卡 | 不满足 AC-D2：新上传进行中仍显示上一次成功卡；并发/切域规则未定义。不选 |
| D-2 仅在面板用 `uploadError` 隐藏成功卡 | 组件层规避 | store 的 `lastUpload` 仍残留旧值，其它 SDK 消费者（移动端/IM Bot）仍会拿到错误状态；不满足“store 与面板行为一致”。不选 |
| D-3 把上传状态全部迁入新的嵌套 state 对象 | 重构 store 字段 | 改变 SDK 公开状态形状，影响所有选择器；超出本缺陷范围。不选 |
| **D-4（推荐）以尝试为单位的门控纯函数 + store 接入 + 面板防御隐藏** | 新增 `uploadLifecycle.ts` 定义尝试门控与转移补丁；store 在发起/本地拒绝/结算/切域四处调用；面板渲染增加防御条件 | 不改变公开方法签名与既有 state 字段；纯函数可穷举测试；旧卡在发起新尝试与本地校验失败时即清除；并发、切域、陈旧响应规则明确。推荐 |

### 5.3 状态机与规则

**阶段模型**（store 侧可观测阶段；`selecting` 属于面板本地文件选择态，不是一次上传尝试）：

```
                   uploadKnowledge(file) 通过并发检查
        ┌──────────────┐  begin(attemptId++, domainId)   ┌────────────────┐
        │ idle         │ ───────────────────────────────→ │ uploading     │
        │ (无尝试)      │                                  │ lastUpload=null│
        └──────┬───────┘                                  │ error=null     │
               │                                    ┌─────┴───────┐
               │ 本地校验失败                        │ success(当前)│ failure(当前)
               ▼                                    ▼             ▼
        ┌──────────────────────────┐            ┌────────────────┐ ┌────────────────┐
        │ failed                   │            │ succeeded      │ │ failed         │
        │ lastUpload=null, error≠null│           │ lastUpload=res │ │ lastUpload=null│
        └──────────────────────────┘            │ error=null     │ │ error=err      │
               │                                └────────────────┘ └────────────────┘
               └────────── 任意阶段 setActiveDomain：invalidate（attemptId++，idle，清 lastUpload 与上传错误） ──→ idle
```

| 事件 | 前置条件 | `lastUpload` | `error`（仅上传作用域） | `isUploadingKnowledge` | `uploadCounter` |
|---|---|---|---|---|---|
| 发起上传 `begin` | 无进行中上传且域/大小校验通过 | **置 null**（旧成功卡在 uploading 阶段即消失，AC-D2） | 清 null | true | ++，记为该尝试 `attemptId` 与 `domainId` |
| 本地校验失败（无有效域 / 文件 >10 MiB / 缺文件名由面板拦截） | 非 uploading（并发检查提前） | **置 null**（最近一次尝试失败，不保留更早成功） | 写错误（`INVALID_DOMAIN` / `INVALID_ARGUMENTS`） | false | ++（作废先前尝试，不进入网络） |
| 进行中再次调用 uploadKnowledge | `isUploadingKnowledge === true` | 不变 | 不变 | 不变 | 不变（直接返回 null，不扰动在途尝试） |
| 成功结果到达，`attemptId === uploadCounter && activeDomain === attempt.domainId` | 当前尝试且域一致 | 置为本次响应 `res` | 清 null | false | 不变 |
| 失败结果到达，当前尝试且域一致（HTTP 400/网络异常等） | 同上 | **置 null** | 写入 `toStoreError('uploadKnowledge', err)` | false | 不变 |
| 陈旧成功/失败结果（`attemptId !== uploadCounter`，含切域后又发起新上传） | — | 不变 | 不变 | 不变 | 不变（完全忽略） |
| 结果到达但 `activeDomain !== attempt.domainId`（切域未作废的防御分支） | — | 不变（切域已将 lastUpload 置 null） | 不变 | 若仍是最新尝试则置 false | 不变 |
| `setActiveDomain(domainId)` | 任意 | **置 null**（现状已做，保留） | 若 `error.action==='uploadKnowledge'` 则清 null，否则保留（不误清 `loadMemories` 等错误） | 置 false | ++（作废在途尝试，其迟到响应被完全忽略） |
| `resetThread()` | 任意 | 不变（上传结果属于域，不属于线程；与现状一致） | 不变 | 不变 | 不变 |
| 面板本地校验失败（`localError !== null`，未调用 store） | 面板态 | store 的 `lastUpload` 不变 | store 不写 | 不变 | 不变；**面板渲染时以 `localError === null` 守卫隐藏旧成功卡** |

### 5.4 模块签名（`packages/agent-sdk/src/uploadLifecycle.ts`，新文件，纯函数、只 `import type`）

```ts
import type { KnowledgeUploadResponse, StoreError } from './types.js';

export interface UploadGate { attemptId: number; domainId: string; }
export interface UploadRuntime { latestAttemptId: number; activeDomain: string; }
export type UploadSettlement =
  | { kind: 'success'; response: KnowledgeUploadResponse }
  | { kind: 'failure'; error: StoreError };

/** store 子集补丁；undefined 字段表示不改写该字段。 */
export interface UploadViewPatch {
  isUploadingKnowledge?: boolean;
  lastUpload?: KnowledgeUploadResponse | null;
  error?: StoreError | null;
}

/** 发起网络尝试前的补丁：进入 uploading，清旧成功卡与旧上传错误。 */
export function uploadBeginPatch(): UploadViewPatch;

/** 本地校验失败（未发请求）的补丁：最近一次尝试失败，清旧成功卡并写错误。 */
export function uploadLocalRejectPatch(error: StoreError): UploadViewPatch;

/** 结算补丁：仅当 attemptId === runtime.latestAttemptId 且 domainId === runtime.activeDomain
 *  才写 lastUpload / error；陈旧尝试返回 null（调用方不 set）。 */
export function uploadSettlePatch(
  gate: UploadGate, runtime: UploadRuntime, settlement: UploadSettlement,
): UploadViewPatch | null;

/** 切域补丁：清 lastUpload、isUploadingKnowledge=false，并仅清除上传作用域的旧错误。 */
export function uploadDomainChangePatch(previousError: StoreError | null): UploadViewPatch;
```

**store 接入（`packages/agent-sdk/src/store.ts`）**

```ts
import { uploadBeginPatch, uploadDomainChangePatch, uploadLocalRejectPatch, uploadSettlePatch } from './uploadLifecycle.js';

// setActiveDomain 的 set({...}) 中：
const previousError = get().error;
...uploadDomainChangePatch(previousError) 展开进同一个 set 调用...
uploadCounter += 1;   // 作废在途尝试

// uploadKnowledge：
if (get().isUploadingKnowledge) return null;                 // 并发检查提前，先于本地校验
if (domainId.length === 0) { uploadCounter += 1; set(uploadLocalRejectPatch(makeError(...))); return null; }
if (file.size > MAX_UPLOAD_BYTES) { uploadCounter += 1; set(uploadLocalRejectPatch(makeError(...))); return null; }
const gate: UploadGate = { attemptId: ++uploadCounter, domainId };
set(uploadBeginPatch());
const settle = (settlement: UploadSettlement): void => {
  const runtime: UploadRuntime = { latestAttemptId: uploadCounter, activeDomain: get().activeDomain };
  const patch = uploadSettlePatch(gate, runtime, settlement);
  if (patch !== null) set(patch);
  return;
};
try {
  const res = await api.uploadKnowledge(domainId, file, name);
  settle({ kind: 'success', response: res });
  // 仅当本次尝试仍是当前尝试且域一致时，把 res 返回给调用方；陈旧响应返回 null
  return uploadSettlePatch(gate, { latestAttemptId: uploadCounter, activeDomain: get().activeDomain },
                            { kind: 'success', response: res }) !== null ? res : null;
} catch (err) {
  settle({ kind: 'failure', error: toStoreError('uploadKnowledge', err) });
  return null;
}
```

（实现时把 `uploadSettlePatch` 结果存入局部变量避免重复调用；语义以 5.3 表为准。成功分支的返回判定可复用同一个 `patch` 变量，不改变公开行为。`uploadCounter` 仍为闭包变量，不进入 state；公开方法签名 `uploadKnowledge(file, filename?) => Promise<KnowledgeUploadResponse | null>` 不变。）

**面板接入（`apps/web/src/components/KnowledgeUploadPanel.tsx`）**

- 现有 `uploadError` 过滤与 `lastUpload` 卡片结构保留；成功卡渲染条件改为：

```ts
const staleSuccessHidden = isUploadingKnowledge || uploadError !== null || localError !== null;
{lastUpload !== null && !staleSuccessHidden && ( /* 现有成功卡 JSX 不变 */ )}
```

- 上传按钮/错误框/本地校验框不变。在发起上传的瞬间 store 已 `lastUpload=null`，因此 uploading 阶段不会出现旧成功卡；面板守卫同时覆盖本地校验失败与极端异步顺序（双保险，Q11）。

### 5.5 缺陷 D 文件级改动点与验收矩阵

| 文件 | 改动 |
|---|---|
| `packages/agent-sdk/src/uploadLifecycle.ts` | 新增纯函数模块（无 DOM/React；`import type` 仅引用类型） |
| `packages/agent-sdk/src/store.ts` | 引入 4 个纯函数；`uploadKnowledge` 调整校验顺序与 4 个转移；`setActiveDomain` 加入上传作废与错误清理 |
| `apps/web/src/components/KnowledgeUploadPanel.tsx` | 成功卡渲染条件加防御守卫（`localError`/`uploadError`/`isUploadingKnowledge`），其余不变 |
| `packages/agent-sdk/tests/uploadLifecycle.test.ts`、`packages/agent-sdk/tests/uploadStore.test.ts` | 新增零依赖 `node:test`：纯函数转移矩阵；用 `createAgentStore` + `fetchImpl` 注入真实 `Response` 驱动完整 store（成功 A → 上传 B 进行中 → 失败 400 → 再成功 C；切域中途完成；并发调用被忽略；本地拒绝） |
| 不改 | `apiClient.ts` 上传方法、后端 `knowledge.py`、错误码、路由、其他组件 |

| AC | 验证 |
|---|---|
| AC-D1 | store 测试：A 成功 → B 400 `INVALID_ARGUMENTS` → `lastUpload===null`、`error.action==='uploadKnowledge'`、`error.code==='INVALID_ARGUMENTS'`、`isUploadingKnowledge===false`；浏览器：`knowledge-upload-error` 与 `error-banner` 可见、`knowledge-upload-result` 不在 DOM、页面文本不含旧 `doc_id` |
| AC-D2 | store 测试：在 B 的 fetch Promise settle 之前（延迟 resolve 的 fetch stub）断言 `isUploadingKnowledge===true` 且 `lastUpload===null`；面板 DOM 无成功卡 |
| AC-D3 | store 测试与浏览器：失败后再传合法 C → 成功卡显示 C 的 `doc_id/chunks_count`、错误消失；SQL 断言 B 无 `knowledge_documents`/`knowledge_chunks` 行，C 计数一致 |
| AC-D4 | 首次即失败：`lastUpload===null`、错误正常、无空成功卡；既有成功流程 200 与 `chunks_count` 不回归 |
| AC-D5 | 后端接口与错误码零改动；`@aegisflow/agent-sdk build` 中 `check-isolation` 通过（新模块仅 `import type`，无 `window/document/localStorage`）；`uploadKnowledge` 签名不变 |

---

## 6. 缺陷 E：可逆指针压缩与回读

### 6.1 现状与完整根因链

1. **工具返回**：`mcp_servers/it_ops_server/server.py::fetch_service_logs` 返回结构化 dict：`lines`（逐行字符串数组）、`raw_text = "\n".join(lines)`、`line_count`、`error_code_stats`、`first_line`、`last_line` 等。
2. **观测序列化**：`coordinator._attempt_execution`（`477`）把 dict 做 `canonical_json(result)`（`ports.canonical_json` 为 `json.dumps(ensure_ascii=False, sort_keys=True)`，无缩进、不换行）：日志换行被转义为 `\n` 两字符，`raw_text` 与 `lines` 各存一遍（同一批日志在 JSON 中出现两次），成为约 65.8 KB 的单行 JSON。该字符串就是模型未压缩时将看到的观测，也是旧实现传给压缩器的 `raw_content`。
3. **落盘与摘要**：`builder._finish_tool_call`（`790-793`）调用 `compactor.compact_tool_output(thread_id, tool_name, raw_content=observation)`；`compactor.py:267` 把 `raw_content` 原样 INSERT 到 `artifact_blobs.raw_content`；`build_summary`（`158-217`）对单行文本 `splitlines()` 得到 `lines=1`，首尾行变成整串 JSON 的两端截断，错误码 Counter 对 canonical JSON 重复计数；`compressed_tokens` 仅 86（压缩本身成立）。
4. **回读**：`read_artifact_blob`（`295-337`）`str(row[0]).splitlines()` 只得到 1 行，`total_lines=1`；`keyword` 命中这唯一一行 → `matched_indices=[0]`、`matched_lines=[1]`；默认 `offset=0, limit=40` 选中这唯一一行，`content` 即整份约 65.8 KB 字符串，再被包进 payload JSON 二次转义。`offset_lines/limit_lines` 完全失效。
5. **成本**：回读轮由 `agent_planner` 两次调用 `read_artifact_blob`，每次把整份日志重新灌入上下文，该轮 `run_complete.prompt_tokens=93,347`（累计自该 tx 全部 LLM 调用的 prompt tokens），约为同环境 saga 单轮 25,505 的 3.7 倍；同时原文弹窗把一整行转义 JSON 显示给值班人员，可读性差。

结论：压缩的“写”是对的（摘要与指针成立），问题在“原文表示”与“回读语义”都绑定了 canonical observation，而没有使用工具已经提供的可读多行原文。

### 6.2 方案对比

| 方案 | 做法 | 评估 |
|---|---|---|
| E-1 只改 reader | reader 解析单行 canonical JSON 的 `lines`/`raw_text` 后按行过滤分页 | 回读变精确，但新 blob 仍是单行 JSON、`summary_text` 仍是 `lines=1`、弹窗仍是一整行转义 JSON、`artifact_blobs` 仍存两份日志；核心收益只修了一半，且 `summary` 的 SSE `context_compact.summary` 仍误导模型。不选为唯一方案 |
| E-2 只改落盘 | builder 传多行原文给压缩器，reader 不改 | 新 blob 回读正确（多行天然可切），但历史库里的旧单行 blob 仍整份返回，AC-E4 不满足。不选为唯一方案 |
| E-3 把整个 result 做 `indent=2` 美化后落盘 | `json.dumps(result, indent=2, ensure_ascii=False)` | 行数从 1 变成大量结构化行，但 `lines` 数组每行元素仍带 `\n` 转义、关键字匹配仍按 JSON 语法行而非日志行；摘要 `first/last` 是花括号与字段名；payload 比 raw_text 更大；模型与人都更难读。不选 |
| **E-4（推荐）投影分离：观测口径与持久化口径各司其职，写入可读投影 + reader 兼容旧格式** | `compact_tool_output(raw_content=observation, artifact_text=可读投影)`：阈值与 `raw_tokens` 仍基于模型将收到的 observation，`raw_content`/`summary` 基于可读投影；reader 用 `_decode_blob_lines` 同时支持新多行原文与旧单行 canonical JSON（`lines` 数组或 `raw_text` 回退），并加字节安全上限。推荐 |

**Q6 与说明书默认假设的差异（需 lead 拍板，理由见 6.3）**：`raw_tokens` 不以多行原文为基准，而以 canonical observation 为基准。实测多行原文 11,488 tokens、observation 23,445 tokens，差一倍而非“很小”，若改口径会把 UI 压缩基准从 23,445 改成 11,488、与 Stage 5 全部报告与历史 blob 不可比，并且低报“若不压缩模型将付出多少上下文”。

### 6.3 推荐方案：三个口径分开定义

| 口径 | 定义 | 值（`fetch_service_logs(limit=250)` 实测） |
|---|---|---|
| `raw_tokens`（节省基准） | `count_tokens(observation)`：未压缩时注入模型的 canonical 观测文本的 token 数；同时是 `> COMPACT_THRESHOLD_TOKENS(800)` 的判定依据 | 23,445（与修复前、与 Stage 5 报告同口径） |
| `raw_content`（持久化原文） | 可读投影 `resolve_artifact_text(result, observation)`：人类可读、按真实日志行分隔的原文，落 `artifact_blobs.raw_content` | `raw_text`，274 行，32,109 B，11,488 tokens |
| `summary_text` / `compressed_tokens` | `build_summary(raw_content)` 的行数、错误码、首尾行摘要及其 token 数；`compressed_tokens < raw_tokens * 0.25` 仍成立 | `lines=274; codes=…=2,…=2; first=…; last=…`，117 tokens，117/23445≈0.5% |
| 模型观测（未压缩时） | `observation = canonical_json(result)`，写入 `ToolMessage.content` 逐字节不变；压缩时 `ARTIFACT_REF` 单行格式逐字节不变，仅摘要内容来自新 `summary_text` | 不变 |
| 审计结构 | `saga_steps.result_json = canonical_json(result)` 原样 | 不变 |

**可读投影解析器（`compactor.py` 模块级纯函数）**

```python
def resolve_artifact_text(result: Mapping[str, Any] | None, observation: str) -> str:
    """落盘/摘要用的可读原文投影。
    1) result 中 raw_text 为非空 str → 规范化换行(\\r\\n|\\r→\\n)后返回；
    2) 否则 lines 为非空且全为 str 的 list → "\\n".join(lines)；
    3) 否则原样返回 canonical observation（普通结构化结果、无行式内容的工具行为不变）。
    """
```

规则对全部成功工具通用，但当前只有 `fetch_service_logs` 命中（`get_service_metrics` 等无 `raw_text`/`lines`，仍走 3，格式与 token 统计不变，Q5）。`artifact_text` 为空字符串或空列表视为没有投影，不把空白落盘。

**压缩接口（向后兼容）**

```python
async def compact_tool_output(
    self, *, thread_id: str, tool_name: str,
    raw_content: str,                 # 模型观测文本；阈值与 raw_tokens 口径（现有调用语义不变）
    artifact_text: str | None = None, # 可读投影；None → 与 raw_content 相同（既有直接调用测试语义不变）
) -> CompactResult:
    raw_tokens = self.count_tokens(raw_content)
    if raw_tokens <= self._threshold_tokens:
        return CompactResult(text=raw_content, compacted=False, blob_id=None,
                             raw_tokens=raw_tokens, compressed_tokens=raw_tokens, summary=None)
    stored_text = artifact_text if artifact_text is not None else raw_content
    summary_text = self.build_summary(stored_text)
    compressed_tokens = self.count_tokens(summary_text)
    # INSERT artifact_blobs(raw_content=stored_text, summary_text=summary_text,
    #                       raw_tokens=raw_tokens, compressed_tokens=compressed_tokens)
    # context_compact 事件、ARTIFACT_REF、CompactResult 字段与格式不变
```

- 未压缩分支仍返回 `text=raw_content`（observation），因此低于阈值的结果模型观测不变；`raw_content` DB 不写。
- `builder._finish_tool_call` 在 `SUCCEEDED` 分支调用：

```python
artifact_text = resolve_artifact_text(result if isinstance(result, Mapping) else None, observation)
compact = await deps.compactor.compact_tool_output(
    thread_id=thread_id, tool_name=tool_name, raw_content=observation, artifact_text=artifact_text
)
```

- `compressed_tokens` 在事件、`context_compact` 轨迹、`ARTIFACT_REF` 与 `artifact_blobs` 中保持同一值；`summary_text` 与事件 `summary` 一致（既有 e2e 断言保留）。

**回读算法（`read_artifact_blob`，返回字段与类型完全不变）**

```python
_MAX_READ_CONTENT_BYTES = 16 * 1024  # 单次 content 安全上限；截断时在 content 末尾加说明，不新增字段
_TRUNCATED_SUFFIX = "\n[CONTENT_TRUNCATED: 超过 16384 字节上限，已截断；请用 keyword 或 offset_lines/limit_lines 缩小范围]"

def _decode_blob_lines(raw_content: str) -> list[str]:
    """新格式：按物理换行切分。旧格式单行 canonical JSON：识别为含 lines/raw_text 的 dict 时展开为行；
    其余单行内容（结构化小对象、不可解析文本）按原有单行处理；任何解析异常都不抛出。"""
    lines = raw_content.splitlines()
    if len(lines) != 1:
        return lines
    stripped = lines[0].strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return lines
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return lines
    if not isinstance(parsed, dict):
        return lines
    nested = parsed.get("lines")
    if isinstance(nested, list) and nested and all(isinstance(item, str) for item in nested):
        return list(nested)
    raw_text = parsed.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        return raw_text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    return lines
```

`read_artifact_blob` 其余流程：

1. `lines = _decode_blob_lines(str(row[0]))`，`total_lines = len(lines)`。
2. `keyword` 非空：`folded = keyword.casefold()`；`matched_indices = [i for i, line in enumerate(lines) if folded in line.casefold()]`，`matched_lines = [i+1 …]`，`candidates = matched_indices`。空 keyword：`matched_lines=[]`、`candidates=range(total_lines)`。
3. `offset = max(0, int(offset_lines))`、`limit = max(0, int(limit_lines))`；`selected = candidates[offset:offset+limit]`；`line_numbers = [i+1 …]`；`content = "\n".join(lines[i] …)`。**offset/limit 作用于候选序列**：有关键字时是命中集合上的切片，无关键字时是全文行窗口；`matched_lines` 始终是全部命中行的 1 起始行号，与分页无关（既有语义保持）。
4. 字节上限：`encoded = content.encode("utf-8")`；若 `len(encoded) > 16384`，`content = encoded[:16384].decode("utf-8", errors="ignore") + _TRUNCATED_SUFFIX`。只在 `content` 内加说明，不新增 JSON 字段，`line_numbers` 仍为所选行号。
5. 返回 `json.dumps(payload, ensure_ascii=False, sort_keys=True)`，字段集合保持 `{blob_id,total_lines,keyword,offset_lines,limit_lines,matched_lines,line_numbers,content}`；`ArtifactNotFound` 行为不变。
6. 入参先按现有 `_coerce_int` 语义处理：负 offset/limit 归零（既有测试覆盖）。

**旧数据兼容矩阵（只读，不回写）**

| `artifact_blobs.raw_content` 形态 | `_decode_blob_lines` 结果 | keyword/分页效果 | `total_lines` |
|---|---|---|---|
| 新：多行可读原文（含物理换行） | `splitlines()` | 精确按日志行 | 274 |
| 旧：单行 canonical JSON，含非空 `lines` 字符串数组 | 返回 `lines` 数组 | 与新版相同：命中 2 行（261/281 B），分页生效 | 274 |
| 旧：单行 canonical JSON，无 `lines` 但有非空字符串 `raw_text` | `raw_text.splitlines()` | 按行过滤分页 | 该文本行数 |
| 旧：单行 canonical JSON 无 `lines`/`raw_text`（如 `get_service_metrics`） | 保持 `[整行]` | keyword 命中即该行，受 `limit_lines` 与 16 KiB 字节上限约束；无 keyword 默认仅该 1 行且受上限 | 1 |
| 单行非 JSON 文本（普通长字符串） | `[整行]` | 同上，超 16 KiB 截断并带 `CONTENT_TRUNCATED` 说明；不抛 500 | 1 |
| 多行但本身是格式化 JSON（非本系统旧格式） | 按物理行 | 按行过滤分页 | 实际行数 |
| `lines` 数组元素含非字符串 / 空数组 | 不采用该数组，回退 `raw_text` 或单行 | 安全降级 | — |
| JSON 解析失败（截断/损坏） | 单行文本 | 同上，不抛异常 | 1 |

**职责边界**

| 层 | 负责 | 不负责 |
|---|---|---|
| MCP 工具 | 返回 `lines`、`raw_text` 等结构化结果与统计 | 不感知压缩、blob、落盘格式 |
| coordinator | `observation=canonical_json(result)`；`saga_steps.result_json` 存原始结构化结果；不碰 blob | 不改落盘格式、不管摘要 |
| compactor | 可读投影解析 `resolve_artifact_text`；阈值/`raw_tokens` 以 observation 计；`raw_content`/摘要取投影；INSERT、事件、`ARTIFACT_REF`；reader 新旧解码、过滤分页、字节上限 | 不调用 MCP、不决定何时压缩、不改 `saga_steps` |
| builder | 在成功分支把 `outcome.result` 与 `observation` 交给 compactor（`raw_content` 与 `artifact_text`）；`ToolMessage` 未压缩时仍用 observation，压缩时用 `ARTIFACT_REF`；`context_compact` 轨迹和 SSE 事件沿用返回字段 | 不做行切分、不解析 JSON、不改 `saga_steps.result_json` |
| SDK/UI | `artifact_blobs.raw_content` 已通过 `GET /trace.blobs[].raw_content` 下发；弹窗 `<pre whitespace-pre-wrap>` 直接显示多行文本 | 不改 API 字段、不改 raw_content |

**与其他机制的兼容性**

- **模型观测与 KV-Cache**：`ContextManager`、`TOOL_USAGE_RULES`、工具 Schema、`ARTIFACT_REF` 模板、系统前缀字节均不变（`test_system_message_is_static_and_byte_stable`、`test_tool_schemas_sorted_and_serialization_deterministic` 继续通过）；只有 `ARTIFACT_REF` 内的 `raw_tokens`/`compressed_tokens`/`summary` 数值与文本随真实摘要变化，这是预期的可观测输出，不改变前缀稳定性。
- **`memory_writer` / `_infer_current_value`**：`memory_writer` 读取 `ToolMessage`（未压缩 observation 或 `ARTIFACT_REF`），不解析 blob JSON，不受落盘格式变化影响；`_infer_current_value` 对 `ARTIFACT_REF` 调 `read_artifact_blob(limit_lines=5)` 得到 payload JSON 后 `json.loads`，payload 仍是 JSON，`_state_from_payload` 对嵌套 `content` 仅在以 `{` 开头时才再解析，新格式日志文本不以 `{` 开头 → 返回未找到，逻辑与旧版对非 JSON content 的处理一致，不抛异常；`saga_steps.result_json` 未变，HITL 影响面仍可从原始结果取状态。
- **`ArtifactBlobModal`（Q1 裁决）**：新 blob 的 `raw_content` 已是多行日志，现有 `<pre className="whitespace-pre-wrap break-words">` 会自动按换行显示（AC-E7 无需改组件代码）；旧 blob 的单行 JSON 保持原样显示、不回写、不改 API。可选增强“对旧单行 JSON 显示只读派生预览（提取 `raw_text` 或缩进展示）并标注来源”登记为候选优化，本轮不做：它不产生验收收益，且会增加一个纯函数与弹窗分支的回归面；若 lead 要求，可另立小任务，实现为 UI 局部派生值而非修改 `blob.raw_content`。
- **旧数据**：旧 `artifact_blobs` 行零修改；旧 `run_traces`/`saga_steps` 零修改；回滚只需退回 compactor/builder 代码，新格式 blob 在旧 reader 下仍能被 `splitlines()` 正常按行处理（旧 reader 本就支持多行文本），不存在不可读的混合格式。

**性能与 token 影响**

| 项 | 修复前 | 修复后估计 |
|---|---|---|
| `artifact_blobs` 每行字节 | 65,827（验收记录） | 32,109（约 −51%，因不再重复 `raw_text` 与 `lines` 数组） |
| `build_summary` 输入 | 1 行 65.8 KB | 274 行 32.1 KB（`splitlines` + Counter + 最多 9 档预算试探，毫秒级） |
| 一次 `context_compact` 额外开销 | — | 一次线性 `resolve_artifact_text`；无额外 tiktoken 编码（`raw_tokens` 仍是原 observation 计数） |
| keyword 回读 `content` | 65.8 KB（约 23,445 tokens，二次转义后更大） | 261 B（OOM）/ 281 B（TIMEOUT），约 70–110 tokens；含 payload 总计约 150–250 tokens |
| 回读轮 `prompt_tokens`（累计该 tx 全部 LLM 调用） | 93,347 | 预估约 45,000–52,000：两次 keyword 回读各少注入约 23k tokens 的原文，换成不足千 token 的返回；`< 60,000` 门限保留约 8k 以上余量用于模型措辞/调用次数波动。以真实 e2e 两轮实测为准，确定性主门禁是 AC-E2 的字节断言 |

---

## 7. 缺陷 F：种子版本指针回填

### 7.1 现状与根因

`backend/app/seed/bootstrap.py:131-159` 定义三条种子记忆（旧阈值 14→1 天前、现行阈值 1 天前至今、持久极限 14 天前至今）；`_INSERT_MEMORY_SQL`（`279-285`）不写 `superseded_by`，插入循环（`357-390`）按 `(domain_id, entity_key, content)` 判重后逐条 INSERT，插入现行版后没有回填旧版指针。全新库与已有库都留下旧版 `valid_to` 非空而 `superseded_by=NULL` 的断链；`memory_engine` 的正常演进路径（`test_memory_bitemporal.py` 已验证）会写 `superseded_by`，只有种子路径缺失。

### 7.2 方案对比

| 方案 | 做法 | 评估 |
|---|---|---|
| F-1 独立一次性 SQL 脚本 | 手工执行 `UPDATE memories SET superseded_by=…` | 两条路径（空库初始化、已有库升级）都要分别运维，易漏；验收要求由 bootstrap 幂等事务完成（Q3）。不选 |
| F-2 泛化回填同 entity 所有断链行 | 对所有 `valid_to IS NOT NULL AND superseded_by IS NULL` 的行找后继 | 会误连用户通过 `memory_writer` 写入、被其他机制关闭的行，或修复与种子无关的历史数据；超出本轮范围（Q12）。不选 |
| F-3 改写种子定义让插入时就自带指针 / 改 memory_engine 或加触发器 | 需要预生成 id 或改 DDL | DDL 变更违反 N2；改写入模板对已有库无效；改引擎超出缺陷范围。不选 |
| **F-4（推荐）bootstrap 种子事务内幂等回填** | 在现有记忆事务的插入循环之后、提交之前执行“查唯一后继 → 条件 UPDATE”；全新库同事务内生效，已有库升级启动即修复；只改 `superseded_by`，条件限定 `source_thread IS NULL` 与精确内容，不覆盖非空指针。推荐 |

### 7.3 推荐流程与 SQL

新增常量（bootstrap.py 内，不改种子内容与相对天数）：

```python
_UPDATE_SEED_SUPERSEDED_BY_SQL = """
UPDATE memories
SET superseded_by = CAST(:successor_id AS uuid)
WHERE id = CAST(:old_id AS uuid)
  AND domain_id = :domain_id
  AND entity_key = :entity_key
  AND volatility = :volatility
  AND content = :old_content
  AND source_thread IS NULL
  AND valid_to IS NOT NULL
  AND superseded_by IS NULL
RETURNING id::text AS id
"""
_SELECT_SEED_OLD_ROWS_SQL = """
SELECT id::text AS id, valid_from, valid_to
FROM memories
WHERE domain_id = :domain_id AND entity_key = :entity_key AND volatility = :volatility
  AND content = :old_content AND source_thread IS NULL
  AND valid_to IS NOT NULL AND superseded_by IS NULL
ORDER BY valid_from ASC, id ASC
"""
_SELECT_SEED_SUCCESSORS_SQL = """
SELECT id::text AS id, valid_from
FROM memories
WHERE domain_id = :domain_id AND entity_key = :entity_key AND volatility = :volatility
  AND content = :current_content AND source_thread IS NULL
ORDER BY valid_from ASC, id ASC
"""
```

`bootstrap_seed` 的记忆事务块（`with session.begin():` 内，原样保留逐条判重 INSERT）：

1. 逐条插入缺失的种子（现状不变；`now` 仍只在真正插入时用于计算 `valid_from/valid_to/ingested_at`，已有行的时间戳不重写）。
2. 对种子对 `(old=记忆里的 well_03_pressure_threshold:old, current=…:current)` 执行回填：
   - 查同一 `(domain_id, entity_key, volatility)` 下 `content=WELL_03_OLD_CONTENT`、`source_thread IS NULL`、`valid_to IS NOT NULL`、`superseded_by IS NULL` 的旧种子行；
   - 查同 entity/volatility 下 `content=WELL_03_CURRENT_CONTENT`、`source_thread IS NULL` 的后继种子行；若**不是恰好 1 条**，跳过并在 `SeedReport`/日志记录 `skipped` 原因与告警，不更新；
   - 对每条旧行，仅当 `old.valid_to <= successor.valid_from`（有效期衔接）时，执行条件 UPDATE；UPDATE 影响 1 行则追加到 `SeedReport.memory_links_backfilled`（如 `"well_03_pressure_threshold:old->current"`），0 行（并发者已先更新或已被其他流程处理）不报错。
3. 事务提交；任一步异常（包括 UPDATE）导致整个记忆事务回滚，不会留下半回填状态。`SeedReport.to_dict` 增加 `memory_links_backfilled` 键（仅内存报告，不落任何表、不改 API）。

**匹配条件说明**

- **`source_thread IS NULL`**：bootstrap 写入的行从不设置 `source_thread`（恒为 NULL），`memory_engine.upsert_memories` 写入的行带 `source_thread=thread_id`。这是区分种子行与用户/抽取写入行的强判别条件，确保不误改用户数据，也不需要凭内容模糊匹配。
- **精确 `content` 相等**：不做相似度或前缀匹配；`entity_key`、`domain_id`、`volatility` 一并限定。
- **有效期条件**：旧行必须有 `valid_to`；后继 `valid_from >= old.valid_to`，且 `successor` 自身 `valid_from >= old.valid_from`。不要求后继当前 `valid_to IS NULL`：如果部署中用户后续已通过 `memory_writer` 把 12.0 MPa 版本演进为更新版本（引擎把 12.0 行的 `valid_to` 置值并写 `superseded_by`），旧种子行仍应指向它的直接后继 12.0 种子行，形成 `10.0 → 12.0 → 更新版` 的完整链，而不是跳过或改指更新版（那样会跳过中间版本）。在标准的干净种子库中后继就是唯一现行版，与 AC-F1 一致。
- **只动 `superseded_by`**：UPDATE 的 SET 只有一列，WHERE 再带 `superseded_by IS NULL` 兜底并发与幂等；不新增/删除行；不碰 `valid_from/valid_to/content/volatility/ingested_at/source_thread`/`embedding`。
- **`now` 每次启动变化**：`now` 只影响“本次是否插入缺失种子”；已有行的有效期字段不回写，回填只按内容与相对有效期判断，不依赖本次 `now`。因此重复启动不会产生时间戳漂移。
- **回填后 `as_of` 不变**：`MemoryEngine.retrieve_memories` 的时态过滤只用 `valid_from/valid_to`，不看 `superseded_by`；现行/历史命中与数值不变（e2e case2 继续断言 12.0/10.0/15.0）。
- **并发启动**：两个实例同时执行 bootstrap：两者都可能查到同一旧行；UPDATE 带 `WHERE superseded_by IS NULL`，PostgreSQL READ COMMITTED 下后到者在行锁释放后重新求值条件，影响 0 行，不报错、不死锁；`memory_links_backfilled` 只记录本实例实际更新的行。

**两条路径的预期结果**

| 路径 | 首次执行 | 第二次执行 |
|---|---|---|
| 全新库（初始无种子） | 插入 3 条 → 同事务回填旧版指针 → `memories_inserted` 3 条、`memory_links_backfilled` 1 条；无需第二次启动 | `memories_inserted=[]`、`memory_links_backfilled=[]`、`skipped` 与修复前同一集合（不新增 skipped 项）；三行逐字段不变 |
| 已有库（Stage 5 现状：3 条种子，旧版指针 NULL） | `memories_inserted=[]`；查询旧行 1 条、后继 1 条 → UPDATE 1 行；仅旧版 `superseded_by` 变化；时间戳/内容/volatility 全部原值 | UPDATE 0 行；无变化 |

**验证 SQL（QA/lead 可直接执行留证）**

```sql
-- 修复前基线（逐字段）
SELECT id, entity_key, volatility, content, valid_from, valid_to, ingested_at, superseded_by, source_thread
FROM memories WHERE domain_id = 'industrial_scada' AND source_thread IS NULL
ORDER BY entity_key, valid_from;

-- 修复后断言：旧版指针=现行版 id；仅 superseded_by 变了；总行数仍 3
SELECT old.id AS old_id, old.superseded_by, cur.id AS current_id,
       (old.superseded_by = cur.id) AS pointer_ok,
       old.valid_to <= cur.valid_from AS window_ok
FROM memories old
JOIN memories cur
  ON cur.domain_id = old.domain_id AND cur.entity_key = old.entity_key
 AND cur.volatility = old.volatility AND cur.content = '经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa'
WHERE old.domain_id = 'industrial_scada' AND old.source_thread IS NULL
  AND old.content = '3 号井口安全告警阈值为 10.0 MPa';
```

回滚（仅在需要撤销本次 F 修改时，由 lead 授权执行，单条精准恢复、不删除行）：

```sql
UPDATE memories SET superseded_by = NULL
WHERE id = '<旧版 id>' AND superseded_by = '<现行版 id>';
```

### 7.4 缺陷 F 文件级改动点与验收矩阵

| 文件 | 改动 |
|---|---|
| `backend/app/seed/bootstrap.py` | 新增 3 条参数化 SQL 与模块级 `backfill_seed_memory_links(session)`（接收同一事务的 AsyncSession，返回已回填标签列表）；`bootstrap_seed` 记忆事务内插入循环后调用；`SeedReport` 增 `memory_links_backfilled: list[str]` 字段并在 `to_dict` 输出；日志 `seed_completed` 增加 `backfilled` 计数；不新增 `skipped` 项（保持既有断言集合） |
| `backend/tests/test_stage3_seed.py` | 扩展全新库用例：首次执行后 `old.superseded_by == current.id`、`first.memory_links_backfilled == ["well_03_pressure_threshold:old->current"]`、第二次为空且三行逐字段不变；新增「已有库升级」用例（预置 NULL 指针、固定旧时间戳 → 运行 → 仅指针变化；之后再次运行 0 变化）；新增保护边界用例（`source_thread` 非空的同内容用户行、其他 entity、`superseded_by` 已非空的行均不被改；后继不唯一时跳过不报错）；新增回滚用例（事务内注入异常后三类行与指针与执行前逐字段相等） |
| `backend/tests/test_e2e_workflows.py`（QA，T05） | `_assert_seed_chain` 去掉“指针为 NULL 亦可”的兼容分支，改为强制 `old["superseded_by"] == current["id"]`；case2 的版本链接口断言加强为必含 `superseded_by=现行版 id` |
| 不改 | `memory/engine.py`、`init.sql`、`api/memory.py`、`MemoryTimeline` 组件、`STAGE5_REVIEW.md` 等既有证据 |

| AC | 验证 |
|---|---|
| AC-F1 | 集成测试（真实 PG）：对既有库先记录 `memories` 三行逐字段快照 → 运行 bootstrap → 仅旧版 `superseded_by` 变为现行版 id，其余字段逐字段相等，总行数 3；真实当前库执行后 SQL 留证（见 7.3） |
| AC-F2 | 第二次 bootstrap（或后端重启）后三行逐字段与第一次后相等、无新增、`memory_links_backfilled=[]`、无锁等待/超时；日志留档 |
| AC-F3 | 空表（独立临时库或清空种子）执行 bootstrap：一次事务内 3 行插入且旧版指针已正确；`memory_links_backfilled` 1 条 |
| AC-F4 | 保护边界用例：现行版 `valid_to IS NULL`、`superseded_by IS NULL` 保持；PERSISTENT 行全字段不变；`source_thread` 非空的同内容用户行不被改；已有非空指针不被覆盖；UPDATE 影响行数：已有库首次 1、之后 0、新库首次 1 |
| AC-F5 | e2e case2 全绿；`GET /memories/.../timeline` 返回旧版带 `superseded_by`；浏览器记忆 Tab 旧版 `Superseded` + 删除线、新版 `Active`、持久条 `Persistent`；现行/历史 `as_of` 答案与命中不变 |
| AC-F6 | 该迁移仅在 bootstrap 现有事务内，无 DDL、无独立脚本、启动无新增外部调用（embedding 次数不变）、耗时增量仅两次 SELECT 与一次 UPDATE（毫秒级） |

---

## 8. 横切设计

### 8.1 接口契约影响表

| 契约面 | 锁定内容 | 本轮变化 | 可见性 |
|---|---|---|---|
| SSE `tool_call` | 事件名与 `{tool,risk_level,args,status,result_preview}` 字段名/类型 | `status=succeeded/failed` 的 `args` 值在 edit 路径改为生效参数（字段同名同型，值修正）；`result_preview` 保持原 base 预览；事件顺序不变 | 对外可见的**取值修正**，无字段增减 |
| SSE `tool_call.started` | 同上 | 取值仍为生效参数（edit 现状已正确）；由 `outcome.effective_args` 统一供给 | 不变 |
| SSE `context_compact` | `{blob_id,tool,raw_tokens,compressed_tokens,summary}` | 字段不变；`summary` 由真实日志行生成（`lines=274…`），`compressed_tokens` 随摘要字数变化（实测约 117），`raw_tokens` 口径不变 | 值变化，字段不变 |
| SSE `hitl_interrupt / saga_rollback / node_update / session_init / token_delta / ui_block / run_complete` | 全部 | 无变化 | 不变 |
| REST `GET /api/v1/threads/{id}/trace` | `{traces, saga_tx, saga_steps, blobs}` | `traces` 中 `tool_call` 终态 payload `args` 取值修正；`blobs[].raw_content` 新 blob 为多行文本（字段名/类型不变，内容格式变化）；`blobs[].summary_text/raw_tokens/compressed_tokens` 值随 E 变化；`saga_steps` 不变 | 值/内容格式变化，结构不变 |
| REST 其他（`/chat/stream`、`/resume`、`/fork`、`/memories*`、`/knowledge/upload`、`/domains`、`/evals*`、`/health`） | 路径、方法、请求/响应字段 | 路径/结构无变化；timeline 的 `superseded_by` 值被正确填充（字段原本存在）；`/evals/run` 仍 503 | 无结构变化 |
| 数据库 | 10 张 public 表 + `langgraph` schema（DDL 不变） | `saga_steps.args_json`/事件值修正（写入方本就是生效参数）；`artifact_blobs.raw_content` 新格式 + 摘要/token 值；`memories.superseded_by` 回填 1 行；`run_traces.payload_json` 的 `tool_call` args 值随 SSE 同步；不增删行/列 | 数据值/格式变化，无 DDL |
| SDK 状态与方法 | `createAgentStore` 返回的 `agentStore` 字段与方法签名 | 新增内部模块 `uploadLifecycle.ts`（不挂到 store 方法）；`lastUpload` 在发起新尝试/本地拒绝/失败/切域时为 null；其余不变 | 无公开签名变化 |
| 服务端内部（新增，不对外） | — | `HitlResolution`、`ToolOutcome.effective_args/hitl_resolution`、`HITL_EXECUTED_MARKER`、`resolve_artifact_text`、`_decode_blob_lines`、`SeedReport.memory_links_backfilled`、`build_hitl_executed_notice` | 不出现在 REST/SSE；`ToolMessage` 说明留存于 checkpoint（内部） |
| 新增源码文件 | — | `apps/web/src/lib/markdownBlocks.ts`、`packages/agent-sdk/src/uploadLifecycle.ts`（纯函数），及 `apps/web/tests/`、`packages/agent-sdk/tests/`、`backend/tests/test_stage5_fix_hitl.py` | 需 lead 批准（Q2 默认假设已明确“抽出可测纯逻辑”，属预期变更） |

### 8.2 数据迁移、回滚与兼容窗口

| 变更 | 迁移 | 兼容窗口 | 回滚 |
|---|---|---|---|
| A/B | 无数据迁移；旧 checkpoint 缺说明仍可读；旧 `run_traces` 不回写 | 永久向后兼容（新代码读旧数据只读） | 回退 `builder.py`/`coordinator.py` 至基线副本；新产生的 checkpoint 含说明文本对旧代码只是普通 ToolMessage 文本（旧 `_infer_current_value` 对非 JSON 文本会解析失败回退到更早观测——若回退代码需接受该已知降级） |
| E | 无离线迁移；旧 blob 只读兼容；新 blob 写入多行；不重写历史 | 新 reader 永久兼容旧单行 canonical JSON；旧 reader 也能按行读取新多行文本 | 回退 `compactor.py`/`builder.py`；旧 blob 未改；修复轮新产生的测试 blob 随数据清理归零 |
| F | bootstrap 启动即迁移（同一事务，幂等，覆盖空库/已有库） | 永久；重复启动无副作用 | 仅对本次记录旧版 id 执行单条 `UPDATE … SET superseded_by=NULL WHERE id=… AND superseded_by=现行版id`（7.3），无删除 |
| C/D | 无数据和后端迁移 | 前端独立发布；旧客户端不受影响 | 回退组件与 SDK 两个文件及新增纯函数/测试 |

修复前由 lead/工程师保存 `backend/app/core/graph/builder.py`、`coordinator.py`、`compactor.py`、`bootstrap.py`、`packages/agent-sdk/src/store.ts`、`apps/web/src/components/MarkdownMessage.tsx`、`KnowledgeUploadPanel.tsx` 的基线副本；`builder.py` 在 T01 与 T02 之间保存中间态（T02 只改 `_finish_tool_call` 的压缩调用与 import，diff 可独立回退）。禁止整树回退命令。

### 8.3 并发与幂等

- **图重放**：`interrupt()` 之后代码只执行一次；`resume_hitl` 的 `effective_args`/`hitl_resolution` 是单次调用的 `ToolOutcome` 数据，无共享可变状态；`_finish_tool_call` 的说明生成是纯函数，重放不叠加（ToolMessage 只在返回 update 时写入一次）。
- **重复 `/resume`/同线程串行**：既有 API/事务状态机不变（非 RUNNING 事务抛 `SAGA_TRANSACTION_NOT_ACTIVE`）；B 不改变并发语义。
- **SDK 上传**：`uploadCounter` 单调递增；发起与切域都自增；任何迟到响应仅在 `attemptId===counter && domain===activeDomain` 时生效，否则完全忽略；进行中再次调用直接返回 null；切域后新域上传可立即开始（旧 `isUploadingKnowledge` 已被切域补丁置 false）。
- **F**：条件 UPDATE + 同一事务；并发启动时后写者影响 0 行；回填 1 行一次，第二次 0 行；无新增锁（沿用行级锁）。
- **E**：`artifact_blobs` 每次压缩生成新 `blob_` id，主键冲突概率按既有设计；reader 只读。

### 8.4 可观测性与日志

- A：`log_event("hitl_approved_executed", thread_id, tx_id, node="tool_executor", tool, decision, effective_args)`；`ToolMessage` 说明留存 checkpoint；既有 `node_completed`（tool/status/compacted/step_id）、`tool_call.succeeded`、`saga_steps` 不变。
- B：无需新增日志；`tool_call.started/succeeded/failed`、`run_traces`、`saga_steps` 已构成完整审计链（提议在 `hitl_interrupt.editable_args` 与 AIMessage，生效在终态事件/trace/saga/ToolMessage 说明）。
- E：`context_compact` 事件与 `artifact_blobs.summary_text` 从 `lines=1` 恢复为 `lines=274`，错误码统计与 `first/last` 可直接作为健康指标；回读 payload 的 `total_lines/matched_lines/line_numbers/content` 可用于验收与排障；可加结构化告警日志当 `read_artifact_blob` 返回被截断（`log_event` 仅记录 blob_id、请求参数、原始字节数，不记录全文）。
- F：`seed_completed` 日志增加 `backfilled` 计数；`SeedReport.memory_links_backfilled` 可在启动日志/测试报告中观察；歧义跳过时 `log_event(level=WARNING, event="seed_link_backfill_skipped", entity_key=..., reason="successor_count=0|>1|window_mismatch")`。
- 前端：不加 console.log；browser 验收检查 `consoleErrors=[]`。

### 8.5 KV-Cache 稳定前缀

- 不修改 `backend/app/core/context/manager.py`（`TOOL_USAGE_RULES`、`build_system_message`、Schema 排序与 `sort_keys=True` 序列化、尾注结构）。
- 不修改 `backend/app/seed/bootstrap.py` 的两个 `system_prefix` 字符串。
- A 的说明仅进入被人工批准且成功的那次调用的 `ToolMessage.content`；该消息本来就随执行结果新增，不是 `Message[0]` 或历史前缀；其他工具消息不变。
- E 的模型侧 `ToolMessage` 在未压缩时仍为 canonical observation，压缩时仍以 `[ARTIFACT_REF id=… tool=… raw_tokens=… compressed_tokens=… summary="…" hint="…"]` 固定格式出现，只是摘要内容由真实日志行生成（预期的可变新内容）。
- 回归门禁：`test_system_message_is_static_and_byte_stable`、`test_tool_schemas_sorted_and_serialization_deterministic`、`test_history_preserved_verbatim_including_error_tool_messages` 全绿，并在 QA 报告附 `Message[0]` 与 `tools_json` 修复前后同哈希/同字节说明。

### 8.6 性能与 token 影响汇总

| 项 | 影响 |
|---|---|
| 后端每轮新增计算 | A 的说明拼接与一次 `canonical_json(effective_args)`（微秒级）；E 的投影提取一次线性扫描（32 KB 级，毫秒内）；F 启动两次 SELECT + 最多一次 UPDATE；B 无额外计算 |
| 数据库 | `artifact_blobs` 新行体积下降约 49–51%（65.8 KB → 32.1 KB）；行数与 DDL 不变；F 一次单行 UPDATE |
| 回读轮 token | 见 6.3 表：两次 keyword 回读从各约 23k tokens 降到各约 0.15–0.25k tokens；`prompt_tokens` 门限 `< 60,000`（基线 93,347，预估 45k–52k），cached token 与延迟同向下降（非门禁，仅报告） |
| UI | 表格为纯节点渲染，无额外请求、无新依赖；上传状态为同步纯函数，无额外渲染成本 |
| 启动 | F 增量毫秒级；bootstrap 的 embedding 调用次数不变（仍只对种子文本 3 条计算，无论是否插入——现状即如此） |

### 8.7 安全边界

- C：不使用 `dangerouslySetInnerHTML`/`innerHTML`/`eval`；表格单元格经 `renderInline` 输出 React 文本/元素，原始 HTML 被转义为可见文本；不生成链接或图片标签；解析器不做任何网络或存储访问。解析器需防止病态输入退化：`parseMarkdownBlocks` 全程单次线性扫描（每个字符每行被常数次检查；反引号闭合查找有界），无回溯正则灾难；对超长输入与大量列仍按行处理。
- A：不改变审批门槛；`hitl_resolution` 只在 `resume_hitl` 的 approve/edit 路径产生，不能由模型输出或 MCP 返回字段伪造；说明要求模型不重复调用，但真正防重复仍由既有事务状态与工具语义负责（本修复不改控制流）。
- B：不改变 `edited_args` 的校验范围与锁、事务、Saga 行为；只是如实记录已生效参数。
- D：不改变 API 校验与错误码；错误对象只展示服务端消息，不引入 HTML 注入面；`uploadLifecycle.ts` 无 DOM 引用。
- E：读取上限防单行巨型内容再次淹没上下文（16 KiB 硬上限 + 截断说明）；旧 blob 解析使用 `json.loads` 仅对单行对象且 `try/except` 兜底，不 `eval`；`keyword` 不拼 SQL（仍全参数化 SELECT，内存过滤）；回读内容只进入工具观测与 payload，不写日志全文。
- F：所有 SQL 参数化；条件更新限定 `source_thread IS NULL` 与精确内容，不误改用户记忆；日志不打印用户内容全文。

---

## 9. 实施计划

### 9.1 任务分解（≤5 个任务，按依赖排序）

```
T01(A+B 后端 HITL 事实一致性) ──→ T02(E 后端压缩回读) ──┐
T03(前端 C 表格 + D 上传) ──────────────────────────────┼──→ T05(QA 回归与验收) ──→ M4 lead 验收
T04(F 种子指针回填) ────────────────────────────────────┘
```

| Task ID | 名称 | Owner（唯一写者） | 源文件（写范围） | 依赖 | 优先级 | 出口（详见 9.4） |
|---|---|---|---|---|---|---|
| T01 | A+B：HITL 事实一致性与生效参数 single source of truth | 工程师（寇豆码） | `backend/app/core/saga/coordinator.py`、`backend/app/core/graph/builder.py`、`backend/tests/test_stage5_fix_hitl.py`（新）、`backend/tests/test_stage3_hitl_fork.py` | 设计评审通过（M1） | P0 | A/B 确定性单测全绿；`test_stage3_hitl_fork.py` 全绿；`ruff check`/`format --check` 通过；保存 `builder.py` 中间态后再交 T02 |
| T02 | E：可逆指针压缩的可读投影落盘与按行回读 | 工程师（寇豆码） | `backend/app/core/context/compactor.py`、`backend/app/core/graph/builder.py`（仅 `_finish_tool_call` 压缩调用与 import/resolver）、`backend/tests/test_context_compaction.py` | T01（同一文件串行，不能并发写 `builder.py`） | P1 | E1–E5 单测全绿；`test_stage3_graph.py` 既有压缩用例、`test_context_compaction.py` 既有用例全绿；ruff 通过 |
| T03 | C+D：安全表格渲染与上传生命周期 | 工程师（寇豆码） | `apps/web/src/lib/markdownBlocks.ts`（新）、`apps/web/src/components/MarkdownMessage.tsx`、`apps/web/tests/markdownBlocks.test.ts`（新）、`packages/agent-sdk/src/uploadLifecycle.ts`（新）、`packages/agent-sdk/src/store.ts`、`apps/web/src/components/KnowledgeUploadPanel.tsx`、`packages/agent-sdk/tests/*.test.ts`（新） | 无（与后端文件不相交，可由同一工程师并行推进或先做；`store.ts` 已被方案 A 改过，基线副本取当前工作树内容） | P1/P2 | C2–C6、D1/D4/D5 单测通过；`node --test` 全绿；SDK 隔离与 Web/SDK 构建通过 |
| T04 | F：种子指针回填 | 工程师（寇豆码） | `backend/app/seed/bootstrap.py`、`backend/tests/test_stage3_seed.py` | 无（与 T01/T02/T03 文件不相交） | P2 | F1–F4 单测全绿；ruff 通过；真实库执行前先由 lead 备份记忆表 |
| T05 | QA 回归、e2e 断言增强、浏览器真实验收与证据 | QA（严过关） | `backend/tests/test_e2e_workflows.py`、`docs/stage5-evidence/` 下**新增**修复轮证据（建议 `docs/stage5-evidence/fix-round/`，不覆盖原证据）；回归报告；浏览器脚本仍为 `/tmp` 不入库 | T01–T04 全部完成且工程师自审通过 | P0 | G0–G7 全过；路由 NoOne 或返工闭环 |

**并行与写冲突说明**：团队只有一名工程师实例，任务按 T01 → T02 → T04 → T03 或 T01 → T02 → T03 → T04 的顺序推进均可；硬约束只有 `builder.py` 必须 T01 先于 T02，且 QA 的 `test_e2e_workflows.py` 不与工程师的测试文件重叠。`store.ts`、`TraceSagaPanel.tsx` 等已带未提交的方案 A 改动，任何批次前以当前工作树版本为准留副本，严禁覆盖既有未提交改动。

### 9.2 文件级改动清单（完整）

| 文件 | 类型 | 任务 | 改动摘要 |
|---|---|---|---|
| `backend/app/core/saga/coordinator.py` | 修改 | T01 | `HitlResolution`、`ToolOutcome` 两字段、`HitlDecision.effective_args`、`_execute_with_guards` 盖章、`resume_hitl` 统一合并与 provenance、reject 不带 provenance |
| `backend/app/core/graph/builder.py` | 修改 | T01+T02 | A：`HITL_EXECUTED_MARKER`、`build_hitl_executed_notice`、`_strip_runtime_notice`、成功分支组装 `ToolMessage`、日志、`_infer_current_value` 剥离说明；B：删除本地合并、`started` 取 `outcome.effective_args`、`_finish_tool_call(..., effective_args=)`、`_emit_final` 用生效参数；E：import `resolve_artifact_text`，成功分支传 `artifact_text=` |
| `backend/app/core/context/compactor.py` | 修改 | T02 | `resolve_artifact_text`、`compact_tool_output(..., artifact_text=None)`、`_decode_blob_lines`、`_MAX_READ_CONTENT_BYTES`、截断说明、docstring |
| `backend/app/seed/bootstrap.py` | 修改 | T04 | 三条 SQL、`backfill_seed_memory_links(session)`、`SeedReport.memory_links_backfilled`、事务内调用、日志 |
| `apps/web/src/lib/markdownBlocks.ts` | 新增（纯函数） | T03 | 块级 AST 解析、`splitTableRow`、`parseDelimiterRow` |
| `apps/web/src/components/MarkdownMessage.tsx` | 修改 | T03 | 块渲染改为消费 AST；新增表格 JSX 与 `alignClass`；`renderInline` 不动 |
| `apps/web/src/components/KnowledgeUploadPanel.tsx` | 修改 | T03 | 成功卡渲染条件加 `localError/uploadError/isUploadingKnowledge` 防御守卫 |
| `packages/agent-sdk/src/uploadLifecycle.ts` | 新增（纯函数） | T03 | 4 个转移补丁函数与类型 |
| `packages/agent-sdk/src/store.ts` | 修改 | T03 | 上传生命周期四转移接入；`setActiveDomain` 上传作废与错误清理；`uploadCounter` 自增点；不改方法签名与既有字段 |
| `backend/tests/test_stage5_fix_hitl.py` | 新增测试 | T01 | A/B 确定性单测与图集成测试（stub MCP） |
| `backend/tests/test_stage3_hitl_fork.py` | 扩展测试 | T01 | edit 用例断言 started/succeeded 生效参数、AIMessage 原提议保留、ToolMessage 含说明与 effective_args |
| `backend/tests/test_context_compaction.py` | 扩展测试 | T02 | resolver、投影落盘、keyword/分页、字节上限、旧 blob 兼容、未压缩路径不变 |
| `backend/tests/test_stage3_seed.py` | 扩展测试 | T04 | 全新库指针、已有库升级、幂等、保护边界、歧义跳过、异常回滚 |
| `apps/web/tests/markdownBlocks.test.ts` | 新增测试 | T03 | 零依赖 node:test 覆盖 AC-C2–C5 |
| `packages/agent-sdk/tests/uploadLifecycle.test.ts`、`uploadStore.test.ts`、`toolCallPairing.test.ts` | 新增测试 | T03 | 零依赖 node:test；纯函数转移矩阵、store 集成（fetch stub）、B 的 SSE 配对（供 T05/QA 参考，不替代 e2e） |
| `backend/tests/test_e2e_workflows.py` | 修改（QA） | T05 | case2 种子链强制指针断言；case3 A 最终回答双向断言 + B started/succeeded/trace/saga 一致；case4 raw_content 新格式断言、reader 结果字节断言、prompt 门限；预期断言数只增不减 |
| `docs/STAGE5_FIX_DESIGN.md` | 新增文档 | 本任务 | 本设计 |
| `docs/STAGE5_FIX_BRIEF.md` | 仅产品修订（不由工程师改） | M1 后 | 登记 AC-E1 错误码计数勘误（=4→与 `error_code_stats` 一致）等经 lead 批准的变更 |
| `evals/**`、根 `README.md`、`mcp_servers/**`、`init.sql`、`manager.py`、`api/**`、`types.ts`、其他组件 | 不触碰 | — | N5/N9/N11；`package.json` 依赖与锁文件不动（可选加 `test` 脚本须 lead 批准，不加也可直接运行 `node --test` 命令） |

### 9.3 测试新增/修改清单（按层）

**后端 pytest（工程师 T01/T02/T04；均由真实 PG/Redis 或纯函数，不依赖 LLM 判断）**

1. `backend/tests/test_stage5_fix_hitl.py`
   - A 纯函数：`build_hitl_executed_notice` 8 种分支；`_strip_runtime_notice` 对带/不带说明文本的行为。
   - A 图集成（`make_harness` + monkeypatch MCP 的 `set_well_valve_state` 返回带 `requires_hitl=true` 等的成功 dict）：approve、edit 两条路径；检查恢复后 checkpoint 的 `ToolMessage` 首部标记/语义/`current_state`/`effective_args`；检查下一次 `stream_chat` 入参与 `memory_writer` `invoke` 入参包含标记；检查 `_infer_current_value` 在带说明的 ToolMessage 后仍取到 `THROTTLED_50`（可续接第二次 HITL 请求断言 `impact_diff.current_value`）。
   - A 负向：reject（真实流程）、挂起、READ `get_service_metrics`、WRITE `log_inspection_event`、失败（stub 抛错）均无标记；证明“非 HITL 的成功不可逆”无标记：直接构造 `ToolOutcome(status=SUCCEEDED, hitl_resolution=None, result=…)` 调纯函数返回空串。
   - B：`HitlDecision.effective_args` 单测（approve/reject 等于原参数；edit 浅合并保留未修改键、不修改入参）；edit 成功：SSE `started.args == succeeded.args == effective`、`run_traces` `tool_call` 终态 args 同值、`saga_steps.args_json` 同值、`GET /trace` 同值、checkpoint `AIMessage.tool_calls[*].args` 仍为原 `CLOSED`。
   - B：stub MCP 对阀门工具抛异常：edit 后 `failed.args.target_state=THROTTLED_50`、`run_traces` 同值、无 `succeeded`、事务回滚；approve 终态等于原参数；reject 无 `succeeded`、`failed.args` 为原参数；普通工具与修复前一致（与既有 case 对照）。
2. `backend/tests/test_stage3_hitl_fork.py`：仅加强既有 `test_edit_decision_applies_edited_args_and_commits`（不改弱现有断言，增加 ToolMessage/SSE 断言）。
3. `backend/tests/test_context_compaction.py`
   - `resolve_artifact_text`：优先 `raw_text`；缺 `raw_text` 用 `lines` 拼接；两者皆无回退 observation；空字符串/空列表/非全字符串列表回退。
   - `compact_tool_output(raw_content=observation, artifact_text=raw_text)`：DB `raw_content` 274 行、`len(splitlines)=274`、`summary` 含 `lines=274`、`codes=ERR_OOM_HEAP_512MB=2,ERR_TIMEOUT_UPSTREAM_504=2`、`first` 为真实首行、`raw_tokens == count_tokens(observation)`、`compressed_tokens == count_tokens(summary)` 且 `< raw_tokens*0.13`（AC 要求 `<0.25`，实测约 0.005）；`context_compact` 事件、`ARTIFACT_REF` 字段与文本格式不变。
   - 不传 `artifact_text` 时行为与既有 559/651 等用例一致（向后兼容）。
   - `read_artifact_blob` 新 blob：keyword=OOM → `total_lines=274`、`matched_lines=[61,72]`（按实际日志行号从内容计算，不硬编码）、`content` 仅 2 行、`len(content.encode())<4096` 且 `< raw_content 的 5%`；keyword=TIMEOUT → 不同行集合；`offset_lines=1, limit_lines=1` 得到第二个命中行；越界 offset → `content=""`、`line_numbers=[]`、不抛错；无 keyword 默认 `limit_lines=40` 返回前 40 行（`line_numbers=1..40`，4,786 B < 16 KiB 不截断）。
   - 旧 blob 兼容：手工 INSERT 旧格式单行 canonical JSON（`lines` 274 项 + `raw_text`，与验收原始形态一致）→ keyword 与分页同新格式、字段集合不变、`raw_content` 字节未被修改；旧格式仅有 `raw_text` → 按行；旧格式无 `lines/raw_text`（`get_service_metrics` 形状，单行长 JSON；构造一个超过 16 KiB 的样例）→ keyword 命中单行时 `content` 被 16 KiB 截断并带 `CONTENT_TRUNCATED`、不抛 500；损坏 JSON 单行/多行 JSON → 安全降级；`lines=[]` 或含非字符串 → 回退；不存在的 blob 仍 `ARTIFACT_NOT_FOUND`。
   - 回归：`test_stage3_graph.py::test_multi_tool_calls_sequential_compaction_and_trace_api`（fetch_service_logs raw_content 现为 raw_text，仍含两错误码）、`test_long_log_compacted_to_artifact_ref_with_db_row_and_event`（直接传 raw_content，无 artifact_text）保持通过；`test_e2e_workflows.py` 中原 `json.loads(blob["raw_content"])` 断言由 QA 改为行数/首尾行/`raw_content.splitlines()` 断言（见 9.5）。
4. `backend/tests/test_stage3_seed.py`：见 7.4。

**前端零依赖测试（工程师 T03；Node v26.15.0 原生 TS，`node:test` + `node:assert/strict`，不改依赖）**

- `node --test apps/web/tests/markdownBlocks.test.ts`
- `node --test packages/agent-sdk/tests/uploadLifecycle.test.ts packages/agent-sdk/tests/uploadStore.test.ts packages/agent-sdk/tests/toolCallPairing.test.ts`（需先 `pnpm --filter @aegisflow/agent-sdk build`，SDK 测试从 `dist/` 导入或直接导入 `src/*.ts` 的纯模块；store 集成测试导入 `dist/store.js`，Node 20+ 自带 `fetch`/`Response`/`Blob`/`FormData`）
- 组件 DOM 与真实流式渲染由 T05 浏览器验收兜底，不引入 vitest/jsdom。

**e2e（QA T05）与浏览器**

- `test_e2e_workflows.py` 修改点：`_assert_seed_chain` 强制指针（第 519-527 行附近）；case2 版本链断言；case3 approve/edit 最终回答 A 断言、`succeeded.args` 与 `run_traces`/`/trace`/`saga_steps` 一致性 B 断言；case4 用 `raw_content.splitlines()` 替代 `json.loads`，新增 `read_artifact_blob` 返回 payload 解析断言（`total_lines>=250`、`content` 字节 `< raw_content` 的 5% 且 `<4096`、`matched_lines` 行号对应含关键字行）、`summary` 含 `lines=274`、`codes` 与 `error_code_stats` 一致、parent `run_complete.prompt_tokens < 60000`。所有既有断言保留或加强，严禁删除/跳过；`ruff check/format --check` 通过。
- 浏览器真实链路见 9.5。

### 9.4 每批验证命令与回滚点

**通用约定**：后端命令在 `backend/` 下执行，使用 `.venv/bin/pytest`、`.venv/bin/ruff`；pnpm 可用 `node ~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/pnpm/bin/pnpm.cjs`（或 shell 已有 pnpm）；基础设施为 `docker compose --profile backend up -d postgres redis mcp-it-ops mcp-industrial backend`（backend 首次启动约 60s，容器持久化数据卷）。每批开工前保存被改文件基线副本到仓库外 `/tmp/aegis-fix-baseline/<batch>/`，回滚只覆盖该批涉及文件（不碰他人未提交改动）。

| 批次 | 验证命令（最低集） | 通过标准 | 回滚点 |
|---|---|---|---|
| T01 | `.venv/bin/pytest tests/test_stage5_fix_hitl.py tests/test_stage3_hitl_fork.py tests/test_saga_rollback.py -v`；`.venv/bin/pytest tests/test_stage3_graph.py -q`；`.venv/bin/ruff check app/core/graph/builder.py app/core/saga/coordinator.py tests/test_stage5_fix_hitl.py tests/test_stage3_hitl_fork.py`；`ruff format --check` 同文件 | 新增/既有全绿；ruff clean；`git diff` 仅 T01 文件 | 用基线副本覆盖 `coordinator.py`、`builder.py`、两个测试文件并删除新增测试；保留 `builder.py` 的 T01 中间态副本供 T02 回退 |
| T02 | `.venv/bin/pytest tests/test_context_compaction.py tests/test_stage3_graph.py -v`；`.venv/bin/pytest tests/test_stage5_fix_hitl.py -v`（A/B 不回归）；ruff / format 对 `compactor.py`、`builder.py`、`test_context_compaction.py` | E 全部新用例与既有压缩/图用例全绿；A/B 仍绿 | 回到 T01 结束时的 `builder.py` 中间态副本；`compactor.py` 回基线；保留 T02 测试或一并回退 |
| T03 | `node --test apps/web/tests/markdownBlocks.test.ts`；`node --test packages/agent-sdk/tests/*.test.ts`（先构建 SDK）；`pnpm --filter @aegisflow/agent-sdk build`（含 `check-isolation`）；`pnpm --filter @aegisflow/web build`；`git diff --name-only -- package.json pnpm-lock.yaml apps/web/package.json packages/agent-sdk/package.json`（应为空或仅批准项） | 零依赖测试全绿、隔离 PASS、两次构建退出码 0、无依赖变更 | 删除新增纯函数/测试文件，回基线覆盖 `store.ts`、`MarkdownMessage.tsx`、`KnowledgeUploadPanel.tsx`（注意 `store.ts` 基线含方案 A 的未提交改动，必须用本批开工时的副本而不是 `git checkout`） |
| T04 | `.venv/bin/pytest tests/test_stage3_seed.py tests/test_memory_bitemporal.py -v`；ruff 对 `bootstrap.py`、`test_stage3_seed.py` | 全新库/已有库/幂等/保护边界全绿；既有记忆双时态测试全绿 | `bootstrap.py` 回基线；测试回基线；若真实库已执行回填，先经 lead 确认再执行 7.3 单条回滚 SQL |
| T05 | `cd backend && .venv/bin/pytest tests -q`（全量，含 e2e 真实 LLM）；`.venv/bin/pytest tests/test_e2e_workflows.py -v` 连续 2 次；`pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build`；浏览器真实写库脚本（见 9.5）；修复轮 SQL 与数据终态核对 | 137+新增全 passed、0 failed/0 error；e2e 4/4 ×2；构建 0 错误；浏览器 A–E 断言与 `consoleErrors=[]`；G6 终态清单全部匹配 | QA 不改业务源码；回归失败路由 Engineer/QA，最多 2 轮；不通过不得以“部分通过”签收 |

**启动与运行提示**：全量 pytest 后 MCP 模拟阀门可能停在 `THROTTLED_50`，需 `docker restart aegisflow-mcp-industrial aegisflow-mcp-it-ops` 复位再只读探活；浏览器验收前 Vite dev 用 `VITE_API_PROXY_TARGET=http://127.0.0.1:8000` 启动在 `http://127.0.0.1:5173`（不要用 `localhost` 避免 IPv6 旧进程）；修复轮 QA 需先确认 backend 加载的是新代码（本地 uvicorn 或重建/重启容器），并核对 `/api/v1/health` 的 `seed` 状态。

### 9.5 浏览器真实链路复验清单（A–E；真实 Vite → 真实 backend → 真实 PG/Redis/MCP/LLM，无 mock）

| 项 | 操作步骤 | 期望 DOM / SSE / DB |
|---|---|---|
| A（edit 与 approve） | 选择 industrial_scada → 新会话 → 发送“先读遥测、查联锁，然后关闭 well-03 阀门”的真实提示 → 等待 `hitl-approval-card` → 在 `hitl-args-editor` 把 `target_state` 改为 `THROTTLED_50` → 点击 `hitl-approve`（文案“批准执行 edit”）。另保留一轮 approve（不改参，`CLOSED`）证据 | SSE `/resume` 最终 `run_complete` 后最终回答文本不含“等待人工审批/尚未获得人工批准/尚未批准/操作仍挂起/未执行任何其他工具/未产生任何状态变更/仍未执行”，含 `THROTTLED_50` 与已执行生效语义；`report.json` 的 `badcase_final_answer_claims_pending=false`；同屏 `tool-call-card` 状态“成功”、`saga-stack`“已提交”、`saga-step-row` args `target_state:THROTTLED_50`；DB `saga_transactions=COMMITTED`、`saga_steps.status=EXECUTED`、`args_json.target_state=THROTTLED_50`、`result_json.current_state=THROTTLED_50`；SSE 中无新增事件名/字段；最终回答渲染为表格（若模型用表格） |
| B | 与 A 同一 edit 轮：在页面 fetch tee 捕获 `/resume` 的 `tool_call` 事件；展开 `tool-call-card` args；打开右侧轨迹或调 `GET /api/v1/threads/{id}/trace` | `/resume` SSE：`tool_call.started.args.target_state === tool_call.succeeded.args.target_state === "THROTTLED_50"`、`node_id=well-03`、`reason` 保真；`tool-call-card` 参数显示 `THROTTLED_50`；`/trace` 中 `tool_call` 终态 `payload.args.target_state=THROTTLED_50`，等于 `saga_steps.args_json.target_state`；`badcase_resume_succeeded_args_stale=false` |
| C | 在同轮真实最终回答（含 GFM 表）或由 QA 发送一条要求“用三列表格列出步骤/工具/结果”的真实提示 → 等 `isStreaming=false`；另在对话中验证围栏代码块内表格文本与含 `<img src=x onerror=alert(1)>` 的文本 | 最终回答 DOM 存在 `table > thead > tr > th`（数量=列数）与 `tbody > tr > td`（数量=行×列），单元格文本正确；页面文本不再出现 `\|---\|` 原样分隔行；围栏代码块中的表格样文本仍在 `<code>` 原样；含 `<img…>` 的文本只作为文字可见，DOM 中无对应 `img` 元素、无 alert/脚本执行；同一回答中既有标题/加粗/行内代码/列表仍正常；流式过程中无 console error、无重复表格 |
| D | 打开“知识库上传”Tab（it_ops）→ 上传合法 `.md`（A）成功 → 选择非法 UTF-8 文件（B）点击 `knowledge-upload-button`（可在慢速网络或立即响应下观察 uploading 态）→ 再上传合法文档（C） | 上传 A：`knowledge-upload-result` 显示 A 的 `doc_id/chunks_count`，`knowledge-upload-error` 不存在；开始上传 B 的瞬间起 `knowledge-upload-result` 从 DOM 消失（AC-D2）；B 返回 400 后 `knowledge-upload-error`（`INVALID_ARGUMENTS`、HTTP 400）与全局 `error-banner` 可见，页面文本不含 A 的 `doc_id`，store `lastUpload===null`；SQL：B 无 `knowledge_documents`/`knowledge_chunks` 行；上传 C 成功后错误消失、成功卡显示 C 的 `doc_id` 与 `chunks_count` 且与 DB 行数一致；切域到 industrial_scada 后无残留成功卡/上传错误；`consoleErrors=[]` |
| E | 选择 it_ops → 新会话（独立线程，记录 `thread_id`）→ 发送真实提示：“拉取 payment-svc 最近日志并定位 ERR_OOM_HEAP_512MB 与 ERR_TIMEOUT_UPSTREAM_504 的原因（先读指标）” → 等完成 → 在“上下文与评测”Tab 点评测行“查看原文”，再在聊天 `blob-badge` 点开 `artifact-blob-modal`；核对 DB/`run_traces` | 新轮 `fetch_service_logs` 的 `context_compact`：`summary` 含 `lines=274` 与两类错误码计数（=2）；DB `length(raw_content)` 约 3.2 万（`splitlines()` 274 行，首行/末行为真实日志），`raw_tokens` 约 23,445（口径不变）、`compressed_tokens < raw_tokens*0.25`；两次 `read_artifact_blob` 的 `result_preview.content` 仅命中少量行（每条 2 行，字节 <4,096 且 < raw_content 5%），`total_lines=274`；最终回答逐字含两错误码并说明 274 行；该父线程 `run_complete.prompt_tokens < 60,000`（同时记录 cached/completion/latency，不使用 Fork 子线程数据）；弹窗原文按多行日志可读显示（`<pre>` 文本含物理换行），两处入口均正常、无 console error；旧库已有 blob 用 SQL/reader 验证仍可按行回读且 `raw_content` 字节未变 |
| 回归项 | 原有 7 项 DoD 中受影响项：HITL reject 回滚、as_of 历史/现行、Saga 回滚链、Fork 父子对比、记忆时间轴徽章（旧版 Superseded/新版 Active/持久 Persistent）与版本链 API 含 `superseded_by` | 行为与 Stage 5 验收一致；reject 最终回答正确且无 `HITL_APPROVED_AND_EXECUTED`；记忆时间轴旧版 `superseded_by=现行版 id`；`consoleErrors=[]`；截图/报告/日志写入 `docs/stage5-evidence/fix-round/`（不覆盖原始 20 张截图与 `report.json`） |

证据与清理：浏览器脚本保持 `/tmp` 不入库；报告新增/记录 `badcase_*` 布尔值、SSE 事件统计、`readback_result_preview_bytes`、`raw_content_bytes`、`prompt_tokens` 对比；QA 不清理数据，交 lead 按 5.5 节清单统一清理并做最后一次 G6 核对（`memories=3` 且旧版指针正确、其余种子基线、运行态表 0、Redis 仅 `aegis:ver:*`、MCP 复位、health ok）。

---

## 10. Q1–Q14 裁决与需 lead 拍板事项

| 编号 | 裁决 | 说明 |
|---|---|---|
| Q1 | **同意默认（本轮不改弹窗）** | 新 blob 已是多行日志，现有 `<pre whitespace-pre-wrap>` 自动多行显示；旧单行 JSON 保持原文显示，不回写、不改 API；可选的旧格式只读派生预览（提取 `raw_text` 或缩进展示）登记为候选优化，不纳入本轮验收 |
| Q2 | **同意并具体化** | 不引入 vitest/jsdom 等依赖；C 的解析器与 D 的转移函数抽为无依赖纯模块；用 Node 内置 `node:test`（本机 v26.15.0 已验证原生 TS）做永久回归；测试目录放 `src` 外；组件 DOM 与流式以真实浏览器验收兜底；是否在两个 `package.json` 加 `test` 脚本（无依赖）由 lead 一并批准，不加也可用文中命令直接运行 |
| Q3 | **同意** | F 全部在 `bootstrap_seed` 现有记忆事务内完成，覆盖全新库与已有库；不新增独立脚本、不改 DDL；真实验证时先备份 `memories` 表 |
| Q4 | **同意并明确** | 判定条件为“本次由人工 approve/edit 恢复（`ToolOutcome.hitl_resolution != null`）且 `status == SUCCEEDED` 且策略为 `IRREVERSIBLE`”，不读工具字段、不泛化为“所有 IRREVERSIBLE 成功”；说明只写 `ToolMessage`（置于首部以保证 memory_writer 800 字窗口可见）；不新增 run_traces 行/SSE 字段，只加结构化日志 `hitl_approved_executed`；`result_preview`、`saga_steps.result_json`、`artifact_blobs` 不变 |
| Q5 | **同意** | 通用规则 `raw_text`（非空 str）→ `lines`（非空全 str 列表）→ observation；当前实际只命中 `fetch_service_logs`；`get_service_metrics` 等非行式结果保持现状，token 统计与摘要不受影响；投影器放 compactor 并由 builder 调用 |
| Q6 | **修改默认假设（需 lead 拍板）** | `raw_tokens` 与阈值判定以 canonical observation（未压缩时将注入模型的文本）为准，不改成多行原文：实测 observation 23,445 tokens、多行原文 11,488 tokens，差一倍（旧 JSON 重复了 `raw_text` 与 `lines`），若改用多行口径会把节省基准腰斩并使 Stage 5 全部基线与历史 blob 不可比；`raw_content` 与 `summary` 按多行原文生成；`compressed_tokens` 实测由 86 变为约 117，压缩比 `117 < 23,445×0.25` 与 `<0.25` 门禁仍成立。若 lead 坚持说明书默认口径，只需在 builder 改传 `raw_content=artifact_text`（代价：基线数值失效、非压缩分支文本改变，不推荐） |
| Q7 | **同意 `< 60,000`** | 基线 93,347；预估修复后 45,000–52,000（两次回读各少注入约 23k tokens）；主要门禁是 AC-E2 的确定性字节断言，prompt 下降作为端到端证据，以两轮真实 e2e 实测记录；若实测落在 60,000–65,000 之间且字节断言全部通过，是否放宽由 lead 依据设计文档估算与实测拆分表拍板，不静默调整 |
| Q8 | **同意并明确边界** | 单行 canonical JSON 解析出非空全字符串 `lines` → 用其作行集；否则若 `raw_text` 为非空 str → 按 `raw_text.splitlines()`；否则按单行文本处理；解析失败/异常一律不抛出；单行或无行内容受 `limit_lines` 与 `content` 16 KiB 字节上限双重约束，超限截断并在 `content` 末尾写 `CONTENT_TRUNCATED` 说明，不新增字段；旧 blob 不回写 |
| Q9 | **同意并补充** | 终态 `succeeded`/`failed` 与 `run_traces`/`/trace` 全部用生效参数；`tool_call.started.args` 保持生效参数；`hitl_interrupt.editable_args` 保持模型原提议；**checkpoint 中 `AIMessage.tool_calls` 也保持模型原提议，不重写为人工值**（避免伪造历史、保持 OpenAI 协议）；生效事实通过 ToolMessage 说明中的 `effective_args` 与观测结果进入后续 LLM 历史；`saga_steps` 维持现状（本就用生效参数）；SDK 保留 started 参数的行为不变但测试直接断言两个事件一致 |
| Q10 | **同意** | 支持标准管道表、可选对齐冒号、单元格内既有行内 code/bold、`\|` 转义；不支持 colspan/rowspan、嵌套表、单元格内原始 HTML；残缺表降级为段落文本；流式半表安全；不在系统提示层做任何“禁用表格”或其他改动（N12），不改静态前缀 |
| Q11 | **同意并补充** | store 在发起上传（begin）时清 `lastUpload` 与上传作用域 `error`，失败分支写错误并保持 `lastUpload=null`；本地校验失败同样清旧成功卡并写错误；进行中并发调用直接返回 null 不扰动；切域自增计数作废在途尝试、清 `lastUpload`、`isUploadingKnowledge=false`，仅当 `error.action==='uploadKnowledge'` 时清错误；面板以 `uploadError/localError/isUploadingKnowledge` 隐藏成功卡作双保险；公开方法签名与 state 字段不变；SDK 无 DOM |
| Q12 | **同意** | 只回填种子旧版行，匹配限定 `domain_id/entity_key/volatility/精确 content/source_thread IS NULL/valid_to IS NOT NULL/superseded_by IS NULL` 且后继种子行唯一、`successor.valid_from >= old.valid_to`；不做泛化回填、不按相似度匹配；若未来要泛化另立变更并先做全量审计查询 |
| Q13 | **同意** | 浏览器验收必须真实写库与真实 LLM，不 mock；脚本留在 `/tmp` 不入库；证据写入 `docs/stage5-evidence/` 下**新增的修复轮目录**（建议 `docs/stage5-evidence/fix-round/`，文件名加 `fix-` 前缀），不覆盖原始 `report.json`、`QA_REPORT.md`、`cleanup-manifest.json` 与 20 张截图 |
| Q14 | **同意** | QA 验收后保留修复轮数据清单交 lead 统一清理；清理前至少对 `memories` 做逻辑备份（`pg_dump` 单表或 `COPY`），备份放仓库外；G6 在最后一次写库测试（含浏览器验收）之后仅执行一次并留档；清理动作不删除任何种子行 |

**需 lead 拍板的事项（汇总）**

1. **Q6 口径变更**：`raw_tokens` 保持 canonical observation 口径而非说明书默认的多行口径（理由见 6.3；需同步修订 AC-E1/E5 的说明文字，但字段与门禁不变）。
2. **AC-E1 错误码计数勘误**：当前 MCP 模拟日志与 `error_code_stats` 均为每码 2 次，说明书所写 `=4` 应改为“与 `error_code_stats`/原文统计一致（当前 2）”；需产品在修订记录登记。
3. **新增文件批准**：`apps/web/src/lib/markdownBlocks.ts`、`packages/agent-sdk/src/uploadLifecycle.ts` 及三个前端测试目录、`backend/tests/test_stage5_fix_hitl.py`；是否允许在两个 `package.json` 添加无依赖的 `test` 脚本（非必须）。
4. **ArtifactBlobModal 旧格式派生预览**：本轮不做，登记候选；如需纳入请明确，将增加一个弹窗展示纯函数与小回归面。
5. **真实库执行 F 的时机与备份方式**：由 lead 统一执行/授权；在执行前做 `memories` 逻辑备份；是否需重建 backend 容器以加载新代码由 lead 结合运行方式决定（本地 `.venv` 启动与容器镜像两条路径必须确认其一）。
6. **prompt_tokens 门限的最终数值**：先按 `< 60,000` 验收，实测若落在边界区间由 lead 依据设计估算与两轮日志裁决，不调整确定性字节门禁。

---

## 11. 风险登记册与缓解

| ID | 风险 | 概率/影响 | 缓解与验证 |
|---|---|---|---|
| R1 | A 的说明虽已注入，模型措辞仍偶发称“待审批” | 中 / 高 | 说明置首、固定标记、显式列出禁止性结论；A1 确定性单测锁入库内容；A3 真实 e2e 连续两次 + 浏览器正负向断言；若仍不稳定，只迭代说明措辞（不改前缀/契约）再跑两轮 |
| R2 | ToolMessage 首部说明破坏既有 JSON 解析消费者 | 中 / 中 | 已定位唯一解析者为 `_infer_current_value` 并加剥离函数；新增“人工批准后再次触发 HITL，影响面 `current_value` 取到生效后状态”的集成断言；`_extract_candidates` 只见文本不受影响；全仓 grep `json.loads` 确认无其他解析点 |
| R3 | `memory_writer` 因 800 字截断或 6000 字总长看不到说明 | 中 / 中 | 说明置于首部（实测说明行约 400–600 字符 <800）；单测断言 `invoke` 提示词含 `HITL_APPROVED_AND_EXECUTED` 与 `effective_args`；若说明超 800，压缩 `effective_args` 展示（仅保留关键键）并补断言 |
| R4 | B 的生效参数在某个分支漏传（失败、precondition、异常） | 低 / 高 | 合并只在 `HitlDecision.effective_args` 一处；`_execute_with_guards` 所有返回分支盖章；`_finish_tool_call` 缺省回退 `call["args"]` 只对非执行路径生效；B 矩阵单测覆盖成功/失败/approve/reject/普通工具/precondition |
| R5 | E 的 `raw_tokens` 口径与产品默认不一致引发验收争议 | 中 / 中 | 本设计要求 lead 拍板（第 10 节）；文档给出实测依据（23,445 vs 11,488）；若采用多行口径，e2e 与报告基线同步更新且不得拿 23,445 作对比 |
| R6 | 旧 blob 形态多样导致 reader 异常或整份溢出 | 中 / 中 | `_decode_blob_lines` 全分支 try/except；`lines` 类型校验；16 KiB 硬上限 + 截断说明；兼容矩阵逐项单测（含损坏 JSON、无 lines 巨型单行、`get_service_metrics`） |
| R7 | 字节上限截断正常回读 | 低 / 低 | 16 KiB 远高于实测 4,786 B（40 行窗口）与 261/281 B（keyword）；截断说明指导缩窗；现有 compactor 测试的 300 行合成日志首 40 行/命中窗口均不受影响（先本地跑确认） |
| R8 | C 的解析器误伤既有 Markdown（把普通文本识别成表格、列表/段落被吞） | 中 / 中 | 表格起点严格要求下一行是合法分隔行且列数一致；数据行必须含未转义管道；围栏最高优先级；段落/列表收集器遇到表格起点即停；旧块 AST 回归用例；真实浏览器复验全部既有回答样式 |
| R9 | C 渲染引入 XSS | 低 / 高 | 纯 React 文本节点，无 `dangerouslySetInnerHTML`/`innerHTML`；不生成链接/图片；恶意 HTML 样例单测 + 浏览器 DOM 断言无 `img/script/b` 元素 |
| R10 | D 的并发/切域后迟到响应污染新域显示 | 中 / 中 | `attemptId` 单调 + 域校验双重门控；切域自增计数并清状态；`uploadStore.test.ts` 用延迟 resolve 的 fetch stub 覆盖“B 进行中切域并返回”“B 与 C 竞争（C 先开始）”；纯函数转移表穷举 |
| R11 | F 误改用户数据或已演进记忆链 | 低 / 高 | `source_thread IS NULL` + 精确 content + entity/domain/volatility + 有效期衔接 + 后继唯一；非唯一跳过并告警；保护边界用例含同内容用户行、已有非空指针、非种子 entity；真实库执行前备份并先 SELECT 基线 |
| R12 | F 并发启动死锁或重复更新 | 低 / 低 | 条件 UPDATE（`superseded_by IS NULL`）单行、同事务、无额外表锁；幂等测试两次执行；无新增隔离级别 |
| R13 | 修复改动覆盖工作树里已有的 Stage 5 未提交改动（`store.ts`、`types.ts`、`ChatWorkspace.tsx` 等） | 中 / 高 | 每批开始保存基线副本；只 `edit` 目标函数区域，不格式化整文件；严禁 `git checkout -- .`/`reset --hard`；diff 逐文件审查；`types.ts` 本轮不改，测试只读它 |
| R14 | 验证环境状态漂移（MCP 阀门被 e2e/全量 pytest 改到 `THROTTLED_50`、backend 仍是旧镜像/旧进程） | 中 / 中 | 每次全量测试与 HITL 演练后重启两套 MCP；浏览器验收前重启/重建加载新代码的 backend 并核对 health；最终 G6 在最后一次写库测试后执行，之后不再跑写库测试 |
| R15 | 测试断言过度依赖模型措辞导致 e2e 不稳 | 中 / 中 | A 的确定性断言以 ToolMessage/DB 为主；真实 LLM 用否定词清单 + 状态值正向断言，不要求固定句式；连续两次 e2e 作为稳定性门禁；失败时保留最终回答原文定位 |
| R16 | 新增前端零依赖测试依赖本机 Node 26，CI Node 20 无法直接跑 TS | 低 / 低 | 文档给出降级命令（用现有 `tsc` 编译纯模块到临时目录后 `node --test`）；不新增依赖；纯模块自身无 Node/React 依赖 |

---

## 12. 待明确 / 假设

1. 假设 lead 评审通过本设计 v1.0 后 T01–T05 才进入实施；T01–T04 的代码工作由同一工程师实例串行或按不冲突顺序执行，T05 由 QA 执行；任何新缺陷登记为候选、由 lead 决定是否纳入本轮。
2. 假设"已有数据库"在修复轮开始时的记忆形态与 Stage 5 终态一致：3 条种子（`source_thread IS NULL`）、旧版 `superseded_by=NULL`、现行版为唯一现行版。若实际库已被其他流程改写（例如已有用户演进版本），按 7.3 的匹配条件处理（仍指向直接后继种子行，或歧义时跳过并告警），由 lead 在执行前用 7.3 的基线 SQL 确认。
3. 假设前端浏览器验收使用本机真实环境（Vite `127.0.0.1:5173`、backend `127.0.0.1:8000`、真实 LLM/Embedding/PG/Redis/MCP），按 Stage 5 既有方式由 QA 临时脚本驱动；脚本不入库；如模型回答偶尔不采用表格，QA 可用一条真实自然语言提示要求表格输出，但不得用 mock/fixture 替代真实回答。
4. 假设真实 e2e 两轮中模型对回读工具调用次数与修复前同量级（两次 keyword 回读）；若某轮调用更多次导致 `prompt_tokens` 上升，以确定性字节断言为主门禁，并由 lead 按 Q7 裁决门限，不事后修改基线数字。
5. 假设 `raw_tokens` 口径按 Q6 的“修改默认”获批；若 lead 不批准，实施 E 时仅需把 builder 的调用改为 `raw_content=artifact_text` 并同步修订 AC-E1/E5 的对照基线，其余设计（投影、存盘、reader、兼容）不变。
6. 假设 AC-E1 的 `=4` 按第 1.3 节勘误为“与 `error_code_stats` 一致（当前=2）”；若产品拒绝修订，E 实现不能同时满足“与原始日志一致”和“=4”，需 lead 裁决。
7. 假设本轮不修改 `docs/stage5-evidence/` 下任何既有文件（含 `report.json` 的 `known_badcases` 与 `QA_REPORT.md` 第 71 行）；是否同步勘误原证据由 lead 决定，不在 A–F 实现范围。
8. 假设 `package.json` 的依赖与锁文件保持不变；新增 `test` 脚本属于可选项，即使获准也不改变运行时依赖；SDK 新模块遵循 `NodeNext` 的 `.js` 相对导入写法（`store.ts` 已使用 `./types.js` 形式），无 DOM 标识符，隔离门禁扫描通过。
9. 假设 `_MAX_READ_CONTENT_BYTES = 16 KiB` 与 `HITL_EXECUTED_MARKER = "HITL_APPROVED_AND_EXECUTED"` 两个常量名/取值为最终约定；标记名取 AC-A1 中列出的第一个约定名，语义不变时不得改名。
10. 假设工程师自测使用本地 `.venv` 与现有容器（PG/Redis/MCP）并可在容器外直连 5432/6379；若容器/native 依赖异常，按 `docs/stage5-evidence/backend-full-pytest.log` 的环境说明恢复，任何环境问题须实际复跑留证，不得口头带过。

---

## 13. Lead 评审结论与实施授权（v1.0-approved）

| 项 | 记录 |
|---|---|
| 评审人 | 齐活林（lead，交付总监） |
| 评审日期 | 2026-12-17 |
| 评审结果 | v1.0 设计通过，状态更新为 **v1.0-approved**；实施授权生效 |
| 授权范围 | T01–T05（第 9.1 节任务分解）；不进入 Stage 6，不 commit / tag / push |
| 唯一写者 | 工程师（寇豆码）为 T01–T04 唯一 owner；QA（严过关）为 T05 唯一 owner；成员间信息流仍经 lead 中转 |

### 13.1 A–F 推荐方案批准

| 缺陷 | 批准的设计要点 |
|---|---|
| A | 批准控制面 provenance 与数据面静态元数据分离：`HitlResolution` 仅由 `resume_hitl` 的 approve/edit 路径写入 `ToolOutcome.hitl_resolution`；`builder._finish_tool_call` 仅在人工 approve/edit 且 `SUCCEEDED`（策略 `IRREVERSIBLE`）时把 `HITL_APPROVED_AND_EXECUTED` 说明**置于 `ToolMessage.content` 首部**，后接原 observation / `ARTIFACT_REF`；判定不读工具返回字段；`_infer_current_value` 作为唯一解析点先剥离说明再解析；`result_preview`、`saga_steps.result_json`、`artifact_blobs`、MCP 返回与 SSE 字段不变；只加 `hitl_approved_executed` 结构化日志，不新增 `run_traces` 行 |
| B | 批准 `coordinator` 独占 `effective_args`：`HitlDecision.effective_args(original)` 为唯一合并入口；`ToolOutcome.effective_args` 覆盖所有已执行结果；`builder._tool_executor` 删除本地重复合并，`started` 取 `outcome.effective_args`，`_finish_tool_call(..., effective_args=)` 的 `_emit_final` 对 `succeeded`/`failed` 统一使用生效参数并随 `_trace_event` 进入 `run_traces`；不重写 checkpoint 中 `AIMessage.tool_calls`（保留模型原提议），生效事实经 `ToolMessage` 说明的 `effective_args` 进入后续 LLM 历史；reject 路径无 `effective_args`/无 `succeeded`，行为不变 |
| C | 批准 AST 纯函数 + 安全表格方案：新增 `apps/web/src/lib/markdownBlocks.ts`（`parseMarkdownBlocks` / `splitTableRow` / `parseDelimiterRow`，零依赖纯函数）；块优先级 围栏 > 标题 > 列表 > 表格起点 > 段落；严格校验分隔行与列数、处理 `\|` 转义与行内代码竖线、对齐、列数规范化、残缺降级段落、流式半表安全；`MarkdownMessage.tsx` 仅做 AST→React 语义节点映射（`table/thead/tbody/tr/th/td`，外层 `overflow-x-auto`），不使用 `dangerouslySetInnerHTML`，`renderInline` 保留；不以提示词禁用表格替代 |
| D | 批准 `uploadLifecycle.ts` 状态机：`uploadBeginPatch` / `uploadLocalRejectPatch` / `uploadSettlePatch` / `uploadDomainChangePatch` 纯函数；store 在发起尝试与本地校验失败时清 `lastUpload` 并写/清对应错误，结算以 `attemptId === uploadCounter && activeDomain === attempt.domainId` 门控，进行中并发调用直接返回 null，`setActiveDomain` 自增计数作废在途尝试并清 `lastUpload`、`isUploadingKnowledge` 与上传作用域错误；`KnowledgeUploadPanel.tsx` 成功卡增加 `uploadError/localError/isUploadingKnowledge` 防御守卫；公开方法签名、state 字段名、后端 API 与错误码不变；SDK 保持无 DOM |
| E | 批准“canonical observation 计 token + 可读投影落盘/摘要 + 旧 blob 兼容”：`raw_tokens` 与 `>800` 阈值判定以 canonical observation 为口径；`raw_content` 与 `summary` 使用 `resolve_artifact_text`（非空 `raw_text` → 非空全字符串 `lines` 拼接 → observation）；`compact_tool_output` 新增可选 `artifact_text`（旧调用语义不变）；`read_artifact_blob` 经 `_decode_blob_lines` 兼容旧单行 canonical JSON 的 `lines` 数组或 `raw_text`，旧数据不回写，解析失败安全降级；单次 `content` 16 KiB 上限并在 `content` 内附 `CONTENT_TRUNCATED` 说明，不新增返回字段；`compactor`/`builder`/`coordinator`/MCP/UI 职责边界按第 6.3 节；`saga_steps.result_json` 与模型观测文本不变 |
| F | 批准 bootstrap 同事务幂等回填 `source_thread IS NULL` 种子：仅匹配 `domain_id / entity_key / volatility` 相同、精确 `content`、`source_thread IS NULL`、`valid_to IS NOT NULL`、`superseded_by IS NULL` 的旧种子行；后继种子行（`content=现行内容`、`source_thread IS NULL`）必须唯一且 `successor.valid_from >= old.valid_to`；条件 `UPDATE` 只改 `superseded_by`（WHERE 再带 `superseded_by IS NULL`）；全新库同事务内完成，已有库首次更新 1 行、之后 0 行；`SeedReport.memory_links_backfilled` 记录；不泛化回填、不改其他字段/行数/`as_of` 结果 |

### 13.2 开放问题与勘误裁决

1. **Q6（口径变更）已批准**：`raw_tokens` 与阈值判定按 canonical observation 口径（不改为多行原文口径）；`raw_content` 与 `summary` 按可读投影生成；`compressed_tokens` 随真实摘要字数变化。第 12 节第 5 条假设以本裁决为准；AC-E1/E5 的对照说明按此口径执行，不追溯修改历史证据文件。
2. **AC-E1 错误码计数勘误已批准**：摘要 `codes=` 的断言与工具返回的 `error_code_stats`、可读原文逐行统计一致（当前 `ERR_OOM_HEAP_512MB=2`、`ERR_TIMEOUT_UPSTREAM_504=2`），**不写死 4**；由产品在说明书修订记录留痕。
3. **Q7 已裁决**：真实链路 `prompt_tokens < 60,000` 作为父线程回读轮目标（对比基线 93,347，禁止引用 Fork 子线程 111,055）；**确定性字节/行数断言为主门禁**（`read_artifact_blob` 命中行 `content` 字节数 `< 4,096` 且 `< raw_content` 的 5%、仅命中真实行、`total_lines=274`、`offset_lines/limit_lines` 生效），目标未达时如实记录交 lead 裁决，不调整确定性门禁。
4. **ArtifactBlobModal 旧单行 prettify 不作为本轮验收**：仅验证新格式多行原文在弹窗可读显示（现有 `<pre whitespace-pre-wrap>` 直接显示），旧 blob 保持原文只读、不回写、不改 API；旧单行派生预览继续登记候选，不纳入 T01–T05。

### 13.3 新增文件与测试批准

允许新增：

- `apps/web/src/lib/markdownBlocks.ts`（纯函数）与 `apps/web/tests/` 下零依赖测试；
- `packages/agent-sdk/src/uploadLifecycle.ts`（纯函数）与 `packages/agent-sdk/tests/` 下零依赖测试；
- `backend/tests/test_stage5_fix_hitl.py`；
- `docs/stage5-evidence/` 下修复轮新证据目录（建议 `docs/stage5-evidence/fix-round/`，不覆盖原始证据；浏览器脚本仍留 `/tmp` 不入库）。

零依赖测试使用 Node 内置 `node:test`（本机 Node v26.15.0 已验证原生 TS 类型剥离；CI Node 20 可用现有 `tsc` 编译纯模块到临时目录后运行）。可在 `apps/web/package.json`、`packages/agent-sdk/package.json` 添加不含新依赖的 `test` 脚本；**不得新增或升级任何依赖，不改 `pnpm-lock.yaml` 的依赖集合**。其余改动文件严格按第 9.2 节清单；`mcp_servers/**`、`backend/app/core/context/manager.py`、`backend/app/api/**`、`init.sql`、`evals/**`、根 `README.md` 不触碰。

### 13.4 F 的执行与加载方式（lead 负责）

1. **备份**：由 lead 在重启 backend 前对 `memories` 表做逻辑备份（`pg_dump` 单表或等价导出，存仓库外），记录修复前三行种子逐字段基线（含旧版 `superseded_by=NULL`）。
2. **新代码加载**：新代码通过 host 侧 `.venv` 运行与/或挂载容器重启两条路径加载，工程师/QA 在验证前须确认 backend 实际进程加载的是修复后代码（核对 `/api/v1/health` 与必要时重启）；容器重启加载新代码后，bootstrap 在启动时同事务完成 F 回填，不单独执行破坏性脚本。
3. **验证与回滚**：重启/执行 bootstrap 后按第 7.3 节 SQL 核对“仅旧版 `superseded_by` 变化、其余字段逐字段相等、行数 3”；再次启动 0 变化；如需撤销，仅由 lead 授权执行第 7.3 节单条回滚 SQL。全量测试/浏览器验收后按第 5.5 节由 lead 统一清理并做最后一次 G6 核对。

### 13.5 实施授权与写范围（T01–T05）

| Task | 内容 | 唯一 owner | 写范围 | 依赖 |
|---|---|---|---|---|
| T01 | A+B：coordinator / builder / `test_stage5_fix_hitl.py`（新）/ `test_stage3_hitl_fork.py` | 工程师（寇豆码） | 第 9.2 节对应文件 | 本授权生效 |
| T02 | E：compactor / builder（仅压缩调用与 import）/ `test_context_compaction.py` | 工程师（寇豆码） | 第 9.2 节对应文件 | T01（共用 `builder.py`，须基于 T01 结束时的中间态并保存副本） |
| T03 | C+D：`markdownBlocks.ts`、`MarkdownMessage.tsx`、`uploadLifecycle.ts`、`store.ts`、`KnowledgeUploadPanel.tsx`、前端零依赖测试 | 工程师（寇豆码） | 第 9.2 节对应文件 | 无（与后端文件不相交） |
| T04 | F：bootstrap / `test_stage3_seed.py` | 工程师（寇豆码） | 第 9.2 节对应文件 | 无（真实库执行由 lead 按 13.4 负责） |
| T05 | QA 回归：`test_e2e_workflows.py` 断言增强、全量 pytest、e2e 连续两次、SDK/Web 构建、浏览器真实复验 A–E、修复轮证据与报告 | QA（严过关） | `backend/tests/test_e2e_workflows.py`、`docs/stage5-evidence/fix-round/` | T01–T04 完成且工程师自审通过 |

授权边界：T01–T04 工程师为唯一写入者，T05 QA 为唯一写入者，QA 不修改业务源码；每批开工前保存被改文件基线副本（`store.ts` 等含既有未提交改动，必须以当前工作树副本为基线，禁止 `git checkout -- .`、`git reset --hard` 等整树回退）；每批出口以第 9.4 节命令与通过标准为准；发现新缺陷登记候选交 lead 裁决；本轮不 commit、不 tag、不 push、不进入 Stage 6。
