"""双时态记忆查询接口（API_SSE §2：/memories 与 /memories/{entity_key}/timeline）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import text

from app.api.common import ensure_domain, get_container
from app.core.errors import AegisError, ErrorCode
from app.core.memory.schemas import MemoryRecord, Volatility, normalize_entity_key
from app.core.ports import ensure_utc
from app.db import postgres as postgres_db

router = APIRouter(prefix="/api/v1", tags=["memory"])

_LIST_MEMORIES_ACTIVE_SQL = """
SELECT id::text AS id, domain_id, entity_key, volatility, content, valid_from, valid_to,
       ingested_at, superseded_by::text AS superseded_by, source_thread
FROM memories
WHERE domain_id = :domain_id AND valid_to IS NULL
ORDER BY entity_key ASC, valid_from ASC, id ASC
"""

_LIST_MEMORIES_ALL_SQL = """
SELECT id::text AS id, domain_id, entity_key, volatility, content, valid_from, valid_to,
       ingested_at, superseded_by::text AS superseded_by, source_thread
FROM memories
WHERE domain_id = :domain_id
ORDER BY entity_key ASC, valid_from ASC, id ASC
"""


def _row_to_record(row: Any) -> MemoryRecord:
    return MemoryRecord(
        id=str(row["id"]),
        domain_id=row["domain_id"],
        entity_key=row["entity_key"],
        volatility=Volatility(row["volatility"]),
        content=row["content"],
        valid_from=ensure_utc(row["valid_from"]),
        valid_to=ensure_utc(row["valid_to"]) if row["valid_to"] is not None else None,
        ingested_at=ensure_utc(row["ingested_at"]),
        superseded_by=str(row["superseded_by"]) if row["superseded_by"] is not None else None,
        source_thread=row["source_thread"],
    )


@router.get("/memories")
async def list_memories(
    domain_id: str = Query(..., description="行业场景 domain_id"),
    active_only: bool = Query(True, description="仅返回当前有效（valid_to IS NULL）的记录"),
) -> dict[str, Any]:
    """列出某 domain 的记忆条目；``active_only=false`` 时包含已被替代的历史版本。"""
    await ensure_domain(domain_id)
    sql = _LIST_MEMORIES_ACTIVE_SQL if active_only else _LIST_MEMORIES_ALL_SQL
    async with postgres_db.async_session_factory() as session:
        rows = (await session.execute(text(sql), {"domain_id": domain_id})).mappings().all()
    return {"items": [_row_to_record(row).model_dump(mode="json") for row in rows]}


@router.get("/memories/{entity_key}/timeline")
async def memory_timeline(
    entity_key: str,
    request: Request,
    domain_id: str = Query(..., description="行业场景 domain_id"),
) -> dict[str, Any]:
    """返回某实体的完整版本链（按 ``valid_from`` 升序，含已被替代的版本）。"""
    await ensure_domain(domain_id)
    try:
        normalized = normalize_entity_key(entity_key)
    except ValueError as exc:
        raise AegisError(ErrorCode.INVALID_ARGUMENTS, str(exc)) from exc
    container = get_container(request)
    versions = await container.memory_engine.get_timeline(domain_id, normalized)
    return {
        "entity_key": normalized,
        "versions": [version.model_dump(mode="json") for version in versions],
    }
