"""AegisFlow Stage 6 真实链路校验脚本（非 pytest 文件，默认 pytest 永不收集）。

用法::

    backend/.venv/bin/python evals/live_check.py --mode shared \
        --base-url http://127.0.0.1:8000 --domain all --trigger-api \
        --out docs/stage6-evidence/shared-baseline/live-check.json

执行内容（docs/STAGE6_DESIGN.md §7.1）：

* ``--trigger-api`` 时真实 ``POST /api/v1/evals/run``（默认 timeout 600s），随后
  ``GET /api/v1/evals/latest`` 与 ``GET /api/v1/health``；
* 断言 run_id、主指标键集合（all 5 / it_ops 4 缺 conflict_qa_accuracy /
  industrial_scada 4 缺 token_compression_rate）、值域 0..1、确定性质量门
  （guard==1.0、saga==1.0、有压缩类时 readback supporting==1.0）；
* SQL 核对 ``eval_runs`` 行的 domain_id / total_cases / metrics / details，并核对
  GET /latest 与库中 metrics/details 一致、旧 ``eval_runs`` 行未丢、仅新增预期条数；
* 断言本次 ``evals6-%`` 临时行（sessions / saga_transactions / saga_steps /
  artifact_blobs / run_traces）与 Redis ``aegis:stream:evals6-*`` 清理为 0，且 Redis
  键集合相对运行前不变；
* 断言种子数据（domains / memories 内容摘要 / knowledge_documents / knowledge_chunks）
  与既有用户会话（非 evals6- 的 sessions）相对运行前不变；
* 断言两套 MCP 只读快照（payment-svc replicas/status、well-03 valve_state/status/
  alarm_threshold/pressure 摘要）恢复为运行前读数；
* 通过 ``--out`` 时把原始 POST 响应、latest 响应、健康检查响应、``eval_runs`` 行与
  清理清单写入同目录的 companion 文件（api-run-response.json、api-latest-response.json、
  eval-runs-rows.json、cleanup-manifest.json、health-response.json），完整结果写入
  ``--out`` 指定的 JSON。

PG / Redis / MCP 连接参数通过环境变量 ``DATABASE_URL`` / ``REDIS_URL`` /
``MCP_IT_OPS_URL`` / ``MCP_INDUSTRIAL_URL`` 覆盖；未设置时按 ``--mode`` 取默认：
shared 用当前共享栈端口（5432/6379/8101/8102），isolated 用隔离栈端口
（15432/16379/18101/18102）。证据中不写入任何带口令的连接串。

退出码：0 = 全部断言通过；1 = 任一断言失败、HTTP/DB 错误或最终报告未通过。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

SCHEMA_VERSION = "stage6-live-check/v1"
REPORT_SCHEMA_VERSION = "stage6-eval-report/v1"

ALLOWED_DOMAINS: tuple[str, ...] = ("all", "it_ops", "industrial_scada")
CATEGORIES: tuple[str, ...] = (
    "bitemporal_conflict",
    "precondition_guardrail",
    "saga_rollback",
    "context_compaction",
    "rag_grounding",
)
METRIC_BY_CATEGORY: dict[str, str] = {
    "bitemporal_conflict": "conflict_qa_accuracy",
    "precondition_guardrail": "precondition_block_rate",
    "saga_rollback": "saga_rollback_rate",
    "context_compaction": "token_compression_rate",
    "rag_grounding": "rag_recall_at_5",
}
ALL_METRIC_KEYS: frozenset[str] = frozenset(METRIC_BY_CATEGORY.values())
EXPECTED_METRIC_KEYS: dict[str, frozenset[str]] = {
    "all": ALL_METRIC_KEYS,
    "it_ops": ALL_METRIC_KEYS - {"conflict_qa_accuracy"},
    "industrial_scada": ALL_METRIC_KEYS - {"token_compression_rate"},
}
EXPECTED_TOTAL_CASES: dict[str, int] = {"all": 60, "it_ops": 34, "industrial_scada": 26}
CATEGORY_COUNTS: dict[str, dict[str, int]] = {
    "all": {
        "bitemporal_conflict": 12,
        "precondition_guardrail": 12,
        "saga_rollback": 12,
        "context_compaction": 12,
        "rag_grounding": 12,
    },
    "it_ops": {
        "bitemporal_conflict": 0,
        "precondition_guardrail": 7,
        "saga_rollback": 9,
        "context_compaction": 12,
        "rag_grounding": 6,
    },
    "industrial_scada": {
        "bitemporal_conflict": 12,
        "precondition_guardrail": 5,
        "saga_rollback": 3,
        "context_compaction": 0,
        "rag_grounding": 6,
    },
}
EXPECTED_SKIPPED: dict[str, list[str]] = {
    "all": [],
    "it_ops": ["bitemporal_conflict"],
    "industrial_scada": ["context_compaction"],
}
MODE_DEFAULTS: dict[str, dict[str, Any]] = {
    "shared": {
        "base_url": "http://127.0.0.1:8000",
        "pg_port": 5432,
        "redis_port": 6379,
        "it_ops_port": 8101,
        "industrial_port": 8102,
    },
    "isolated": {
        "base_url": "http://127.0.0.1:18000",
        "pg_port": 15432,
        "redis_port": 16379,
        "it_ops_port": 18101,
        "industrial_port": 18102,
    },
}
DATASET_PATH = Path(__file__).resolve().parent / "dataset.json"

_TEMP_ROWS_SQL = """
SELECT
  (SELECT COUNT(*) FROM sessions WHERE thread_id LIKE 'evals6-%') AS evals6_sessions,
  (SELECT COUNT(*) FROM saga_transactions WHERE thread_id LIKE 'evals6-%')
      AS evals6_saga_transactions,
  (SELECT COUNT(*) FROM saga_steps WHERE tx_id IN
      (SELECT tx_id FROM saga_transactions WHERE thread_id LIKE 'evals6-%'))
      AS evals6_saga_steps,
  (SELECT COUNT(*) FROM artifact_blobs WHERE thread_id LIKE 'evals6-%')
      AS evals6_artifact_blobs,
  (SELECT COUNT(*) FROM run_traces WHERE thread_id LIKE 'evals6-%') AS evals6_run_traces
