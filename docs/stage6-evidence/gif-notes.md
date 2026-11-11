# AegisFlow 30 秒核心演示 GIF — 录制说明

- **产物**：[docs/assets/demo-30s.gif](assets/demo-30s.gif)（相对本目录 `docs/`；工作区路径 `docs/assets/demo-30s.gif`）
- **录制日期**：2026-12-17 晚（Asia/Shanghai；UTC 2026-12-17T14:19:38Z–14:20:08Z 左右，见 `isolated/gif-capture-meta-final.json` 的 `started_at` / `finished_at`）
- **来源**：真实隔离栈 `aegisflow-s6` 的真实 Web 容器 `http://127.0.0.1:15173`（`aegisflow-s6-web` → `aegisflow-s6-backend` → 隔离 PG/Redis/MCP），真实 Chrome Headless（Chrome/159.0.8154.108）通过 CDP 鼠标/滚轮/选择事件操作，**无 mock、无假数据、无拼接静态画面**。
- **画面数据来源**：
  - 真实隔离评测行 `f7cabf98-274e-479e-9d85-38c41edf0d5d`（`it_ops`，34 例，评测历史第 1 行；真实浏览器先前点击“运行离线评测”产生，约 107s 完成，结果表与历史表均为该次真实 runner 输出）；
  - 真实 UI 对话 `d2652ff86cc14562ac16de6c791a890c`（`it_ops`，“只查询 payment-svc 当前服务指标（副本数与状态），不要做任何变更”，真实 LLM 调用 `get_service_metrics` → 工具卡片/压缩徽标/延迟图表/回读摘要/最终回答，右侧 7 个 LangGraph 节点与已提交 Saga 事务）；
  - 种子双时态记忆（`well_03_max_design_limit` PERSISTENT、`well_03_pressure_threshold` EVOLVING 两版本链，点击“查看版本链”后展开）。
- **隔离栈效果**：录制只读取/切换隔离栈界面状态，未对共享栈做任何操作；隔离卷数据在 task-6 末尾随 `down -v` 销毁。

## 规格（ffprobe 实测）

| 项 | 值 |
|---|---|
| 输出尺寸 | **1280 × 800**（宽 1280，16:10） |
| 输出帧率 | **10 fps**（GIF 固定帧延迟 100 ms） |
| 输出帧数 / 时长 | **300 帧 / 30.000 s**（符合 30s±2s） |
| 文件体积 | **1,767,591 字节 ≈ 1.69 MiB（1.77 MB）**（< 8 MB） |
| 调色板 | `palettegen max_colors=128 stats_mode=diff` + `paletteuse dither=bayer:bayer_scale=3:diff_mode=rectangle`；`scale=1280:-1:flags=lanczos` |
| 采集视口 | Chrome Headless 1440 × 900 CSS px，DPR 1（右侧 40% 面板宽 576 px，历史表徽章可完整显示） |
| 原始 PNG 帧 | **262 帧 / 30,001 ms → 实际采集速率 8.73 fps（≥8 fps）**，1440×900 PNG，共约 46 MB（临时目录，不入库） |
| 采样节奏 | 100 ms 目标节拍，按真实屏幕变化（鼠标移动/点击/滚轮/页面重排）逐帧 `Page.captureScreenshot` |
| 编码重采样 | 不规则时间戳原始帧 → 均匀 10 fps 时间线（取每个输出时刻最近的一帧；300 帧中用到 246 个不同原始帧） |
| 编码命令 | `python3 /tmp/aegis-s6-gif-encode.py --meta /tmp/aegis-gif-meta2.json --raw-dir /tmp/aegis-gif-frames2 --out-dir /tmp/aegis-gif-out --out-gif docs/assets/demo-30s.gif --fps 10 --width 1280 --colors 128` |

> 说明：曾先以 1280×800 视口采集过一版（262 帧、8.73 fps，元数据保留在 `isolated/gif-capture-meta-1280-first.json`、日志 `isolated/gates/12a-gif-capture-1280-first.log`），但该视口下右侧 40% 面板仅 512 px，“历史评测记录”徽章右缘被横向滚动容器裁切；因此**改用 1440×900 视口重采**（使用同一真实会话的真实界面，重新做一次同题只读 UI 对话 `d2652ff8…` 以获得真实聊天/轨迹画面），编码时缩放到 1280 宽。最终产物来自第二次采集，裁切问题已消除。

## 时间线 / 场景顺序（相对录制起点，真实标注元数据动作时间）

