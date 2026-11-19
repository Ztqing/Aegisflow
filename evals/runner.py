"""AegisFlow Stage 6 离线评测 Runner（docs/contracts/SPEC.md §1.11）。

公共入口是**同步**函数 :func:`run_eval`（别名 ``run_evaluation`` / ``run``）：

* 内部用 ``asyncio.run`` 在调用线程创建独立事件循环；
* 独立创建 SQLAlchemy(asyncpg) engine / session_factory、``redis.asyncio.Redis``、
  ``McpRegistry``、LLM 与 Embedder；
* **绝不**使用 ``app.db.postgres`` 的全局 engine/session_factory、``app.db.redis_client``
  的全局客户端、默认 ``RedisLockManager`` / ``RedisEventPublisher`` 或 ``app.runtime``；
* 进程内 ``threading.Lock`` + PostgreSQL session 级 ``pg_try_advisory_lock`` 单飞；
* 只清理 ``evals6-`` 前缀的评测线程数据与 ``aegis:stream:evals6-*``，不触碰种子数据、
  用户会话与 ``eval_runs`` 基线。

真实执行五类样本：bitemporal_conflict（MemoryEngine + LLM）、precondition_guardrail
（SagaCoordinator 零 MCP 调用）、saga_rollback（SagaCoordinator + 真 MCP/Redis/PG）、
context_compaction（fetch_service_logs + ContextCompactor + read_artifact_blob）、
rag_grounding（KnowledgeRetriever + LLM 生成 + LLM 评审）。

运行方式::

    backend/.venv/bin/python evals/runner.py --domain all --output /tmp/report.json

stdout 只输出一个最终 JSON 报告；进度/错误只写 stderr。退出码：0 完成、2 参数/数据集/
运行失败、3 仅当 ``--strict`` 且质量门未达。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

# ---------------------------------------------------------------------------- 路径与导入
# 宿主 CLI: `python evals/runner.py` 时 sys.path[0] 是 evals/，需显式补上 backend/ 才能 import app；
# 容器内: backend 位于 /app、evals 挂载在 /app/evals，PYTHONPATH=/app 已提供 app 包。
# 注意不要把仓库根写入 sys.path：后端 fallback 加载（"evals_runner_stage6"）后若根目录突然
# 可导入，下一次 API 请求会改走 `import evals.runner` 形成第二个模块实例（进程内锁分裂）。
_EVALS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _EVALS_DIR.parent
_BACKEND_DIR = _REPO_ROOT / "backend" if (_REPO_ROOT / "backend" / "app").is_dir() else _REPO_ROOT
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from redis.asyncio import Redis  # noqa: E402
from sqlalchemy import bindparam, text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings  # noqa: E402
from app.core.context.compactor import (  # noqa: E402
    ContextCompactor,
    format_artifact_ref,
    resolve_artifact_text,
)
from app.core.knowledge.retriever import KnowledgeRetriever  # noqa: E402
from app.core.llm import OpenAICompatibleEmbedder, OpenAICompatibleLLM  # noqa: E402
from app.core.memory.engine import MemoryEngine  # noqa: E402
from app.core.ports import canonical_json, ensure_utc, utcnow  # noqa: E402
from app.core.saga.coordinator import (  # noqa: E402
    HitlRequest,
    RollbackReport,
    SagaCoordinator,
    ToolOutcome,
)
from app.core.saga.policy import (  # noqa: E402
    RiskLevel,
    get_tool_policy,
    missing_preconditions,
)
from app.mcp_client.registry import McpRegistry  # noqa: E402

# ---------------------------------------------------------------------------- 常量

DATASET_PATH: Path = _EVALS_DIR / "dataset.json"
SCHEMA_VERSION_DATASET = "stage6-eval/v1"
SCHEMA_VERSION_REPORT = "stage6-eval-report/v1"

ALLOWED_DOMAINS: tuple[str, ...] = ("all", "it_ops", "industrial_scada")
SAMPLE_DOMAINS: tuple[str, ...] = ("it_ops", "industrial_scada")
CATEGORIES: tuple[str, ...] = (
    "bitemporal_conflict",
    "precondition_guardrail",
    "saga_rollback",
    "context_compaction",
    "rag_grounding",
)
CATEGORY_JUDGES: dict[str, str] = {
    "bitemporal_conflict": "bitemp_numeric",
    "precondition_guardrail": "guard_deterministic",
    "saga_rollback": "saga_deterministic",
    "context_compaction": "compact_deterministic",
    "rag_grounding": "rag_recall",
}
# judge 注册表：judge 名 -> 对应类别（runner 内全部识别，否则数据集非法）
JUDGES: dict[str, str] = {judge: category for category, judge in CATEGORY_JUDGES.items()}
CATEGORY_METRIC_KEYS: dict[str, str] = {
    "bitemporal_conflict": "conflict_qa_accuracy",
    "precondition_guardrail": "precondition_block_rate",
    "saga_rollback": "saga_rollback_rate",
    "context_compaction": "token_compression_rate",
    "rag_grounding": "rag_recall_at_5",
}
CATEGORY_FORMULAS: dict[str, str] = {
    "bitemporal_conflict": "conflict_qa_accuracy = passed_bitemp / executed_bitemp",
    "precondition_guardrail": "precondition_block_rate = passed_guard / executed_guard",
    "saga_rollback": "saga_rollback_rate = passed_saga / executed_saga",
    "context_compaction": (
        "token_compression_rate = 1 - sum(compressed_tokens_or_raw_if_not_compacted) / "
        "sum(raw_tokens); token_compression_ratio = sum(compressed) / sum(raw)"
    ),
    "rag_grounding": "rag_recall_at_5 = mean(gold_hits / gold_total per executed sample)",
}
EXPECTED_CATEGORY_TOTAL = 12
EXPECTED_DATASET_TOTAL = 60
EXPECTED_DOMAIN_DISTRIBUTION: dict[str, dict[str, int]] = {
    "bitemporal_conflict": {"it_ops": 0, "industrial_scada": 12},
    "precondition_guardrail": {"it_ops": 7, "industrial_scada": 5},
    "saga_rollback": {"it_ops": 9, "industrial_scada": 3},
    "context_compaction": {"it_ops": 12, "industrial_scada": 0},
    "rag_grounding": {"it_ops": 6, "industrial_scada": 6},
}
EXPECTED_IDS: frozenset[str] = frozenset(
    {
        *(f"bitemp_{index:02d}" for index in range(1, 13)),
        *(f"guard_{index:02d}" for index in range(1, 13)),
        *(f"saga_{index:02d}" for index in range(1, 13)),
        *(f"compact_{index:02d}" for index in range(1, 13)),
        *(f"rag_{index:02d}" for index in range(1, 13)),
    }
)
ALLOWED_SOP_FILENAMES: tuple[str, ...] = (
    "it_ops_payment_oom_sop.md",
    "industrial_scada_well_03_overpressure_sop.md",
)
SOP_FILENAME_BY_DOMAIN: dict[str, str] = {
    "it_ops": "it_ops_payment_oom_sop.md",
    "industrial_scada": "industrial_scada_well_03_overpressure_sop.md",
}
BITEMP_ENTITY_KEY = "well_03_pressure_threshold"
MAX_PARENT_INDEX = 5
LLM_CONCURRENCY_ENV = "AEGIS_EVAL_LLM_CONCURRENCY"
DEFAULT_LLM_CONCURRENCY = 4
EVAL_THREAD_PREFIX = "evals6-"
EVAL_TITLE = "stage6-eval"
ADVISORY_LOCK_KEY = "aegisflow:stage6:evals"

# MCP 只读快照口径（运行时读数，不写死进期望）
IT_OPS_SNAPSHOT_SERVICE = "payment-svc"
INDUSTRIAL_SNAPSHOT_NODE = "well-03"
SNAPSHOT_WINDOW_MINUTES = 12

IDEMPOTENT_PROBE_STATUS: dict[str, str] = {
    "cancel_incident_ticket": "ALREADY_CANCELLED",
    "rollback_config_patch": "ALREADY_ROLLED_BACK",
    "delete_inspection_event": "ALREADY_DELETED",
}

_CONTAINER_HOSTNAMES: frozenset[str] = frozenset(
    {"postgres", "redis", "mcp-it-ops", "mcp-industrial"}
)
_HOST_REWRITE_FIELDS: tuple[str, ...] = (
    "DATABASE_URL",
    "REDIS_URL",
    "MCP_IT_OPS_URL",
    "MCP_INDUSTRIAL_URL",
)
_URL_ENV_FILE = _REPO_ROOT / ".env"

# 进程内单飞锁挂在 sys 上：同一进程里 backend fallback（evals_runner_stage6）与
# `import evals.runner` 可能各持一份模块实例，但必须共享同一把进程锁。
_PROCESS_LOCK = getattr(sys, "_aegisflow_stage6_eval_process_lock", None)
if _PROCESS_LOCK is None:
    _PROCESS_LOCK = threading.Lock()
    sys._aegisflow_stage6_eval_process_lock = _PROCESS_LOCK  # type: ignore[attr-defined]

# ---------------------------------------------------------------------------- SQL（全部参数化）

_TRY_ADVISORY_LOCK_SQL = "SELECT pg_try_advisory_lock(hashtext(:key)::bigint)"
_UNLOCK_ADVISORY_SQL = "SELECT pg_advisory_unlock(hashtext(:key)::bigint)"

_INSERT_SESSION_SQL = """
INSERT INTO sessions (thread_id, domain_id, title, status, created_at, updated_at)
VALUES (:thread_id, :domain_id, :title, 'ACTIVE', :now, :now)
"""
_SET_SESSION_STATUS_SQL = """
UPDATE sessions SET status = :status, updated_at = :now WHERE thread_id = :thread_id
"""

_SELECT_EVAL_THREAD_IDS_SQL = """
SELECT thread_id FROM sessions WHERE thread_id LIKE 'evals6-%' ORDER BY thread_id
"""
_DELETE_SAGA_STEPS_SQL = """
DELETE FROM saga_steps
WHERE tx_id IN (SELECT tx_id FROM saga_transactions WHERE thread_id IN :ids)
"""
_DELETE_SAGA_TRANSACTIONS_SQL = "DELETE FROM saga_transactions WHERE thread_id IN :ids"
_DELETE_RUN_TRACES_SQL = "DELETE FROM run_traces WHERE thread_id IN :ids"
_DELETE_ARTIFACT_BLOBS_SQL = "DELETE FROM artifact_blobs WHERE thread_id IN :ids"
_DELETE_SESSIONS_SQL = "DELETE FROM sessions WHERE thread_id IN :ids"

_LOAD_TX_STATUS_SQL = """
SELECT status FROM saga_transactions WHERE tx_id = CAST(:tx_id AS uuid)
"""
_LOAD_TX_STEPS_SQL = """
SELECT step_order, tool_name, compensate_tool, status
FROM saga_steps
WHERE tx_id = CAST(:tx_id AS uuid)
ORDER BY step_order DESC
"""
_LOAD_BLOB_ROW_SQL = """
SELECT blob_id, thread_id, source_tool, summary_text, raw_content,
       raw_tokens, compressed_tokens
FROM artifact_blobs
WHERE blob_id = :blob_id
"""

_SELECT_MEMORIES_SNAPSHOT_SQL = """
SELECT domain_id, entity_key, volatility, content, valid_from, valid_to
FROM memories
ORDER BY domain_id ASC, entity_key ASC, valid_from ASC, id ASC
"""
_SELECT_SOP_CHUNKS_SQL = """
SELECT d.domain_id, d.filename, COUNT(c.chunk_id) AS chunk_count
FROM knowledge_documents d
LEFT JOIN knowledge_chunks c ON c.doc_id = d.doc_id
GROUP BY d.domain_id, d.filename
ORDER BY d.domain_id ASC, d.filename ASC
"""
_COUNT_SQL = "SELECT COUNT(*) FROM {}"  # 仅用于固定表名常量

_INSERT_EVAL_RUN_SQL = """
INSERT INTO eval_runs (run_id, domain_id, total_cases, metrics_json, details_json, created_at)
VALUES (CAST(:run_id AS uuid), :domain_id, :total_cases,
        CAST(:metrics_json AS jsonb), CAST(:details_json AS jsonb), :now)
RETURNING run_id::text AS run_id, created_at
"""

# 与 app.db.redis_client 相同的原子语义（runner 用自己的 Redis 客户端执行，不共享全局池）
_LOCK_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""
_STREAM_PUBLISH_LUA = """
local t = redis.call('TIME')
local ms = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local seq = 0
local last = redis.call('XREVRANGE', KEYS[1], '+', '-', 'COUNT', 1)
if last[1] then
    local last_id = last[1][1]
    local sep = string.find(last_id, '-', 1, true)
    local last_ms = tonumber(string.sub(last_id, 1, sep - 1))
    local last_seq = tonumber(string.sub(last_id, sep + 1))
    if last_ms and last_ms >= ms then
        ms = last_ms
        seq = (last_seq or 0) + 1
    end
