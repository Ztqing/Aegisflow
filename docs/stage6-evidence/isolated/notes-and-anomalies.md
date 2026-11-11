# task-6 隔离栈验证 — 说明与异常留痕（QA 严过关）

本文件如实记录 task-6 执行过程中的失败、修复与重验，不伪称一次成功。

## 1) 隔离栈首次 `up --build -d` 结果与 Web 运行时缺陷（已由工程师修复后重验）

- 严格隔离 env：`COMPOSE_PROJECT_NAME=aegisflow-s6 CONTAINER_PREFIX=aegisflow-s6 VOLUME_PREFIX=aegisflow-s6 POSTGRES_PORT=15432 REDIS_PORT=16379 MCP_IT_OPS_PORT=18101 MCP_INDUSTRIAL_PORT=18102 BACKEND_PORT=18000 WEB_PORT=15173`；`project=aegisflow-s6`，未使用任何 offline override。
- 先只对隔离 project 执行 `docker compose -p aegisflow-s6 down -v`（无资源，exit 0；共享 project/卷未触碰）→ `00-isolated-preclean.log`。
- 默认路径 `docker compose -p aegisflow-s6 up --build -d`：`01-isolated-up-build.log`。**构建全部成功**（`Image aegisflow-s6-mcp-it-ops/mcp-industrial/backend/web Built`），up 从 2026-12-17T13:49:23Z 到 13:50:41Z 返回 exit 0（78s；backend 冷启动 tiktoken `cl100k_base` 本次约 62s：lifespan 13:49:36Z → uvicorn running 13:50:38Z，仍明显慢于正常启动）。
- **但 web 容器 `aegisflow-s6-web` 启动后立即退出 Exit 1**：`Error: EACCES: permission denied, open '/app/server.mjs'`。根因：宿主 `apps/web/server.mjs` 权限 0600，`Dockerfile` 的 `COPY` 保留 0600 + root:root，而 runtime `USER node` 无法读取。证据：`02-web-runtime-failure.log`（含 docker logs、inspect、镜像内 `stat` 权限）。`compose up -d` 本身 exit 0 是因为 web 没有 healthcheck 等待（只 depends_on backend healthy）。
- 其余 5 个容器（backend/postgres/redis/mcp-it-ops/mcp-industrial）当时均 healthy；`03-isolated-init-state.txt` 已记录 backend health 200、种子 2/3/2/14、初始 eval_runs=0、public 10 表 + langgraph 4 表、Redis 2 vers 键、容器内 loader `evals.runner.run_eval` 可用。
- Lead 安排工程师修复：`apps/web/Dockerfile` runtime 阶段在 `USER node` 前增加 `RUN chmod 0644 /app/server.mjs && chmod -R a+rX /app/dist`。QA 在修复后按默认路径重建 web：`docker compose -p aegisflow-s6 up -d --build --no-deps web`（exit 0；构建 13:54:31Z 完成，随后 `healthy`），日志 `05-web-rebuild.log`。从首次 up 开始到 6 容器全 healthy 共约 5 分 16 秒（含首次失败诊断与修复重建；不是一次成功）。
- Web 修复后真实探针（`06-web-probes.log`）：`http://127.0.0.1:15173/` 200（`<title>AegisFlow 控制台</title>`、assets JS、no-cache）、`/api/v1/health` 200 ok、`/api/v1/domains` 200（两场景）、SPA fallback `/some/spa/route` 200 text/html、缺失 asset 404 JSON。SSE 代理由真实浏览器 UI 对话端到端验证（真实 LLM 流、工具卡片、轨迹 7/8 节点）。

## 2) 隔离演示/评测（全部真实 runner，无 mock）

隔离栈上一共写入 **5 条真实 `eval_runs`**（明细见 `eval-runs-manifest.json`、`gates/16-isolated-final-state-before-teardown.txt`，卷已销毁）：

| # | 来源 | run_id | domain | total_cases | metrics |
|---|---|---|---|---|---|
| 1 | 宿主 CLI `runner.py --domain all`（exit 0，178.9s） | `01e40fd7-b81b-470b-8b9c-20374a4bba86` | all | 60 | rag 1.0 / saga 1.0 / conflict_qa 0.833333 / token_compression 0.997231 / precondition 1.0 |
| 2 | API all（`live_check --mode isolated --trigger-api`，exit 0，50/50，147.9s） | `4f7d377b-3eb0-4bc8-8a58-82588be37139` | all | 60 | 同上 |
| 3 | API it_ops（`live_check --trigger-api`，exit 0，50/50，82.1s） | `b91e8674-af85-4a23-9760-679b1ab43a8f` | it_ops | 34 | rag 1.0 / saga 1.0 / token_compression 0.997231 / precondition 1.0（无 conflict_qa_accuracy；skipped bitemporal_conflict） |
| 4 | API industrial_scada（`live_check --trigger-api`，真实 POST 耗时 81.8s；随后脚本修复只读重验 46/46） | `03203bc9-29b1-487a-80d3-92d054c0d8e1` | industrial_scada | 26 | rag 1.0 / saga 1.0 / conflict_qa 0.75 / precondition 1.0（无 token_compression_rate；skipped context_compaction） |
| 5 | 真实浏览器点击“运行离线评测”（域选 it_ops；真实 POST 200，UI 完成 107.4s） | `f7cabf98-274e-479e-9d85-38c41edf0d5d` | it_ops | 34 | rag 1.0 / saga 1.0 / token_compression 0.997231 / precondition 1.0 |