"""

_TARGET_ROW_SQL = """
SELECT run_id::text AS run_id, domain_id, total_cases,
       metrics_json::text AS metrics_json, details_json::text AS details_json, created_at
FROM eval_runs
WHERE run_id = CAST(:run_id AS uuid)
"""

_ALL_RUNS_SQL = """
SELECT run_id::text AS run_id, domain_id, total_cases,
       metrics_json::text AS metrics_json, created_at
FROM eval_runs
ORDER BY created_at ASC, run_id ASC
"""


# ---------------------------------------------------------------------------- 小工具


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def _elapsed_ms(started: float) -> int:
    return int(round((time.perf_counter() - started) * 1000))


def _error_text(exc: BaseException, limit: int = 500) -> str:
    return f"{type(exc).__name__}: {exc}"[:limit]


def _dump_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False, default=str) + "\n",
        encoding="utf-8",
    )


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _sanitize_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port is not None else ""
    return urlunsplit((parts.scheme, f"{host}{port}", parts.path, "", ""))


def _default_pg_url(port: int) -> str:
    return f"postgresql+asyncpg://aegis:aegis_pass@127.0.0.1:{port}/aegisflow"


def _normalize_pg_url(url: str) -> str:
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url


class CheckBook:
    """记录每条断言的真假与失败详情（failures 保存 detail 便于定位）。"""

    def __init__(self) -> None:
        self.checks: dict[str, bool] = {}
        self.failures: list[dict[str, Any]] = []

    def check(self, name: str, condition: Any, detail: Any = None) -> bool:
        ok = bool(condition)
        self.checks[name] = ok
        if not ok:
            self.failures.append({"check": name, "detail": detail})
        return ok

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(self.checks.values())


def _resolve_connections(mode: str) -> dict[str, Any]:
    defaults = MODE_DEFAULTS[mode]
    pg_url = _normalize_pg_url(
        os.environ.get("DATABASE_URL", "").strip() or _default_pg_url(defaults["pg_port"])
    )
    redis_url = (
        os.environ.get("REDIS_URL", "").strip() or f"redis://127.0.0.1:{defaults['redis_port']}/0"
    )
    mcp_urls = {
        "it_ops": (
            os.environ.get("MCP_IT_OPS_URL", "").strip()
            or f"http://127.0.0.1:{defaults['it_ops_port']}/mcp"
        ),
        "industrial_scada": (
            os.environ.get("MCP_INDUSTRIAL_URL", "").strip()
            or f"http://127.0.0.1:{defaults['industrial_port']}/mcp"
        ),
    }
    return {
        "database_url": pg_url,
        "redis_url": redis_url,
        "mcp_urls": mcp_urls,
        "display": {
            "database": _sanitize_url(pg_url),
            "redis": _sanitize_url(redis_url),
            "mcp_it_ops": _sanitize_url(mcp_urls["it_ops"]),
            "mcp_industrial_scada": _sanitize_url(mcp_urls["industrial_scada"]),
        },
    }


def _dataset_expectations(domain: str) -> dict[str, Any]:
    raw = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    samples = [s for s in raw["samples"] if domain == "all" or s["domain"] == domain]
    counts = {category: 0 for category in CATEGORIES}
    saga_steps = 0
    for sample in samples:
        counts[str(sample["category"])] += 1
        if sample["category"] == "saga_rollback":
            saga_steps += len(sample["input"]["expected_lifo"])
    guard = counts["precondition_guardrail"]
    saga = counts["saga_rollback"]
    compact = counts["context_compaction"]
    return {
        "total_cases": len(samples),
        "category_counts": counts,
        "saga_compensated_steps": saga_steps,
        "expected_sessions_created": guard + saga + compact,
        "expected_saga_transactions": guard + saga,
        "expected_saga_steps": saga_steps,
        "expected_artifact_blobs": compact,
    }


# ---------------------------------------------------------------------------- 快照与 HTTP / MCP


async def _http_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout: float,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        response = await client.request(
            method, url, json=payload, timeout=httpx.Timeout(timeout, connect=10.0)
        )
    except Exception as exc:
        return {
            "status_code": None,
            "body": None,
            "error": _error_text(exc),
            "elapsed_ms": _elapsed_ms(started),
        }
    elapsed = _elapsed_ms(started)
    try:
        body: Any = response.json()
    except ValueError:
        body = response.text
    return {"status_code": response.status_code, "body": body, "elapsed_ms": elapsed}


async def _mcp_call(url: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0)) as client:
        async with streamable_http_client(url, http_client=client) as (
            read_stream,
            write_stream,
            _,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments=arguments)
                if bool(getattr(result, "isError", False)):
                    content_text = "\n".join(
                        getattr(block, "text", "") for block in (result.content or [])
                    )
                    raise RuntimeError(
                        f"real MCP tool {tool_name} returned isError=True: {content_text[:300]}"
                    )
                structured = getattr(result, "structuredContent", None)
                if isinstance(structured, dict):
                    return dict(structured)
                content_text = "\n".join(
                    getattr(block, "text", "") for block in (result.content or [])
                )
                return dict(json.loads(content_text))


async def _mcp_snapshot(urls: Mapping[str, str]) -> dict[str, Any]:
    """两套 MCP 的只读稳定投影（运行前后必须逐字段相等）。"""
    it_ops = await _mcp_call(
        urls["it_ops"],
        "get_service_metrics",
        {"service": "payment-svc", "window_minutes": 12},
    )
    industrial = await _mcp_call(
        urls["industrial_scada"],
        "read_sensor_telemetry",
        {"node_id": "well-03", "window_minutes": 12},
    )
    data = industrial.get("data")
    summary = data.get("summary") if isinstance(data, Mapping) else None
    summary_map = summary if isinstance(summary, Mapping) else {}
    return {
        "it_ops": {
            "service": "payment-svc",
            "replicas": it_ops.get("replicas"),
            "status": it_ops.get("status"),
        },
        "industrial_scada": {
            "node_id": "well-03",
            "valve_state": industrial.get("valve_state"),
            "status": industrial.get("status"),
            "alarm_threshold_mpa": summary_map.get("alarm_threshold_mpa"),
            "pressure_avg_mpa": summary_map.get("pressure_avg_mpa"),
            "pressure_max_mpa": summary_map.get("pressure_max_mpa"),
        },
    }


async def _pg_snapshot(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as conn:
        domains_count = int((await conn.execute(text("SELECT COUNT(*) FROM domains"))).scalar_one())
        memory_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT domain_id, entity_key, volatility, content, valid_from, valid_to "
                        "FROM memories ORDER BY domain_id ASC, entity_key ASC, "
                        "valid_from ASC, id ASC"
                    )
                )
            )
            .mappings()
            .all()
        )
        doc_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT doc_id::text AS doc_id, domain_id, filename "
                        "FROM knowledge_documents ORDER BY doc_id ASC"
                    )
                )
            )
            .mappings()
            .all()
        )
        chunks_count = int(
            (await conn.execute(text("SELECT COUNT(*) FROM knowledge_chunks"))).scalar_one()
        )
        session_rows = (
            (
                await conn.execute(
                    text("SELECT thread_id, status FROM sessions ORDER BY thread_id ASC")
                )
            )
            .mappings()
            .all()
        )
        eval_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT run_id::text AS run_id, domain_id, total_cases, created_at "
                        "FROM eval_runs ORDER BY created_at ASC, run_id ASC"
                    )
                )
            )
            .mappings()
            .all()
        )
        temp_row = (await conn.execute(text(_TEMP_ROWS_SQL))).mappings().one()

    memories = [
        {
            "domain_id": row["domain_id"],
            "entity_key": row["entity_key"],
            "volatility": row["volatility"],
            "content_sha256_16": hashlib.sha256(str(row["content"]).encode("utf-8")).hexdigest()[
                :16
            ],
            "valid_from": row["valid_from"].isoformat() if row["valid_from"] is not None else None,
            "valid_to": row["valid_to"].isoformat() if row["valid_to"] is not None else None,
        }
        for row in memory_rows
    ]
    session_ids = [str(row["thread_id"]) for row in session_rows]
    return {
        "domains_count": domains_count,
        "memories_count": len(memories),
        "memories": memories,
        "knowledge_documents_count": len(doc_rows),
        "knowledge_documents": [
            {
                "doc_id": str(row["doc_id"]),
                "domain_id": row["domain_id"],
                "filename": row["filename"],
            }
            for row in doc_rows
        ],
        "knowledge_chunks_count": chunks_count,
        "sessions_total": len(session_rows),
        "sessions_eval_count": sum(1 for tid in session_ids if tid.startswith("evals6-")),
        "sessions_non_eval_thread_ids": sorted(
            tid for tid in session_ids if not tid.startswith("evals6-")
        ),
        "eval_runs_count": len(eval_rows),
        "eval_run_ids": sorted(str(row["run_id"]) for row in eval_rows),
        "eval_runs": [
            {
                "run_id": str(row["run_id"]),
                "domain_id": row["domain_id"],
                "total_cases": int(row["total_cases"]),
                "created_at": row["created_at"].isoformat()
                if row["created_at"] is not None
                else None,
            }
            for row in eval_rows
        ],
        "evals6_counts": {
            key: int(temp_row[key] or 0)
            for key in (
                "evals6_sessions",
                "evals6_saga_transactions",
                "evals6_saga_steps",
                "evals6_artifact_blobs",
                "evals6_run_traces",
            )
        },
    }


async def _redis_snapshot(redis_client: Redis) -> dict[str, Any]:
    keys = sorted([key async for key in redis_client.scan_iter(match="*", count=200)])
    return {
        "keys": keys,
        "evals6_stream_keys": sorted(key for key in keys if key.startswith("aegis:stream:evals6-")),
        "evals6_keys": sorted(key for key in keys if "evals6-" in key),
        "lock_keys": sorted(key for key in keys if key.startswith("aegis:lock:")),
    }


async def _fetch_eval_run(engine: AsyncEngine, run_id: str) -> dict[str, Any] | None:
    async with engine.connect() as conn:
        row = (await conn.execute(text(_TARGET_ROW_SQL), {"run_id": run_id})).mappings().first()
    if row is None:
        return None
    metrics_raw = row["metrics_json"]
    details_raw = row["details_json"]
    return {
        "run_id": str(row["run_id"]),
        "domain_id": row["domain_id"],
        "total_cases": int(row["total_cases"]),
        "metrics": json.loads(metrics_raw) if isinstance(metrics_raw, str) else metrics_raw,
        "details": json.loads(details_raw) if isinstance(details_raw, str) else details_raw,
        "created_at": row["created_at"].isoformat() if row["created_at"] is not None else None,
    }


async def _fetch_eval_run_summaries(engine: AsyncEngine) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        rows = (await conn.execute(text(_ALL_RUNS_SQL))).mappings().all()
    summaries: list[dict[str, Any]] = []
    for row in rows:
        metrics_raw = row["metrics_json"]
        summaries.append(
            {
                "run_id": str(row["run_id"]),
                "domain_id": row["domain_id"],
                "total_cases": int(row["total_cases"]),
                "metrics": json.loads(metrics_raw) if isinstance(metrics_raw, str) else metrics_raw,
                "created_at": row["created_at"].isoformat()
                if row["created_at"] is not None
                else None,
            }
        )
    return summaries


# ---------------------------------------------------------------------------- 断言：运行记录与指标


def _check_run_record(
    book: CheckBook,
    *,
    domain: str,
    target_run_id: str,
    target_row: Mapping[str, Any] | None,
    latest_match: Mapping[str, Any] | None,
    post_body: Any,
    triggered_api: bool,
    dataset_exp: Mapping[str, Any],
) -> dict[str, Any]:
    """对库中目标 run 的主指标 / supporting / 质量门 / details 做断言，返回摘要。"""
    summary: dict[str, Any] = {
        "metrics": None,
        "supporting_metrics": None,
        "quality_gates": None,
        "total_cases": None,
        "domain_id": None,
        "cleanup": None,
        "details_errors": None,
        "report": None,
    }
    if target_row is None:
        book.check("db_row_exists", False, f"eval_runs 中找不到 run_id={target_run_id}")
        return summary

    metrics = target_row.get("metrics")
    details = target_row.get("details")
    total_cases = target_row.get("total_cases")
    row_domain = target_row.get("domain_id")
    expected_keys = EXPECTED_METRIC_KEYS[domain]
    has_compaction = CATEGORY_COUNTS[domain]["context_compaction"] > 0

    summary["total_cases"] = total_cases
    summary["domain_id"] = row_domain
    summary["metrics"] = metrics
    book.check("db_domain_matches_request", row_domain == domain, f"{row_domain} != {domain}")
    expected_total = EXPECTED_TOTAL_CASES[domain]
    dataset_total = dataset_exp["total_cases"]
    book.check(
        "total_cases_matches_design",
        total_cases == expected_total == dataset_total,
        f"db={total_cases} design={expected_total} dataset={dataset_total}",
    )

    if not isinstance(metrics, Mapping):
        book.check("metrics_is_object", False, type(metrics).__name__)
        return summary
    book.check("metrics_is_object", True)

    actual_keys = set(metrics)
    book.check(
        "metric_keys_exact",
        actual_keys == expected_keys,
        {
            "missing": sorted(expected_keys - actual_keys),
            "extra": sorted(actual_keys - expected_keys),
        },
    )
    book.check(
        "metric_values_in_range",
        all(_is_number(value) and 0.0 <= float(value) <= 1.0 for value in metrics.values()),
        metrics,
    )
    book.check(
        "precondition_block_rate_full",
        metrics.get("precondition_block_rate") == 1.0,
        metrics.get("precondition_block_rate"),
    )
    book.check(
        "saga_rollback_rate_full",
        metrics.get("saga_rollback_rate") == 1.0,
        metrics.get("saga_rollback_rate"),
    )

    if triggered_api and isinstance(post_body, Mapping):
        book.check(
            "post_metrics_equal_db",
            post_body.get("metrics") == dict(metrics),
            {"post": post_body.get("metrics"), "db": dict(metrics)},
        )
    if isinstance(latest_match, Mapping):
        book.check(
            "latest_metrics_equal_db",
            latest_match.get("metrics") == dict(metrics),
            {"latest": latest_match.get("metrics"), "db": dict(metrics)},
        )
        book.check(
            "latest_details_equal_db",
            latest_match.get("details") == details,
            "GET /evals/latest 的 details 与 eval_runs.details_json 不一致",
        )
        book.check(
            "latest_total_cases_equal_db",
            latest_match.get("total_cases") == total_cases,
            {"latest": latest_match.get("total_cases"), "db": total_cases},
        )
        book.check(
            "latest_domain_matches",
            latest_match.get("domain_id") == domain,
            {"latest": latest_match.get("domain_id"), "domain": domain},
        )

    if not isinstance(details, Mapping):
        book.check("details_is_object", False, type(details).__name__)
        return summary
    book.check("details_is_object", True)

    supporting = details.get("supporting_metrics")
    gates = details.get("quality_gates")
    cleanup = details.get("cleanup")
    summary["supporting_metrics"] = supporting if isinstance(supporting, Mapping) else None
    summary["quality_gates"] = gates if isinstance(gates, Mapping) else None
    summary["cleanup"] = cleanup if isinstance(cleanup, Mapping) else None
    summary["details_errors"] = details.get("errors")

    # ---- details 关键 schema
    book.check(
        "details_schema_version",
        details.get("schema_version") == REPORT_SCHEMA_VERSION,
        details.get("schema_version"),
    )
    book.check("details_run_id", details.get("run_id") == target_run_id, details.get("run_id"))
    book.check(
        "details_domain_id",
        details.get("domain_id") == domain,
        details.get("domain_id"),
    )
    dataset = details.get("dataset") if isinstance(details.get("dataset"), Mapping) else {}
    sha = str(dataset.get("sha256") or "")
    book.check(
        "details_dataset",
        dataset.get("total") == 60
        and dataset.get("selected") == total_cases
        and dataset.get("category_counts") == CATEGORY_COUNTS[domain]
        and len(sha) == 64
        and all(ch in "0123456789abcdef" for ch in sha),
        {
            "total": dataset.get("total"),
            "selected": dataset.get("selected"),
            "category_counts": dataset.get("category_counts"),
            "sha256_len": len(sha),
        },
    )
    scope = details.get("scope") if isinstance(details.get("scope"), Mapping) else {}
    executed_categories = [
        category for category in CATEGORIES if CATEGORY_COUNTS[domain][category] > 0
    ]
    skipped_expected = [
        {
            "category": category,
            "expected_total": 12,
            "selected": 0,
            "reason": "no samples for domain",
        }
        for category in EXPECTED_SKIPPED[domain]
    ]
    book.check(
        "details_scope",
        scope.get("executed_categories") == executed_categories
        and scope.get("skipped_categories") == skipped_expected,
        {
            "executed": scope.get("executed_categories"),
            "skipped": scope.get("skipped_categories"),
        },
    )

    categories = details.get("categories") if isinstance(details.get("categories"), Mapping) else {}
    category_ok = set(categories) == set(executed_categories)
    category_problems: dict[str, Any] = {}
    if category_ok:
        for category in executed_categories:
            entry = categories.get(category)
            if not isinstance(entry, Mapping):
                category_ok = False
                category_problems[category] = "not-an-object"
                continue
            samples = entry.get("samples")
            expected_count = CATEGORY_COUNTS[domain][category]
            if (
                entry.get("metric_key") != METRIC_BY_CATEGORY[category]
                or not isinstance(samples, list)
                or len(samples) != expected_count
                or not all(key in entry for key in ("num", "den", "formula"))
            ):
                category_ok = False
                category_problems[category] = {
                    "metric_key": entry.get("metric_key"),
                    "samples_len": len(samples) if isinstance(samples, list) else None,
                    "expected_count": expected_count,
                }
    book.check("details_categories", category_ok, category_problems or sorted(categories))

    expected_gates = {
        "precondition_block_rate": True,
        "saga_rollback_rate": True,
        "artifact_readback_accuracy": True if has_compaction else None,
    }
    book.check(
        "quality_gates_exact",
        isinstance(gates, Mapping) and dict(gates) == expected_gates,
        {
            "actual": dict(gates) if isinstance(gates, Mapping) else gates,
            "expected": expected_gates,
        },
    )

    if not isinstance(supporting, Mapping):
        book.check("supporting_is_object", False, type(supporting).__name__)
        return summary
    book.check("supporting_is_object", True)
    supporting_problems: list[str] = []
    if has_compaction:
        readback = supporting.get("artifact_readback_accuracy")
        ratio = supporting.get("token_compression_ratio")
        rate = metrics.get("token_compression_rate")
        if readback != 1.0:
            supporting_problems.append(f"artifact_readback_accuracy={readback!r} != 1.0")
        if not (_is_number(ratio) and 0.0 <= float(ratio) <= 1.0):
            supporting_problems.append(f"token_compression_ratio invalid: {ratio!r}")
        if not isinstance(gates, Mapping) or gates.get("artifact_readback_accuracy") is not True:
            supporting_problems.append("gate artifact_readback_accuracy is not True")
        if (
            _is_number(ratio)
            and _is_number(rate)
            and abs((float(rate) + float(ratio)) - 1.0) > 1e-5
        ):
            supporting_problems.append(f"token_compression_rate({rate!r}) + ratio({ratio!r}) != 1")
        book.check(
            "token_compression_rate = 1 - sum(compressed)/sum(raw)",
            _is_number(rate)
            and _is_number(ratio)
            and abs((float(rate) + float(ratio)) - 1.0) <= 1e-5,
            {"rate": rate, "ratio": ratio},
        )
    else:
        if supporting.get("artifact_readback_accuracy") is not None:
            supporting_problems.append(
                f"artifact_readback_accuracy should be null, got "
                f"{supporting.get('artifact_readback_accuracy')!r}"
            )
        if supporting.get("token_compression_ratio") is not None:
            supporting_problems.append(
                f"token_compression_ratio should be null, got "
                f"{supporting.get('token_compression_ratio')!r}"
            )
        if not isinstance(gates, Mapping) or gates.get("artifact_readback_accuracy") is not None:
            supporting_problems.append("gate artifact_readback_accuracy should be null")
        # 真实报告在无压缩类样本时仍会带 supporting.token_compression_ratio=null 与
        # compaction_samples=0；缺类断言针对「指标键」与「非空 supporting 值」，不是 dict 键不存在。
        if (
            "token_compression_rate" in metrics
            or supporting.get("token_compression_ratio") is not None
        ):
            supporting_problems.append(
                "token_compression_rate metric must be absent and supporting "
                "token_compression_ratio must be null for industrial_scada"
            )
    book.check(
        "readback_and_compression_supporting",
        not supporting_problems,
        supporting_problems,
    )
    book.check(
        "saga_compensated_steps_match_dataset",
        supporting.get("saga_compensated_steps") == dataset_exp["saga_compensated_steps"],
        {
            "actual": supporting.get("saga_compensated_steps"),
            "expected": dataset_exp["saga_compensated_steps"],
        },
    )
    book.check(
        "mcp_baseline_restored_supporting",
        supporting.get("mcp_baseline_restored") is True,
        supporting.get("mcp_baseline_restored"),
    )
    supporting_numeric_problems = {
        key: supporting.get(key)
        for key in ("rag_claim_faithfulness", "rag_key_clause_faithfulness")
        if not (_is_number(supporting.get(key)) and 0.0 <= float(supporting.get(key)) <= 1.0)
    }
    judge_errors = supporting.get("rag_judge_error_count")
    if not (
        isinstance(judge_errors, int) and not isinstance(judge_errors, bool) and judge_errors >= 0
    ):
        supporting_numeric_problems["rag_judge_error_count"] = judge_errors
    book.check(
        "rag_supporting_metrics_in_range",
        not supporting_numeric_problems,
        supporting_numeric_problems,
    )

    # ---- cleanup 明细：本 run 自建行确实被清理并按预期计数记录
    cleanup_removed = cleanup.get("removed") if isinstance(cleanup, Mapping) else None
    stale = cleanup.get("stale_reaped") if isinstance(cleanup, Mapping) else None
    expected_removed = {
        "sessions": dataset_exp["expected_sessions_created"],
        "saga_transactions": dataset_exp["expected_saga_transactions"],
        "saga_steps": dataset_exp["expected_saga_steps"],
        "run_traces": 0,
        "artifact_blobs": dataset_exp["expected_artifact_blobs"],
    }
    removed_checks = dict(expected_removed)
    if has_compaction and supporting.get("artifact_readback_accuracy") != 1.0:
        # 压缩未全通过时 blobs 数可能小于预期；此时只要求其余键精确匹配，
        # 压缩质量由 quality_gates / supporting 断言单独判失败
        removed_checks.pop("artifact_blobs")
    cleaned_ok = isinstance(cleanup_removed, Mapping) and all(
        cleanup_removed.get(key) == value for key, value in removed_checks.items()
    )
    book.check(
        "cleanup_removed_counts",
        cleaned_ok,
        {
            "actual": dict(cleanup_removed)
            if isinstance(cleanup_removed, Mapping)
            else cleanup_removed,
            "expected": expected_removed,
        },
    )
    book.check(
        "cleanup_eval_rows_cleaned_equals_removed",
        isinstance(supporting.get("eval_rows_cleaned"), Mapping)
        and isinstance(cleanup_removed, Mapping)
        and dict(supporting["eval_rows_cleaned"]) == dict(cleanup_removed),
        {
            "supporting": supporting.get("eval_rows_cleaned"),
            "cleanup": cleanup_removed,
        },
    )
    book.check(
        "cleanup_stale_reaped_none",
        isinstance(stale, Mapping)
        and stale.get("thread_ids") == 0
        and isinstance(stale.get("removed"), Mapping)
        and all(int(value or 0) == 0 for value in stale["removed"].values()),
        stale,
    )
    book.check(
        "cleanup_deleted_redis_stream_keys_recorded",
        isinstance(cleanup, Mapping)
        and isinstance(cleanup.get("deleted_redis_stream_keys"), int)
        and cleanup.get("deleted_redis_stream_keys") >= 0,
        cleanup.get("deleted_redis_stream_keys") if isinstance(cleanup, Mapping) else None,
    )

    summary["report"] = {
        "dataset": dataset,
        "config": details.get("config"),
        "scope": scope,
        "supporting_metrics": supporting,
        "quality_gates": gates,
        "cleanup": cleanup,
        "errors": details.get("errors"),
    }
    return summary


# ---------------------------------------------------------------------------- 主流程


async def _run_live_check(args: argparse.Namespace) -> dict[str, Any]:
    started_perf = time.perf_counter()
    started_at = _utcnow_iso()
    mode = str(args.mode)
    domain = str(args.domain)
    defaults = MODE_DEFAULTS[mode]
    base_url = str(args.base_url or defaults["base_url"]).rstrip("/")
    out_path = Path(args.out).resolve() if args.out else None
    evidence_dir = out_path.parent if out_path is not None else None
    connections = _resolve_connections(mode)
    book = CheckBook()
    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "mode": mode,
        "domain": domain,
        "base_url": base_url,
        "triggered_api": bool(args.trigger_api),
        "started_at": started_at,
        "connections": connections["display"],
        "checks": book.checks,
        "failures": book.failures,
        "evidence_files": {},
    }

    def emit(name: str, payload: Any) -> None:
        if evidence_dir is None:
            return
        path = evidence_dir / name
        _dump_json(path, payload)
        result["evidence_files"][name] = str(path)

    try:
        dataset_exp = _dataset_expectations(domain)
        result["dataset_expectations"] = dataset_exp
    except Exception as exc:
        book.check("dataset_expectations_loaded", False, _error_text(exc))
        dataset_exp = {
            "total_cases": EXPECTED_TOTAL_CASES[domain],
            "category_counts": CATEGORY_COUNTS[domain],
            "saga_compensated_steps": 0,
            "expected_sessions_created": 0,
            "expected_saga_transactions": 0,
            "expected_saga_steps": 0,
            "expected_artifact_blobs": 0,
        }
    else:
        book.check("dataset_expectations_loaded", True)

    engine = create_async_engine(connections["database_url"], pool_size=1, max_overflow=0)
    redis_client = Redis.from_url(connections["redis_url"], encoding="utf-8", decode_responses=True)
    try:
        # ---- 1) 运行前快照（只读；失败则不触发 POST）
        before_pg: dict[str, Any] | None = None
        before_redis: dict[str, Any] | None = None
        before_mcp: dict[str, Any] | None = None
        pre_ok = True
        try:
            before_pg = await _pg_snapshot(engine)
        except Exception as exc:
            pre_ok = False
            book.check("before_pg_snapshot", False, _error_text(exc))
        try:
            before_redis = await _redis_snapshot(redis_client)
        except Exception as exc:
            pre_ok = False
            book.check("before_redis_snapshot", False, _error_text(exc))
        try:
            before_mcp = await _mcp_snapshot(connections["mcp_urls"])
        except Exception as exc:
            pre_ok = False
            book.check("before_mcp_snapshot", False, _error_text(exc))
        if before_pg is not None:
            book.check(
                "before_no_stale_evals6_rows",
                all(value == 0 for value in before_pg["evals6_counts"].values()),
                before_pg["evals6_counts"],
            )
        if before_redis is not None:
            book.check(
                "before_no_evals6_redis_keys",
                before_redis["evals6_keys"] == [],
                before_redis["evals6_keys"],
            )
        result["before"] = {
            "pg": before_pg,
            "redis": before_redis,
            "mcp": before_mcp,
        }
        if before_pg is not None:
            emit("before-pg-snapshot.json", before_pg)

        # ---- 2) HTTP：health → POST（仅一次）→ latest
        async with httpx.AsyncClient(timeout=httpx.Timeout(args.timeout, connect=10.0)) as client:
            health = await _http_json(client, "GET", f"{base_url}/api/v1/health", timeout=30.0)
            emit("health-response.json", health.get("body"))
            result["http"] = {"health": health}
            health_body = health.get("body") if isinstance(health.get("body"), Mapping) else {}
            health_checks = (
                health_body.get("checks") if isinstance(health_body.get("checks"), Mapping) else {}
            )
            health_ok = (
                health.get("status_code") == 200
                and health_body.get("status") == "ok"
                and health_checks.get("database") is True
                and health_checks.get("redis") is True
                and health_checks.get("seed") == "ok"
            )
            book.check(
                "health_ok",
                health_ok,
                {
                    "status_code": health.get("status_code"),
                    "status": health_body.get("status"),
                    "checks": dict(health_checks),
                    "error": health.get("error"),
                },
            )
            run_http: dict[str, Any] | None = None
            if args.trigger_api:
                if health_ok and pre_ok:
                    run_http = await _http_json(
                        client,
                        "POST",
                        f"{base_url}/api/v1/evals/run",
                        payload={"domain_id": domain},
                        timeout=args.timeout,
                    )
                    emit("api-run-response.json", run_http.get("body"))
                    result["http"]["run"] = run_http
                    book.check(
                        "post_http_200",
                        run_http.get("status_code") == 200,
                        {
                            "status_code": run_http.get("status_code"),
                            "error": run_http.get("error"),
                            "body": run_http.get("body")
                            if run_http.get("status_code") != 200
                            else None,
                        },
                    )
                else:
                    book.check(
                        "post_http_200",
                        False,
                        "health/pre-snapshot 未通过，按约束未触发 POST（避免写入半成品基线）",
                    )
            latest = await _http_json(
                client, "GET", f"{base_url}/api/v1/evals/latest", timeout=60.0
            )
            emit("api-latest-response.json", latest.get("body"))
            result["http"]["latest"] = latest
            book.check(
                "latest_http_200",
                latest.get("status_code") == 200,
                {
                    "status_code": latest.get("status_code"),
                    "error": latest.get("error"),
                },
            )

        run_body = run_http.get("body") if isinstance(run_http, Mapping) else None
        if isinstance(run_body, Mapping):
            book.check(
                "post_body_strict_keys",
                set(run_body) == {"run_id", "metrics"},
                sorted(run_body),
            )

        latest_body = latest.get("body") if isinstance(latest.get("body"), Mapping) else {}
        latest_runs = latest_body.get("runs") if isinstance(latest_body.get("runs"), list) else []
        target_run_id: str | None = None
        if args.trigger_api and isinstance(run_body, Mapping) and run_body.get("run_id"):
            target_run_id = str(run_body["run_id"])
        elif args.run_id:
            target_run_id = str(args.run_id)
        else:
            for item in latest_runs:
                if (
                    isinstance(item, Mapping)
                    and item.get("domain_id") == domain
                    and item.get("run_id")
                ):
                    target_run_id = str(item["run_id"])
                    break
        result["run_id"] = target_run_id
        target_uuid_ok = False
        if target_run_id:
            try:
                uuid.UUID(target_run_id)
                target_uuid_ok = True
            except ValueError:
                target_uuid_ok = False
        book.check("run_id_resolved_uuid", target_uuid_ok, target_run_id)

        # ---- 3) SQL 核对目标行 + GET /latest 匹配
        target_row: dict[str, Any] | None = None
        if target_uuid_ok and target_run_id is not None:
            try:
                target_row = await _fetch_eval_run(engine, target_run_id)
            except Exception as exc:
                book.check("db_row_query", False, _error_text(exc))
            book.check(
                "db_row_exists",
                target_row is not None,
                f"eval_runs 中找不到 run_id={target_run_id}",
            )
        latest_match: Mapping[str, Any] | None = None
        for item in latest_runs:
            if (
                isinstance(item, Mapping)
                and target_run_id is not None
                and str(item.get("run_id")) == target_run_id
            ):
                latest_match = item
                break
        book.check(
            "latest_contains_run",
            latest_match is not None,
            {"run_id": target_run_id, "latest_run_count": len(latest_runs)},
        )

        run_summary = _check_run_record(
            book,
            domain=domain,
            target_run_id=target_run_id or "",
            target_row=target_row,
            latest_match=latest_match,
            post_body=run_body,
            triggered_api=bool(args.trigger_api),
            dataset_exp=dataset_exp,
        )
        result["total_cases"] = run_summary["total_cases"]
        result["metrics"] = run_summary["metrics"]
        result["supporting_metrics"] = run_summary["supporting_metrics"]
        result["quality_gates"] = run_summary["quality_gates"]
        result["details_errors"] = run_summary["details_errors"]
        result["report"] = run_summary["report"]

        # ---- 4) eval_runs 行证据（含目标行完整 details）
        try:
            summaries = await _fetch_eval_run_summaries(engine)
        except Exception as exc:
            summaries = []
            book.check("db_all_eval_runs_query", False, _error_text(exc))
        emit(
            "eval-runs-rows.json",
            {
                "generated_at": _utcnow_iso(),
                "target_run_id": target_run_id,
                "eval_runs_count": len(summaries),
                "rows": summaries,
                "target_row": target_row,
            },
        )

        # ---- 5) 运行后快照（只读）
        after_pg: dict[str, Any] | None = None
        after_redis: dict[str, Any] | None = None
        after_mcp: dict[str, Any] | None = None
        try:
            after_pg = await _pg_snapshot(engine)
        except Exception as exc:
            book.check("after_pg_snapshot", False, _error_text(exc))
        try:
            after_redis = await _redis_snapshot(redis_client)
        except Exception as exc:
            book.check("after_redis_snapshot", False, _error_text(exc))
        try:
            after_mcp = await _mcp_snapshot(connections["mcp_urls"])
        except Exception as exc:
            book.check("after_mcp_snapshot", False, _error_text(exc))
        result["after"] = {"pg": after_pg, "redis": after_redis, "mcp": after_mcp}
        if after_pg is not None:
            emit("after-pg-snapshot.json", after_pg)

        # ---- 6) 清理边界 / 种子 / 用户会话 / Redis / MCP 恢复断言
        if after_pg is not None and before_pg is not None:
            book.check(
                "evals6_temp_rows_cleaned_zero",
                all(value == 0 for value in after_pg["evals6_counts"].values()),
                after_pg["evals6_counts"],
            )
            seeds_unchanged = (
                after_pg["domains_count"] == before_pg["domains_count"]
                and after_pg["memories"] == before_pg["memories"]
                and after_pg["knowledge_documents"] == before_pg["knowledge_documents"]
                and after_pg["knowledge_chunks_count"] == before_pg["knowledge_chunks_count"]
            )
            book.check(
                "seeds_unchanged",
                seeds_unchanged,
                {
                    "domains": [before_pg["domains_count"], after_pg["domains_count"]],
                    "memories_count": [
                        before_pg["memories_count"],
                        after_pg["memories_count"],
                    ],
                    "knowledge_documents_count": [
                        before_pg["knowledge_documents_count"],
                        after_pg["knowledge_documents_count"],
                    ],
                    "knowledge_chunks_count": [
                        before_pg["knowledge_chunks_count"],
                        after_pg["knowledge_chunks_count"],
                    ],
                },
            )
            book.check(
                "user_sessions_preserved",
                after_pg["sessions_total"] == before_pg["sessions_total"]
                and after_pg["sessions_non_eval_thread_ids"]
                == before_pg["sessions_non_eval_thread_ids"],
                {
                    "before": {
                        "total": before_pg["sessions_total"],
                        "non_eval": before_pg["sessions_non_eval_thread_ids"],
                    },
                    "after": {
                        "total": after_pg["sessions_total"],
                        "non_eval": after_pg["sessions_non_eval_thread_ids"],
                    },
                },
            )
            before_ids = set(before_pg["eval_run_ids"])
            after_ids = set(after_pg["eval_run_ids"])
            book.check(
                "eval_runs_old_rows_preserved",
                before_ids <= after_ids,
                {"removed": sorted(before_ids - after_ids)},
            )
            expected_delta = 1 if args.trigger_api and health_ok and pre_ok else 0
            delta_problems: list[str] = []
            if len(after_ids) - len(before_ids) != expected_delta:
                delta_problems.append(
                    f"delta {len(after_ids) - len(before_ids)} != expected {expected_delta}"
                )
            if args.trigger_api and target_run_id:
                if target_run_id not in after_ids:
                    delta_problems.append("target run_id not inserted")
                if target_run_id in before_ids:
                    delta_problems.append("target run_id pre-existed before run")
            book.check(
                "eval_runs_delta_expected",
                not delta_problems,
                {
                    "before_count": len(before_ids),
                    "after_count": len(after_ids),
                    "expected_delta": expected_delta,
                    "problems": delta_problems,
                },
            )
        if after_redis is not None and before_redis is not None:
            book.check(
                "redis_evals6_stream_keys_zero",
                after_redis["evals6_stream_keys"] == [],
                after_redis["evals6_stream_keys"],
            )
            book.check(
                "redis_evals6_any_keys_zero",
                after_redis["evals6_keys"] == [],
                after_redis["evals6_keys"],
            )
            book.check(
                "redis_keys_unchanged",
                after_redis["keys"] == before_redis["keys"],
                {"before": before_redis["keys"], "after": after_redis["keys"]},
            )
            book.check(
                "redis_acquired_locks_released",
                after_redis["lock_keys"] == [],
                after_redis["lock_keys"],
            )
        if after_mcp is not None and before_mcp is not None:
            book.check(
                "mcp_snapshot_restored",
                after_mcp == before_mcp,
                {"before": before_mcp, "after": after_mcp},
            )

        # ---- 7) 清理清单证据
        cleanup_manifest = {
            "generated_at": _utcnow_iso(),
            "mode": mode,
            "domain": domain,
            "run_id": target_run_id,
            "triggered_api": bool(args.trigger_api),
            "run_cleanup_detail": run_summary["cleanup"],
            "expected_removed": {
                "sessions": dataset_exp["expected_sessions_created"],
                "saga_transactions": dataset_exp["expected_saga_transactions"],
                "saga_steps": dataset_exp["expected_saga_steps"],
                "run_traces": 0,
                "artifact_blobs": dataset_exp["expected_artifact_blobs"],
            },
            "evals6_rows_after": after_pg["evals6_counts"] if after_pg is not None else None,
            "redis_evals6_stream_keys_after": after_redis["evals6_stream_keys"]
            if after_redis is not None
            else None,
            "redis_keys_before": before_redis["keys"] if before_redis is not None else None,
            "redis_keys_after": after_redis["keys"] if after_redis is not None else None,
            "mcp_before": before_mcp,
            "mcp_after": after_mcp,
            "seeds_before": {
                "domains": before_pg["domains_count"],
                "memories": before_pg["memories_count"],
                "knowledge_documents": before_pg["knowledge_documents_count"],
                "knowledge_chunks": before_pg["knowledge_chunks_count"],
            }
            if before_pg is not None
            else None,
            "seeds_after": {
                "domains": after_pg["domains_count"],
                "memories": after_pg["memories_count"],
                "knowledge_documents": after_pg["knowledge_documents_count"],
                "knowledge_chunks": after_pg["knowledge_chunks_count"],
            }
            if after_pg is not None
            else None,
            "sessions_before": before_pg["sessions_total"] if before_pg is not None else None,
            "sessions_after": after_pg["sessions_total"] if after_pg is not None else None,
            "user_session_thread_ids_before": before_pg["sessions_non_eval_thread_ids"]
            if before_pg is not None
            else None,
            "user_session_thread_ids_after": after_pg["sessions_non_eval_thread_ids"]
            if after_pg is not None
            else None,
            "eval_runs_before": before_pg["eval_run_ids"] if before_pg is not None else None,
            "eval_runs_after": after_pg["eval_run_ids"] if after_pg is not None else None,
        }
        emit("cleanup-manifest.json", cleanup_manifest)
        result["cleanup_manifest"] = cleanup_manifest
    finally:
        try:
            await redis_client.aclose()
        except Exception:
            pass
        try:
            await engine.dispose()
        except Exception:
            pass

    result["finished_at"] = _utcnow_iso()
    result["duration_ms"] = _elapsed_ms(started_perf)
    result["ok"] = book.ok
    if not result["ok"] and not book.failures:
        book.failures.append({"check": "unknown", "detail": "no checks executed"})
    if out_path is not None:
        _dump_json(out_path, result)
        result["evidence_files"]["live-check.json"] = str(out_path)
    return result


# ---------------------------------------------------------------------------- CLI


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evals.live_check",
        description="AegisFlow Stage 6 live verification (API + SQL + cleanup + seeds + MCP)",
    )
    parser.add_argument("--base-url", default=None, help="backend base URL (default: by --mode)")
    parser.add_argument("--domain", choices=ALLOWED_DOMAINS, default="all")
    parser.add_argument("--mode", choices=("shared", "isolated"), default="shared")
    parser.add_argument(
        "--trigger-api",
        action="store_true",
        help="real POST /api/v1/evals/run once before verifying (timeout --timeout)",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help="verify this run_id when --trigger-api is not set (default: latest run for domain)",
    )
    parser.add_argument("--timeout", type=float, default=600.0, help="POST timeout seconds")
    parser.add_argument(
        "--out", default=None, help="write JSON result (and companion files) to PATH"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result = asyncio.run(_run_live_check(args))
    except Exception as exc:
        message = _error_text(exc)
        result = {
            "schema_version": SCHEMA_VERSION,
            "ok": False,
            "mode": args.mode,
            "domain": args.domain,
            "triggered_api": bool(args.trigger_api),
            "checks": {},
            "failures": [{"check": "live_check_fatal", "detail": message}],
            "error": message,
        }
        if args.out:
            _dump_json(Path(args.out), result)
        print(
            json.dumps({"ok": False, "error": message}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    print(
        json.dumps(
            {
                "ok": result.get("ok"),
                "run_id": result.get("run_id"),
                "failed_checks": [item["check"] for item in result.get("failures", [])],
                "duration_ms": result.get("duration_ms"),
            },
            ensure_ascii=False,
        ),
        file=sys.stderr,
    )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