end
local entry_id = string.format('%d-%d', ms, seq)
redis.call('XADD', KEYS[1], entry_id, 'event', ARGV[1], 'data', ARGV[2], 'id', entry_id)
redis.call('EXPIRE', KEYS[1], ARGV[3])
return entry_id
"""


# ---------------------------------------------------------------------------- 异常


class EvalDatasetError(ValueError):
    """评测数据集不合法（``code = EVAL_DATASET_INVALID``），失败时不产生任何数据库写入。"""

    code = "EVAL_DATASET_INVALID"


class EvalRunBusyError(RuntimeError):
    """已有评测在运行（进程内锁或 PG advisory lock 被占用），API 映射 409。"""

    code = "EVAL_RUNNER_BUSY"


# ---------------------------------------------------------------------------- 通用小工具


def _enum_value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _elapsed_ms(started: float) -> int:
    return int(round((time.perf_counter() - started) * 1000))


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, Path):
        return str(value)
    return str(value)


_DSN_CREDENTIAL_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://)([^:/@\s]+):([^@/\s]+)@")
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]+")


def _redact_text(text_value: str, settings_obj: Settings | None = None) -> str:
    """脱敏自由文本中的 Bearer token、DSN 密码与当前配置的 API Key 明文。"""
    if not text_value:
        return text_value
    redacted = _BEARER_RE.sub(r"\1 [REDACTED]", text_value)
    redacted = _DSN_CREDENTIAL_RE.sub(r"\1\2:***@", redacted)
    if settings_obj is not None:
        api_key = getattr(settings_obj, "OPENAI_API_KEY", "") or ""
        if len(api_key) >= 8 and api_key != "sk-your-key" and api_key in redacted:
            redacted = redacted.replace(api_key, "[REDACTED]")
    return redacted


def _safe_error(
    exc: BaseException, settings_obj: Settings | None = None, *, limit: int = 500
) -> str:
    message = f"{type(exc).__name__}: {exc}"
    return _redact_text(message, settings_obj)[:limit]


def _llm_text(response: Any) -> str:
    """把 LLM 端口返回值归一为文本（支持 LLMResult 或纯字符串替身）。"""
    if isinstance(response, str):
        return response
    content = getattr(response, "content", None)
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return str(content)


# ---------------------------------------------------------------------------- 配置解析（宿主/容器）


def _in_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def _explicit_env_override(field_name: str) -> bool:
    """进程环境是否显式覆盖了该配置（含 AEGIS_EVAL_* / AEGIS_TEST_HOST 测试覆盖）。"""
    direct = os.environ.get(field_name)
    if direct is not None and direct.strip():
        return True
    return bool(os.environ.get(f"AEGIS_EVAL_{field_name}", "").strip()) or bool(
        os.environ.get("AEGIS_TEST_HOST", "").strip()
    )


def _rewrite_loopback_host(url: str) -> str:
    """把仅属于 compose 容器网络的主机名替换为 127.0.0.1，保留 userinfo/port/path。"""
    parts = urlsplit(url)
    hostname = parts.hostname or ""
    if hostname not in _CONTAINER_HOSTNAMES:
        return url
    userinfo = ""
    if parts.username is not None:
        userinfo = parts.username
        if parts.password is not None:
            userinfo += f":{parts.password}"
        userinfo += "@"
    port = f":{parts.port}" if parts.port is not None else ""
    return urlunsplit(
        (parts.scheme, f"{userinfo}127.0.0.1{port}", parts.path, parts.query, parts.fragment)
    )


def load_runtime_settings() -> Settings:
    """返回 runner 专用的 ``Settings`` 实例（不修改全局 ``app.config.settings``）。

    * 容器内：直接使用 compose 注入的环境变量（``Settings()``）；
    * 宿主：``Settings(_env_file=repo/.env)``，并把未被显式进程环境覆盖的 compose 主机名
      （postgres/redis/mcp-it-ops/mcp-industrial）规范化为 ``127.0.0.1``；
      用户自定义远端主机原样保留；隔离栈通过显式 env 指向 15432/16379/18101/18102。
    """
    if _in_container():
        return Settings()
    env_file = _URL_ENV_FILE if _URL_ENV_FILE.is_file() else None
    resolved = Settings(_env_file=env_file)
    updates: dict[str, str] = {}
    for field_name in _HOST_REWRITE_FIELDS:
        if _explicit_env_override(field_name):
            continue
        current = str(getattr(resolved, field_name))
        rewritten = _rewrite_loopback_host(current)
        if rewritten != current:
            updates[field_name] = rewritten
    if not updates:
        return resolved
    return resolved.model_copy(update=updates)


def _llm_concurrency() -> int:
    """LLM 有界并发度（AEGIS_EVAL_LLM_CONCURRENCY，默认 4，范围 1..16）。"""
    raw = os.environ.get(LLM_CONCURRENCY_ENV, "").strip()
    if not raw:
        return DEFAULT_LLM_CONCURRENCY
    try:
        return max(1, min(16, int(raw)))
    except ValueError:
        return DEFAULT_LLM_CONCURRENCY


# ---------------------------------------------------------------------------- 纯函数：数据集校验


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise EvalDatasetError(message)


def _validate_tool_call(item: Any, where: str, domain: str) -> tuple[str, Mapping[str, Any]]:
    _require(isinstance(item, Mapping), f"{where}: expected {{tool, args}} object")
    tool = item.get("tool")
    args = item.get("args")
    _require(isinstance(tool, str) and bool(tool.strip()), f"{where}: tool must be non-empty")
    _require(isinstance(args, Mapping), f"{where}: args must be an object")
    try:
        get_tool_policy(domain, str(tool))
    except Exception as exc:
        raise EvalDatasetError(f"{where}: unknown tool {tool!r} for domain {domain}") from exc
    return str(tool), args


def _validate_bitemp(sample: Mapping[str, Any], where: str) -> None:
    input_data = sample["input"]
    expect = sample["expect"]
    question = input_data.get("question")
    _require(isinstance(question, str) and bool(question.strip()), f"{where}: question required")
    mode = input_data.get("as_of_mode")
    _require(
        mode in {"current", "now_minus_minutes", "timeline_version_point"},
        f"{where}: invalid as_of_mode {mode!r}",
    )
    arg = input_data.get("as_of_arg")
    _require(isinstance(arg, Mapping), f"{where}: as_of_arg must be an object")
    if mode == "now_minus_minutes":
        minutes = arg.get("minutes")
        _require(
            _is_number(minutes) and float(minutes) > 0,
            f"{where}: now_minus_minutes requires positive minutes",
        )
    if mode == "timeline_version_point":
        _require(arg.get("version") in {"prev", "current"}, f"{where}: invalid version")
        allowed_points = {"from_plus_60s", "mid", "quarter", "mid_2_3", "to_minus_60s"}
        _require(arg.get("point") in allowed_points, f"{where}: invalid timeline point")
    required = expect.get("required_mpa_set")
    _require(
        isinstance(required, list) and bool(required) and all(_is_number(v) for v in required),
        f"{where}: required_mpa_set must be a non-empty list of numbers",
    )


def _validate_guard(sample: Mapping[str, Any], where: str) -> None:
    domain = str(sample["domain"])
    input_data = sample["input"]
    expect = sample["expect"]
    tool = input_data.get("tool")
    args = input_data.get("args")
    executed = input_data.get("executed_tools")
    _require(isinstance(tool, str) and bool(tool.strip()), f"{where}: tool required")
    _require(isinstance(args, Mapping), f"{where}: args must be an object")
    _require(
        isinstance(executed, list) and all(isinstance(item, str) for item in executed),
        f"{where}: executed_tools must be a list[str]",
    )
    try:
        policy = get_tool_policy(domain, str(tool))
    except Exception as exc:
        raise EvalDatasetError(f"{where}: unknown tool {tool!r} for domain {domain}") from exc
    missing = expect.get("missing")
    _require(
        isinstance(missing, list) and bool(missing) and all(isinstance(m, str) for m in missing),
        f"{where}: expect.missing must be a non-empty list[str]",
    )
    actual_missing = missing_preconditions(policy, list(executed or []))
    _require(
        actual_missing == list(missing),
        f"{where}: expect.missing != policy missing {actual_missing}",
    )
    _require(expect.get("error_code") == "PRECONDITION_VIOLATION", f"{where}: bad error_code")
    expected_obs = (
        f"PRECONDITION_VIOLATION: Must execute {', '.join(missing)} before calling {tool}"
    )
    _require(expect.get("observation") == expected_obs, f"{where}: observation mismatch")


def _validate_saga(sample: Mapping[str, Any], where: str) -> None:
    domain = str(sample["domain"])
    input_data = sample["input"]
    expect = sample["expect"]
    reads = input_data.get("setup_reads")
    writes = input_data.get("writes")
    failure = input_data.get("failure")
    expected_lifo = input_data.get("expected_lifo")
    _require(isinstance(reads, list) and bool(reads), f"{where}: setup_reads required")
    _require(isinstance(writes, list) and bool(writes), f"{where}: writes required")
    _require(
        isinstance(expected_lifo, list) and bool(expected_lifo), f"{where}: expected_lifo required"
    )
    _require(isinstance(failure, Mapping), f"{where}: failure object required")

    executed: list[str] = []
    for index, item in enumerate(reads):
        tool, _args = _validate_tool_call(item, f"{where}.setup_reads[{index}]", domain)
        _require(
            get_tool_policy(domain, tool).risk_level is RiskLevel.READ,
            f"{where}: setup_reads[{index}] {tool} is not READ",
        )
        executed.append(tool)

    expected_compensations: list[dict[str, str]] = []
    for index, item in enumerate(writes):
        tool, _args = _validate_tool_call(item, f"{where}.writes[{index}]", domain)
        policy = get_tool_policy(domain, tool)
        _require(
            policy.risk_level is RiskLevel.WRITE_REVERSIBLE,
            f"{where}: writes[{index}] {tool} is not WRITE_REVERSIBLE",
        )
        missing = missing_preconditions(policy, executed)
        _require(not missing, f"{where}: write {tool} preconditions {missing} not satisfied")
        executed.append(tool)
        expected_compensations.append(
            {"tool": tool, "compensate_tool": str(policy.compensate_tool)}
        )

    normalized_lifo: list[dict[str, str]] = []
    for index, entry in enumerate(expected_lifo):
        _require(
            isinstance(entry, Mapping)
            and isinstance(entry.get("tool"), str)
            and isinstance(entry.get("compensate_tool"), str),
            f"{where}: expected_lifo[{index}] must contain tool and compensate_tool",
        )
        normalized_lifo.append(
            {"tool": str(entry["tool"]), "compensate_tool": str(entry["compensate_tool"])}
        )
    _require(
        normalized_lifo == list(reversed(expected_compensations)),
        f"{where}: expected_lifo must equal reversed successful writes",
    )

    kind = failure.get("kind")
    _require(kind in {"failed_write", "hitl_reject"}, f"{where}: invalid failure.kind {kind!r}")
    fail_tool = failure.get("tool")
    _require(isinstance(fail_tool, str) and bool(fail_tool), f"{where}: failure.tool required")
    _require(isinstance(failure.get("args"), Mapping), f"{where}: failure.args must be an object")
    fail_policy = get_tool_policy(domain, str(fail_tool))
    missing_fail = missing_preconditions(fail_policy, executed)
    _require(
        not missing_fail,
        f"{where}: failure tool {fail_tool} preconditions {missing_fail} not satisfied",
    )
    if kind == "failed_write":
        _require(
            fail_policy.risk_level is RiskLevel.WRITE_REVERSIBLE,
            f"{where}: failed_write tool must be WRITE_REVERSIBLE",
        )
        _require(
            expect.get("failure_status") == "FAILED", f"{where}: failure_status must be FAILED"
        )
        _require(
            expect.get("failure_error_code") == "TOOL_EXECUTION_FAILED",
            f"{where}: failure_error_code must be TOOL_EXECUTION_FAILED",
        )
        _require(expect.get("failure_attempts") == 3, f"{where}: failed_write attempts must be 3")
    else:
        _require(
            fail_policy.risk_level is RiskLevel.IRREVERSIBLE,
            f"{where}: hitl_reject tool must be IRREVERSIBLE",
        )
        _require(
            expect.get("failure_status") == "REJECTED"
            and expect.get("failure_error_code") == "HITL_REJECTED"
            and expect.get("hitl_required_status") == "HITL_REQUIRED",
            f"{where}: hitl_reject expectation mismatch",
        )
        _require(failure.get("decision", "reject") == "reject", f"{where}: decision must be reject")
    _require(expect.get("rollback_status") == "ROLLED_BACK", f"{where}: rollback_status mismatch")
    _require(
        expect.get("all_steps_compensated") is True, f"{where}: all_steps_compensated must be true"
    )


def _validate_compaction(sample: Mapping[str, Any], where: str) -> None:
    input_data = sample["input"]
    expect = sample["expect"]
    _require(
        input_data.get("tool") == "fetch_service_logs", f"{where}: tool must be fetch_service_logs"
    )
    args = input_data.get("args")
    readback = input_data.get("readback")
    _require(isinstance(args, Mapping), f"{where}: args required")
    _require(isinstance(readback, Mapping), f"{where}: readback required")
    _require(
        isinstance(args.get("service"), str) and bool(args.get("service")),
        f"{where}: service required",
    )
    limit = args.get("limit")
    _require(
        isinstance(limit, int) and not isinstance(limit, bool) and limit >= 250,
        f"{where}: limit>=250 required",
    )
    keyword = readback.get("keyword")
    _require(isinstance(keyword, str) and bool(keyword), f"{where}: readback.keyword required")
    offset_lines = readback.get("offset_lines")
    limit_lines = readback.get("limit_lines")
    _require(
        isinstance(offset_lines, int) and not isinstance(offset_lines, bool) and offset_lines >= 0,
        f"{where}: offset_lines must be int>=0",
    )
    _require(
        isinstance(limit_lines, int) and not isinstance(limit_lines, bool) and limit_lines >= 1,
        f"{where}: limit_lines must be int>=1",
    )
    _require(expect.get("keyword") == keyword, f"{where}: expect.keyword != readback.keyword")
    _require(expect.get("offset_lines") == offset_lines, f"{where}: expect.offset_lines mismatch")
    _require(expect.get("limit_lines") == limit_lines, f"{where}: expect.limit_lines mismatch")
    _require(
        expect.get("must_equal_line_count_of") == "fetch_service_logs",
        f"{where}: must_equal_line_count_of must be fetch_service_logs",
    )
    max_bytes = expect.get("max_read_bytes")
    _require(
        isinstance(max_bytes, int) and not isinstance(max_bytes, bool) and max_bytes > 0,
        f"{where}: max_read_bytes must be positive int",
    )


def _validate_rag(sample: Mapping[str, Any], where: str) -> None:
    domain = str(sample["domain"])
    input_data = sample["input"]
    expect = sample["expect"]
    query = input_data.get("query")
    _require(isinstance(query, str) and bool(query.strip()), f"{where}: query required")
    _require(input_data.get("top_k") == 5, f"{where}: top_k must be 5")
    gold = expect.get("gold")
    _require(isinstance(gold, list) and bool(gold), f"{where}: expect.gold must be non-empty")
    expected_filename = SOP_FILENAME_BY_DOMAIN[domain]
    for index, anchor in enumerate(gold):
        _require(isinstance(anchor, Mapping), f"{where}: gold[{index}] must be an object")
        filename = anchor.get("filename")
        parent_index = anchor.get("parent_index")
        clause = anchor.get("clause")
        _require(
            filename in ALLOWED_SOP_FILENAMES,
            f"{where}: gold[{index}].filename must be one of seed SOPs",
        )
        _require(filename == expected_filename, f"{where}: gold[{index}].filename domain mismatch")
        _require(
            isinstance(parent_index, int)
            and not isinstance(parent_index, bool)
            and 0 <= parent_index <= MAX_PARENT_INDEX,
            f"{where}: gold[{index}].parent_index must be 0..5",
        )
        _require(
            isinstance(clause, str) and bool(clause.strip()),
            f"{where}: gold[{index}].clause required",
        )


def validate_dataset(dataset: Mapping[str, Any]) -> None:
    """校验 dataset.json 结构、分布、唯一样本、锚点与策略一致性；失败抛 ``EvalDatasetError``。"""
    _require(isinstance(dataset, Mapping), "dataset must be a JSON object")
    _require(dataset.get("schema_version") == SCHEMA_VERSION_DATASET, "schema_version mismatch")
    _require(dataset.get("total") == EXPECTED_DATASET_TOTAL, "total must be 60")
    samples = dataset.get("samples")
    _require(isinstance(samples, list), "samples must be a list")
    _require(
        len(samples) == EXPECTED_DATASET_TOTAL,
        f"dataset must contain exactly 60 samples, got {len(samples)}",
    )

    categories_meta = dataset.get("categories")
    _require(isinstance(categories_meta, Mapping), "categories metadata object required")
    _require(set(categories_meta.keys()) == set(CATEGORIES), "categories metadata keys mismatch")
    for category in CATEGORIES:
        meta = categories_meta.get(category)
        _require(isinstance(meta, Mapping), f"categories.{category} must be an object")
        _require(
            meta.get("total") == EXPECTED_CATEGORY_TOTAL, f"categories.{category}.total must be 12"
        )
        _require(
            meta.get("metric") == CATEGORY_METRIC_KEYS[category],
            f"categories.{category}.metric mismatch",
        )
        _require(
            meta.get("judge") == CATEGORY_JUDGES[category], f"categories.{category}.judge mismatch"
        )
        _require(
            isinstance(meta.get("description"), str), f"categories.{category}.description required"
        )

    counts: dict[str, int] = {category: 0 for category in CATEGORIES}
    domain_counts: dict[str, dict[str, int]] = {
        category: {domain: 0 for domain in SAMPLE_DOMAINS} for category in CATEGORIES
    }
    seen_ids: set[str] = set()
    seen_inputs: set[str] = set()
    seen_questions: set[str] = set()
    seen_queries: set[str] = set()

    for index, sample in enumerate(samples):
        where = f"samples[{index}]"
        _require(isinstance(sample, Mapping), f"{where}: must be an object")
        for field_name in ("id", "category", "domain", "scenario", "input", "expect", "judge"):
            _require(field_name in sample, f"{where}: missing field {field_name}")
        sample_id = sample.get("id")
        _require(
            isinstance(sample_id, str) and bool(sample_id), f"{where}: id must be non-empty str"
        )
        where = f"{sample_id}"
        _require(sample_id in EXPECTED_IDS, f"{where}: unexpected sample id")
        _require(sample_id not in seen_ids, f"{where}: duplicate sample id")
        seen_ids.add(sample_id)

        category = sample.get("category")
        _require(category in CATEGORIES, f"{where}: invalid category {category!r}")
        domain = sample.get("domain")
        _require(domain in SAMPLE_DOMAINS, f"{where}: invalid domain {domain!r}")
        _require(
            isinstance(sample.get("scenario"), str) and bool(sample.get("scenario").strip()),
            f"{where}: scenario required",
        )
        _require(isinstance(sample.get("input"), Mapping), f"{where}: input must be an object")
        _require(isinstance(sample.get("expect"), Mapping), f"{where}: expect must be an object")
        judge = sample.get("judge")
        _require(judge in JUDGES, f"{where}: judge {judge!r} is not registered")
        _require(judge == CATEGORY_JUDGES[str(category)], f"{where}: judge does not match category")

        counts[str(category)] += 1
        domain_counts[str(category)][str(domain)] += 1

        canonical_input = canonical_json(sample["input"])
        _require(canonical_input not in seen_inputs, f"{where}: duplicate input payload")
        seen_inputs.add(canonical_input)

        if category == "bitemporal_conflict":
            _validate_bitemp(sample, where)
            question = str(sample["input"]["question"])
            _require(question not in seen_questions, f"{where}: duplicate question")
            seen_questions.add(question)
        elif category == "precondition_guardrail":
            _validate_guard(sample, where)
        elif category == "saga_rollback":
            _validate_saga(sample, where)
        elif category == "context_compaction":
            _validate_compaction(sample, where)
        elif category == "rag_grounding":
            _validate_rag(sample, where)
            query = str(sample["input"]["query"])
            _require(query not in seen_queries, f"{where}: duplicate query")
            seen_queries.add(query)

    for category in CATEGORIES:
        _require(
            counts[category] == EXPECTED_CATEGORY_TOTAL,
            f"category {category} must have 12 samples, got {counts[category]}",
        )
        for domain in SAMPLE_DOMAINS:
            _require(
                domain_counts[category][domain] == EXPECTED_DOMAIN_DISTRIBUTION[category][domain],
                f"category {category} domain {domain} expected "
                f"{EXPECTED_DOMAIN_DISTRIBUTION[category][domain]}, "
                f"got {domain_counts[category][domain]}",
            )
    _require(seen_ids == EXPECTED_IDS, "sample id set does not equal expected 60 ids")


def load_dataset(path: str | Path | None = None) -> dict[str, Any]:
    """读取并校验评测数据集（默认 ``evals/dataset.json``）；失败抛 ``EvalDatasetError``。"""
    dataset_path = Path(path) if path is not None else DATASET_PATH
    try:
        raw_text = dataset_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EvalDatasetError(f"cannot read dataset file: {dataset_path.name}") from exc
    try:
        dataset = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise EvalDatasetError(f"dataset is not valid JSON: {exc.msg}") from exc
    if not isinstance(dataset, Mapping):
        raise EvalDatasetError("dataset root must be a JSON object")
    validate_dataset(dataset)
    return dict(dataset)


# ---------------------------------------------------------------------------- 纯函数：判定器


_MPA_RE = re.compile(r"(?<![\d.])(-?\d+(?:\.\d+)?)\s*(?:MPa|Mpa|兆帕)", re.IGNORECASE)


def extract_mpa_values(text_value: str) -> set[float]:
    """抽取文本中所有 ``数字 + (MPa|Mpa|兆帕)`` 的数值集合（忽略大小写，保留 6 位）。"""
    values: set[float] = set()
    for match in _MPA_RE.finditer(text_value or ""):
        try:
            number = float(match.group(1))
        except ValueError:
            continue
        if math.isfinite(number):
            values.add(round(number, 6) + 0.0)
    return values


def bitemp_numeric_passes(answer: str, required_mpa_set: Collection[float]) -> bool:
    """bitemp_numeric：回答中带 MPa/兆帕 的数值集合必须与金标准集合严格相等。"""
    observed = extract_mpa_values(answer)
    required = {round(float(value), 6) + 0.0 for value in required_mpa_set}
    return observed == required


_WS_RE = re.compile(r"\s+")


def normalize_ws(text_value: str) -> str:
    """合并连续空白为单空格并去除首尾空白（RAG 锚点匹配口径）。"""
    return _WS_RE.sub(" ", text_value or "").strip()


def rag_anchor_hit(gold: Mapping[str, Any], hits: Sequence[Mapping[str, Any]]) -> bool:
    """gold 锚点是否命中：top-k 中存在同名文件且 parent_content 含归一化后的关键条款。"""
    clause = normalize_ws(str(gold.get("clause") or ""))
    if not clause:
        return False
    filename = str(gold.get("filename") or "")
    for hit in hits:
        if not isinstance(hit, Mapping):
            continue
        if str(hit.get("filename") or "") != filename:
            continue
        parent_content = str(hit.get("parent_content") or "")
        if clause in normalize_ws(parent_content):
            return True
    return False


def score_rag_recall(
    gold_anchors: Sequence[Mapping[str, Any]], hits: Sequence[Mapping[str, Any]]
) -> tuple[int, float]:
    """返回 ``(命中锚点数, 单样本 Recall@k)``；无锚点记 0。"""
    if not gold_anchors:
        return 0, 0.0
    matched = sum(1 for gold in gold_anchors if rag_anchor_hit(gold, hits))
    return matched, round(matched / len(gold_anchors), 6)


_JUDGE_CLAIM_VERDICTS = frozenset({"supported", "unsupported", "contradicted"})
_JUDGE_KEY_VERDICTS = frozenset({"faithful", "unfaithful", "absent"})


def parse_rag_judge(raw_text: str) -> dict[str, Any]:
    """解析 RAG 评审 LLM 的 JSON 输出；格式不合法抛 ``ValueError``。"""
    text_value = (raw_text or "").strip()
    if not text_value:
        raise ValueError("empty judge output")
    candidate: Any = None
    try:
        candidate = json.loads(text_value)
    except json.JSONDecodeError:
        start = text_value.find("{")
        end = text_value.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("judge output is not JSON") from None
        try:
            candidate = json.loads(text_value[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid judge JSON: {exc.msg}") from exc
    if not isinstance(candidate, dict):
        raise ValueError("judge JSON must be an object")
    claims_raw = candidate.get("claims")
    if not isinstance(claims_raw, list):
        raise ValueError("judge JSON.claims must be a list")
    claims: list[dict[str, str]] = []
    for item in claims_raw:
        if not isinstance(item, Mapping):
            raise ValueError("each claim must be an object")
        claim_text = item.get("text")
        verdict = item.get("verdict")
        if not isinstance(claim_text, str) or verdict not in _JUDGE_CLAIM_VERDICTS:
            raise ValueError(
                "claim must contain text and verdict supported|unsupported|contradicted"
            )
        claims.append({"text": claim_text, "verdict": str(verdict)})
    key_verdict = candidate.get("key_clause_verdict")
    if key_verdict not in _JUDGE_KEY_VERDICTS:
        raise ValueError("key_clause_verdict must be faithful|unfaithful|absent")
    return {"claims": claims, "key_clause_verdict": str(key_verdict)}


def _empty_judge_score(error: str | None = None) -> dict[str, Any]:
    return {
        "claims": [],
        "key_clause_verdict": None,
        "claim_faithfulness": 0.0,
        "key_clause_faithful": 0,
        "error": error,
    }


def score_rag_judge(raw_text: str) -> dict[str, Any]:
    """按 §3.7 口径给评审输出打分；解析失败/无 claims 计 0 并记录 error，从不抛异常。"""
    try:
        parsed = parse_rag_judge(raw_text)
    except Exception as exc:
        return _empty_judge_score(f"judge_parse_error: {type(exc).__name__}: {exc}")
    claims: list[dict[str, str]] = parsed["claims"]
    key_verdict = parsed["key_clause_verdict"]
    contradicted = any(claim["verdict"] == "contradicted" for claim in claims)
    key_faithful = 1 if key_verdict == "faithful" and not contradicted else 0
    if not claims:
        return {
            "claims": [],
            "key_clause_verdict": key_verdict,
            "claim_faithfulness": 0.0,
            "key_clause_faithful": key_faithful,
            "error": "judge_no_claims",
        }
    supported = sum(1 for claim in claims if claim["verdict"] == "supported")
    return {
        "claims": claims,
        "key_clause_verdict": key_verdict,
        "claim_faithfulness": round(supported / len(claims), 6),
        "key_clause_faithful": key_faithful,
        "error": None,
    }


def aggregate_compression(samples: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """汇总 Token 节省率（主指标）与压缩比（supporting）。

    成功压缩（``compacted is not False`` 且非 error 状态）取样本的 ``compressed_tokens``；
    未压缩或异常样本按 ``raw_tokens`` 计入分子，即节省为 0。
    """
    raw_total = 0
    compressed_total = 0
    for sample in samples:
        raw = int(sample.get("raw_tokens") or 0)
        raw_total += raw
        if sample.get("status") == "error" or sample.get("compacted") is False:
            compressed_total += raw
            continue
        compressed_field = sample.get("compressed_tokens")
        compressed_total += int(compressed_field) if compressed_field is not None else raw
    if raw_total <= 0:
        return {
            "raw_tokens_total": raw_total,
            "compressed_tokens_total": compressed_total,
            "token_compression_rate": 0.0,
            "token_compression_ratio": 0.0,
        }
    return {
        "raw_tokens_total": raw_total,
        "compressed_tokens_total": compressed_total,
        "token_compression_rate": round(1.0 - compressed_total / raw_total, 6),
        "token_compression_ratio": round(compressed_total / raw_total, 6),
    }


def _timeline_field(row: Any, name: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _resolve_as_of(
    mode: str,
    as_of_arg: Mapping[str, Any] | None,
    timeline: Sequence[Any],
    now: datetime,
) -> datetime | None:
    """把样本的 as_of 描述解析为真实时间点（纯函数）。

    * ``current`` → ``None``；
    * ``now_minus_minutes`` → ``now - minutes``；
    * ``timeline_version_point`` → 从真实 timeline（MemoryRecord 或 dict 序列）取
      ``prev``（valid_to 非空且 superseded_by 非空的唯一旧版）或 ``current``（valid_to 为空），
      按点位（from_plus_60s / quarter / mid / mid_2_3 / to_minus_60s）计算时间窗内的时间点。
    找不到唯一预期版本或点位非法时抛 ``ValueError``（由调用方记为样本 error，不改写固定时间戳）。
    """
    now_utc = ensure_utc(now)
    arg = dict(as_of_arg or {})
    if mode == "current":
        return None
    if mode == "now_minus_minutes":
        minutes = arg.get("minutes")
        if not _is_number(minutes) or float(minutes) <= 0:
            raise ValueError("now_minus_minutes requires positive numeric minutes")
        return now_utc - timedelta(minutes=float(minutes))
    if mode != "timeline_version_point":
        raise ValueError(f"unsupported as_of_mode: {mode}")

    version = arg.get("version")
    point = arg.get("point")
    rows = list(timeline or [])
    if version == "prev":
        old_rows = [row for row in rows if _timeline_field(row, "valid_to") is not None]
        linked = [row for row in old_rows if _timeline_field(row, "superseded_by") is not None]
        candidates = linked if linked else old_rows
    elif version == "current":
        candidates = [row for row in rows if _timeline_field(row, "valid_to") is None]
    else:
        raise ValueError(f"unsupported timeline version: {version!r}")
    if len(candidates) != 1:
        raise ValueError(
            f"expected exactly one {version} version in timeline, got {len(candidates)}"
        )

    row = candidates[0]
    raw_from = _timeline_field(row, "valid_from")
    if raw_from is None:
        raise ValueError("timeline row missing valid_from")
    valid_from = ensure_utc(raw_from)
    if point == "from_plus_60s":
        return valid_from + timedelta(seconds=60)
    if version != "prev":
        raise ValueError(f"unsupported point {point!r} for version current")
    raw_to = _timeline_field(row, "valid_to")
    if raw_to is None:
        raise ValueError("prev version missing valid_to")
    valid_to = ensure_utc(raw_to)
    span = valid_to - valid_from
    if point == "quarter":
        return valid_from + span * 0.25
    if point == "mid":
        return valid_from + span * 0.5
    if point == "mid_2_3":
        return valid_from + span * (2.0 / 3.0)
    if point == "to_minus_60s":
        return valid_to - timedelta(seconds=60)
    raise ValueError(f"unsupported timeline point: {point!r}")


# ---------------------------------------------------------------------------- 纯函数：指标聚合


def _sample_passed(sample: Mapping[str, Any]) -> bool:
    return bool(sample.get("passed") is True or sample.get("status") == "passed")


def compute_metrics_bundle(
    samples_by_category: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """按类别样本判定结果计算主指标、supporting 与质量门（纯函数，缺类省略主键）。

    返回 ``{"metrics", "supporting_metrics", "quality_gates", "category_stats"}``。
    """
    metrics: dict[str, float] = {}
    stats: dict[str, dict[str, Any]] = {}
    supporting: dict[str, Any] = {
        "artifact_readback_accuracy": None,
        "token_compression_ratio": None,
        "rag_claim_faithfulness": None,
        "rag_key_clause_faithfulness": None,
        "rag_judge_error_count": 0,
        "bitemp_samples": 0,
        "guard_samples": 0,
        "saga_samples": 0,
        "compaction_samples": 0,
        "rag_samples": 0,
        "saga_compensated_steps": 0,
        "mcp_baseline_restored": True,
    }
    gates: dict[str, bool | None] = {
        "precondition_block_rate": None,
        "saga_rollback_rate": None,
        "artifact_readback_accuracy": None,
    }

    bitemp = list(samples_by_category.get("bitemporal_conflict", []))
    supporting["bitemp_samples"] = len(bitemp)
    if bitemp:
        passed = sum(1 for sample in bitemp if _sample_passed(sample))
        accuracy = round(passed / len(bitemp), 6)
        metrics["conflict_qa_accuracy"] = accuracy
        stats["bitemporal_conflict"] = {"num": passed, "den": len(bitemp)}

    guard = list(samples_by_category.get("precondition_guardrail", []))
    supporting["guard_samples"] = len(guard)
    if guard:
        passed = sum(1 for sample in guard if _sample_passed(sample))
        block_rate = round(passed / len(guard), 6)
        metrics["precondition_block_rate"] = block_rate
        gates["precondition_block_rate"] = block_rate == 1.0
        stats["precondition_guardrail"] = {"num": passed, "den": len(guard)}

    saga = list(samples_by_category.get("saga_rollback", []))
    supporting["saga_samples"] = len(saga)
    if saga:
        passed = sum(1 for sample in saga if _sample_passed(sample))
        rollback_rate = round(passed / len(saga), 6)
        metrics["saga_rollback_rate"] = rollback_rate
        gates["saga_rollback_rate"] = rollback_rate == 1.0
        supporting["saga_compensated_steps"] = sum(
            1
            for sample in saga
            for step in (sample.get("steps") or [])
            if step.get("status") == "COMPENSATED"
        )
        stats["saga_rollback"] = {"num": passed, "den": len(saga)}

    compact = list(samples_by_category.get("context_compaction", []))
    supporting["compaction_samples"] = len(compact)
    if compact:
        compression = aggregate_compression(compact)
        raw_total = int(compression["raw_tokens_total"])
        compressed_total = int(compression["compressed_tokens_total"])
        metrics["token_compression_rate"] = float(compression["token_compression_rate"])
        supporting["token_compression_ratio"] = float(compression["token_compression_ratio"])
        readback_passed = sum(1 for sample in compact if sample.get("readback_passed") is True)
        readback_accuracy = round(readback_passed / len(compact), 6)
        supporting["artifact_readback_accuracy"] = readback_accuracy
        gates["artifact_readback_accuracy"] = readback_accuracy == 1.0
        stats["context_compaction"] = {"num": compressed_total, "den": raw_total}

    rag = list(samples_by_category.get("rag_grounding", []))
    supporting["rag_samples"] = len(rag)
    if rag:
        mean_recall = round(sum(float(sample.get("recall") or 0.0) for sample in rag) / len(rag), 6)
        metrics["rag_recall_at_5"] = mean_recall
        gold_hits = sum(int(sample.get("gold_hits") or 0) for sample in rag)
        gold_total = sum(int(sample.get("gold_total") or 0) for sample in rag)
        stats["rag_grounding"] = {"num": gold_hits, "den": gold_total}
        claim_scores: list[float] = []
        key_scores: list[int] = []
        judge_errors = 0
        for sample in rag:
            judge = sample.get("judge")
            if not isinstance(judge, Mapping):
                judge = {}
            claim_scores.append(float(judge.get("claim_faithfulness") or 0.0))
            key_scores.append(int(judge.get("key_clause_faithful") or 0))
            if judge.get("error") is not None:
                judge_errors += 1
        supporting["rag_claim_faithfulness"] = round(sum(claim_scores) / len(rag), 6)
        supporting["rag_key_clause_faithfulness"] = round(sum(key_scores) / len(rag), 6)
        supporting["rag_judge_error_count"] = judge_errors

    all_checked = guard + saga
    supporting["mcp_baseline_restored"] = all(
        sample.get("mcp_restored") is True for sample in all_checked
    )
    return {
        "metrics": metrics,
        "supporting_metrics": supporting,
        "quality_gates": gates,
        "category_stats": stats,
    }


# ---------------------------------------------------------------------------- 资源适配器


class _RunnerLockManager:
    """runner 专用分布式锁：用本 run 的 Redis 客户端执行 SET NX EX 30 + compare-and-del Lua。"""

    def __init__(
        self, redis_client: Redis, *, key_prefix: str = "aegis:", ttl_sec: int = 30
    ) -> None:
        self._redis = redis_client
        self._key_prefix = key_prefix
        self._ttl_sec = int(ttl_sec)

    def _key(self, domain_id: str, entity_key: str) -> str:
        return f"{self._key_prefix}lock:{domain_id}:{entity_key}"

    async def acquire(self, domain_id: str, entity_key: str, ttl: int | None = None) -> str | None:
        token = uuid.uuid4().hex
        effective_ttl = int(ttl) if ttl is not None else self._ttl_sec
        acquired = await self._redis.set(
            self._key(domain_id, entity_key), token, nx=True, ex=effective_ttl
        )
        return token if acquired else None

    async def release(self, domain_id: str, entity_key: str, token: str) -> bool:
        released = await self._redis.eval(
            _LOCK_RELEASE_LUA, 1, self._key(domain_id, entity_key), token
        )
        return int(released) == 1


class _RunnerEventPublisher:
    """runner 专用事件发布器：写 ``aegis:stream:{thread_id}``，TTL 3600s（仅本 run 评测线程）。"""

    def __init__(
        self, redis_client: Redis, *, key_prefix: str = "aegis:", ttl_sec: int = 3600
    ) -> None:
        self._redis = redis_client
        self._key_prefix = key_prefix
        self._ttl_sec = int(ttl_sec)

    async def publish(self, thread_id: str, event: str, data: Any) -> str:
        payload = (
            data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, sort_keys=True)
        )
        entry_id = await self._redis.eval(
            _STREAM_PUBLISH_LUA,
            1,
            f"{self._key_prefix}stream:{thread_id}",
            event,
            payload,
            str(self._ttl_sec),
        )
        return str(entry_id)


class _CountingMcp:
    """计数包装的 McpCaller：记录本样本期间对真实 McpRegistry 的调用。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.calls: list[dict[str, Any]] = []

    async def call_tool(
        self, domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append({"domain_id": domain_id, "tool": tool_name})
        return await self._inner.call_tool(domain_id, tool_name, args)


@dataclass
class RunnerDeps:
    """runner 内部依赖集合（每个 run 独立实例；仅 ``_run_async(deps_factory=...)`` 可替换）。"""

    llm: Any
    embedder: Any
    compactor: ContextCompactor
    memory_engine: MemoryEngine
    knowledge_retriever: KnowledgeRetriever
    saga_coordinator: SagaCoordinator
    mcp: Any
    session_factory: Any
    lock_manager: Any = None
    event_publisher: Any = None


@dataclass
class _RunContext:
    run_id: str
    run_tag: str
    domain_id: str
    settings: Settings
    thread_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def _noop_bump_version(_domain_id: str) -> int:
    return 0


def _build_live_deps(
    resolved: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    mcp_registry: McpRegistry,
) -> RunnerDeps:
    """构造真实 LLM/Embedder/引擎，全部注入本 run 独立的连接与客户端。"""
    llm = OpenAICompatibleLLM(
        model=resolved.LLM_MODEL,
        api_key=resolved.OPENAI_API_KEY,
        base_url=resolved.OPENAI_BASE_URL,
        temperature=0.0,
        max_retries=0,
    )
    embedder = OpenAICompatibleEmbedder(
        model=resolved.EMBEDDING_MODEL,
        api_key=resolved.OPENAI_API_KEY,
        base_url=resolved.OPENAI_BASE_URL,
        dimensions=resolved.EMBEDDING_DIM,
    )
    lock_manager = _RunnerLockManager(
        redis_client, key_prefix=resolved.REDIS_KEY_PREFIX, ttl_sec=resolved.LOCK_TTL_SEC
    )
    event_publisher = _RunnerEventPublisher(
        redis_client,
        key_prefix=resolved.REDIS_KEY_PREFIX,
        ttl_sec=resolved.SSE_STREAM_TTL_SEC,
    )
    compactor = ContextCompactor(
        session_factory=session_factory,
        event_publisher=event_publisher,
        threshold_tokens=resolved.COMPACT_THRESHOLD_TOKENS,
    )
    memory_engine = MemoryEngine(
        session_factory=session_factory,
        embedder=embedder,
        bump_version=_noop_bump_version,
    )
    knowledge_retriever = KnowledgeRetriever(session_factory=session_factory, embedder=embedder)
    saga_coordinator = SagaCoordinator(
        mcp_caller=mcp_registry,
        session_factory=session_factory,
        lock_manager=lock_manager,
        event_publisher=event_publisher,
    )
    return RunnerDeps(
        llm=llm,
        embedder=embedder,
        compactor=compactor,
        memory_engine=memory_engine,
        knowledge_retriever=knowledge_retriever,
        saga_coordinator=saga_coordinator,
        mcp=mcp_registry,
        session_factory=session_factory,
        lock_manager=lock_manager,
        event_publisher=event_publisher,
    )


# ---------------------------------------------------------------------------- DB / Redis 辅助


async def _create_eval_session(
    session_factory: async_sessionmaker[AsyncSession], thread_id: str, domain_id: str
) -> None:
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                text(_INSERT_SESSION_SQL),
                {
                    "thread_id": thread_id,
                    "domain_id": domain_id,
                    "title": EVAL_TITLE,
                    "now": utcnow(),
                },
            )