- CLI all details：schema `stage6-eval-report/v1`；quality_gates 全 true；supporting：`artifact_readback_accuracy=1.0`、`token_compression_ratio=0.002769`、`rag_claim_faithfulness=1.0`、`rag_key_clause_faithfulness=1.0`、`rag_judge_error_count=0`、`saga_compensated_steps=21`、`mcp_baseline_restored=true`；cleanup removed `{sessions:36, run_traces:0, saga_steps:21, artifact_blobs:12, saga_transactions:24}`、`deleted_redis_stream_keys=24`、stale 0、errors []；scope 5/5 类全执行；dataset sha256 `1a657d4b…`。stderr 有两行 `mcp_reconnecting`（长跑期间传输层重连日志），运行仍完整完成、门禁与清理全部通过。
- API all：live_check 50/50 true；supporting `artifact_readback_accuracy=1.0`、`rag_claim_faithfulness=0.916667`、`rag_key_clause_faithfulness=0.916667`、**`rag_judge_error_count=1`**（真实 LLM judge 有一次解析/调用失败，非门禁；按实保留）；cleanup 同 CLI；`mcp_baseline_restored=true`。
- API it_ops：live_check 50/50 true；supporting samples `rag 6 / saga 9 / guard 7 / compaction 12 / bitemp 0`；`rag_judge_error_count=0`、faithfulness 1.0；cleanup removed `{sessions:28, saga_steps:17, artifact_blobs:12, saga_transactions:16, run_traces:0}`、`deleted_redis_stream_keys=21`；`skipped_categories=[{category:'bitemporal_conflict', selected:0, expected_total:12, reason:'no samples for domain'}]`。
- API industrial_scada：**首次 live_check 仅 1 项失败且是 QA 脚本自身断言口径错误**（`readback_and_compression_supporting: "compaction keys must be absent for industrial_scada"`）：真实 runner 在无压缩类样本时仍输出 `supporting.token_compression_ratio=null`、`artifact_readback_accuracy=null`、`compaction_samples=0`，并在 `quality_gates.artifact_readback_accuracy=null`，而 metrics 里确实没有 `token_compression_rate` 键；原脚本错误地要求 supporting 的 `token_compression_ratio` 键不存在。**评测本身没有异常**（guard/saga=1.0，readback gate null，cleanup removed `{sessions:8, saga_steps:4, saga_transactions:8, artifact_blobs:0, run_traces:0}`、stream keys 3、supporting bitemp 12 / guard 5 / saga 3 / rag 6、faithfulness 0.97619 / key clause 1.0 / judge errors 0）。处理：保留原始失败证据 `domain-scope/industrial_scada-attempt1-check-bug/` 与 `gates/09-domain-industrial_scada-attempt1-check-bug.log`；QA 修改自己的 `evals/live_check.py` 该断言为「metrics 不得含 `token_compression_rate` 且 supporting `token_compression_ratio` 为 null」（与设计/真实报告一致），随后用 `--run-id 03203bc9…` **只读重验同一条既有 run（不重新 POST、eval_runs 保持 4 条）**：`ok=true`、`triggered_api=false`、46/46 项全通过，`eval_runs_delta_expected` 期望 delta 0 通过；日志 `gates/09b-domain-industrial_scada-revalidate.log`。未盲目重跑刷数。
- industrial_scada：`skipped_categories=[{category:'context_compaction', selected:0, expected_total:12}]`，executed 4 类；metrics 精确 4 键缺 `token_compression_rate`；details 的 supporting readback/token ratio 均 null 且 gate readback null。
- 真实 LLM 的 bitemp 非门禁指标：all 0.833333（10/12），industrial_scada 0.75（9/12），按实保留；全部 run 的 guard/saga/readback 门禁为 true。

## 3) 隔离 e2e（4 剧本 + 非 live helper 共 5 passed）

