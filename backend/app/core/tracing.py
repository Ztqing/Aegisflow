"""运行轨迹记录器（SPEC §1.7.2、API_SSE §3、DATA_MODEL §1 ``run_traces`` 表）。

每条轨迹记录一个节点或关键事件：

* ``thread_id`` / 真实 LangGraph ``checkpoint_id`` / ``node_name`` / ``event_type``；
* ``payload_json``：已脱敏的结构化载荷，**必须携带 ``tx_id``**，用于按事务汇总
  一次完整运行（含 HITL 中断后跨进程 resume）的 token 与耗时；
* ``latency_ms`` 与 LLM token 计数（prompt / cached / completion）。

``run_complete`` 的四个统计值由 :meth:`TraceRecorder.token_totals` 从持久化记录汇总，
因此中断后重启进程继续执行也能得到与 ``run_traces`` 完全一致的数值。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from app.core.ports import Clock, SessionFactory, ensure_utc, utcnow
from app.core.redaction import sanitize
from app.db.postgres import async_session_factory

_INSERT_TRACE_SQL = """
INSERT INTO run_traces
  (thread_id, checkpoint_id, node_name, event_type, payload_json,
   latency_ms, prompt_tokens, cached_tokens, completion_tokens, created_at)
VALUES
  (:thread_id, :checkpoint_id, :node_name, :event_type, CAST(:payload_json AS jsonb),
   :latency_ms, :prompt_tokens, :cached_tokens, :completion_tokens, :now)
RETURNING trace_id
"""

_EXISTS_TRACE_SQL = """
SELECT 1 AS found
FROM run_traces
WHERE thread_id = :thread_id
  AND checkpoint_id IS NOT DISTINCT FROM CAST(:checkpoint_id AS text)
  AND node_name = :node_name
  AND event_type = :event_type
LIMIT 1
"""

_TOKEN_TOTALS_SQL = """
SELECT
    COALESCE(SUM(prompt_tokens), 0)::bigint AS prompt_tokens,
    COALESCE(SUM(cached_tokens), 0)::bigint AS cached_tokens,
    COALESCE(SUM(completion_tokens), 0)::bigint AS completion_tokens,
    COALESCE(SUM(latency_ms), 0)::bigint AS total_latency_ms
FROM run_traces
WHERE thread_id = :thread_id
  AND payload_json ->> 'tx_id' = :tx_id
"""

_LIST_TRACES_SQL = """
SELECT trace_id, thread_id, checkpoint_id, node_name, event_type, payload_json,
       latency_ms, prompt_tokens, cached_tokens, completion_tokens, created_at
FROM run_traces
WHERE thread_id = :thread_id
ORDER BY trace_id ASC
"""


@dataclass(frozen=True)
class TokenTotals:
    """一次运行（按 ``tx_id`` 聚合）的 token 与耗时汇总。"""

    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_latency_ms: int = 0

    def to_payload(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "total_latency_ms": self.total_latency_ms,
        }


def _decode_json(value: Any) -> Any:
    if isinstance(value, (Mapping, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return {}
    return {}


class TraceRecorder:
    """``run_traces`` 的写入 / 幂等查询 / 汇总。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        clock: Clock = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock

    async def record(
        self,
        *,
        thread_id: str,
        checkpoint_id: str | None,
        node_name: str,
        event_type: str,
        payload: Mapping[str, Any] | None = None,
        latency_ms: int = 0,
        prompt_tokens: int = 0,
        cached_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> int:
        """写入一条轨迹并返回 ``trace_id``（payload 落库前统一脱敏）。"""
        safe_payload = sanitize(dict(payload or {}))
        payload_json = json.dumps(safe_payload, ensure_ascii=False, sort_keys=True, default=str)
        now = ensure_utc(self._clock())
        async with self._session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    text(_INSERT_TRACE_SQL),
                    {
                        "thread_id": thread_id,
                        "checkpoint_id": checkpoint_id or None,
                        "node_name": node_name,
                        "event_type": event_type,
                        "payload_json": payload_json,
                        "latency_ms": max(0, int(latency_ms)),
                        "prompt_tokens": max(0, int(prompt_tokens)),
                        "cached_tokens": max(0, int(cached_tokens)),
                        "completion_tokens": max(0, int(completion_tokens)),
                        "now": now,
                    },
                )
                return int(result.scalar_one())

    async def exists(
        self,
        *,
        thread_id: str,
        checkpoint_id: str | None,
        node_name: str,
        event_type: str,
    ) -> bool:
        """判断同一节点执行（thread + checkpoint + node + event_type）是否已记录。

        节点被 ``interrupt()`` 挂起后恢复时 LangGraph 会从节点开头重放；该查询用作
        持久化的幂等栅栏，避免重复发送 ``node_update`` 事件或重复写轨迹。
        """
        async with self._session_factory() as session:
            result = await session.execute(
                text(_EXISTS_TRACE_SQL),
                {
                    "thread_id": thread_id,
                    "checkpoint_id": checkpoint_id or None,
                    "node_name": node_name,
                    "event_type": event_type,
                },
            )
            return result.first() is not None

    async def token_totals(self, *, thread_id: str, tx_id: str) -> TokenTotals:
        """按 ``tx_id`` 汇总该次运行在 ``run_traces`` 中的 token 与耗时。"""
        async with self._session_factory() as session:
            result = await session.execute(
                text(_TOKEN_TOTALS_SQL), {"thread_id": thread_id, "tx_id": tx_id}
            )
            row = result.mappings().first()
        if row is None:
            return TokenTotals()
        return TokenTotals(
            prompt_tokens=int(row["prompt_tokens"] or 0),
            cached_tokens=int(row["cached_tokens"] or 0),
            completion_tokens=int(row["completion_tokens"] or 0),
            total_latency_ms=int(row["total_latency_ms"] or 0),
        )

    async def list_traces(self, thread_id: str) -> list[dict[str, Any]]:
        """返回某线程的全部轨迹（按 trace_id 升序），供 ``/threads/{id}/trace`` 使用。"""
        async with self._session_factory() as session:
            result = await session.execute(text(_LIST_TRACES_SQL), {"thread_id": thread_id})
            rows = result.mappings().all()
        traces: list[dict[str, Any]] = []
        for row in rows:
            traces.append(
                {
                    "trace_id": int(row["trace_id"]),
                    "thread_id": row["thread_id"],
                    "checkpoint_id": row["checkpoint_id"],
                    "node_name": row["node_name"],
                    "event_type": row["event_type"],
                    "payload": _decode_json(row["payload_json"]),
                    "latency_ms": int(row["latency_ms"]),
                    "prompt_tokens": int(row["prompt_tokens"]),
                    "cached_tokens": int(row["cached_tokens"]),
                    "completion_tokens": int(row["completion_tokens"]),
                    "created_at": ensure_utc(row["created_at"]).isoformat(),
                }
            )
        return traces