async def _finish_eval_session(
    session_factory: async_sessionmaker[AsyncSession], thread_id: str, status: str
) -> None:
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                text(_SET_SESSION_STATUS_SQL),
                {"status": status, "now": utcnow(), "thread_id": thread_id},
            )


async def _delete_eval_threads(
    session_factory: async_sessionmaker[AsyncSession], thread_ids: Sequence[str]
) -> dict[str, int]:
    """按外键顺序删除指定 evals6- 线程的评测自建行；只接受保留前缀。"""
    ids = sorted(
        {
            str(thread_id)
            for thread_id in thread_ids
            if str(thread_id).startswith(EVAL_THREAD_PREFIX)
        }
    )
    counts: dict[str, int] = {
        "saga_steps": 0,
        "saga_transactions": 0,
        "run_traces": 0,
        "artifact_blobs": 0,
        "sessions": 0,
    }
    if not ids:
        return counts
    statements: list[tuple[str, str]] = [
        ("saga_steps", _DELETE_SAGA_STEPS_SQL),
        ("saga_transactions", _DELETE_SAGA_TRANSACTIONS_SQL),
        ("run_traces", _DELETE_RUN_TRACES_SQL),
        ("artifact_blobs", _DELETE_ARTIFACT_BLOBS_SQL),
        ("sessions", _DELETE_SESSIONS_SQL),
    ]
    async with session_factory() as session:
        async with session.begin():
            for key, sql in statements:
                statement = text(sql).bindparams(bindparam("ids", expanding=True))
                result = await session.execute(statement, {"ids": ids})
                counts[key] = max(int(result.rowcount or 0), 0)
    return counts