- 授权的一行测试环境覆盖：`backend/tests/test_e2e_workflows.py` `INDUSTRIAL_CONTAINER = os.environ.get("AEGIS_E2E_INDUSTRIAL_CONTAINER", "aegisflow-mcp-industrial")`（仅隔离复位用，默认值/断言/SSE/MCP/DB 校验一字未改；ruff clean）。
- 命令 env：`AEGIS_E2E_BASE_URL=http://127.0.0.1:18000 AEGIS_E2E_IT_OPS_MCP_URL=http://127.0.0.1:18101/mcp AEGIS_E2E_INDUSTRIAL_MCP_URL=http://127.0.0.1:18102/mcp AEGIS_E2E_INDUSTRIAL_CONTAINER=aegisflow-s6-mcp-industrial AEGIS_E2E_EVIDENCE_DIR=<repo>/docs/stage6-evidence/isolated/e2e-evidence DATABASE_URL=postgresql+asyncpg://aegis:aegis_pass@127.0.0.1:15432/aegisflow REDIS_URL=redis://127.0.0.1:16379/0`（另设 `MCP_IT_OPS_URL/MCP_INDUSTRIAL_URL` 指向隔离端口避免 conftest setdefault 落到共享）。
- 结果：**`5 passed in 350.19s`**（helper + case1/2/3/4 全 PASSED，exit 0；`gates/10-isolated-e2e.log`），证据 `e2e-evidence/case{1..4}-*.json`。e2e 后隔离 DB：eval_runs=4（未被 e2e 改）、sessions/saga_tx/saga_steps/blobs/traces 全 0、evals6 行 0、Redis 仅 2 ver 键、隔离 MCP 值复原（payment-svc 4/DEGRADED；well-03 OPEN/ALARM/12.0/12.46/12.73）。

## 4) 隔离真实浏览器验证（ContextEvalBoard + 真实 UI 对话）

- 真实 Web `http://127.0.0.1:15173`，自起 Chrome Headless CDP 9333（不属于用户的任何浏览器；已停止）。`browser-check-functional.json`（原始 71 项，其中 **2 项为 QA 脚本探测 bug 导致的假阴性**，见下）、`browser-check-functional-recheck.json`（只读复核 6/6 true）、`browser-check-persist.json`（23/23 true）。
- 真实结果（截图 `screenshots/`）：初始历史表 4 条（CLI all、API all、it_ops、industrial_scada）中文徽章/数值全部正确；真实 `realClick` 运行离线评测（`eval-domain-select=it_ops`）→ 捕获运行中态（按钮禁用、文字“评测运行中…”，`isolated-eval-running.png`）→ 107.4s 完成，结果表 4 行真实值：`前置拦截率 1（100.0%）`、`Saga 回滚率 1（100.0%）`、`Token 压缩率 0.997231（99.7%）`、`RAG Recall@5 1（100.0%）`，**无冲突问答准确率行**，run_id 短码 `f7cabf98-274`；历史表 5 条含该新行；网络 `POST /api/v1/evals/run` 恰好 1 次 200，响应 `{run_id, metrics}` 与 DB/latest 深比较一致；无 `eval-unavailable`、无 error banner、`consoleErrors=0`、`exceptions=0`、`http.errors` 仅静态 `/favicon.ico` 404（非应用错误）。
- 点击“刷新历史”→ `GET /api/v1/evals/latest` 200（delta +1），结果表仍在、历史仍 5 条；整页 reload 后 transient `evalResult` 清除（符合设计，未运行就没有结果表），历史表仍从后端加载 5 条且含 `f7cabf98…` 的全部中文指标徽章/数值 → 持久化验证通过；无 banner / unavailable / console error。
- **两处 QA 脚本探测 bug（非产品问题）**：(1) 初次功能脚本等待“send 按钮变为 enabled”判定真实聊天结束，但输入框发送后已清空，`发送` 按钮在空输入时本就 disabled=true，于是等到 180s 超时；实际上后端 14:12:19Z 已 `run_complete`、header 显示 `已完成`、stop 按钮已消失、3 个 tool-call-card、8 个 trace-node、Saga tx `COMMITTED`。(2) threadId 是 32 位无连字符 hex（如 `81612499b2b5485b9260a45475265af4`），初版脚本按带连字符 UUID 正则找不到；(3) POST body 与 latest metrics 的 `JSON.stringify` 比较因对象键顺序不同误报（实际 key/value 完全一致）。保存原始报告 `browser-check-functional-initial-script-detection-bugs.json`；在**不重跑评测/不重跑该次聊天**的前提下，用只读 CDP 复核当前真实页面与 API（`browser-check-functional-recheck.json` ok=true：threadId、header 已完成、无 stop、tool cards 3、trace nodes 8、saga 已提交、error banner 无、`GET /api/v1/threads/{id}/trace` 200 → `chat-thread-trace.json`、POST body 与 latest 深比较一致）。随后录制 GIF 前另做了一次真实 UI 对话（`d2652ff8…`，53.98s，7 节点、2 工具卡，用于 1440×900 重采），记录于 `chat2-setup.json`。