| 时间 | 真实操作 / 画面 |
|---|---|
| 0.0–2.6 s | **轨迹与回滚**（`it_ops`）：真实对话展示用户问题、`get_service_metrics` 只读工具成功、`上下文已压缩 1787 → 77 tokens（压缩比 4.3%）`、metric_chart 延迟/QPS/错误率图、`read_artifact_blob` 回读成功、最终回答“payment-svc 当前有 4 个副本，状态为 DEGRADED（本次只做了只读查询，未做任何变更）”；右侧“节点轨迹（共 7 条）”与已提交 Saga 事务栈。 |
| 2.6 s | 顶部场景下拉真实切换：`IT 运维排障` → `矿场与石油监控`（页面真实重载记忆；右侧面板未切）。 |
| 3.5 s | 真实点击 **双时态记忆**：记忆时间点回溯（纯客户端筛选）、`well_03_max_design_limit`（PERSISTENT，1 个版本）、`well_03_pressure_threshold`（EVOLVING，2 个版本，权威版本链）。 |
| 5.7 s | 真实点击 `well_03_pressure_threshold` 的 **查看版本链**：展开 v1 Superseded（旧阈值 10.0 MPa，被 `06c0b090` 替代，valid_to 2026/12/16 21:50:22）→ v2 Active（经安全科审批，临时告警阈值 12.0 MPa，valid_from 2026/12/16 21:50:22 → 至今）以及“版本链变更（1 处内容差异）”旧版/新版对比。 |
| 8.7 s | 真实点击 **上下文与评测**：上下文压缩/KV-Cache（切场景后空态）+ **离线评测** 结果区：`run_id: f7cabf98-274`、指标表 4 行真实值——前置拦截率 `1（100.0%）`、Saga 回滚率 `1（100.0%）`、Token 压缩率 `0.997231（99.7%）`、RAG Recall@5 `1（100.0%）`（`it_ops` 无冲突问答准确率行）；下方历史表共 5 条。 |
| 10.05–10.60 s、13.0–13.4 s | 真实鼠标滚轮在右侧面板滚动：先展示结果表，再滚到 **历史评测记录**（5 条真实行：`f7cabf98  it_ops 34`、`03203bc9  industrial_scada 26`、`b91e8674  it_ops 34`、`4f7d377b  all 60`、`01e40fd7  all 60`）与各行的中文指标徽章（含 `冲突问答准确率: 0.75（75.0%）` / `0.833333（83.3%）` 等真实值）。 |
| 16.1 s | 真实点击 **刷新历史**：`GET /api/v1/evals/latest` 返回 200，历史 5 条不变（持久化）。 |
| 17.8–18.3 s | 真实滚轮回到历史表停留展示。 |
| 23.2 s | 真实点击 **双时态记忆**：再次展示已展开的记忆版本链。 |
| 27.1 s | 真实点击 **上下文与评测**：回到历史/结果界面，停留至 30.0 s 结束。 |

18 个动作全部成功（`actions_failed=[]`）；录制期间页面 `exceptions=0`、`consoleErrors=0`。

## 复现脚本与证据路径（脚本只在 `/tmp`，未入库）

- `/tmp/aegis-iso-lib.mjs`：CDP 连接、真实鼠标/滚轮/截图/事件采集工具。
- `/tmp/aegis-s6-iso-functional.mjs`：隔离浏览器功能验证（真实点击运行评测、截图、真实 UI 对话）。
- `/tmp/aegis-s6-iso-chat2.mjs`：第二次真实 UI 对话（为 1440×900 重采提供真实会话）。
- `/tmp/aegis-s6-iso-gif.mjs`：30 s 真实操作 + PNG 帧采集（`Page.captureScreenshot` 逐帧）。
- `/tmp/aegis-s6-gif-encode.py`：时间线重采样 + ffmpeg 调色板编码 + ffprobe 校验。
- 临时原始帧目录：`/tmp/aegis-gif-frames2`（262 张 1440×900 PNG，不入库）；重采样输出：`/tmp/aegis-gif-out`（300 帧，不入库）。
- 入库证据：`docs/stage6-evidence/isolated/gif-capture-meta-final.json`（原始帧时间戳、动作、布局探针、0 异常）、`isolated/gates/12-gif-capture-final.log`、`isolated/gates/12a-gif-capture-1280-first.log` + `gif-capture-meta-1280-first.json`（首采留痕）、`isolated/gates/14-gif-encode.json`（编码/ffprobe 信息）、`isolated/gates/13-isolated-chat2-setup.log` + `chat2-setup.json`、`isolated/screenshots/gif-frame-*.png`（GIF 对应关键原始帧副本）、`isolated/screenshots/` 下浏览器验证截图。
- 产物校验：`ffprobe docs/assets/demo-30s.gif` → `width=1280, height=800, avg_frame_rate=10/1, nb_frames=300, duration=30.000000, format=gif`；`sha256 = 5457fb645b0afd8bf7d37bd2ff122543ea6eab57686fb214961ecdb5e60e01f7`、`size = 1767591 bytes`（见 `isolated/gates/18-final-lint-and-gif-artifact.log` 与 `isolated/gates/14-gif-encode.json`）。