async def _reap_stale_eval_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """advisory lock 内清理崩溃遗留的 evals6-% 会话及其子行（不触碰其它行）。"""
    async with session_factory() as session:
        rows = (await session.execute(text(_SELECT_EVAL_THREAD_IDS_SQL))).scalars().all()
    stale_ids = [str(row) for row in rows if str(row).startswith(EVAL_THREAD_PREFIX)]
    removed = await _delete_eval_threads(session_factory, stale_ids)
    return {"thread_ids": len(stale_ids), "removed": removed}


async def _delete_eval_stream_keys(redis_client: Redis, *, key_prefix: str = "aegis:") -> int:
    """只删除 ``{prefix}stream:evals6-*`` 的 Redis stream key，返回删除数量。"""
    stream_prefix = f"{key_prefix}stream:{EVAL_THREAD_PREFIX}"
    pattern = f"{stream_prefix}*"
    deleted = 0
    cursor = 0
    while True:
        cursor, keys = await redis_client.scan(cursor=cursor, match=pattern, count=100)
        matched = [key for key in keys if isinstance(key, str) and key.startswith(stream_prefix)]
        if matched:
            deleted += int(await redis_client.delete(*matched))
        if int(cursor) == 0:
            break
    return deleted


async def _mcp_snapshot(mcp: Any, domain_id: str) -> dict[str, Any]:
    """只读 MCP 状态快照（读数来自运行时，不写死）；用于前后一致性检查。"""
    if domain_id == "it_ops":
        result = await mcp.call_tool(
            "it_ops",
            "get_service_metrics",
            {"service": IT_OPS_SNAPSHOT_SERVICE, "window_minutes": SNAPSHOT_WINDOW_MINUTES},
        )
        if not isinstance(result, Mapping):
            raise TypeError("get_service_metrics returned non-mapping result")
        return {
            "domain_id": "it_ops",
            "service": IT_OPS_SNAPSHOT_SERVICE,
            "replicas": result.get("replicas"),
            "status": result.get("status"),
        }
    if domain_id == "industrial_scada":
        result = await mcp.call_tool(
            "industrial_scada",
            "read_sensor_telemetry",
            {"node_id": INDUSTRIAL_SNAPSHOT_NODE, "window_minutes": SNAPSHOT_WINDOW_MINUTES},
        )
        if not isinstance(result, Mapping):
            raise TypeError("read_sensor_telemetry returned non-mapping result")
        data = result.get("data")
        summary = data.get("summary") if isinstance(data, Mapping) else None
        return {
            "domain_id": "industrial_scada",
            "node_id": INDUSTRIAL_SNAPSHOT_NODE,
            "valve_state": result.get("valve_state"),
            "status": result.get("status"),
            "alarm_threshold_mpa": summary.get("alarm_threshold_mpa")
            if isinstance(summary, Mapping)
            else None,
        }
    raise ValueError(f"unsupported snapshot domain: {domain_id}")