## 5) GIF 采集调整

- 首采 1280×800（262 帧、8.73 fps、30.001s）画面真实但右侧历史表徽章右缘被窄面板裁切；保留 `gif-capture-meta-1280-first.json` 与 `gates/12a-gif-capture-1280-first.log`。**终版**用 1440×900 视口 + 新真实 UI 对话重采（262 帧、8.73 fps、30.001s、18 个真实动作全成功、0 exception/console error），编码缩放为 1280×800、10 fps、300 帧、30.000s、1,767,591 字节；详见 `docs/stage6-evidence/gif-notes.md`。

## 6) 隔离销毁与共享终态

- 严格隔离 env 执行 `docker compose -p aegisflow-s6 down -v`（exit 0；`gates/17-isolated-down-v.log`）：6 个 `aegisflow-s6-*` 容器、`aegisflow-s6_postgres_data` / `aegisflow-s6_redis_data` 两卷、`aegisflow-s6_default` 网络全部删除；隔离镜像保留（down -v 不删镜像；不影响共享）。全部隔离端口与 9333 已释放；自起 Chrome 已停止。
- 共享 project `aegisflow` 完整保留：5 容器 healthy；health 200 ok；**eval_runs 仍恰好 1 条且为同共享基线 `1af474c8-5bb9-43ca-8d5e-a53f03c49677`**（metrics、quality gates、supporting 均未变）；sessions=1（`9324417c…|it_ops|我应该怎么使用这个系统|COMPLETED`）；种子 2/3/2/14；saga_transactions=2 / saga_steps=0 / artifact_blobs=2 / run_traces=37 / evals6 行=0；Redis 仅 `aegis:ver:industrial_scada`、`aegis:ver:it_ops`；MCP 值 `payment-svc 4/DEGRADED`、`well-03 OPEN/ALARM/12.0/12.46/12.73`。见 `gates/19-shared-final-after-isolated-teardown.txt` 与 `docs/stage6-evidence/cleanup/task6-isolated-teardown-and-shared-verification.json`。

## 7) 修复后最终代码的隔离从零单次 `up --build -d` 复验（2026-12-17 补充）

- **修复后最终代码的隔离从零单次 `up --build -d` 复验通过，保留首次失败历史**：严格同一隔离 env 先 `docker compose -p aegisflow-s6 down -v`（无残留）→ 单次默认 `docker compose -p aegisflow-s6 up --build -d` exit 0（14:45:56Z→14:46:41Z，45 s），6 容器全部 healthy 于 ≈14:46:47.0Z（启动后约 51 s；backend 首次启动 tiktoken+seed 约 35.9 s，期间健康检查 exit=1 后自动恢复 healthy，RestartCount 全 0；web 启动后约 5.2 s healthy），无手动重启/重建。只读核对：health 200 ok、web `/` 200（title `AegisFlow 控制台`）、代理 `/api/v1/health` 200、初始种子 2/3/2/14、`eval_runs=0`、public 10 表 + langgraph 4 表、Redis 仅 2 个 `aegis:ver:*`、容器内 loader 可用。随后仅对 `aegisflow-s6` 执行 `down -v` 并核对共享终态未变（`eval_runs=1` 同 run、用户会话/种子/MCP/Redis 不变）。证据：`gates/21-clean-final-up-build.log`、`22-clean-final-up-build-state.txt`、`23-clean-final-down-v.log`、`24-shared-final-after-clean-rerun.txt`。首次失败历史仍保留在 `gates/01-isolated-up-build.log`、`02-web-runtime-failure.log`、`05-web-rebuild.log` 与 `isolated/notes-and-anomalies.md` §1。
- **QA 操作事故留痕（非产品问题）**：在补记上述证据时，一次说明性 `echo` 中未转义的反引号被 shell 当作命令执行，意外以 `-p aegisflow-s6` + 默认前缀触发 compose，与共享容器名冲突。经只读核对，共享 5 容器 healthy、health 200、`eval_runs=1` 同 run、`sessions=1`、种子/Redis/MCP 全部不变（共享数据无损）；隔离 project 出现部分退出容器与 4 个临时哈希前缀容器（标签均为 `project=aegisflow-s6`，不含共享数据）。QA 已用严格隔离 env `docker compose -p aegisflow-s6 down -v --remove-orphans` 清除隔离全部残留（含临时容器、`aegisflow-s6_*` 两卷、`aegisflow-s6_default` 网络；共享未触碰），随后从零重新执行单次默认 `up --build -d` 得到 §7 的干净记录（`21`/`22` 为该次重做结果），并完成 `23`/`24` 核对；未改共享容器/卷/数据、未改代码/测试。此后记录命令改为引号安全的脚本写法。
