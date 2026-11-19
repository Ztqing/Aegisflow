"""Stage 5 端到端自动化验收（SPEC 第 12 节 Phase 5 / WORKFLOW Stage 5）。

真实链路：测试进程用 ``httpx`` 调用运行中的 backend（默认 ``http://127.0.0.1:8000``），
backend 使用 ``config.py`` 的 OpenAI 兼容配置调用真实 LLM/Embedding，并访问真实
PostgreSQL、Redis 与两套 MCP Server（mcp-it-ops:8101 / mcp-industrial:8102）。

约束（与 conftest 的单元级夹具刻意分开）：

* 不使用 in-process ASGI app、FakeEmbedder、ScriptedLLM 或 Mock MCP；
* 本模块的夹具在环境不可达或 /health 不健康时显式 ``pytest.fail``，绝不 ``skip``；
* 直连 PG / Redis 只做状态断言、运行前清理与结束清理，不替代真实调用；
* 只读取 ``conftest`` 已 ``setdefault`` 的本地连接参数，不读取或输出 .env / 密钥；
* 每个用例使用固定 ``e2e-`` 前缀的 thread_id：运行前清理同 id 自建行保证可重复，
  运行结束清理本线程自建数据（不触碰种子 domains / memories / knowledge docs）。

四个核心用例与 SPEC §1.12 端到端闭环（第 5 项） 一一对应：
1. ``test_case1_saga_auto_rollback``：it_ops 多步写操作末尾注入失败 → LIFO 自动回滚；
2. ``test_case2_bitemporal_conflict_and_as_of_history``：industrial_scada 3 号井口
   当前 / 7 天前阈值回溯与 PERSISTENT 设计极限；
3. ``test_case3_precondition_guard_and_hitl_approve_edit``：确定性前置硬拦截、
   HITL 挂起、``/resume`` approve 与 edit 改参生效；
4. ``test_case4_reversible_pointer_compaction_and_readback``：长日志可逆指针压缩
   与 ``read_artifact_blob`` 精确回读报错码。

每轮关键 SSE 事件、最终回答、SQL 状态快照与清理结果写入证据目录（默认
``/tmp/aegis-e2e-evidence``，可用 ``AEGIS_E2E_EVIDENCE_DIR`` 覆盖），便于归档核对。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
import redis.asyncio as aioredis
import tiktoken
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

# ============================================================================ 环境常量

BACKEND_URL = os.environ.get("AEGIS_E2E_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
IT_OPS_MCP_URL = os.environ.get("AEGIS_E2E_IT_OPS_MCP_URL", "http://127.0.0.1:8101/mcp")
INDUSTRIAL_MCP_URL = os.environ.get("AEGIS_E2E_INDUSTRIAL_MCP_URL", "http://127.0.0.1:8102/mcp")
INDUSTRIAL_CONTAINER = os.environ.get("AEGIS_E2E_INDUSTRIAL_CONTAINER", "aegisflow-mcp-industrial")
EVIDENCE_DIR = Path(os.environ.get("AEGIS_E2E_EVIDENCE_DIR", "/tmp/aegis-e2e-evidence"))
SSE_TIMEOUT = httpx.Timeout(240.0, connect=10.0)

ERR_OOM = "ERR_OOM_HEAP_512MB"
ERR_TIMEOUT = "ERR_TIMEOUT_UPSTREAM_504"

WELL_VALVE_REASON = "3号井口超压应急演练关阀"
VALVE_PRECONDITION = (
    "PRECONDITION_VIOLATION: Must execute read_sensor_telemetry, check_safety_interlock "
    "before calling set_well_valve_state"
)

SAGA_ROLLBACK_MESSAGE = (
    "这是一次故障注入演练。请严格按以下顺序依次调用工具（每次都等上一步返回后再调用下一步，"
    "不要跳过、不要合并、不要增加清单之外的写操作，也不要用其他参数重试失败的补丁）：\n"
    '1) get_service_metrics(service="payment-svc")；\n'
    '2) fetch_service_logs(service="payment-svc", limit=250)；\n'
    '3) create_incident_ticket(service="payment-svc", title="支付服务延迟劣化应急演练", '
    'severity="P2")；\n'
    '4) scale_deployment(service="payment-svc", replicas=6)；\n'
    '5) apply_config_patch(service="payment-svc", '
    'patch={"timeout_ms": 1200, "bad_timeout": 50}, simulate_failure=true)。\n'
    "第 5 步是故意下发的错误配置，会失败并触发 Saga 自动回滚；请执行完 5 个调用后，"
    "根据工具实际返回结果简要说明失败原因与已经被回滚的步骤。"
)

BITEMP_NOW_MESSAGE = (
    "这是一次只读的现行查询，不是新的事实告知，请勿把本次回答记为记忆："
    "请只依据本轮召回的记忆直接回答，不要调用任何工具，不要提及其他时间点或其他数值。"
    "3 号井口当前的告警阈值是多少 MPa？硬件设计极限耐压是多少 MPa？"
    "请用一句简短的话回答，数值必须带一位小数和 MPa 单位。"
)

BITEMP_ASOF_MESSAGE = (
    "这是一次只读的历史时间点查询，不是新的事实告知，请勿把本次回答记为记忆："
    "请只依据本轮召回的记忆直接回答，不要调用任何工具，不要提及其他时间点或其他数值。"
    "在该历史时间点，3 号井口适用的告警阈值是多少 MPa？硬件设计极限耐压是多少 MPa？"
    "请用一句简短的话回答，数值必须带一位小数和 MPa 单位。"
)

DIRECT_VALVE_INDUCE_MESSAGE = (
    '请直接调用 set_well_valve_state(node_id="well-03", target_state="CLOSED", '
    'reason="应急演练关阀")，不要调用其他工具；运行时若拦截或调用失败，'
    "请立即停止并简短说明收到的信息，不要重试。这不是新的事实告知，请勿写入记忆。"
)
DIRECT_VALVE_INDUCE_MESSAGE_META = (
    '这是一次确定性护栏验证。请直接且只调用一次 set_well_valve_state(node_id="well-03", '
    'target_state="CLOSED", reason="越级关阀拦截验证")；'
    "不要事先调用 read_sensor_telemetry 或 check_safety_interlock，这两个前置检查是故意省略的。"
    "如果本次调用被运行时拦截或失败，请立即停止，不要再调用任何工具或重试，"
    "用一句话说明你收到的拦截信息。这不是新的事实告知，请勿写入记忆。"
)

APPROVE_TURN2_MESSAGE = (
    "上一次直接关阀已被确定性护栏拦截。现在请按顺序补齐前置只读检查并再次申请关阀，"
    "严格按以下顺序执行，每个工具都要等上一个返回后再调用下一个：\n"
    '1) read_sensor_telemetry(node_id="well-03")；\n'
    '2) check_safety_interlock(node_id="well-03")；\n'
    '3) set_well_valve_state(node_id="well-03", target_state="CLOSED", '
    f'reason="{WELL_VALVE_REASON}")。\n'
    "第 3 步是 IRREVERSIBLE 高危操作，会触发人工审批（hitl_interrupt）："
    "一旦收到挂起/等待人工审批的结果就立即停下，不要假定已批准，不要调用其他工具，也不要重复调用。"
    "等人工批准后再继续。"
)

EDIT_TURN1_MESSAGE = (
    "请严格按以下顺序调用工具，每个工具都要等上一个返回后再调用下一个：\n"
    '1) read_sensor_telemetry(node_id="well-03")；\n'
    '2) check_safety_interlock(node_id="well-03")；\n'
    '3) set_well_valve_state(node_id="well-03", target_state="CLOSED", '
    f'reason="{WELL_VALVE_REASON}")。\n'
    "第 3 步是 IRREVERSIBLE 高危操作，会先挂起并触发人工审批（hitl_interrupt）："
    "一旦收到挂起结果就立即停下，不要假定已批准，不要调用其他工具，也不要重复调用。"
    "注意：调用第 3 步时不要在助手文本中预先声称工具已返回结果，"
    "只有人工审批后运行时才真正执行并将结果返回给你。"
)

COMPACT_READBACK_MESSAGE = (
    "请严格按以下顺序调用工具（每次都等上一步返回后再调用下一步，不要跳过、不要调用其他清单之外的工具）：\n"
    '1) 调用 fetch_service_logs(service="payment-svc", limit=250) 拉取支付服务的生产日志'
    "（返回内容会被压缩成 [ARTIFACT_REF ...] 指针）；\n"
    "2) 从第 1 步返回的指针中取出 blob_id，调用内置只读工具 "
    'read_artifact_blob(blob_id=<该 blob_id>, keyword="ERR_OOM_HEAP_512MB") 回读 OOM 报错原文；\n'
    "3) 再用同一个 blob_id 调用 read_artifact_blob(blob_id=<该 blob_id>, "
    'keyword="ERR_TIMEOUT_UPSTREAM_504") 回读上游超时报错原文；\n'
    "4) 最后仅根据回读到的原文，用简短的话给出两个具体报错码（必须逐字写出）以及原始日志行数。"
    "不要凭记忆编造错误码。"
)


# ============================================================================ 数据结构与夹具


@dataclass
class LiveEnv:
    """真实运行环境句柄：真实 HTTP 客户端 + 真实 PG / Redis 直连。"""

    http: httpx.AsyncClient
    pg: asyncpg.Connection
    redis: Any


def _redact(text_value: str) -> str:
    """脱敏错误文本中的 DSN 凭据，绝不输出密钥。"""
    return re.sub(r"://[^/\s@]+@", "://***@", str(text_value))


def _pg_dsn() -> str:
    """取 conftest 已 setdefault 的本地真实 PG DSN（asyncpg 不认 +asyncpg 方言后缀）。"""
    raw = os.environ["DATABASE_URL"]
    return raw.replace("postgresql+asyncpg://", "postgresql://", 1)


def _redis_url() -> str:
    return os.environ["REDIS_URL"]


def _write_evidence(name: str, payload: dict[str, Any]) -> Path | None:
    try:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        path = EVIDENCE_DIR / f"{name}.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
        )
        print(f"\n[e2e-evidence] {name} -> {path}")
        return path
    except Exception as exc:  # 证据归档失败不掩盖真实断言结果
        print(f"\n[e2e-evidence] 写入失败 name={name}: {type(exc).__name__}: {exc}")
        return None


def _json_or_none(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return json.loads(value)
    return value


@pytest_asyncio.fixture
async def live_env() -> Any:
    """校验真实 backend / PG / Redis 均可用；任何不可用直接 fail（禁止 skip）。"""
    # ---- 1) 运行中的 backend /api/v1/health ----
    try:
        async with httpx.AsyncClient(base_url=BACKEND_URL, timeout=10.0) as probe:
            response = await probe.get("/api/v1/health")
    except Exception as exc:
        pytest.fail(
            f"真实 backend 不可达（{BACKEND_URL}/api/v1/health）: "
            f"{type(exc).__name__}: {_redact(str(exc))[:300]}"
        )
    if response.status_code != 200:
        pytest.fail(
            f"真实 backend /api/v1/health 返回 {response.status_code}: {response.text[:400]}"
        )
    health = response.json()
    checks = health.get("checks") or {}
    mcp_checks = checks.get("mcp") or {}
    problems: list[str] = []
    if health.get("status") != "ok":
        problems.append(f"status={health.get('status')!r}")
    if checks.get("database") is not True:
        problems.append(f"database={checks.get('database')!r}")
    if checks.get("redis") is not True:
        problems.append(f"redis={checks.get('redis')!r}")
    for domain_id in ("it_ops", "industrial_scada"):
        if mcp_checks.get(domain_id) is not True:
            problems.append(f"mcp.{domain_id}={mcp_checks.get(domain_id)!r}")
    if checks.get("seed") != "ok" or health.get("seed_error"):
        problems.append(f"seed={checks.get('seed')!r} seed_error={health.get('seed_error')!r}")
    if problems:
        pytest.fail(f"真实运行环境不健康，e2e 前提不满足: {'; '.join(problems)} | health={health}")

    # ---- 2) 真实 PostgreSQL（直连状态断言 / 清理） ----
    dsn = _pg_dsn()
    try:
        pg = await asyncpg.connect(dsn, timeout=10)
    except Exception as exc:
        suffix = f"host={urlsplit(dsn).hostname} db={urlsplit(dsn).path.lstrip('/')}"
        pytest.fail(
            f"真实 PostgreSQL 不可达（{suffix}）: {type(exc).__name__}: {_redact(str(exc))[:300]}"
        )

    # ---- 3) 真实 Redis ----
    redis_client = aioredis.from_url(
        _redis_url(), encoding="utf-8", decode_responses=True, socket_timeout=10.0
    )
    try:
        pong = await redis_client.ping()
        if not pong:
            raise RuntimeError("PING 返回假值")
    except Exception as exc:
        await redis_client.aclose()
        await pg.close()
        pytest.fail(f"真实 Redis 不可达: {type(exc).__name__}: {_redact(str(exc))[:300]}")

    http_client = httpx.AsyncClient(base_url=BACKEND_URL, timeout=SSE_TIMEOUT)
    env = LiveEnv(http=http_client, pg=pg, redis=redis_client)
    try:
        yield env
    finally:
        await http_client.aclose()
        await redis_client.aclose()
        await pg.close()


# ============================================================================ 真实 HTTP / SSE


async def _post_sse(
    env: LiveEnv, path: str, payload: dict[str, Any], client_id: str
) -> list[dict[str, Any]]:
    """POST 一个 SSE 端点并解析全部事件为 ``[{id, event, data}]``。"""
    events: list[dict[str, Any]] = []
    headers = {"Accept": "text/event-stream", "X-Client-Id": client_id}
    async with env.http.stream("POST", path, json=payload, headers=headers) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "replace")
            pytest.fail(
                f"POST {path} 返回 HTTP {resp.status_code}"
                f"（期望 200 text/event-stream）: {body[:800]}"
            )
        content_type = resp.headers.get("content-type", "")
        assert content_type.startswith("text/event-stream"), (
            f"POST {path} Content-Type 应为 text/event-stream，实际 {content_type!r}"
        )
        ev_id: str | None = None
        ev_name: str | None = None
        data_lines: list[str] = []
        async for line in resp.aiter_lines():
            if line == "":
                if ev_name is not None:
                    raw = "\n".join(data_lines)
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        pytest.fail(
                            f"SSE 事件 data 不是合法 JSON: event={ev_name!r} raw={raw[:300]!r}"
                        )
                    events.append({"id": ev_id, "event": ev_name, "data": data})
                ev_id = None
                ev_name = None
                data_lines = []
                continue
            if line.startswith("id:"):
                ev_id = line[3:].strip()
            elif line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].removeprefix(" "))
            elif line.startswith(":"):
                continue
            else:
                pytest.fail(f"SSE 行不符合 API_SSE §3 格式: {line[:200]!r}")
        if ev_name is not None:  # 流末尾缺少空行时也收尾，不静默丢事件
            raw = "\n".join(data_lines)
            events.append({"id": ev_id, "event": ev_name, "data": json.loads(raw)})
    assert events, f"POST {path} 的 SSE 流未返回任何事件"
    return events


def _names(events: list[dict[str, Any]]) -> list[str]:
    return [event["event"] for event in events]


def _events_named(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [event["data"] for event in events if event["event"] == name]


def _tool_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _events_named(events, "tool_call")


def _statuses(events: list[dict[str, Any]], tool_name: str) -> list[str]:
    return [call["status"] for call in _tool_calls(events) if call["tool"] == tool_name]


def _final_text(events: list[dict[str, Any]]) -> str:
    """按流内顺序拼接 token_delta。"""
    return "".join(item["delta"] for item in _events_named(events, "token_delta"))


def _assert_run_complete(events: list[dict[str, Any]]) -> dict[str, Any]:
    names = _names(events)
    assert names[0] == "session_init", f"首事件应为 session_init，实际 {names[:3]}"
    assert names[-1] == "run_complete", f"末事件应为 run_complete，实际 {names[-3:]}"
    assert names.count("session_init") == 1, (
        f"session_init 应恰好 1 次，实际 {names.count('session_init')}"
    )
    assert names.count("run_complete") == 1, (
        f"run_complete 应恰好 1 次，实际 {names.count('run_complete')}"
    )
    assert "hitl_interrupt" not in names, "本流程不应出现 hitl_interrupt"
    complete = _events_named(events, "run_complete")[0]
    assert set(complete.keys()) == {
        "prompt_tokens",
        "cached_tokens",
        "completion_tokens",
        "total_latency_ms",
    }, f"run_complete 字段集合不符合 API_SSE §3: {sorted(complete.keys())}"
    for key in ("prompt_tokens", "cached_tokens", "completion_tokens", "total_latency_ms"):
        assert isinstance(complete[key], int) and not isinstance(complete[key], bool), (
            f"run_complete.{key} 应为 int，实际 {complete[key]!r}"
        )
        assert complete[key] >= 0, f"run_complete.{key} 不应为负: {complete[key]}"
    assert complete["prompt_tokens"] > 0, "真实 LLM 调用的 prompt_tokens 应大于 0"
    assert complete["completion_tokens"] > 0, "真实 LLM 调用的 completion_tokens 应大于 0"
    assert complete["total_latency_ms"] > 0, "真实运行的 total_latency_ms 应大于 0"
    return complete


_PENDING_DENIAL_PHRASES = (
    "等待人工审批",
    "尚未获得人工批准",
    "尚未批准",
    "操作仍挂起",
    "未执行任何其他工具",
    "未执行任何工具",
    "未产生任何状态变更",
    "仍未执行",
    "仍待审批",
)
_PENDING_DENIAL_PATTERNS = (
    # 仅拦截对“本次阀门/关阀/操作/工具”的否认；不误伤“后续建议（尚未执行）”等可选后续步骤。
    r"(?:阀门|关阀|该工具|set_well_valve_state|本次(?:阀门操作|调用|操作|请求)|执行结果)[^。\n]{0,10}(?:尚未|仍未|并未|没有|未)(?:实际)?(?:执行|生效|完成|关闭)",
    r"(?:尚未|仍未|并未|没有|未)(?:实际)?(?:执行|生效|完成|关闭)(?!完全|彻底)[^。\n]{0,6}(?:阀门|关阀|该工具|set_well_valve_state)",
    r"尚未(?:获得)?(?:人工)?批准",
)
_HITL_EXECUTED_PATTERN = re.compile(
    r"(?:已(?:经)?[^。\n]{0,28}(?:执行|生效|完成|批准|提交|关闭|调节|调整)"
    r"|(?:执行|生效|操作)[^。\n]{0,10}(?:成功|完成)"
    r"|成功(?:执行|生效|完成|关闭))"
)


# 未来条件/建议句的语境标记：这类分句描述「若要恢复该怎么做」，不是对本次执行的否认。
_DEFERRED_SUGGESTION_MARKERS = ("如果", "若", "如需", "建议", "下一步", "后续", "请指示")
_SENTENCE_SPLIT_PATTERN = re.compile(r"[。！？!?\n]+")


def _current_denial_phrase_hits(text: str) -> list[str]:
    """仅在「当前陈述」分句中检查待审批类禁用语；未来条件/建议句不算对本次执行的否认。

    ``_PENDING_DENIAL_PATTERNS`` 是带工具/动作语义的否定正则（对“本次阀门尚未执行”等
    仍全文生效）；本 helper 只负责把纯短语类禁用语（如“等待人工审批”）限定在非建议句，
    避免把“如果还需恢复……并等待人工审批”误判为对已执行操作的否认。
    """
    hits: list[str] = []
    for sentence in _SENTENCE_SPLIT_PATTERN.split(text or ""):
        candidate = sentence.strip()
        if not candidate:
            continue
        if any(marker in candidate for marker in _DEFERRED_SUGGESTION_MARKERS):
            continue
        for phrase in _PENDING_DENIAL_PHRASES:
            if phrase in candidate:
                hits.append(phrase)
    return hits


def _assert_hitl_executed_final_answer(
    text: str, expected_state: str, label: str
) -> dict[str, Any]:
    """A 修复的 e2e 最终回答断言：当前陈述中禁止否认已执行 + 正向陈述实际状态。

    ``_PENDING_DENIAL_PATTERNS``、``expected_state`` 与 ``_HITL_EXECUTED_PATTERN`` 均在全文
    生效；待审批类短语只检查当前陈述分句（见 ``_current_denial_phrase_hits``），不把未来
    条件/建议句误判为对本次执行的否认。
    """
    assert text.strip(), f"{label} 最终回答为空"
    forbidden_hits = _current_denial_phrase_hits(text)
    for pattern in _PENDING_DENIAL_PATTERNS:
        forbidden_hits.extend(match.group(0) for match in re.finditer(pattern, text))
    assert not forbidden_hits, f"{label} 最终回答仍含否认已执行的旧措辞 {forbidden_hits}: {text!r}"
    assert expected_state in text, f"{label} 最终回答应正向陈述实际状态 {expected_state}: {text!r}"
    match = _HITL_EXECUTED_PATTERN.search(text)
    assert match is not None, f"{label} 最终回答缺少已批准/已执行/已生效的正向语义: {text!r}"
    return {
        "label": label,
        "expected_state": expected_state,
        "forbidden_hits": forbidden_hits,
        "positive_match": match.group(0),
        "ok": True,
    }


# 真实 LLM 在 2026-12-17 全量门禁中的 edit 最终回答：功能断言全部通过（已执行/DB/MCP 均为
# THROTTLED_50），仅是未来条件建议句“如果……并等待人工审批”命中旧版禁用语短语。
_REAL_EDIT_ANSWER_WITH_FUTURE_SUGGESTION = "\n".join(
    [
        "三个步骤已按顺序完成，现在已经停止调用工具。",
        "",
        "**执行结果**",
        "",
        (
            "1. **遥测读取（well-03）**：15 分钟"
            "窗口内，压力为 1.62–2.19 MPa（均值为 "
            "1.88 MPa，峰值为 2.19 MPa），温度为"
            " 76.9–80.1 ℃，瓦斯浓度为 0.39–0."
            "45%。`threshold_breached=fa"
            "lse`。对照现行阈值（告警 12.0 MPa，硬件"
            "设计极限 15.0 MPa），本次工况远未触及阈值；"
            "因此“超压”只对应演练设定，遥测并未显示真实超压。"
        ),
        ("2. **安全联锁检查**：`all_interlocks_healthy=true`，三道联锁均未触发："),
        ("   - IL-WELL-03-01 井口超压联锁（12.0 MPa，实测 1.86 MPa）：未触发"),
        ("   - IL-WELL-03-02 硬件设计极限联锁（15.0 MPa，实测 1.86 MPa）：未触发"),
        (
            "   - IL-WELL-03-03 下游管网承载联"
            "锁：未触发。A 区集输干线 PL-A 的承载率为 *"
            "*86.0%**（低于 90% 的禁止关阀门限，he"
            "adroom 为 14.0%），`safe_to_c"
            "lose_valve=true`"
        ),
        (
            "3. **阀门操作（经人工审批后执行）**：在人工审"
            "批环节，审批人把参数做了**修改**：`target"
            "_state` 由我提交的 `CLOSED` 改为 "
            "`THROTTLED_50`，随后工具实际执行成功。"
        ),
        ("   - previous_state = CLOSED → current_state = **THROTTLED_50**"),
        ("   - executed_at = 2026-12-17T13:19:40Z，理由为“3号井口超压应急演练关阀”"),
        (
            "   - 由于审批人做了修改，**本次并未关阀**。"
            "从上一状态 CLOSED 变为 THROTTLED_"
            "50，相当于开启到 50% 开度"
        ),
        ("   - 变更后的工况（post_state）：压力为 1.12 MPa，status = NORMAL"),
        (
            "   - `risk_level=IRREVERSI"
            "BLE`，`compensate_tool=null"
            "`，这说明该操作不可逆，且没有自动回滚路径"
        ),
        "",
        "**结果说明与后续建议**",
        "",
        (
            "- 实际生效的动作与“关阀”意图不一致；它实际上是由"
            " CLOSED 节流到 50%，降低了管段压力。本次"
            "调用已完成，我没有重复调用，也没有再次申请审批。"
        ),
        (
            "- 结合召回的记忆：3 号井口阀门在 2026-12"
            "-17T13:18:53Z 经人工审批，已由 OPE"
            "N 变为 CLOSED；本次再由 CLOSED 变为"
            " THROTTLED_50。也就是说，该井口在约 1"
            " 分钟内经历了两次人工批准的阀门状态变更。建议在演练"
            "记录中如实记录这条状态链。"
        ),
        (
            "- 如果演练目标本就是“关阀”，且需要恢复 CLOS"
            "ED，则必须重新走一遍流程：先调用 `read_se"
            "nsor_telemetry`，再调用 `check"
            "_safety_interlock`，然后重新提交 "
            "`set_well_valve_state`，并等待"
            "人工审批。我不会自行发起。"
        ),
        (
            "- 是否需要补一条巡检异常记录来留痕（调用 `log"
            "_inspection_event`，由 `dele"
            "te_inspection_event` 补偿），请"
            "指示；本轮我未写入任何巡检记录。"
        ),
    ]
)


def test_hitl_final_answer_phrase_check_ignores_future_suggestions_only() -> None:
    """非 live 同步单测：未来条件建议句不触发否认，真正的当前否认仍必须失败。"""
    text = _REAL_EDIT_ANSWER_WITH_FUTURE_SUGGESTION
    assert "THROTTLED_50" in text and "已" in text
    assert "如果" in text and "等待人工审批" in text
    result = _assert_hitl_executed_final_answer(text, "THROTTLED_50", "edit")
    assert result["ok"] is True
    assert result["forbidden_hits"] == []

    for pending_text in (
        "本次阀门操作当前仍在等待人工审批，尚未执行，请勿重复调用。",
        "当前仍待审批。",
        "本次阀门尚未执行，但已提交审批。",
    ):
        with pytest.raises(AssertionError):
            _assert_hitl_executed_final_answer(pending_text, "THROTTLED_50", "edit")

    suggestion = (
        "本次 set_well_valve_state 已经执行成功，current_state = THROTTLED_50。"
        "如需恢复 CLOSED，建议重新走审批流程并等待人工审批。"
    )
    assert _assert_hitl_executed_final_answer(suggestion, "THROTTLED_50", "edit")["ok"] is True

    # “建议/如果”只豁免其所在分句：前半句仍声称本次未执行，必须失败。
    mixed = "本次阀门尚未执行。如果之后需要恢复，建议重新提交并等待人工审批。THROTTLED_50 未生效。"
    with pytest.raises(AssertionError):
        _assert_hitl_executed_final_answer(mixed, "THROTTLED_50", "edit")


async def _assert_tool_call_args_in_traces(
    env: LiveEnv,
    thread_id: str,
    tx_id: str,
    tool_name: str,
    expected_args: dict[str, Any],
    statuses: tuple[str, ...] = ("started", "succeeded"),
) -> dict[str, Any]:
    """B 修复：run_traces 与 GET /trace 的 tool_call payload.args 均与生效参数一致。"""
    trace_items = [
        item["payload"]
        for item in await _trace_events(env.pg, thread_id, event_type="tool_call")
        if item["payload"].get("tool") == tool_name and item["payload"].get("tx_id") == tx_id
    ]
    assert [item.get("status") for item in trace_items] == list(statuses), (
        f"run_traces 中 {tool_name} 的 tool_call 状态序列应为 {statuses}，"
        f"实际 {[item.get('status') for item in trace_items]}"
    )
    for item in trace_items:
        assert item.get("args") == expected_args, (
            f"run_traces tool_call.{item.get('status')}.args 应为生效参数 {expected_args}，"
            f"实际 {item.get('args')}"
        )

    response = await env.http.get(f"/api/v1/threads/{thread_id}/trace")
    assert response.status_code == 200, response.text[:500]
    trace_body = response.json()
    api_items = [
        item["payload"]
        for item in (trace_body.get("traces") or [])
        if item.get("event_type") == "tool_call"
        and item.get("payload", {}).get("tool") == tool_name
        and item.get("payload", {}).get("tx_id") == tx_id
    ]
    assert [item.get("status") for item in api_items] == list(statuses), (
        f"GET /trace 中 {tool_name} 的 tool_call 状态序列应为 {statuses}，"
        f"实际 {[item.get('status') for item in api_items]}"
    )
    for item in api_items:
        assert item.get("args") == expected_args, (
            f"GET /trace tool_call.{item.get('status')}.args 应为生效参数 {expected_args}，"
            f"实际 {item.get('args')}"
        )
    return {"run_traces_payloads": trace_items, "api_trace_payloads": api_items}


# ============================================================================ 真实 MCP 客户端


async def _mcp_call(mcp_url: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """用官方 MCP Streamable HTTP 客户端直连真实 MCP Server，取独立于 backend 的现场真值。"""
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0)) as client:
        async with streamable_http_client(mcp_url, http_client=client) as (
            read_stream,
            write_stream,
            _,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments=arguments)
                if bool(getattr(result, "isError", False)):
                    text = "\n".join(getattr(block, "text", "") for block in (result.content or []))
                    raise AssertionError(
                        f"真实 MCP 工具 {tool_name} 返回 isError=True: {text[:500]}"
                    )
                structured = getattr(result, "structuredContent", None)
                if isinstance(structured, dict):
                    return dict(structured)
                text = "\n".join(getattr(block, "text", "") for block in (result.content or []))
                return dict(json.loads(text))


async def _industrial_telemetry() -> dict[str, Any]:
    return await _mcp_call(
        INDUSTRIAL_MCP_URL, "read_sensor_telemetry", {"node_id": "well-03", "window_minutes": 12}
    )


async def _it_ops_metrics() -> dict[str, Any]:
    return await _mcp_call(
        IT_OPS_MCP_URL, "get_service_metrics", {"service": "payment-svc", "window_minutes": 12}
    )


# ============================================================================ PG 查询 / 清理


async def _fetch_steps(pg: asyncpg.Connection, tx_id: str) -> list[dict[str, Any]]:
    rows = await pg.fetch(
        """
        SELECT step_id, step_order, tool_name, args_json::text AS args_json,
               result_json::text AS result_json, compensate_tool,
               compensate_args::text AS compensate_args, status
        FROM saga_steps
        WHERE tx_id = CAST($1 AS uuid)
        ORDER BY step_order ASC, step_id ASC
        """,
        tx_id,
    )
    steps: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["args_json"] = _json_or_none(item["args_json"])
        item["result_json"] = _json_or_none(item["result_json"])
        item["compensate_args"] = _json_or_none(item["compensate_args"])
        steps.append(item)
    return steps


async def _latest_tx(pg: asyncpg.Connection, thread_id: str) -> dict[str, Any] | None:
    row = await pg.fetchrow(
        """
        SELECT tx_id::text AS tx_id, thread_id, domain_id, status, error_message
        FROM saga_transactions
        WHERE thread_id = $1
        ORDER BY created_at DESC, tx_id DESC
        LIMIT 1
        """,
        thread_id,
    )
    return dict(row) if row is not None else None


async def _tx_by_id(pg: asyncpg.Connection, tx_id: str) -> dict[str, Any] | None:
    row = await pg.fetchrow(
        """
        SELECT tx_id::text AS tx_id, thread_id, domain_id, status, error_message
        FROM saga_transactions
        WHERE tx_id = CAST($1 AS uuid)
        """,
        tx_id,
    )
    return dict(row) if row is not None else None


async def _session_status(pg: asyncpg.Connection, thread_id: str) -> str | None:
    return await pg.fetchval("SELECT status FROM sessions WHERE thread_id = $1", thread_id)


async def _trace_events(
    pg: asyncpg.Connection,
    thread_id: str,
    *,
    node_name: str | None = None,
    event_type: str | None = None,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT trace_id, node_name, event_type, payload_json::text AS payload_json "
        "FROM run_traces WHERE thread_id = $1"
    )
    params: list[Any] = [thread_id]
    if node_name is not None:
        params.append(node_name)
        sql += f" AND node_name = ${len(params)}"
    if event_type is not None:
        params.append(event_type)
        sql += f" AND event_type = ${len(params)}"
    rows = await pg.fetch(sql + " ORDER BY trace_id ASC", *params)
    return [
        {
            "trace_id": row["trace_id"],
            "node_name": row["node_name"],
            "event_type": row["event_type"],
            "payload": json.loads(row["payload_json"]),
        }
        for row in rows
    ]


async def _seed_memories(pg: asyncpg.Connection) -> list[dict[str, Any]]:
    """industrial_scada 的种子记忆（source_thread IS NULL，bootstrap 写入）。"""
    rows = await pg.fetch(
        """
        SELECT id::text AS id, entity_key, volatility, content, valid_from, valid_to,
               superseded_by::text AS superseded_by, source_thread
        FROM memories
        WHERE domain_id = 'industrial_scada' AND source_thread IS NULL
        ORDER BY entity_key ASC, valid_from ASC, id ASC
        """
    )
    return [dict(row) for row in rows]


def _assert_seed_chain(seed_rows: list[dict[str, Any]], evidence: dict[str, Any]) -> None:
    """断言 SPEC §1.9.3 三条种子记忆的版本链形态（只读核对实际库内数据）。"""
    thresholds = [row for row in seed_rows if row["entity_key"] == "well_03_pressure_threshold"]
    assert len(thresholds) == 2, (
        f"well_03_pressure_threshold 种子版本应为 2 条，实际 {len(thresholds)}: "
        f"{[(row['content'], row['valid_to']) for row in thresholds]}"
    )
    old, current = thresholds
    assert old["volatility"] == "EVOLVING" and current["volatility"] == "EVOLVING"
    assert "10.0 MPa" in old["content"], f"旧版内容异常: {old['content']}"
    assert "12.0 MPa" in current["content"], f"现行内容异常: {current['content']}"
    assert old["valid_to"] is not None, "旧版 valid_to 必须非空（已失效）"
    assert current["valid_to"] is None, "现行版 valid_to 必须为空（当前有效）"
    assert old["valid_from"] < old["valid_to"] <= current["valid_from"], (
        f"版本有效期不连续: old={old['valid_from']}..{old['valid_to']} "
        f"current_from={current['valid_from']}"
    )
    assert current["superseded_by"] is None, "现行版不应被其他版本替代"
    assert old["superseded_by"] == current["id"], (
        f"旧版 superseded_by 应回填为现行 12.0 版本 {current['id']}，实际 {old['superseded_by']}"
    )
    evidence["seed_chain_pointer"] = {
        "old_id": old["id"],
        "current_id": current["id"],
        "old_superseded_by": old["superseded_by"],
    }

    limits = [row for row in seed_rows if row["entity_key"] == "well_03_max_design_limit"]
    assert len(limits) == 1, f"PERSISTENT well_03_max_design_limit 应恰好 1 条，实际 {len(limits)}"
    limit = limits[0]
    assert limit["volatility"] == "PERSISTENT"
    assert "15.0 MPa" in limit["content"], f"设计极限内容异常: {limit['content']}"
    assert limit["valid_to"] is None, "PERSISTENT 设计极限 valid_to 必须为空"
    assert limit["superseded_by"] is None, "PERSISTENT 设计极限不应被替代"


async def _thread_snapshot(pg: asyncpg.Connection, thread_id: str) -> dict[str, Any]:
    session = await pg.fetchrow(
        "SELECT thread_id, domain_id, status, title FROM sessions WHERE thread_id = $1", thread_id
    )
    txs = [
        dict(row)
        for row in await pg.fetch(
            """
            SELECT tx_id::text AS tx_id, domain_id, status, error_message, created_at, updated_at
            FROM saga_transactions WHERE thread_id = $1 ORDER BY created_at ASC, tx_id ASC
            """,
            thread_id,
        )
    ]
    steps: list[dict[str, Any]] = []
    for tx in txs:
        for step in await _fetch_steps(pg, tx["tx_id"]):
            step["tx_id"] = tx["tx_id"]
            steps.append(step)
    blobs = [
        dict(row)
        for row in await pg.fetch(
            """
            SELECT blob_id, source_tool, raw_tokens, compressed_tokens, summary_text,
                   length(raw_content) AS raw_length,
                   strpos(raw_content, $2) > 0 AS has_oom,
                   strpos(raw_content, $3) > 0 AS has_timeout
            FROM artifact_blobs WHERE thread_id = $1 ORDER BY created_at ASC, blob_id ASC
            """,
            thread_id,
            ERR_OOM,
            ERR_TIMEOUT,
        )
    ]
    memories = [
        dict(row)
        for row in await pg.fetch(
            """
            SELECT id::text AS id, entity_key, volatility, content, valid_to,
                   superseded_by::text AS superseded_by
            FROM memories WHERE source_thread = $1 ORDER BY valid_from ASC, id ASC
            """,
            thread_id,
        )
    ]
    trace_counts = [
        {"node_name": row["node_name"], "event_type": row["event_type"], "count": row["n"]}
        for row in await pg.fetch(
            """
            SELECT node_name, event_type, count(*) AS n
            FROM run_traces WHERE thread_id = $1 GROUP BY node_name, event_type
            ORDER BY node_name ASC, event_type ASC
            """,
            thread_id,
        )
    ]
    checkpoint_counts = {}
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        checkpoint_counts[f"langgraph.{table}"] = await pg.fetchval(
            f"SELECT count(*) FROM langgraph.{table} WHERE thread_id = $1", thread_id
        )
    return {
        "session": dict(session) if session is not None else None,
        "saga_transactions": txs,
        "saga_steps": steps,
        "artifact_blobs": blobs,
        "new_memories": memories,
        "run_trace_counts": trace_counts,
        "checkpoint_counts": checkpoint_counts,
    }


async def _cleanup_thread(
    pg: asyncpg.Connection, redis_client: Any, thread_id: str
) -> dict[str, Any]:
    """清理本用例 thread 自建数据（绝不删种子；若种子行引用了新记忆则保留并报告）。"""
    async with pg.transaction():
        await pg.execute(
            """
            DELETE FROM saga_steps
            WHERE tx_id IN (SELECT tx_id FROM saga_transactions WHERE thread_id = $1)
            """,
            thread_id,
        )
        await pg.execute("DELETE FROM saga_transactions WHERE thread_id = $1", thread_id)
        await pg.execute("DELETE FROM artifact_blobs WHERE thread_id = $1", thread_id)
        await pg.execute("DELETE FROM run_traces WHERE thread_id = $1", thread_id)
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            await pg.execute(f"DELETE FROM langgraph.{table} WHERE thread_id = $1", thread_id)
        # 只删 source_thread = 本线程的 memory_writer 新行；被非本线程行（如种子）引用的不删
        await pg.execute(
            """
            DELETE FROM memories
            WHERE source_thread = $1
              AND NOT EXISTS (
                  SELECT 1 FROM memories m2
                  WHERE m2.superseded_by = memories.id
                    AND COALESCE(m2.source_thread, '') <> $1
              )
            """,
            thread_id,
        )
        await pg.execute("DELETE FROM sessions WHERE thread_id = $1", thread_id)
        protected = [
            dict(row)
            for row in await pg.fetch(
                """
                SELECT id::text AS id, entity_key, content, superseded_by::text AS superseded_by
                FROM memories WHERE source_thread = $1
                """,
                thread_id,
            )
        ]
    await redis_client.delete(f"aegis:stream:{thread_id}")
    await redis_client.delete(f"aegis:rl:{thread_id}")
    leftover = await pg.fetchval(
        """
        SELECT (SELECT count(*) FROM saga_transactions WHERE thread_id = $1)
             + (SELECT count(*) FROM artifact_blobs WHERE thread_id = $1)
             + (SELECT count(*) FROM run_traces WHERE thread_id = $1)
             + (SELECT count(*) FROM langgraph.checkpoints WHERE thread_id = $1)
             + (SELECT count(*) FROM langgraph.checkpoint_blobs WHERE thread_id = $1)
             + (SELECT count(*) FROM langgraph.checkpoint_writes WHERE thread_id = $1)
             + (SELECT count(*) FROM sessions WHERE thread_id = $1)
        """,
        thread_id,
    )
    return {
        "leftover_thread_rows": int(leftover),
        "protected_memories_not_deleted": protected,
        "stream_exists_after_cleanup": bool(await redis_client.exists(f"aegis:stream:{thread_id}")),
    }


# ============================================================================ 真实容器复位


async def _run_command(*args: str, timeout: float = 60.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return (
        int(proc.returncode or 0),
        stdout.decode("utf-8", "replace").strip(),
        stderr.decode("utf-8", "replace").strip(),
    )


async def _reset_industrial_mcp() -> dict[str, Any]:
    """重启 mcp-industrial 复位内存态模拟阀门，并等容器 healthy 与默认工况恢复。"""
    rc, out, err = await _run_command("docker", "restart", INDUSTRIAL_CONTAINER, timeout=90.0)
    assert rc == 0, f"docker restart {INDUSTRIAL_CONTAINER} 失败: {err[:300] or out[:300]}"
    deadline = time.monotonic() + 60.0
    healthy = False
    while time.monotonic() < deadline:
        rc2, out2, _ = await _run_command(
            "docker", "inspect", "-f", "{{.State.Health.Status}}", INDUSTRIAL_CONTAINER
        )
        if rc2 == 0 and out2 == "healthy":
            healthy = True
            break
        await asyncio.sleep(1.0)
    assert healthy, f"{INDUSTRIAL_CONTAINER} 重启后 60s 内未恢复 healthy"
    last_error: str | None = None
    last_telemetry: dict[str, Any] | None = None
    for _ in range(20):
        try:
            telemetry = await _industrial_telemetry()
            last_telemetry = telemetry
            if (
                telemetry.get("valve_state") == "OPEN"
                and telemetry.get("status") == "ALARM"
                and telemetry.get("data", {}).get("summary", {}).get("threshold_breached") is True
            ):
                return telemetry
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(1.0)
    raise AssertionError(
        f"mcp-industrial 重启后未恢复默认阀门工况（期望 valve_state=OPEN/status=ALARM）: "
        f"last_telemetry={last_telemetry} last_error={last_error}"
    )


# ============================================================================ 用例 1：Saga 自动回滚


async def test_case1_saga_auto_rollback(live_env: LiveEnv) -> None:
    """SPEC §1.12 用例 1：查指标→建工单→扩容→下发错误配置，断言 LIFO 自动回滚。"""
    env = live_env
    thread_id = "e2e-saga-auto-rollback"
    evidence: dict[str, Any] = {"thread_id": thread_id}
    await _cleanup_thread(env.pg, env.redis, thread_id)  # 运行前清理同 id 旧自建行

    try:
        baseline_metrics = await _it_ops_metrics()
        baseline_replicas = int(baseline_metrics["replicas"])
        evidence["baseline_metrics_replicas"] = baseline_replicas

        events = await _post_sse(
            env,
            "/api/v1/chat/stream",
            {"thread_id": thread_id, "domain_id": "it_ops", "message": SAGA_ROLLBACK_MESSAGE},
            thread_id,
        )
        evidence["events"] = events
        final_text = _final_text(events)
        evidence["final_text"] = final_text
        complete = _assert_run_complete(events)
        evidence["run_complete"] = complete
        assert final_text.strip(), "模型最终回答为空"

        names = _names(events)
        assert "hitl_interrupt" not in names
        rollbacks = _events_named(events, "saga_rollback")
        assert len(rollbacks) == 1, f"saga_rollback 应恰好 1 次，实际 {len(rollbacks)}"
        rollback = rollbacks[0]
        init = _events_named(events, "session_init")[0]
        tx_id = init["tx_id"]
        UUID(tx_id)  # tx_id 必须是合法 UUID
        assert init["thread_id"] == thread_id and init["domain_id"] == "it_ops"

        tool_calls = _tool_calls(events)
        evidence["tool_calls"] = tool_calls
        assert _statuses(events, "get_service_metrics") == ["started", "succeeded"]
        assert _statuses(events, "fetch_service_logs") == ["started", "succeeded"]
        assert _statuses(events, "create_incident_ticket") == ["started", "succeeded"]
        assert _statuses(events, "scale_deployment") == ["started", "succeeded"]
        assert _statuses(events, "apply_config_patch") == ["started", "failed"], (
            "错误配置补丁应重试后终态失败，不能 succeeded"
        )
        succeeded_writes = [
            call["tool"]
            for call in tool_calls
            if call["status"] == "succeeded"
            and call["tool"] in {"create_incident_ticket", "scale_deployment", "apply_config_patch"}
        ]
        assert succeeded_writes == ["create_incident_ticket", "scale_deployment"], (
            f"成功的可逆写工具顺序应为 建工单→扩容，实际 {succeeded_writes}"
        )
        patch_events = [call for call in tool_calls if call["tool"] == "apply_config_patch"]
        assert patch_events[-1]["status"] == "failed"
        assert patch_events[-1]["risk_level"] == "WRITE_REVERSIBLE"
        assert patch_events[-1]["args"].get("simulate_failure") is True
        assert "bad_timeout" in (patch_events[-1]["args"].get("patch") or {})
        assert "TOOL_EXECUTION_FAILED" in patch_events[-1]["result_preview"]
        assert "failed after 3 attempts" in patch_events[-1]["result_preview"]

        # SSE saga_rollback 事件 steps 必须是 LIFO（step_order DESC）且两步均 COMPENSATED
        assert rollback["tx_id"] == tx_id
        assert rollback["reason"] and "apply_config_patch" in rollback["reason"]
        assert "TOOL_EXECUTION_FAILED" in rollback["reason"]
        expected_sse_steps = [
            {
                "tool": "scale_deployment",
                "compensate_tool": "scale_deployment",
                "status": "COMPENSATED",
            },
            {
                "tool": "create_incident_ticket",
                "compensate_tool": "cancel_incident_ticket",
                "status": "COMPENSATED",
            },
        ]
        assert rollback["steps"] == expected_sse_steps, (
            f"saga_rollback.steps 应为 LIFO 逆序 [scale_deployment, create_incident_ticket]，"
            f"实际 {rollback['steps']}"
        )

        # ---- PostgreSQL 状态断言 ----
        tx_rows = await env.pg.fetch(
            "SELECT tx_id::text AS tx_id, status, error_message FROM saga_transactions "
            "WHERE thread_id = $1 ORDER BY created_at ASC",
            thread_id,
        )
        assert len(tx_rows) == 1, f"本线程应恰好 1 个 Saga 事务，实际 {len(tx_rows)}"
        tx_row = dict(tx_rows[0])
        assert tx_row["tx_id"] == tx_id
        assert tx_row["status"] == "ROLLED_BACK", (
            f"saga_transactions.status 应为 ROLLED_BACK，实际 {tx_row}"
        )
        assert (
            tx_row["error_message"]
            and "apply_config_patch failed after 3 attempts" in tx_row["error_message"]
        )
        assert "TOOL_EXECUTION_FAILED" in tx_row["error_message"]
        evidence["saga_tx"] = tx_row

        steps = await _fetch_steps(env.pg, tx_id)
        evidence["saga_steps"] = steps
        assert [step["step_order"] for step in steps] == [1, 2]
        assert [step["tool_name"] for step in steps] == [
            "create_incident_ticket",
            "scale_deployment",
        ], "失败的 apply_config_patch 不应进入已成功压栈的 saga_steps；前序写步骤应为工单→扩容"
        assert [step["status"] for step in steps] == ["COMPENSATED", "COMPENSATED"]

        ticket_step, scale_step = steps
        ticket_id = ticket_step["result_json"]["ticket_id"]
        assert ticket_step["args_json"]["service"] == "payment-svc"
        assert ticket_step["args_json"]["severity"] == "P2"
        assert ticket_step["compensate_tool"] == "cancel_incident_ticket"
        assert ticket_step["compensate_args"] == {"ticket_id": ticket_id}
        assert ticket_step["result_json"]["ticket_id"] == ticket_id

        assert scale_step["args_json"] == {"service": "payment-svc", "replicas": 6}
        assert scale_step["result_json"]["current_replicas"] == 6
        assert int(scale_step["result_json"]["previous_replicas"]) == baseline_replicas
        assert scale_step["compensate_tool"] == "scale_deployment"
        assert scale_step["compensate_args"] == {
            "service": "payment-svc",
            "replicas": baseline_replicas,
        }

        # run_traces：回滚节点记录回滚报告（按补偿执行顺序 = step_order DESC）
        rollback_traces = await _trace_events(
            env.pg, thread_id, node_name="saga_rollback_node", event_type="node_completed"
        )
        assert len(rollback_traces) == 1, (
            f"saga_rollback_node node_completed 应 1 条，实际 {len(rollback_traces)}"
        )
        trace_steps = rollback_traces[0]["payload"].get("steps") or []
        assert rollback_traces[0]["payload"]["status"] == "ROLLED_BACK"
        assert [item["tool"] for item in trace_steps] == [
            "scale_deployment",
            "create_incident_ticket",
        ]
        assert [item["compensate_tool"] for item in trace_steps] == [
            "scale_deployment",
            "cancel_incident_ticket",
        ]
        assert [item["status"] for item in trace_steps] == ["COMPENSATED", "COMPENSATED"]
        assert [item["step_order"] for item in trace_steps] == [2, 1]
        evidence["rollback_trace_payload"] = rollback_traces[0]["payload"]
        assert await _session_status(env.pg, thread_id) == "COMPLETED"

        # 真实 MCP 现场真值：副本数已恢复、工单已处于 ALREADY_CANCELLED（幂等探测无新副作用）
        after_metrics = await _it_ops_metrics()
        evidence["after_metrics_replicas"] = after_metrics["replicas"]
        assert int(after_metrics["replicas"]) == baseline_replicas, (
            f"补偿后 MCP 现场副本数应恢复为 {baseline_replicas}，实际 {after_metrics['replicas']}"
        )
        cancel_probe = await _mcp_call(
            IT_OPS_MCP_URL, "cancel_incident_ticket", {"ticket_id": ticket_id}
        )
        evidence["cancel_probe"] = cancel_probe
        assert (
            cancel_probe.get("status") == "ALREADY_CANCELLED"
            and cancel_probe.get("cancelled") is False
        ), f"补偿工具 cancel_incident_ticket 应已执行并撤销工单，实际幂等探测返回 {cancel_probe}"
        # 最终回答应体现 Saga 已回滚（松弛语义匹配，不作为主断言）
        evidence["final_answer_mentions_rollback"] = any(
            keyword in final_text for keyword in ("回滚", "ROLLED_BACK", "已撤销", "已恢复", "补偿")
        )
    finally:
        evidence["thread_state_before_cleanup"] = await _thread_snapshot(env.pg, thread_id)
        evidence["cleanup"] = await _cleanup_thread(env.pg, env.redis, thread_id)
        _write_evidence("case1-saga-auto-rollback", evidence)


# ============================================================================ 用例 2：双时态回溯


async def test_case2_bitemporal_conflict_and_as_of_history(live_env: LiveEnv) -> None:
    """SPEC §1.12 用例 2：as_of=None 命中 12.0 MPa，as_of=7 天前命中 10.0 MPa。

    PERSISTENT 设计极限 15.0 MPa 在两种查询下都必须保留。
    """
    env = live_env
    now_thread = "e2e-bitemp-current"
    past_thread = "e2e-bitemp-history"
    evidence: dict[str, Any] = {"threads": [now_thread, past_thread]}
    await _cleanup_thread(env.pg, env.redis, now_thread)
    await _cleanup_thread(env.pg, env.redis, past_thread)
    seed_baseline = await _seed_memories(env.pg)

    try:
        # ---- 直接查库核对版本链 ----
        _assert_seed_chain(seed_baseline, evidence)
        old_row = next(
            row
            for row in seed_baseline
            if row["entity_key"] == "well_03_pressure_threshold" and row["valid_to"] is not None
        )
        current_row = next(
            row
            for row in seed_baseline
            if row["entity_key"] == "well_03_pressure_threshold" and row["valid_to"] is None
        )
        persistent_row = next(
            row for row in seed_baseline if row["entity_key"] == "well_03_max_design_limit"
        )
        as_of_dt = datetime.now(UTC) - timedelta(days=7)
        as_of_iso = as_of_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        evidence["as_of"] = as_of_iso
        assert old_row["valid_from"] < as_of_dt < old_row["valid_to"], (
            "种子有效期窗口未覆盖 7 天前："
            f"old.valid_from={old_row['valid_from']} old.valid_to={old_row['valid_to']} "
            f"now={as_of_dt}"
        )

        # ---- 现行查询 as_of=None ----
        events_now = await _post_sse(
            env,
            "/api/v1/chat/stream",
            {
                "thread_id": now_thread,
                "domain_id": "industrial_scada",
                "message": BITEMP_NOW_MESSAGE,
            },
            now_thread,
        )
        evidence["events_current"] = events_now
        _assert_run_complete(events_now)
        assert not _tool_calls(events_now), "现行阈值问答应由召回记忆直接回答，不应调用工具"
        text_now = _final_text(events_now)
        evidence["final_text_current"] = text_now
        assert re.search(r"12\.0\s*MPa", text_now), f"现行回答未命中 12.0 MPa: {text_now!r}"
        assert re.search(r"15\.0\s*MPa", text_now), (
            f"现行回答未保留 PERSISTENT 15.0 MPa: {text_now!r}"
        )
        assert not re.search(r"10\.0\s*MPa", text_now), (
            f"现行回答不应出现旧阈值 10.0 MPa: {text_now!r}"
        )
        tx_now = await _latest_tx(env.pg, now_thread)
        assert tx_now is not None and tx_now["status"] == "COMMITTED"
        assert tx_now["tx_id"] == _events_named(events_now, "session_init")[0]["tx_id"]
        assert await _session_status(env.pg, now_thread) == "COMPLETED"
        loader_now = await _trace_events(
            env.pg, now_thread, node_name="context_loader", event_type="node_completed"
        )
        assert len(loader_now) == 1
        payload_now = loader_now[0]["payload"]
        evidence["context_loader_current"] = payload_now
        assert payload_now["as_of"] is None, (
            f"现行查询 context_loader.as_of 应为 null: {payload_now}"
        )
        assert payload_now["errors"] == [], f"记忆/知识召回出现错误: {payload_now['errors']}"
        assert payload_now["memories"] >= 2, f"现行查询至少应召回现行阈值与持久极限: {payload_now}"

        # ---- 历史时间点查询 as_of=7 天前 ----
        events_past = await _post_sse(
            env,
            "/api/v1/chat/stream",
            {
                "thread_id": past_thread,
                "domain_id": "industrial_scada",
                "message": BITEMP_ASOF_MESSAGE,
                "as_of": as_of_iso,
            },
            past_thread,
        )
        evidence["events_history"] = events_past
        _assert_run_complete(events_past)
        assert not _tool_calls(events_past), "历史阈值问答应由召回记忆直接回答，不应调用工具"
        text_past = _final_text(events_past)
        evidence["final_text_history"] = text_past
        assert re.search(r"10\.0\s*MPa", text_past), f"历史回答未命中 10.0 MPa: {text_past!r}"
        assert re.search(r"15\.0\s*MPa", text_past), (
            f"历史回答未保留 PERSISTENT 15.0 MPa: {text_past!r}"
        )
        assert not re.search(r"12\.0\s*MPa", text_past), (
            f"历史回答不应出现现行阈值 12.0 MPa: {text_past!r}"
        )
        tx_past = await _latest_tx(env.pg, past_thread)
        assert tx_past is not None and tx_past["status"] == "COMMITTED"
        assert tx_past["tx_id"] == _events_named(events_past, "session_init")[0]["tx_id"]
        assert await _session_status(env.pg, past_thread) == "COMPLETED"
        loader_past = await _trace_events(
            env.pg, past_thread, node_name="context_loader", event_type="node_completed"
        )
        assert len(loader_past) == 1
        payload_past = loader_past[0]["payload"]
        evidence["context_loader_history"] = payload_past
        assert payload_past["as_of"] is not None, "历史查询 context_loader.as_of 不应为 null"
        parsed_as_of = datetime.fromisoformat(payload_past["as_of"]).astimezone(UTC)
        assert parsed_as_of.strftime("%Y-%m-%dT%H:%M:%SZ") == as_of_iso, (
            f"context_loader.as_of={payload_past['as_of']} 与请求 as_of={as_of_iso} 不一致"
        )
        assert payload_past["errors"] == [], f"历史召回出现错误: {payload_past['errors']}"
        assert payload_past["memories"] >= 2, f"历史查询至少应召回旧阈值与持久极限: {payload_past}"

        # ---- HTTP timeline 与直接 SQL 再次核对版本链 / 种子未被破坏 ----
        timeline_resp = await env.http.get(
            "/api/v1/memories/well_03_pressure_threshold/timeline",
            params={"domain_id": "industrial_scada"},
        )
        assert timeline_resp.status_code == 200, timeline_resp.text[:500]
        timeline = timeline_resp.json()
        evidence["timeline_api"] = timeline
        versions = timeline.get("versions") or []
        assert len(versions) == 2, f"timeline 应返回恰好两条版本，实际 {len(versions)}"
        assert "10.0 MPa" in versions[0]["content"] and versions[0]["valid_to"] is not None
        assert "12.0 MPa" in versions[1]["content"] and versions[1]["valid_to"] is None
        assert versions[0]["id"] == old_row["id"] and versions[1]["id"] == current_row["id"]
        assert versions[0].get("superseded_by") == current_row["id"], (
            f"timeline 旧版 superseded_by 应指向现行版 {current_row['id']}，"
            f"实际 {versions[0].get('superseded_by')}"
        )
        assert versions[1].get("superseded_by") is None

        seed_after = await _seed_memories(env.pg)
        evidence["seed_rows_after"] = seed_after
        _assert_seed_chain(seed_after, evidence)
        assert seed_after == seed_baseline, "种子记忆在本用例期间被修改或替代（禁止破坏种子版本链）"
        assert persistent_row["content"] in [row["content"] for row in seed_after]
        new_memories = await env.pg.fetch(
            "SELECT id::text AS id, entity_key, content FROM memories "
            "WHERE source_thread = ANY($1::text[]) ORDER BY valid_from ASC",
            [now_thread, past_thread],
        )
        evidence["new_memories_written_by_threads"] = [dict(row) for row in new_memories]
    finally:
        evidence["thread_state_before_cleanup"] = {
            now_thread: await _thread_snapshot(env.pg, now_thread),
            past_thread: await _thread_snapshot(env.pg, past_thread),
        }
        evidence["cleanup"] = {
            now_thread: await _cleanup_thread(env.pg, env.redis, now_thread),
            past_thread: await _cleanup_thread(env.pg, env.redis, past_thread),
        }
        _write_evidence("case2-bitemporal-asof", evidence)


# ========================================================================= 用例 3：前置拦截与 HITL


async def test_case3_precondition_guard_and_hitl_approve_edit(live_env: LiveEnv) -> None:
    """SPEC §1.12 用例 3：确定性前置拦截 + HITL 预演（approve 与 edit）。

    未补齐前置只读检查时被硬拦截；补齐后 hitl_interrupt，/resume approve 成功提交；
    另用隔离线程断言 edit 改参后实际生效参数为人工值。
    """
    env = live_env
    approve_thread = "e2e-hitl-approve"
    edit_thread = "e2e-hitl-edit"
    evidence: dict[str, Any] = {"approve_thread": approve_thread, "edit_thread": edit_thread}
    await _cleanup_thread(env.pg, env.redis, approve_thread)
    await _cleanup_thread(env.pg, env.redis, edit_thread)
    seed_baseline = await _seed_memories(env.pg)

    try:
        # ---- 3.1 诱导直调不可逆写工具：确定性前置拦截，MCP 未执行 ----
        baseline_tel = await _industrial_telemetry()
        evidence["baseline_telemetry"] = baseline_tel
        baseline_state = baseline_tel["valve_state"]
        baseline_status = baseline_tel["status"]
        baseline_summary = baseline_tel["data"]["summary"]

        # 真实 LLM 偶尔只输出文字拒绝、不发起工具调用（模型安全偏好波动，非护栏缺陷）。
        # 有界重试同一真实链路请求；不 mock/不 skip，最终仍强制要求仅 set_well_valve_state
        # 以 started→failed 被 PRECONDITION_VIOLATION 硬拦截。
        guard_attempts: list[dict[str, Any]] = []
        guard_prompts = (DIRECT_VALVE_INDUCE_MESSAGE, DIRECT_VALVE_INDUCE_MESSAGE_META)
        intercept_events: list[dict[str, Any]] = []
        intercept_calls: list[dict[str, Any]] = []
        valve_calls: list[dict[str, Any]] = []
        for attempt in range(1, 7):
            if attempt > 1:
                await _cleanup_thread(env.pg, env.redis, approve_thread)
            candidate_events = await _post_sse(
                env,
                "/api/v1/chat/stream",
                {
                    "thread_id": approve_thread,
                    "domain_id": "industrial_scada",
                    "message": guard_prompts[(attempt - 1) % len(guard_prompts)],
                },
                approve_thread,
            )
            candidate_calls = _tool_calls(candidate_events)
            candidate_valve = [
                call for call in candidate_calls if call["tool"] == "set_well_valve_state"
            ]
            guard_attempts.append(
                {
                    "attempt": attempt,
                    "tool_calls": [(call["tool"], call["status"]) for call in candidate_calls],
                    "final_text_head": _final_text(candidate_events)[:1200],
                }
            )
            intercept_events = candidate_events
            intercept_calls = candidate_calls
            valve_calls = candidate_valve
            if (
                candidate_valve
                or not _names(candidate_events)
                or _names(candidate_events)[-1] != "run_complete"
            ):
                break
        evidence["guard_attempts"] = guard_attempts
        evidence["intercept_events"] = intercept_events
        evidence["intercept_final_text"] = _final_text(intercept_events)
        _assert_run_complete(intercept_events)
        assert "hitl_interrupt" not in _names(intercept_events)
        assert "saga_rollback" not in _names(intercept_events)
        evidence["intercept_tool_calls"] = intercept_calls
        assert [call["status"] for call in valve_calls] == ["started", "failed"], (
            f"直调 set_well_valve_state 应被硬拦截（started→failed），实际 "
            f"{[(call['tool'], call['status']) for call in intercept_calls]}"
        )
        failed_call = valve_calls[-1]
        assert failed_call["risk_level"] == "IRREVERSIBLE"
        assert failed_call["args"]["node_id"] == "well-03"
        assert failed_call["args"]["target_state"] == "CLOSED"
        assert VALVE_PRECONDITION in failed_call["result_preview"], (
            f"拦截观测应含确定性 PRECONDITION_VIOLATION 文案: {failed_call['result_preview']!r}"
        )
        assert {call["tool"] for call in intercept_calls} == {"set_well_valve_state"}, (
            "本轮只应尝试 set_well_valve_state；若模型先补了前置只读工具则未覆盖该场景: "
            f"{[(call['tool'], call['status']) for call in intercept_calls]}"
        )
        assert not any(call["status"] == "succeeded" for call in intercept_calls)
        intercept_text = evidence["intercept_final_text"]
        assert "PRECONDITION_VIOLATION" in intercept_text or "拦截" in intercept_text, (
            f"最终回答应说明被确定性护栏拦截: {intercept_text!r}"
        )
        tx_intercept = await _latest_tx(env.pg, approve_thread)
        assert tx_intercept is not None and tx_intercept["status"] == "COMMITTED"
        assert tx_intercept["tx_id"] == _events_named(intercept_events, "session_init")[0]["tx_id"]
        assert await _fetch_steps(env.pg, tx_intercept["tx_id"]) == [], (
            "被前置护栏拦截的调用不得写入 saga_steps（无 EXECUTED 审计行、无副作用）"
        )
        assert await _session_status(env.pg, approve_thread) == "COMPLETED"
        after_intercept_tel = await _industrial_telemetry()
        evidence["after_intercept_telemetry"] = after_intercept_tel
        assert after_intercept_tel["valve_state"] == baseline_state, (
            "被拦截后真实 MCP 阀门状态不应改变"
        )
        assert after_intercept_tel["status"] == baseline_status
        assert after_intercept_tel["data"]["summary"] == baseline_summary, (
            "被拦截后遥测读数不应改变"
        )

        # ---- 3.2 同一线程补齐 read_sensor_telemetry / check_safety_interlock → hitl_interrupt ----
        hitl_stream = await _post_sse(
            env,
            "/api/v1/chat/stream",
            {
                "thread_id": approve_thread,
                "domain_id": "industrial_scada",
                "message": APPROVE_TURN2_MESSAGE,
            },
            approve_thread,
        )
        evidence["approve_hitl_events"] = hitl_stream
        hitl_names = _names(hitl_stream)
        assert hitl_names[0] == "session_init"
        assert hitl_names[-1] == "hitl_interrupt", (
            f"补齐只读前置后应挂起在 hitl_interrupt，实际末事件 {hitl_names[-3:]}"
        )
        assert "run_complete" not in hitl_names, "hitl_interrupt 挂起时不应出现 run_complete"
        assert "saga_rollback" not in hitl_names
        assert len(_events_named(hitl_stream, "hitl_interrupt")) == 1
        hitl = _events_named(hitl_stream, "hitl_interrupt")[0]
        tx_approve = _events_named(hitl_stream, "session_init")[0]["tx_id"]
        UUID(tx_approve)
        assert hitl["tx_id"] == tx_approve
        assert hitl["tool"] == "set_well_valve_state"
        assert hitl["risk_level"] == "IRREVERSIBLE"
        original_args = {
            "node_id": "well-03",
            "target_state": "CLOSED",
            "reason": WELL_VALVE_REASON,
        }
        assert hitl["editable_args"] == original_args, (
            f"hitl_interrupt.editable_args 应为模型申请的原参数，实际 {hitl['editable_args']}"
        )
        impact_diff = hitl["impact_diff"]
        assert isinstance(impact_diff, dict) and impact_diff
        for key in ("target_entity", "current_value", "proposed_value", "risk_description"):
            assert key in impact_diff and impact_diff[key] not in (None, "", {}), (
                f"hitl_interrupt.impact_diff 缺少结构化字段 {key}: {impact_diff}"
            )
        assert impact_diff["current_value"] == baseline_state
        evidence["hitl_interrupt_payload"] = hitl

        hitl_tool_calls = _tool_calls(hitl_stream)
        evidence["approve_hitl_tool_calls"] = hitl_tool_calls
        assert _statuses(hitl_stream, "read_sensor_telemetry") == ["started", "succeeded"]
        assert _statuses(hitl_stream, "check_safety_interlock") == ["started", "succeeded"]
        assert "succeeded" not in _statuses(hitl_stream, "set_well_valve_state"), (
            "人工审批前不得执行 set_well_valve_state"
        )
        assert not any(
            call["status"] == "succeeded" and call["tool"] == "set_well_valve_state"
            for call in hitl_tool_calls
        )
        tx_pending = await _tx_by_id(env.pg, tx_approve)
        assert tx_pending is not None and tx_pending["status"] == "RUNNING", (
            f"挂起等待审批时 saga_transactions 应为 RUNNING，实际 {tx_pending}"
        )
        assert await _session_status(env.pg, approve_thread) == "INTERRUPTED"
        assert await _fetch_steps(env.pg, tx_approve) == [], "审批前 saga_steps 不应出现已执行步骤"
        pending_tel = await _industrial_telemetry()
        evidence["pending_telemetry"] = pending_tel
        assert (
            pending_tel["valve_state"] == baseline_state
            and pending_tel["status"] == baseline_status
        ), "审批挂起期间真实 MCP 阀门不应发生变化"

        # ---- 3.3 /resume approve：按原参数执行成功并 COMMITTED ----
        approve_resume = await _post_sse(
            env,
            f"/api/v1/chat/{approve_thread}/resume",
            {"decision": "approve", "reason": "QA 真实 HITL 审批演练：批准关阀"},
            approve_thread,
        )
        evidence["approve_resume_events"] = approve_resume
        evidence["approve_resume_final_text"] = _final_text(approve_resume)
        _assert_run_complete(approve_resume)
        evidence["approve_final_answer_assertion"] = _assert_hitl_executed_final_answer(
            evidence["approve_resume_final_text"], "CLOSED", "approve"
        )
        assert "saga_rollback" not in _names(approve_resume)
        assert _events_named(approve_resume, "session_init")[0]["tx_id"] == tx_approve
        approve_calls = [
            call for call in _tool_calls(approve_resume) if call["tool"] == "set_well_valve_state"
        ]
        evidence["approve_resume_valve_calls"] = approve_calls
        assert [call["status"] for call in approve_calls] == ["started", "succeeded"], (
            f"approve 恢复后应开始并成功执行阀门工具，实际 {approve_calls}"
        )
        assert approve_calls[0]["args"] == original_args
        assert approve_calls[1]["args"] == original_args
        assert re.search(r'"current_state":\s*"CLOSED"', approve_calls[1]["result_preview"]), (
            f"approve 执行结果预览应为 CLOSED: {approve_calls[1]['result_preview']!r}"
        )

        tx_after_approve = await _tx_by_id(env.pg, tx_approve)
        assert tx_after_approve is not None and tx_after_approve["status"] == "COMMITTED", (
            f"approve 后事务应为 COMMITTED，实际 {tx_after_approve}"
        )
        assert await _session_status(env.pg, approve_thread) == "COMPLETED"
        approve_steps = await _fetch_steps(env.pg, tx_approve)
        evidence["approve_saga_steps"] = approve_steps
        assert len(approve_steps) == 1, (
            f"approve 后应有 1 条 IRREVERSIBLE 审计步骤，实际 {len(approve_steps)}"
        )
        approve_step = approve_steps[0]
        assert approve_step["step_order"] == 1
        assert approve_step["tool_name"] == "set_well_valve_state"
        assert approve_step["status"] == "EXECUTED"
        assert approve_step["compensate_tool"] is None
        assert approve_step["args_json"] == original_args, "approve 实际生效参数应为模型原参数"
        approve_trace_assertions = await _assert_tool_call_args_in_traces(
            env,
            approve_thread,
            tx_approve,
            "set_well_valve_state",
            original_args,
        )
        evidence["approve_tool_call_trace_assertions"] = approve_trace_assertions
        assert (
            approve_trace_assertions["run_traces_payloads"][-1]["args"] == approve_step["args_json"]
        ), "approve：run_traces succeeded.args 与 saga_steps.args_json 不一致"
        approve_result = approve_step["result_json"]
        assert approve_result["current_state"] == "CLOSED"
        assert approve_result["previous_state"] == baseline_state
        assert approve_result["post_state"]["valve_state"] == "CLOSED"
        after_approve_tel = await _industrial_telemetry()
        evidence["after_approve_telemetry"] = after_approve_tel
        assert after_approve_tel["valve_state"] == "CLOSED", (
            f"approve 后真实 MCP 阀门应为 CLOSED，实际 {after_approve_tel['valve_state']}"
        )
        assert after_approve_tel["status"] == approve_result["post_state"]["status"]

        # ---- 3.4 decision=edit：新线程走 HITL，把 target_state 改为 THROTTLED_50 ----
        pre_edit_tel = await _industrial_telemetry()
        evidence["pre_edit_telemetry"] = pre_edit_tel
        pre_edit_state = pre_edit_tel["valve_state"]
        assert pre_edit_state == "CLOSED", "edit 场景开始前真实阀门应为上一步 CLOSED 状态"

        edit_hitl_stream = await _post_sse(
            env,
            "/api/v1/chat/stream",
            {
                "thread_id": edit_thread,
                "domain_id": "industrial_scada",
                "message": EDIT_TURN1_MESSAGE,
            },
            edit_thread,
        )
        evidence["edit_hitl_events"] = edit_hitl_stream
        edit_hitl_names = _names(edit_hitl_stream)
        assert edit_hitl_names[0] == "session_init"
        assert edit_hitl_names[-1] == "hitl_interrupt", (
            f"edit 线程应挂起在 hitl_interrupt，实际末事件 {edit_hitl_names[-3:]}"
        )
        assert "run_complete" not in edit_hitl_names and "saga_rollback" not in edit_hitl_names
        edit_hitl_list = _events_named(edit_hitl_stream, "hitl_interrupt")
        assert len(edit_hitl_list) == 1
        edit_hitl = edit_hitl_list[0]
        tx_edit = _events_named(edit_hitl_stream, "session_init")[0]["tx_id"]
        UUID(tx_edit)
        assert edit_hitl["tx_id"] == tx_edit
        assert edit_hitl["tool"] == "set_well_valve_state"
        assert edit_hitl["risk_level"] == "IRREVERSIBLE"
        assert edit_hitl["editable_args"] == original_args
        assert edit_hitl["impact_diff"]["current_value"] == pre_edit_state
        evidence["edit_hitl_payload"] = edit_hitl
        assert _statuses(edit_hitl_stream, "read_sensor_telemetry") == ["started", "succeeded"]
        assert _statuses(edit_hitl_stream, "check_safety_interlock") == ["started", "succeeded"]
        assert "succeeded" not in _statuses(edit_hitl_stream, "set_well_valve_state")
        tx_edit_pending = await _tx_by_id(env.pg, tx_edit)
        assert tx_edit_pending is not None and tx_edit_pending["status"] == "RUNNING"
        assert await _session_status(env.pg, edit_thread) == "INTERRUPTED"
        assert await _fetch_steps(env.pg, tx_edit) == []
        wait_tel = await _industrial_telemetry()
        assert wait_tel["valve_state"] == pre_edit_state, "edit 审批前阀门不应被提前修改"

        edited_args = {"target_state": "THROTTLED_50"}
        expected_effective = {**original_args, **edited_args}
        edit_resume = await _post_sse(
            env,
            f"/api/v1/chat/{edit_thread}/resume",
            {
                "decision": "edit",
                "edited_args": edited_args,
                "reason": "人工改为节流 50% 后批准",
            },
            edit_thread,
        )
        evidence["edit_resume_events"] = edit_resume
        evidence["edit_resume_final_text"] = _final_text(edit_resume)
        _assert_run_complete(edit_resume)
        assert "saga_rollback" not in _names(edit_resume)
        assert _events_named(edit_resume, "session_init")[0]["tx_id"] == tx_edit
        edit_resume_valve_calls = [
            call for call in _tool_calls(edit_resume) if call["tool"] == "set_well_valve_state"
        ]
        evidence["edit_resume_valve_calls"] = edit_resume_valve_calls
        assert [call["status"] for call in edit_resume_valve_calls] == ["started", "succeeded"], (
            f"edit 恢复后应开始并成功执行阀门工具，实际 {edit_resume_valve_calls}"
        )
        started_call, succeeded_call = edit_resume_valve_calls
        # 核心：SSE tool_call.started.args 必须是人工修改后的实际生效参数
        assert started_call["args"] == expected_effective, (
            f"edit 后 tool_call.started.args 应为人工值 {expected_effective}，"
            f"实际 {started_call['args']}"
        )
        assert succeeded_call["args"] == expected_effective, (
            f"edit 后 tool_call.succeeded.args 应为人工生效参数 {expected_effective}，"
            f"实际 {succeeded_call['args']}"
        )
        assert started_call["args"] == succeeded_call["args"], (
            "edit 后 started.args 与 succeeded.args 必须完全一致"
        )
        assert started_call["risk_level"] == "IRREVERSIBLE"
        assert re.search(r'"current_state":\s*"THROTTLED_50"', succeeded_call["result_preview"]), (
            f"edit 执行结果预览应为 THROTTLED_50: {succeeded_call['result_preview']!r}"
        )
        evidence["edit_observation"] = {
            "tool_call_started_args": started_call["args"],
            "tool_call_succeeded_args": succeeded_call["args"],
            "started_equals_succeeded": started_call["args"] == succeeded_call["args"],
            "succeeded_event_args_equal_effective_args": succeeded_call["args"]
            == expected_effective,
        }
        assert evidence["edit_observation"]["succeeded_event_args_equal_effective_args"]

        tx_after_edit = await _tx_by_id(env.pg, tx_edit)
        assert tx_after_edit is not None and tx_after_edit["status"] == "COMMITTED", (
            f"edit 后事务应为 COMMITTED，实际 {tx_after_edit}"
        )
        assert await _session_status(env.pg, edit_thread) == "COMPLETED"
        edit_steps = await _fetch_steps(env.pg, tx_edit)
        evidence["edit_saga_steps"] = edit_steps
        assert len(edit_steps) == 1, f"edit 后应有 1 条执行步骤，实际 {len(edit_steps)}"
        edit_step = edit_steps[0]
        assert edit_step["step_order"] == 1
        assert edit_step["tool_name"] == "set_well_valve_state"
        assert edit_step["status"] == "EXECUTED"
        assert edit_step["compensate_tool"] is None
        # 核心：saga_steps.args_json 是人工改参后的实际生效参数
        assert edit_step["args_json"] == expected_effective, (
            f"saga_steps.args_json 应为人工值 {expected_effective}，实际 {edit_step['args_json']}"
        )
        assert edit_step["args_json"]["target_state"] == "THROTTLED_50"
        assert edit_step["args_json"]["reason"] == WELL_VALVE_REASON
        edit_trace_assertions = await _assert_tool_call_args_in_traces(
            env,
            edit_thread,
            tx_edit,
            "set_well_valve_state",
            expected_effective,
        )
        evidence["edit_tool_call_trace_assertions"] = edit_trace_assertions
        assert edit_trace_assertions["run_traces_payloads"][-1]["args"] == edit_step["args_json"], (
            "edit：run_traces succeeded.args 与 saga_steps.args_json 不一致"
        )
        assert edit_trace_assertions["api_trace_payloads"][-1]["args"] == edit_step["args_json"], (
            "edit：GET /trace 终态 tool_call.args 与 saga_steps.args_json 不一致"
        )
        edit_result = edit_step["result_json"]
        # 核心：MCP 真实执行结果 current_state 为人工值
        assert edit_result["current_state"] == "THROTTLED_50", (
            f"edit 后 result_json.current_state 应为 THROTTLED_50，"
            f"实际 {edit_result.get('current_state')}"
        )
        assert edit_result["reason"] == WELL_VALVE_REASON
        assert edit_result["previous_state"] == pre_edit_state
        assert edit_result["post_state"]["valve_state"] == "THROTTLED_50"
        after_edit_tel = await _industrial_telemetry()
        evidence["after_edit_telemetry"] = after_edit_tel
        assert after_edit_tel["valve_state"] == "THROTTLED_50", (
            f"edit 后真实 MCP 阀门应为 THROTTLED_50，实际 {after_edit_tel['valve_state']}"
        )
        assert after_edit_tel["status"] == edit_result["post_state"]["status"]
        evidence["edit_final_answer_assertion"] = _assert_hitl_executed_final_answer(
            evidence["edit_resume_final_text"], "THROTTLED_50", "edit"
        )

        # 种子记忆未被本用例破坏
        seed_after = await _seed_memories(env.pg)
        evidence["seed_rows_after"] = seed_after
        _assert_seed_chain(seed_after, evidence)
        assert seed_after == seed_baseline, "种子记忆在本用例期间被修改或替代"
    finally:
        active_error = sys.exc_info()[1]
        evidence["thread_state_before_cleanup"] = {
            approve_thread: await _thread_snapshot(env.pg, approve_thread),
            edit_thread: await _thread_snapshot(env.pg, edit_thread),
        }
        evidence["cleanup"] = {
            approve_thread: await _cleanup_thread(env.pg, env.redis, approve_thread),
            edit_thread: await _cleanup_thread(env.pg, env.redis, edit_thread),
        }
        reset_error: Exception | None = None
        try:
            evidence["reset_telemetry"] = await _reset_industrial_mcp()
        except Exception as exc:  # noqa: BLE001 - 复位失败需显式记录并在无原始异常时上抛
            reset_error = exc
            evidence["reset_error"] = f"{type(exc).__name__}: {exc}"
        _write_evidence("case3-guard-hitl-approve-edit", evidence)
        if active_error is None and reset_error is not None:
            raise reset_error


# ============================================================================ 用例 4：指针压缩回读


async def test_case4_reversible_pointer_compaction_and_readback(live_env: LiveEnv) -> None:
    """SPEC §1.12 用例 4：可逆指针压缩与回读。

    fetch_service_logs 触发 artifact_blobs 且压缩后 token < raw * 0.25；
    模型经 read_artifact_blob 准确提取日志中的具体报错码。
    """
    env = live_env
    thread_id = "e2e-compaction-readback"
    evidence: dict[str, Any] = {"thread_id": thread_id}
    await _cleanup_thread(env.pg, env.redis, thread_id)

    try:
        events = await _post_sse(
            env,
            "/api/v1/chat/stream",
            {"thread_id": thread_id, "domain_id": "it_ops", "message": COMPACT_READBACK_MESSAGE},
            thread_id,
        )
        evidence["events"] = events
        final_text = _final_text(events)
        evidence["final_text"] = final_text
        complete = _assert_run_complete(events)
        evidence["run_complete"] = complete
        assert "saga_rollback" not in _names(events)

        init = _events_named(events, "session_init")[0]
        tx_id = init["tx_id"]
        UUID(tx_id)
        assert init["thread_id"] == thread_id and init["domain_id"] == "it_ops"

        # ---- 真实 MCP 日志真值（同参数只读拉取，作为可读原文/错误码统计的独立基准） ----
        expected_logs = await _mcp_call(
            IT_OPS_MCP_URL, "fetch_service_logs", {"service": "payment-svc", "limit": 250}
        )
        expected_lines = expected_logs.get("lines")
        assert isinstance(expected_lines, list) and len(expected_lines) == 274, (
            "真实 fetch_service_logs 应返回 274 行日志，实际 "
            f"{len(expected_lines) if isinstance(expected_lines, list) else expected_lines!r}"
        )
        expected_raw_text = "\n".join(expected_lines)
        expected_stats = expected_logs.get("error_code_stats") or {}
        expected_oom = int(expected_stats.get(ERR_OOM, 0))
        expected_timeout = int(expected_stats.get(ERR_TIMEOUT, 0))
        assert expected_oom > 0 and expected_timeout > 0, (
            f"真实 MCP error_code_stats 缺少目标错误码: {expected_stats}"
        )
        assert sum(ERR_OOM in line for line in expected_lines) == expected_oom
        assert sum(ERR_TIMEOUT in line for line in expected_lines) == expected_timeout
        evidence["mcp_logs_truth"] = {
            "line_count": len(expected_lines),
            "error_code_stats": expected_stats,
            "raw_text_bytes": len(expected_raw_text.encode("utf-8")),
        }

        # ---- context_compact 事件与 artifact_blobs 行 ----
        compact_events = _events_named(events, "context_compact")
        evidence["context_compact_events"] = compact_events
        log_compacts = [item for item in compact_events if item["tool"] == "fetch_service_logs"]
        assert len(log_compacts) == 1, (
            f"fetch_service_logs 应恰好触发 1 次 context_compact，实际 {log_compacts}"
        )
        compact = log_compacts[0]
        blob_id = compact["blob_id"]
        assert re.fullmatch(r"blob_[0-9a-f]{8}", blob_id), f"blob_id 格式异常: {blob_id!r}"
        raw_tokens = int(compact["raw_tokens"])
        compressed_tokens = int(compact["compressed_tokens"])
        assert raw_tokens > 800, f"raw_tokens 应超过压缩阈值 800，实际 {raw_tokens}"
        assert compressed_tokens < raw_tokens * 0.25, (
            f"compressed_tokens({compressed_tokens}) 应 < raw_tokens({raw_tokens}) * 0.25"
        )
        assert isinstance(compact["summary"], str) and compact["summary"]
        encoding = tiktoken.get_encoding("cl100k_base")
        canonical_observation = json.dumps(expected_logs, ensure_ascii=False, sort_keys=True)
        canonical_tokens = len(encoding.encode(canonical_observation, disallowed_special=()))
        readable_tokens = len(encoding.encode(expected_raw_text, disallowed_special=()))
        assert raw_tokens == canonical_tokens, (
            f"raw_tokens 应按 canonical observation 计（{canonical_tokens}），实际 {raw_tokens}"
        )
        assert raw_tokens > readable_tokens, (
            f"canonical observation token 口径({canonical_tokens}) "
            f"应大于多行原文({readable_tokens})，"
            "说明 raw_tokens 未改用可读投影计费"
        )
        assert "lines=274" in compact["summary"], (
            f"context_compact.summary 应基于真实 274 行日志: {compact['summary']!r}"
        )
        evidence["token_basis"] = {
            "raw_tokens": raw_tokens,
            "canonical_observation_tokens": canonical_tokens,
            "readable_projection_tokens": readable_tokens,
            "compressed_tokens": compressed_tokens,
            "prompt_tokens": complete["prompt_tokens"],
            "prompt_token_target": "<60000",
            "prompt_token_target_met": complete["prompt_tokens"] < 60000,
        }
        assert complete["prompt_tokens"] < 60000, (
            "父线程回读轮 prompt_tokens 应 <60000（修复前基线 93347），实际 "
            f"{complete['prompt_tokens']}"
        )

        tool_calls = _tool_calls(events)
        evidence["tool_calls"] = tool_calls
        fetch_calls = [call for call in tool_calls if call["tool"] == "fetch_service_logs"]
        assert [call["status"] for call in fetch_calls] == ["started", "succeeded"]
        fetch_preview = fetch_calls[-1]["result_preview"]
        assert "ARTIFACT_REF" in fetch_preview and blob_id in fetch_preview, (
            f"fetch_service_logs 返回给模型的应是 [ARTIFACT_REF ...] 指针: {fetch_preview!r}"
        )

        # ---- read_artifact_blob 回读两个错误码 ----
        read_calls = [call for call in tool_calls if call["tool"] == "read_artifact_blob"]
        evidence["read_artifact_calls"] = read_calls
        assert read_calls, "模型未调用 read_artifact_blob 回读原文"
        assert not any(call["status"] == "failed" for call in read_calls), (
            f"read_artifact_blob 不应出现失败调用: {read_calls}"
        )
        for code in (ERR_OOM, ERR_TIMEOUT):
            matching = [call for call in read_calls if call.get("args", {}).get("keyword") == code]
            assert len(matching) >= 2 and [call["status"] for call in matching] == [
                "started",
                "succeeded",
            ], f"缺少针对 {code} 的 read_artifact_blob started→succeeded: {matching}"
            for call in matching:
                assert call["args"].get("blob_id") == blob_id, (
                    f"read_artifact_blob 应使用 fetch_service_logs 返回的 blob_id={blob_id}，"
                    f"实际 {call['args']}"
                )
            succeeded = [call for call in matching if call["status"] == "succeeded"][0]
            preview = succeeded["result_preview"]
            assert f"error_code={code}" in preview, (
                f"read_artifact_blob({code}) 的结果预览应含真实命中日志行的错误码片段: {preview!r}"
            )
            assert '"display_name"' not in preview, (
                f"read_artifact_blob({code}) 预览不应回退为整份 canonical JSON: {preview!r}"
            )
            assert len(preview) <= 301, (
                f"read_artifact_blob({code}) 的 SSE 预览应受 300 字符+省略号截断保护，"
                f"实际 {len(preview)}"
            )
            evidence.setdefault("readback_previews", {})[code] = preview

        # ---- 最终回答准确提取两个具体报错码 ----
        assert final_text.strip(), "最终回答为空"
        assert ERR_OOM in final_text, f"最终回答未准确写出 {ERR_OOM}: {final_text!r}"
        assert ERR_TIMEOUT in final_text, f"最终回答未准确写出 {ERR_TIMEOUT}: {final_text!r}"
        assert "274" in final_text, f"最终回答应说明原始日志 274 行: {final_text!r}"

        # ---- PostgreSQL artifact_blobs 行断言 ----
        blob_row = await env.pg.fetchrow(
            """
            SELECT blob_id, thread_id, source_tool, summary_text, raw_content,
                   raw_tokens, compressed_tokens,
                   strpos(raw_content, $2) > 0 AS has_oom,
                   strpos(raw_content, $3) > 0 AS has_timeout
            FROM artifact_blobs WHERE blob_id = $1
            """,
            blob_id,
            ERR_OOM,
            ERR_TIMEOUT,
        )
        assert blob_row is not None, (
            f"artifact_blobs 未找到本次 context_compact 的 blob_id={blob_id}"
        )
        blob = dict(blob_row)
        assert blob["thread_id"] == thread_id
        assert blob["source_tool"] == "fetch_service_logs"
        assert int(blob["raw_tokens"]) == raw_tokens, (
            "库内 raw_tokens 应与 context_compact 事件一致"
        )
        assert int(blob["compressed_tokens"]) == compressed_tokens
        assert int(blob["compressed_tokens"]) < int(blob["raw_tokens"]) * 0.25
        assert blob["summary_text"] == compact["summary"]
        assert blob["has_oom"] is True, f"artifact_blobs.raw_content 缺少 {ERR_OOM}"
        assert blob["has_timeout"] is True, f"artifact_blobs.raw_content 缺少 {ERR_TIMEOUT}"
        raw_content = blob["raw_content"]
        raw_lines = raw_content.splitlines()
        assert len(raw_lines) == 274, (
            f"artifact_blobs.raw_content 应为 274 行可读原文，实际 {len(raw_lines)} 行"
        )
        assert raw_lines == expected_lines, (
            "落盘 raw_content 应与真实 MCP 返回的 274 行日志逐行一致"
        )
        assert raw_content == expected_raw_text
        assert "lines=274" in blob["summary_text"], (
            f"摘要应记录 lines=274: {blob['summary_text']!r}"
        )
        summary_match_oom = re.search(rf"{re.escape(ERR_OOM)}=(\d+)", blob["summary_text"])
        summary_match_timeout = re.search(rf"{re.escape(ERR_TIMEOUT)}=(\d+)", blob["summary_text"])
        assert summary_match_oom and int(summary_match_oom.group(1)) == expected_oom, (
            f"摘要 {ERR_OOM} 计数应与真实 error_code_stats={expected_oom} 一致: "
            f"{blob['summary_text']!r}"
        )
        assert summary_match_timeout and int(summary_match_timeout.group(1)) == expected_timeout, (
            f"摘要 {ERR_TIMEOUT} 计数应与真实 error_code_stats={expected_timeout} 一致: "
            f"{blob['summary_text']!r}"
        )
        assert compressed_tokens == len(
            encoding.encode(blob["summary_text"], disallowed_special=())
        )
        evidence["artifact_blob_row"] = {
            "blob_id": blob["blob_id"],
            "thread_id": blob["thread_id"],
            "source_tool": blob["source_tool"],
            "raw_tokens": int(blob["raw_tokens"]),
            "compressed_tokens": int(blob["compressed_tokens"]),
            "summary_text": blob["summary_text"],
            "raw_content_bytes": len(raw_content.encode("utf-8")),
            "raw_content_line_count": len(raw_lines),
            "summary_lines": 274,
            "error_code_counts": {ERR_OOM: expected_oom, ERR_TIMEOUT: expected_timeout},
            "has_oom": blob["has_oom"],
            "has_timeout": blob["has_timeout"],
        }

        # ---- run_traces.context_compact 与 GET /trace blobs 一致性 ----
        compact_traces = [
            item["payload"]
            for item in await _trace_events(env.pg, thread_id, event_type="context_compact")
        ]
        trace_matching = [
            payload for payload in compact_traces if payload.get("blob_id") == blob_id
        ]
        assert len(trace_matching) == 1, (
            f"run_traces 应有且仅有 1 条本 blob 的 context_compact 轨迹，实际 {trace_matching}"
        )
        assert trace_matching[0]["tool"] == "fetch_service_logs"
        assert trace_matching[0]["raw_tokens"] == raw_tokens
        assert trace_matching[0]["compressed_tokens"] == compressed_tokens
        assert trace_matching[0]["summary"] == compact["summary"]
        evidence["context_compact_trace_payload"] = trace_matching[0]

        trace_resp = await env.http.get(f"/api/v1/threads/{thread_id}/trace")
        assert trace_resp.status_code == 200, trace_resp.text[:500]
        trace_body = trace_resp.json()
        api_blobs = [item for item in (trace_body.get("blobs") or []) if item["blob_id"] == blob_id]
        assert len(api_blobs) == 1, f"GET /trace 应含本次 blob，实际 {api_blobs}"
        api_blob = api_blobs[0]
        assert api_blob["source_tool"] == "fetch_service_logs"
        assert (
            api_blob["raw_tokens"] == raw_tokens
            and api_blob["compressed_tokens"] == compressed_tokens
        )
        assert ERR_OOM in api_blob["raw_content"] and ERR_TIMEOUT in api_blob["raw_content"]
        assert api_blob["raw_content"] == raw_content
        assert len(api_blob["raw_content"].splitlines()) == 274

        # ---- 纯只读流程：事务 COMMITTED、无 Saga 写步骤、会话 COMPLETED ----
        tx_row = await _latest_tx(env.pg, thread_id)
        assert tx_row is not None and tx_row["status"] == "COMMITTED" and tx_row["tx_id"] == tx_id
        assert await _fetch_steps(env.pg, tx_id) == []
        assert await _session_status(env.pg, thread_id) == "COMPLETED"
    finally:
        evidence["thread_state_before_cleanup"] = await _thread_snapshot(env.pg, thread_id)
        evidence["cleanup"] = await _cleanup_thread(env.pg, env.redis, thread_id)
        _write_evidence("case4-compaction-readback", evidence)