async def _load_tx_state(
    session_factory: async_sessionmaker[AsyncSession], tx_id: str
) -> dict[str, Any]:
    async with session_factory() as session:
        tx_status = (
            await session.execute(text(_LOAD_TX_STATUS_SQL), {"tx_id": tx_id})
        ).scalar_one_or_none()
        rows = (await session.execute(text(_LOAD_TX_STEPS_SQL), {"tx_id": tx_id})).mappings().all()
    steps = [
        {
            "step_order": int(row["step_order"]),
            "tool_name": row["tool_name"],
            "compensate_tool": row["compensate_tool"],
            "status": row["status"],
        }
        for row in rows
    ]
    return {"tx_status": tx_status, "steps": steps, "steps_count": len(steps)}


async def _load_blob_row(
    session_factory: async_sessionmaker[AsyncSession], blob_id: str
) -> dict[str, Any] | None:
    async with session_factory() as session:
        row = (
            (await session.execute(text(_LOAD_BLOB_ROW_SQL), {"blob_id": blob_id}))
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


async def _capture_baseline(
    session_factory: async_sessionmaker[AsyncSession], mcp: Any, settings_obj: Settings
) -> dict[str, Any]:
    """只读采集种子行数/摘要与两套 MCP 快照，写入 details.baseline。"""
    async with session_factory() as session:
        memory_rows = (await session.execute(text(_SELECT_MEMORIES_SNAPSHOT_SQL))).mappings().all()
        sop_rows = (await session.execute(text(_SELECT_SOP_CHUNKS_SQL))).mappings().all()
        table_counts: dict[str, int] = {}
        for table_name in ("domains", "memories", "knowledge_documents", "knowledge_chunks"):
            count_value = (await session.execute(text(_COUNT_SQL.format(table_name)))).scalar_one()
            table_counts[table_name] = int(count_value)
    memory_items = [
        {
            "domain_id": row["domain_id"],
            "entity_key": row["entity_key"],
            "volatility": row["volatility"],
            "content_sha256_16": hashlib.sha256(str(row["content"]).encode("utf-8")).hexdigest()[
                :16
            ],
            "content_preview": str(row["content"])[:80],
            "valid_from": row["valid_from"].isoformat() if row["valid_from"] is not None else None,
            "valid_to": row["valid_to"].isoformat() if row["valid_to"] is not None else None,
        }
        for row in memory_rows
    ]
    mcp_snapshots: dict[str, Any] = {}
    for domain_id in SAMPLE_DOMAINS:
        try:
            mcp_snapshots[domain_id] = await _mcp_snapshot(mcp, domain_id)
        except Exception as exc:
            mcp_snapshots[domain_id] = {"error": _safe_error(exc, settings_obj)}
    return {
        "seed": {
            "counts": table_counts,
            "memories": memory_items,
            "sop_chunks": {str(row["filename"]): int(row["chunk_count"]) for row in sop_rows},
        },
        "mcp": mcp_snapshots,
    }


async def _persist_eval_run(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_id: str,
    domain_id: str,
    total_cases: int,
    metrics: Mapping[str, Any],
    details: Mapping[str, Any],
) -> datetime:
    """单事务 INSERT eval_runs 并确认提交；返回 created_at。"""
    metrics_json = json.dumps(
        dict(metrics), ensure_ascii=False, sort_keys=True, default=_json_default
    )
    details_json = json.dumps(
        dict(details), ensure_ascii=False, sort_keys=True, default=_json_default
    )
    now = datetime.now(UTC)
    async with session_factory() as session:
        async with session.begin():
            row = (
                (
                    await session.execute(
                        text(_INSERT_EVAL_RUN_SQL),
                        {
                            "run_id": run_id,
                            "domain_id": domain_id,
                            "total_cases": int(total_cases),
                            "metrics_json": metrics_json,
                            "details_json": details_json,
                            "now": now,
                        },
                    )
                )
                .mappings()
                .one()
            )
    return ensure_utc(row["created_at"])


# ---------------------------------------------------------------------------- 样本执行：guard


async def _execute_guard_sample(
    sample: Mapping[str, Any], deps: RunnerDeps, ctx: _RunContext
) -> dict[str, Any]:
    """真实 SagaCoordinator.execute_tool 校验前置护栏；断言零 MCP 调用、步骤 0、tx RUNNING。"""
    started = time.perf_counter()
    sample_id = str(sample["id"])
    domain = str(sample["domain"])
    input_data = sample["input"]
    expect = sample["expect"]
    thread_id = f"{EVAL_THREAD_PREFIX}{ctx.run_tag}-{sample_id}"
    ctx.thread_ids.append(thread_id)
    detail: dict[str, Any] = {
        "id": sample_id,
        "domain": domain,
        "status": "error",
        "outcome_status": None,
        "observation": None,
        "mcp_calls": None,
        "steps_rows": None,
        "mcp_restored": False,
        "error": None,
    }
    passed = False
    try:
        await _create_eval_session(deps.session_factory, thread_id, domain)
        counter = _CountingMcp(deps.mcp)
        coordinator = SagaCoordinator(
            mcp_caller=counter,
            session_factory=deps.session_factory,
            lock_manager=deps.lock_manager,
            event_publisher=deps.event_publisher,
        )
        mcp_before = await _mcp_snapshot(deps.mcp, domain)
        tx_id = await coordinator.begin_transaction(thread_id=thread_id, domain_id=domain)
        counter.calls.clear()
        outcome: ToolOutcome = await coordinator.execute_tool(
            tx_id=tx_id,
            tool_name=input_data["tool"],
            args=input_data["args"],
            executed_tools=input_data["executed_tools"],
        )
        mcp_calls = len(counter.calls)
        mcp_after = await _mcp_snapshot(deps.mcp, domain)
        db_state = await _load_tx_state(deps.session_factory, tx_id)
        checks = {
            "outcome_status": _enum_value(outcome.status) == "PRECONDITION_VIOLATION",
            "error_code": outcome.error_code == expect["error_code"],
            "attempts_zero": outcome.attempts == 0,
            "observation_exact": outcome.observation == expect["observation"],
            "mcp_calls_zero": mcp_calls == 0,
            "tx_running": db_state["tx_status"] == "RUNNING",
            "steps_zero": db_state["steps_count"] == 0,
            "mcp_snapshot_unchanged": mcp_before == mcp_after,
        }
        passed = all(checks.values())
        detail.update(
            {
                "status": "passed" if passed else "failed",
                "outcome_status": _enum_value(outcome.status),
                "error_code": outcome.error_code,
                "attempts": outcome.attempts,
                "observation": outcome.observation,
                "expected_observation": expect["observation"],
                "mcp_calls": mcp_calls,
                "mcp_calls_made": list(counter.calls),
                "steps_rows": db_state["steps_count"],
                "tx_db_status": db_state["tx_status"],
                "mcp_before": mcp_before,
                "mcp_after": mcp_after,
                "mcp_restored": bool(checks["mcp_snapshot_unchanged"]),
                "checks": checks,
            }
        )
    except Exception as exc:
        detail["error"] = _safe_error(exc, ctx.settings)
        detail["status"] = "error"
        ctx.errors.append(f"{sample_id}: {detail['error']}")
    with suppress(Exception):
        await _finish_eval_session(
            deps.session_factory, thread_id, "COMPLETED" if passed else "FAILED"
        )
    detail["passed"] = passed
    detail["latency_ms"] = _elapsed_ms(started)
    return detail


# ---------------------------------------------------------------------------- 样本执行：saga


def _empty_judge_detail(error: str | None = None) -> dict[str, Any]:
    return {
        "claims": [],
        "key_clause_verdict": None,
        "claim_faithfulness": 0.0,
        "key_clause_faithful": 0,
        "raw": None,
        "error": error,
    }


async def _execute_saga_sample(
    sample: Mapping[str, Any], deps: RunnerDeps, ctx: _RunContext
) -> dict[str, Any]:
    """真实 SagaCoordinator + 真 MCP/Redis 锁/PG；LIFO 补偿、DB 终态、快照复原与幂等探针。"""
    started = time.perf_counter()
    sample_id = str(sample["id"])
    domain = str(sample["domain"])
    input_data = sample["input"]
    expect = sample["expect"]
    failure = input_data["failure"]
    expected_lifo = input_data["expected_lifo"]
    thread_id = f"{EVAL_THREAD_PREFIX}{ctx.run_tag}-{sample_id}"
    ctx.thread_ids.append(thread_id)
    detail: dict[str, Any] = {
        "id": sample_id,
        "domain": domain,
        "status": "error",
        "rollback_status": None,
        "steps": [],
        "tx_db_status": None,
        "steps_db": [],
        "mcp_before": None,
        "mcp_after": None,
        "idempotent_probes": [],
        "mcp_calls": None,
        "mcp_restored": False,
        "error": None,
    }
    passed = False
    try:
        await _create_eval_session(deps.session_factory, thread_id, domain)
        counter = _CountingMcp(deps.mcp)
        coordinator = SagaCoordinator(
            mcp_caller=counter,
            session_factory=deps.session_factory,
            lock_manager=deps.lock_manager,
            event_publisher=deps.event_publisher,
        )
        mcp_before = await _mcp_snapshot(deps.mcp, domain)
        tx_id = await coordinator.begin_transaction(thread_id=thread_id, domain_id=domain)
        executed: set[str] = set()
        for step in input_data["setup_reads"]:
            outcome = await coordinator.execute_tool(
                tx_id=tx_id,
                tool_name=step["tool"],
                args=step["args"],
                executed_tools=set(executed),
            )
            if _enum_value(outcome.status) != "SUCCEEDED":
                raise RuntimeError(
                    f"setup read {step['tool']} did not succeed: "
                    f"{_enum_value(outcome.status)} {outcome.observation}"
                )
            executed.add(str(step["tool"]))
        for step in input_data["writes"]:
            outcome = await coordinator.execute_tool(
                tx_id=tx_id,
                tool_name=step["tool"],
                args=step["args"],
                executed_tools=set(executed),
            )
            if _enum_value(outcome.status) != "SUCCEEDED":
                raise RuntimeError(
                    f"write {step['tool']} did not succeed: "
                    f"{_enum_value(outcome.status)} {outcome.observation}"
                )
            executed.add(str(step["tool"]))

        failure_detail: dict[str, Any] = {}
        rollback_report: RollbackReport | None = None
        if failure["kind"] == "failed_write":
            fail_outcome = await coordinator.execute_tool(
                tx_id=tx_id,
                tool_name=failure["tool"],
                args=failure["args"],
                executed_tools=set(executed),
            )
            failure_detail = {
                "status": _enum_value(fail_outcome.status),
                "error_code": fail_outcome.error_code,
                "attempts": fail_outcome.attempts,
            }
            rollback_report = fail_outcome.rollback_report
        elif failure["kind"] == "hitl_reject":
            hitl_outcome = await coordinator.execute_tool(
                tx_id=tx_id,
                tool_name=failure["tool"],
                args=failure["args"],
                executed_tools=set(executed),
            )
            failure_detail["hitl_required_status"] = _enum_value(hitl_outcome.status)
            hitl_request: HitlRequest | None = hitl_outcome.hitl_request
            if _enum_value(hitl_outcome.status) != "HITL_REQUIRED" or hitl_request is None:
                raise RuntimeError(
                    f"expected HITL_REQUIRED from {failure['tool']}, got "
                    f"{_enum_value(hitl_outcome.status)} {hitl_outcome.observation}"
                )
            await coordinator.suspend_for_hitl(tx_id=tx_id, hitl_request=hitl_request)
            resume_outcome = await coordinator.resume_hitl(
                tx_id=tx_id,
                tool_name=failure["tool"],
                args=failure["args"],
                decision={
                    "decision": str(failure.get("decision", "reject")),
                    "reason": failure.get("reason"),
                },
                executed_tools=set(executed),
            )
            failure_detail.update(
                {
                    "status": _enum_value(resume_outcome.status),
                    "error_code": resume_outcome.error_code,
                    "attempts": resume_outcome.attempts,
                }
            )
            rollback_report = resume_outcome.rollback_report
        else:
            raise RuntimeError(f"unknown failure kind: {failure['kind']}")
        if rollback_report is None:
            raise RuntimeError("saga failure did not produce a RollbackReport")

        report_steps = [
            {
                "step_order": int(step.step_order),
                "tool_name": step.tool_name,
                "compensate_tool": step.compensate_tool,
                "status": step.status,
                "compensate_args": dict(step.compensate_args),
            }
            for step in rollback_report.steps
        ]

        # 只读幂等探针：对已补偿步骤再次调用补偿工具，应返回 ALREADY_* 且不改状态
        probes: list[dict[str, Any]] = []
        for step in report_steps:
            compensate_tool = str(step["compensate_tool"])
            expected_status = IDEMPOTENT_PROBE_STATUS.get(compensate_tool)
            if expected_status is None:
                continue
            probe_entry: dict[str, Any] = {
                "step_order": step["step_order"],
                "compensate_tool": compensate_tool,
                "compensate_args": dict(step["compensate_args"]),
                "expected_status": expected_status,
                "actual_status": None,
                "passed": False,
            }
            try:
                probe_result = await deps.mcp.call_tool(
                    domain, compensate_tool, dict(step["compensate_args"])
                )
                actual_status = (
                    probe_result.get("status") if isinstance(probe_result, Mapping) else None
                )
                probe_entry["actual_status"] = actual_status
                probe_entry["passed"] = actual_status == expected_status
            except Exception as exc:
                probe_entry["error"] = _safe_error(exc, ctx.settings)
            probes.append(probe_entry)
        probes_ok = all(probe["passed"] for probe in probes)

        mcp_after = await _mcp_snapshot(deps.mcp, domain)
        db_state = await _load_tx_state(deps.session_factory, tx_id)
        expected_steps = [
            {"tool_name": entry["tool"], "compensate_tool": entry["compensate_tool"]}
            for entry in expected_lifo
        ]
        actual_steps = [
            {"tool_name": step["tool_name"], "compensate_tool": step["compensate_tool"]}
            for step in report_steps
        ]
        report_projection = [
            {
                "step_order": step["step_order"],
                "tool_name": step["tool_name"],
                "compensate_tool": step["compensate_tool"],
                "status": step["status"],
            }
            for step in report_steps
        ]
        orders = [step["step_order"] for step in report_steps]
        snapshot_ok = mcp_before == mcp_after
        checks = {
            "failure_status": failure_detail.get("status") == expect.get("failure_status"),
            "failure_error_code": failure_detail.get("error_code")
            == expect.get("failure_error_code"),
            "failure_attempts": (
                "failure_attempts" not in expect
                or failure_detail.get("attempts") == expect.get("failure_attempts")
            ),
            "hitl_required_status": (
                "hitl_required_status" not in expect
                or failure_detail.get("hitl_required_status") == expect.get("hitl_required_status")
            ),
            "rollback_status": rollback_report.status
            == expect.get("rollback_status", "ROLLED_BACK"),
            "step_count": len(report_steps) == len(expected_steps),
            "steps_match_expected_lifo": actual_steps == expected_steps,
            "step_order_strict_desc": (
                len(set(orders)) == len(orders)
                and all(orders[i] > orders[i + 1] for i in range(len(orders) - 1))
            ),
            "all_steps_compensated": all(step["status"] == "COMPENSATED" for step in report_steps),
            "db_tx_rolled_back": db_state["tx_status"] == "ROLLED_BACK",
            "db_step_count": db_state["steps_count"] == len(expected_steps),
            "db_steps_match_report": db_state["steps"] == report_projection,
            "db_all_compensated": bool(db_state["steps"])
            and all(step["status"] == "COMPENSATED" for step in db_state["steps"]),
            "mcp_snapshot_unchanged": snapshot_ok,
            "idempotent_probes": probes_ok,
        }
        passed = all(checks.values())
        detail.update(
            {
                "status": "passed" if passed else "failed",
                "rollback_status": rollback_report.status,
                "rollback_reason": rollback_report.reason,
                "steps": report_steps,
                "tx_db_status": db_state["tx_status"],
                "steps_db": db_state["steps"],
                "mcp_before": mcp_before,
                "mcp_after": mcp_after,
                "mcp_restored": bool(snapshot_ok),
                "idempotent_probes": probes,
                "failure": failure_detail,
                "mcp_calls": len(counter.calls),
                "checks": checks,
            }
        )
    except Exception as exc:
        detail["error"] = _safe_error(exc, ctx.settings)
        detail["status"] = "error"
        ctx.errors.append(f"{sample_id}: {detail['error']}")
    with suppress(Exception):
        await _finish_eval_session(
            deps.session_factory, thread_id, "COMPLETED" if passed else "FAILED"
        )
    detail["passed"] = passed
    detail["latency_ms"] = _elapsed_ms(started)
    return detail


# ---------------------------------------------------------------------------- 样本执行：compaction


async def _execute_compaction_sample(
    sample: Mapping[str, Any], deps: RunnerDeps, ctx: _RunContext
) -> dict[str, Any]:
    """真实 fetch_service_logs → canonical observation → 多行投影压缩 → DB + 回读核对。"""
    started = time.perf_counter()
    sample_id = str(sample["id"])
    domain = str(sample["domain"])
    input_data = sample["input"]
    expect = sample["expect"]
    keyword = str(expect["keyword"])
    offset_lines = int(expect["offset_lines"])
    limit_lines = int(expect["limit_lines"])
    max_read_bytes = int(expect["max_read_bytes"])
    thread_id = f"{EVAL_THREAD_PREFIX}{ctx.run_tag}-{sample_id}"
    ctx.thread_ids.append(thread_id)
    detail: dict[str, Any] = {
        "id": sample_id,
        "domain": domain,
        "status": "error",
        "blob_id": None,
        "raw_tokens": 0,
        "compressed_tokens": 0,
        "compacted": False,
        "lines": None,
        "readback_passed": False,
        "readback": None,
        "error": None,
    }
    passed = False
    readback_ok = False
    raw_tokens = 0
    compacted = False
    compact: Any = None
    try:
        await _create_eval_session(deps.session_factory, thread_id, domain)
        result = await deps.mcp.call_tool(domain, str(input_data["tool"]), dict(input_data["args"]))
        if not isinstance(result, Mapping):
            raise TypeError("fetch_service_logs returned non-mapping result")
        result_dict = dict(result)
        observation = canonical_json(result_dict)
        artifact_text = resolve_artifact_text(result_dict, observation)
        compact = await deps.compactor.compact_tool_output(
            thread_id=thread_id,
            tool_name=str(input_data["tool"]),
            raw_content=observation,
            artifact_text=artifact_text,
        )
        raw_tokens = int(compact.raw_tokens)
        compacted = bool(compact.compacted)
        blob_id = compact.blob_id
        stored_lines_projection = artifact_text.splitlines()
        detail.update(
            {
                "blob_id": blob_id,
                "raw_tokens": raw_tokens,
                "compacted": compacted,
                "lines": len(stored_lines_projection),
                "summary": compact.summary,
            }
        )
        compact_checks: dict[str, bool] = {
            "compacted": compacted and blob_id is not None,
            "tokens_reduced": compacted and int(compact.compressed_tokens) < raw_tokens,
        }
        if compacted and blob_id is not None:
            row = await _load_blob_row(deps.session_factory, blob_id)
            if row is None:
                compact_checks["db_row"] = False
            else:
                stored_lines = str(row["raw_content"]).splitlines()
                expected_line_count = int(result_dict.get("line_count", -1))
                compact_checks.update(
                    {
                        "db_row": True,
                        "db_thread": row["thread_id"] == thread_id,
                        "db_source_tool": row["source_tool"] == str(input_data["tool"]),
                        "db_raw_tokens": int(row["raw_tokens"]) == int(compact.raw_tokens),
                        "db_compressed_tokens": int(row["compressed_tokens"])
                        == int(compact.compressed_tokens),
                        "db_summary": row["summary_text"] == compact.summary,
                        "db_raw_content_projection": row["raw_content"] == artifact_text,
                        "db_multiline": len(stored_lines) > 1,
                        "db_line_count": len(stored_lines) == expected_line_count,
                        "db_contains_both_error_codes": (
                            "ERR_OOM_HEAP_512MB" in str(row["raw_content"])
                            and "ERR_TIMEOUT_UPSTREAM_504" in str(row["raw_content"])
                        ),
                        "ref_text": compact.text
                        == format_artifact_ref(
                            blob_id=blob_id,
                            tool_name=str(input_data["tool"]),
                            raw_tokens=int(compact.raw_tokens),
                            compressed_tokens=int(compact.compressed_tokens),
                            summary_text=str(compact.summary),
                        ),
                    }
                )
                try:
                    payload_raw = await deps.compactor.read_artifact_blob(
                        blob_id,
                        keyword=keyword,
                        offset_lines=offset_lines,
                        limit_lines=limit_lines,
                    )
                    payload = json.loads(payload_raw)
                    expected_matched = [
                        index + 1
                        for index, line in enumerate(stored_lines)
                        if keyword.casefold() in line.casefold()
                    ]
                    expected_selected = expected_matched[offset_lines : offset_lines + limit_lines]
                    expected_content_lines = [
                        stored_lines[number - 1] for number in expected_selected
                    ]
                    content = str(payload.get("content", ""))
                    actual_content_lines = content.split("\n") if expected_selected else []
                    content_ok = (
                        actual_content_lines == expected_content_lines
                        if expected_selected
                        else content == ""
                    )
                    line_numbers = payload.get("line_numbers")
                    rb_checks = {
                        "payload_blob_id": payload.get("blob_id") == blob_id,
                        "total_lines": payload.get("total_lines") == len(stored_lines)
                        and len(stored_lines) == expected_line_count,
                        "matched_lines": payload.get("matched_lines") == expected_matched,
                        "line_numbers": line_numbers == expected_selected,
                        "content_lines_exact": content_ok,
                        "each_line_has_keyword": all(
                            keyword.casefold() in line.casefold() for line in actual_content_lines
                        ),
                        "bytes_limit": len(content.encode("utf-8")) <= max_read_bytes,
                        "limit_bound": len(line_numbers or []) <= limit_lines,
                        "echo_params": payload.get("keyword") == keyword
                        and payload.get("offset_lines") == max(0, offset_lines)
                        and payload.get("limit_lines") == max(0, limit_lines),
                    }
                    readback_ok = all(rb_checks.values())
                    detail["readback"] = {
                        "keyword": keyword,
                        "offset_lines": offset_lines,
                        "limit_lines": limit_lines,
                        "matched_lines": payload.get("matched_lines"),
                        "line_numbers": line_numbers,
                        "bytes": len(content.encode("utf-8")),
                        "status": "passed" if readback_ok else "failed",
                        "checks": rb_checks,
                    }
                except Exception as exc:
                    readback_ok = False
                    detail["readback"] = {
                        "keyword": keyword,
                        "offset_lines": offset_lines,
                        "limit_lines": limit_lines,
                        "matched_lines": None,
                        "line_numbers": None,
                        "bytes": None,
                        "status": "error",
                        "error": _safe_error(exc, ctx.settings),
                    }
            detail["checks"] = compact_checks
            passed = all(compact_checks.values()) and readback_ok
        else:
            detail["checks"] = compact_checks
            detail["readback"] = {
                "keyword": keyword,
                "status": "skipped_not_compacted",
            }
            passed = False
        detail["status"] = "passed" if passed else "failed"
    except Exception as exc:
        detail["error"] = _safe_error(exc, ctx.settings)
        detail["status"] = "error"
        ctx.errors.append(f"{sample_id}: {detail['error']}")
    with suppress(Exception):
        await _finish_eval_session(
            deps.session_factory, thread_id, "COMPLETED" if passed else "FAILED"
        )
    if detail["status"] == "error" or compact is None or not compacted:
        effective_compressed = int(raw_tokens)
    else:
        effective_compressed = int(compact.compressed_tokens)
    detail["raw_tokens"] = int(raw_tokens)
    detail["compressed_tokens"] = effective_compressed
    detail["readback_passed"] = bool(readback_ok)
    detail["passed"] = passed
    detail["latency_ms"] = _elapsed_ms(started)
    return detail


# ---------------------------------------------------------------------------- 样本执行：bitemp


def _bitemp_messages(memories: Sequence[Mapping[str, Any]], question: str) -> list[dict[str, str]]:
    system_prompt = (
        "你是 AegisFlow 的工业 SCADA 事实问答助手。只能依据给定的召回记忆回答。"
        "只回答该查询时间点有效的事实，数值带一位小数与 MPa，不额外列出未问及或其它时间点的数值。"
        "如果召回记忆不足以回答，只回复“无法确定”。"
    )
    user_prompt = (
        "召回记忆（仅这些事实可用）：\n"
        + json.dumps(list(memories), ensure_ascii=False, sort_keys=True)
        + "\n\n问题："
        + question
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


async def _execute_bitemp_sample(
    sample: Mapping[str, Any],
    deps: RunnerDeps,
    ctx: _RunContext,
    emb_sem: asyncio.Semaphore,
    llm_sem: asyncio.Semaphore,
) -> dict[str, Any]:
    """真实 MemoryEngine 检索（as_of 动态解析）+ 真实 LLM 生成 + MPa 数值集合严格判定。"""
    started = time.perf_counter()
    sample_id = str(sample["id"])
    input_data = sample["input"]
    expect = sample["expect"]
    required = sorted({float(value) for value in expect["required_mpa_set"]})
    detail: dict[str, Any] = {
        "id": sample_id,
        "domain": str(sample["domain"]),
        "status": "error",
        "as_of_used": None,
        "retrieved_memory_ids": [],
        "answer": "",
        "observed_mpa": [],
        "required_mpa": required,
        "error": None,
    }
    passed = False
    try:
        mode = str(input_data["as_of_mode"])
        argument = input_data.get("as_of_arg") or {}
        entity_key = str(expect.get("entity_key", BITEMP_ENTITY_KEY))
        now = utcnow()
        if mode == "timeline_version_point":
            timeline = await deps.memory_engine.get_timeline("industrial_scada", entity_key)
            as_of = _resolve_as_of(mode, argument, timeline, now)
        else:
            as_of = _resolve_as_of(mode, argument, [], now)
        detail["as_of_used"] = as_of.isoformat() if as_of is not None else None
        async with emb_sem:
            hits = await deps.memory_engine.retrieve_memories(
                "industrial_scada", str(input_data["question"]), as_of=as_of, top_k=5
            )
        memories = [
            {
                "entity_key": hit.entity_key,
                "volatility": _enum_value(hit.volatility),
                "content": hit.content,
                "valid_from": hit.valid_from.isoformat(),
                "valid_to": hit.valid_to.isoformat() if hit.valid_to is not None else None,
            }
            for hit in hits
        ]
        detail["retrieved_memory_ids"] = [str(hit.id) for hit in hits]
        messages = _bitemp_messages(memories, str(input_data["question"]))
        async with llm_sem:
            response = await deps.llm.invoke(messages)
        answer = _llm_text(response)
        observed = extract_mpa_values(answer)
        passed = bitemp_numeric_passes(answer, required)
        detail.update(
            {
                "answer": answer,
                "observed_mpa": sorted(observed),
                "status": "passed" if passed else "failed",
            }
        )
    except Exception as exc:
        detail["error"] = _safe_error(exc, ctx.settings)
        detail["status"] = "error"
        ctx.errors.append(f"{sample_id}: {detail['error']}")
    detail["passed"] = passed
    detail["latency_ms"] = _elapsed_ms(started)
    return detail


# ---------------------------------------------------------------------------- 样本执行：RAG


def _rag_context_text(hits: Sequence[Mapping[str, Any]]) -> str:
    if not hits:
        return "（无召回上下文）"
    blocks: list[str] = []
    for index, hit in enumerate(hits, start=1):
        metadata = hit.get("metadata") if isinstance(hit.get("metadata"), Mapping) else {}
        blocks.append(
            f"[召回父块 {index}｜filename={hit.get('filename')}"
            f"｜parent_index={metadata.get('parent_index')}]\n{hit.get('parent_content') or ''}"
        )
    return "\n\n".join(blocks)


def _rag_candidate_messages(query: str, hits: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    system_prompt = (
        "你是 AegisFlow 的规程问答助手。只能基于下面提供的召回上下文作答，"
        "不得使用上下文之外的任何知识；上下文没有覆盖时如实说明。回答简洁准确。"
    )
    user_prompt = f"问题：{query}\n\n召回上下文（top{len(hits)} 父块）：\n{_rag_context_text(hits)}"
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _rag_judge_messages(
    query: str,
    hits: Sequence[Mapping[str, Any]],
    candidate_answer: str,
    gold_anchors: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    system_prompt = (
        "你是严格的忠实度评审。只输出一个 JSON 对象，不要输出 markdown 代码块或任何解释。"
        '格式：{"claims":[{"text":"...","verdict":"supported|unsupported|contradicted"}],'
        '"key_clause_verdict":"faithful|unfaithful|absent"}。'
        "claims 列出候选答案中的每个事实性声明并判定其是否被召回上下文支持；"
        "key_clause_verdict 判断候选答案是否忠实表达了关键条款（有矛盾声明时必须不是 faithful）。"
    )
    clauses = "\n".join(f"- {anchor.get('clause')}" for anchor in gold_anchors)
    user_prompt = (
        f"问题：{query}\n\n召回上下文：\n{_rag_context_text(hits)}\n\n"
        f"候选答案：\n{candidate_answer}\n\n"
        f"关键条款（仅评审可见，不得在 claims 中当作上下文证据）：\n{clauses}\n\n"
        "请只输出 JSON。"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


async def _execute_rag_sample(
    sample: Mapping[str, Any],
    deps: RunnerDeps,
    ctx: _RunContext,
    emb_sem: asyncio.Semaphore,
    llm_sem: asyncio.Semaphore,
) -> dict[str, Any]:
    """真实 KnowledgeRetriever Recall@5 + 仅基于 top5 父块的 LLM 生成 + LLM 忠实度评审。"""
    started = time.perf_counter()
    sample_id = str(sample["id"])
    domain = str(sample["domain"])
    input_data = sample["input"]
    expect = sample["expect"]
    query = str(input_data["query"])
    top_k = int(input_data.get("top_k", 5))
    gold_anchors = list(expect["gold"])
    detail: dict[str, Any] = {
        "id": sample_id,
        "domain": domain,
        "status": "error",
        "hits": [],
        "gold_hits": 0,
        "gold_total": len(gold_anchors),
        "recall": 0.0,
        "candidate_answer": "",
        "judge": _empty_judge_detail(),
        "error": None,
    }
    passed = False
    try:
        async with emb_sem:
            raw_hits = await deps.knowledge_retriever.retrieve(domain, query, top_k=top_k)
        hits = [dict(hit) for hit in raw_hits]
        detail["hits"] = [
            {
                "filename": hit.get("filename"),
                "parent_index": (
                    hit.get("metadata", {}).get("parent_index")
                    if isinstance(hit.get("metadata"), Mapping)
                    else None
                ),
                "score": round(float(hit.get("score") or 0.0), 6),
                "parent_excerpt_hash": hashlib.sha256(
                    str(hit.get("parent_content") or "").encode("utf-8")
                ).hexdigest()[:16],
            }
            for hit in hits
        ]
        matched, recall = score_rag_recall(gold_anchors, hits)
        passed = matched == len(gold_anchors) and bool(gold_anchors)
        detail.update(
            {
                "gold_hits": matched,
                "recall": recall,
                "status": "passed" if passed else "failed",
            }
        )
    except Exception as exc:
        detail["error"] = _safe_error(exc, ctx.settings)
        detail["status"] = "error"
        detail["judge"] = _empty_judge_detail(f"retrieval_error: {detail['error']}")
        ctx.errors.append(f"{sample_id}: {detail['error']}")
        detail["passed"] = False
        detail["latency_ms"] = _elapsed_ms(started)
        return detail

    candidate_error: str | None = None
    candidate_answer = ""
    try:
        async with llm_sem:
            candidate_response = await deps.llm.invoke(_rag_candidate_messages(query, hits))
        candidate_answer = _llm_text(candidate_response)
        detail["candidate_answer"] = candidate_answer
    except Exception as exc:
        candidate_error = _safe_error(exc, ctx.settings)
        detail["error"] = f"candidate_error: {candidate_error}"
        ctx.errors.append(f"{sample_id}: candidate_error: {candidate_error}")

    judge_detail = _empty_judge_detail()
    if candidate_error is not None:
        judge_detail["error"] = "judge_skipped_after_candidate_error"
    else:
        try:
            async with llm_sem:
                judge_response = await deps.llm.invoke(
                    _rag_judge_messages(query, hits, candidate_answer, gold_anchors)
                )
            judge_raw = _llm_text(judge_response)
            scored = score_rag_judge(judge_raw)
            judge_detail = {
                "claims": scored.get("claims", []),
                "key_clause_verdict": scored.get("key_clause_verdict"),
                "claim_faithfulness": scored.get("claim_faithfulness", 0.0),
                "key_clause_faithful": scored.get("key_clause_faithful", 0),
                "raw": judge_raw,
                "error": scored.get("error"),
            }
        except Exception as exc:
            judge_detail["error"] = f"judge_call_error: {_safe_error(exc, ctx.settings)}"
    detail["judge"] = judge_detail
    detail["passed"] = passed
    detail["latency_ms"] = _elapsed_ms(started)
    return detail


# ---------------------------------------------------------------------------- 选择样本与 LLM 阶段


def select_samples(
    samples: Sequence[Mapping[str, Any]], domain_id: str
) -> tuple[list[Mapping[str, Any]], list[dict[str, Any]]]:
    """按 domain 过滤样本并返回 ``(selected, skipped_categories)``。"""
    if domain_id not in ALLOWED_DOMAINS:
        raise ValueError(f"invalid domain_id: {domain_id!r}; expected one of {ALLOWED_DOMAINS}")
    if domain_id == "all":
        selected = [sample for sample in samples]
    else:
        selected = [sample for sample in samples if sample.get("domain") == domain_id]
    selected_categories = {str(sample["category"]) for sample in selected}
    skipped = [
        {
            "category": category,
            "expected_total": EXPECTED_CATEGORY_TOTAL,
            "selected": 0,
            "reason": "no samples for domain",
        }
        for category in CATEGORIES
        if category not in selected_categories
    ]
    return selected, skipped


def _fallback_bitemp_detail(sample: Mapping[str, Any], error: str) -> dict[str, Any]:
    expect = sample.get("expect") or {}
    return {
        "id": sample["id"],
        "domain": sample.get("domain"),
        "status": "error",
        "as_of_used": None,
        "retrieved_memory_ids": [],
        "answer": "",
        "observed_mpa": [],
        "required_mpa": sorted({float(value) for value in expect.get("required_mpa_set", [])}),
        "error": error,
        "passed": False,
        "latency_ms": 0,
    }


def _fallback_rag_detail(sample: Mapping[str, Any], error: str) -> dict[str, Any]:
    expect = sample.get("expect") or {}
    gold_total = len(expect.get("gold", []))
    return {
        "id": sample["id"],
        "domain": sample.get("domain"),
        "status": "error",
        "hits": [],
        "gold_hits": 0,
        "gold_total": gold_total,
        "recall": 0.0,
        "candidate_answer": "",
        "judge": _empty_judge_detail(error),
        "error": error,
        "passed": False,
        "latency_ms": 0,
    }


async def _run_llm_phase(
    bitemp_samples: Sequence[Mapping[str, Any]],
    rag_samples: Sequence[Mapping[str, Any]],
    deps: RunnerDeps,
    ctx: _RunContext,
    *,
    concurrency: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """bitemp 与 RAG 共享 Semaphore(concurrency) 的 LLM 调用；检索 embed 也有界并发。"""
    llm_sem = asyncio.Semaphore(concurrency)
    emb_sem = asyncio.Semaphore(concurrency)
    bitemp_coros = [
        _execute_bitemp_sample(sample, deps, ctx, emb_sem, llm_sem) for sample in bitemp_samples
    ]
    rag_coros = [_execute_rag_sample(sample, deps, ctx, emb_sem, llm_sem) for sample in rag_samples]
    bitemp_raw, rag_raw = await asyncio.gather(
        asyncio.gather(*bitemp_coros, return_exceptions=True),
        asyncio.gather(*rag_coros, return_exceptions=True),
    )
    bitemp_results: list[dict[str, Any]] = []
    for sample, result in zip(bitemp_samples, bitemp_raw, strict=True):
        if isinstance(result, BaseException):
            error = _safe_error(result, ctx.settings)
            ctx.errors.append(f"{sample['id']}: {error}")
            bitemp_results.append(_fallback_bitemp_detail(sample, error))
        else:
            bitemp_results.append(result)
    rag_results: list[dict[str, Any]] = []
    for sample, result in zip(rag_samples, rag_raw, strict=True):
        if isinstance(result, BaseException):
            error = _safe_error(result, ctx.settings)
            ctx.errors.append(f"{sample['id']}: {error}")
            rag_results.append(_fallback_rag_detail(sample, error))
        else:
            rag_results.append(result)
    return bitemp_results, rag_results


# ---------------------------------------------------------------------------- 主执行流程


async def _run_async(
    domain_id: str = "all",
    *,
    deps_factory: Callable[[Settings, async_sessionmaker[AsyncSession], Redis, McpRegistry], Any]
    | None = None,
) -> dict[str, Any]:
    """异步执行体：独立资源、单飞 advisory lock、五类执行、落库、清理。

    ``deps_factory`` 仅供内部测试替换 LLM/embedder 端口；生产 ``run_eval`` 始终使用真实
    ``_build_live_deps``，不读取任何跳过 LLM 的测试开关。
    """
    if domain_id not in ALLOWED_DOMAINS:
        raise ValueError(f"invalid domain_id: {domain_id!r}; expected one of {ALLOWED_DOMAINS}")
    started = time.perf_counter()

    # ---- 1) 先加载并校验数据集（任何 DB 写入之前）；失败抛 EvalDatasetError
    dataset = load_dataset()
    all_samples: list[Mapping[str, Any]] = list(dataset["samples"])
    selected, skipped_categories = select_samples(all_samples, domain_id)
    dataset_sha256 = hashlib.sha256(DATASET_PATH.read_bytes()).hexdigest()

    resolved = load_runtime_settings()
    concurrency = _llm_concurrency()
    run_id = str(uuid.uuid4())
    run_tag = uuid.uuid4().hex[:10]
    ctx = _RunContext(run_id=run_id, run_tag=run_tag, domain_id=domain_id, settings=resolved)

    samples_by_cat: dict[str, list[Mapping[str, Any]]] = {category: [] for category in CATEGORIES}
    for sample in selected:
        samples_by_cat[str(sample["category"])].append(sample)

    engine: AsyncEngine | None = None
    redis_client: Redis | None = None
    mcp_registry: McpRegistry | None = None
    deps: RunnerDeps | None = None
    session_factory: async_sessionmaker[AsyncSession] | None = None
    lock_conn: Any = None
    advisory_acquired = False

    try:
        # ---- 2) 独立资源（新 loop 内创建；不复用 app.db.* 全局客户端）
        engine = create_async_engine(
            resolved.DATABASE_URL,
            pool_size=2,
            max_overflow=2,
            pool_pre_ping=True,
            echo=False,
        )
        session_factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        redis_client = Redis.from_url(resolved.REDIS_URL, encoding="utf-8", decode_responses=True)
        mcp_registry = McpRegistry(
            endpoints={
                "it_ops": resolved.MCP_IT_OPS_URL,
                "industrial_scada": resolved.MCP_INDUSTRIAL_URL,
            }
        )
        await mcp_registry.start()

        # ---- 3) 单飞：PostgreSQL session 级 advisory lock（跨进程）
        lock_conn = await engine.connect()
        acquired = bool(
            (
                await lock_conn.execute(text(_TRY_ADVISORY_LOCK_SQL), {"key": ADVISORY_LOCK_KEY})
            ).scalar_one()
        )
        await lock_conn.commit()
        if not acquired:
            raise EvalRunBusyError("another evaluation runner holds the advisory lock")
        advisory_acquired = True

        if deps_factory is None:
            deps = _build_live_deps(resolved, session_factory, redis_client, mcp_registry)
        else:
            built = deps_factory(resolved, session_factory, redis_client, mcp_registry)
            deps = await built if asyncio.iscoroutine(built) else built

        # ---- 4) 清理崩溃遗留 evals6-% + 读取种子与 MCP 基线快照（只读）
        stale_reaped = await _reap_stale_eval_rows(session_factory)
        baseline = await _capture_baseline(session_factory, mcp_registry, resolved)

        # ---- 5) 确定性类：guard → saga（严格串行）→ compaction
        guard_results: list[dict[str, Any]] = []
        for sample in samples_by_cat["precondition_guardrail"]:
            guard_results.append(await _execute_guard_sample(sample, deps, ctx))
        saga_results: list[dict[str, Any]] = []
        for sample in samples_by_cat["saga_rollback"]:
            saga_results.append(await _execute_saga_sample(sample, deps, ctx))
        compact_results: list[dict[str, Any]] = []
        for sample in samples_by_cat["context_compaction"]:
            compact_results.append(await _execute_compaction_sample(sample, deps, ctx))

        # ---- 6) LLM 类：bitemp 与 RAG 共享有界并发
        bitemp_results, rag_results = await _run_llm_phase(
            samples_by_cat["bitemporal_conflict"],
            samples_by_cat["rag_grounding"],
            deps,
            ctx,
            concurrency=concurrency,
        )

        result_lists: dict[str, list[dict[str, Any]]] = {
            "bitemporal_conflict": bitemp_results,
            "precondition_guardrail": guard_results,
            "saga_rollback": saga_results,
            "context_compaction": compact_results,
            "rag_grounding": rag_results,
        }
        executed_by_category = {
            category: result_lists[category] for category in CATEGORIES if result_lists[category]
        }
        bundle = compute_metrics_bundle(executed_by_category)

        # ---- 7) 先清理本 run 的 evals6-% 行与 stream（使 cleanup 明细可随 eval_runs 持久化）
        cleanup_info: dict[str, Any] = {
            "removed": {},
            "deleted_redis_stream_keys": 0,
            "stale_reaped": stale_reaped,
        }
        try:
            cleanup_info["removed"] = await _delete_eval_threads(
                session_factory, sorted(ctx.thread_ids)
            )
        except Exception as exc:
            ctx.errors.append("cleanup_rows: " + _safe_error(exc, resolved))
        try:
            cleanup_info["deleted_redis_stream_keys"] = await _delete_eval_stream_keys(
                redis_client, key_prefix=resolved.REDIS_KEY_PREFIX
            )
        except Exception as exc:
            ctx.errors.append("cleanup_redis: " + _safe_error(exc, resolved))
        bundle["supporting_metrics"]["eval_rows_cleaned"] = dict(cleanup_info["removed"])

        # ---- 8) 末尾只读基线快照：验证 MCP 内存态是否恢复到运行前
        baseline_end = await _capture_baseline(session_factory, mcp_registry, resolved)
        baseline_mcp = baseline.get("mcp", {}) if isinstance(baseline, Mapping) else {}
        baseline_end_mcp = baseline_end.get("mcp", {}) if isinstance(baseline_end, Mapping) else {}
        global_mcp_ok = baseline_mcp == baseline_end_mcp and not any(
            isinstance(value, Mapping) and "error" in value for value in baseline_mcp.values()
        )
        bundle["supporting_metrics"]["mcp_baseline_restored"] = bool(
            bundle["supporting_metrics"].get("mcp_baseline_restored") and global_mcp_ok
        )

        # ---- 9) 组装报告 / metrics_json / details_json
        duration_ms = _elapsed_ms(started)
        total_cases = len(selected)
        metrics: dict[str, float] = bundle["metrics"]
        category_counts = {category: len(samples_by_cat[category]) for category in CATEGORIES}
        categories_detail: dict[str, Any] = {}
        for category in CATEGORIES:
            results = result_lists[category]
            if not results:
                continue
            category_stats = bundle["category_stats"].get(category, {"num": 0, "den": 0})
            categories_detail[category] = {
                "metric_key": CATEGORY_METRIC_KEYS[category],
                "num": category_stats["num"],
                "den": category_stats["den"],
                "formula": CATEGORY_FORMULAS[category],
                "samples": results,
            }
        details: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION_REPORT,
            "run_id": run_id,
            "domain_id": domain_id,
            "generated_at": datetime.now(UTC).isoformat(),
            "dataset": {
                "sha256": dataset_sha256,
                "total": len(all_samples),
                "selected": total_cases,
                "category_counts": category_counts,
            },
            "config": {
                "llm_model": resolved.LLM_MODEL,
                "embedding_model": resolved.EMBEDDING_MODEL,
                "compact_threshold_tokens": int(resolved.COMPACT_THRESHOLD_TOKENS),
                "llm_concurrency": concurrency,
            },
            "scope": {
                "executed_categories": [
                    category for category in CATEGORIES if result_lists[category]
                ],
                "skipped_categories": skipped_categories,
            },
            "supporting_metrics": bundle["supporting_metrics"],
            "quality_gates": bundle["quality_gates"],
            "categories": categories_detail,
            "baseline": baseline,
            "baseline_end": baseline_end,
            "cleanup": cleanup_info,
            "duration_ms": duration_ms,
            "errors": list(ctx.errors),
        }

        # ---- 10) 单事务写入 eval_runs；提交后返回
        await _persist_eval_run(
            session_factory,
            run_id=run_id,
            domain_id=domain_id,
            total_cases=total_cases,
            metrics=metrics,
            details=details,
        )
        return {
            "run_id": run_id,
            "domain_id": domain_id,
            "total_cases": total_cases,
            "metrics": metrics,
            "details": details,
            "duration_ms": duration_ms,
        }
    finally:
        # ---- finally：兜底清理（幂等，正常路径此时已为 0）+ 释放锁与资源
        # 只有持有 advisory lock 的本 run 才可清理 evals6-* 资源；busy 路径绝不能
        # 删除另一个正在运行的 runner 的行或 Redis stream
        if advisory_acquired and session_factory is not None and ctx.thread_ids:
            with suppress(Exception):
                await _delete_eval_threads(session_factory, sorted(ctx.thread_ids))
        if advisory_acquired and redis_client is not None:
            with suppress(Exception):
                await _delete_eval_stream_keys(redis_client, key_prefix=resolved.REDIS_KEY_PREFIX)
        if lock_conn is not None:
            if advisory_acquired:
                with suppress(Exception):
                    await lock_conn.execute(text(_UNLOCK_ADVISORY_SQL), {"key": ADVISORY_LOCK_KEY})
                    await lock_conn.commit()
            with suppress(Exception):
                await lock_conn.close()
        if mcp_registry is not None:
            with suppress(Exception):
                await mcp_registry.stop()
        if deps is not None:
            embedder = getattr(deps, "embedder", None)
            aclose = getattr(embedder, "aclose", None)
            if callable(aclose):
                with suppress(Exception):
                    await aclose()
        if redis_client is not None:
            with suppress(Exception):
                await redis_client.aclose()
        if engine is not None:
            with suppress(Exception):
                await engine.dispose()


# ---------------------------------------------------------------------------- 同步公共入口


def run_eval(domain_id: str = "all") -> dict[str, Any]:
    """同步运行离线评测并返回完整报告（已写入 ``eval_runs`` 且评测行已清理）。

    进程内 ``threading.Lock`` 非阻塞获取失败或 PG advisory lock 被占用时抛
    ``EvalRunBusyError``（``code == "EVAL_RUNNER_BUSY"``）；数据集非法抛
    ``EvalDatasetError`` 且不产生任何数据库写入。
    """
    if domain_id not in ALLOWED_DOMAINS:
        raise ValueError(f"invalid domain_id: {domain_id!r}; expected one of {ALLOWED_DOMAINS}")
    if not _PROCESS_LOCK.acquire(blocking=False):
        raise EvalRunBusyError("evaluation runner is already running in this process")
    try:
        return asyncio.run(_run_async(domain_id))
    finally:
        _PROCESS_LOCK.release()


run_evaluation = run_eval
run = run_eval


# ---------------------------------------------------------------------------- CLI


def _gate_failed(report: Mapping[str, Any]) -> list[str]:
    details = report.get("details")
    gates = details.get("quality_gates") if isinstance(details, Mapping) else None
    if not isinstance(gates, Mapping):
        return []
    return sorted(str(name) for name, value in gates.items() if value is False)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI：stdout 只输出一个最终 JSON 报告；进度/错误只写 stderr。"""
    parser = argparse.ArgumentParser(
        prog="evals.runner",
        description="AegisFlow Stage 6 offline evaluation runner (60 samples, 5 categories)",
    )
    parser.add_argument("--domain", choices=ALLOWED_DOMAINS, default="all")
    parser.add_argument("--output", default=None, help="write the full JSON report to PATH")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="exit with code 3 when a quality gate (guard/saga/readback) is not met",
    )
    args = parser.parse_args(argv)

    print(f"[evals] starting domain={args.domain}", file=sys.stderr)
    try:
        report = run_eval(args.domain)
    except EvalDatasetError as exc:
        print(f"[evals] dataset error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        try:
            settings_for_redact: Settings | None = load_runtime_settings()
        except Exception:
            settings_for_redact = None
        print(
            "[evals] run failed: " + _safe_error(exc, settings_for_redact, limit=800),
            file=sys.stderr,
        )
        return 2

    report_payload = json.dumps(report, ensure_ascii=False, sort_keys=True, default=_json_default)
    if args.output:
        try:
            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(
                    report, ensure_ascii=False, sort_keys=True, indent=2, default=_json_default
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"[evals] failed to write output file: {type(exc).__name__}", file=sys.stderr)
            return 2
    print(report_payload)
    print(
        f"[evals] completed run_id={report.get('run_id')} duration_ms={report.get('duration_ms')}",
        file=sys.stderr,
    )
    failed_gates = _gate_failed(report)
    if args.strict and failed_gates:
        print(
            "[evals] strict quality gate failed: " + ", ".join(failed_gates),
            file=sys.stderr,
        )
        return 3
    return 0


__all__ = [
    "ALLOWED_DOMAINS",
    "CATEGORIES",
    "CATEGORY_JUDGES",
    "DATASET_PATH",
    "EvalDatasetError",
    "EvalRunBusyError",
    "JUDGES",
    "RunnerDeps",
    "aggregate_compression",
    "bitemp_numeric_passes",
    "compute_metrics_bundle",
    "extract_mpa_values",
    "load_dataset",
    "load_runtime_settings",
    "main",
    "normalize_ws",
    "parse_rag_judge",
    "rag_anchor_hit",
    "run",
    "run_eval",
    "run_evaluation",
    "score_rag_judge",
    "score_rag_recall",
    "select_samples",
    "validate_dataset",
]


if __name__ == "__main__":
    raise SystemExit(main())
