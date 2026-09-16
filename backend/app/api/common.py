"""API 层公共工具：容器获取、domain / session 查询。"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy import text

from app.core.errors import AegisError, ErrorCode
from app.db import postgres as postgres_db

_SESSION_SELECT_SQL = """
SELECT thread_id, domain_id, title, status, created_at, updated_at
FROM sessions
WHERE thread_id = :thread_id
"""

_DOMAIN_EXISTS_SQL = """
SELECT 1 AS found FROM domains WHERE domain_id = :domain_id
"""


def get_container(request: Request) -> Any:
    """取 lifespan 挂载的 :class:`app.runtime.AppContainer`。"""
    return request.app.state.container


async def domain_exists(domain_id: str) -> bool:
    async with postgres_db.async_session_factory() as session:
        row = (await session.execute(text(_DOMAIN_EXISTS_SQL), {"domain_id": domain_id})).first()
    return row is not None


async def ensure_domain(domain_id: str) -> None:
    if not await domain_exists(domain_id):
        raise AegisError(ErrorCode.DOMAIN_NOT_FOUND, f"domain not found: {domain_id}")


async def fetch_session(thread_id: str) -> dict[str, Any] | None:
    async with postgres_db.async_session_factory() as session:
        row = (
            await session.execute(text(_SESSION_SELECT_SQL), {"thread_id": thread_id})
        ).mappings().first()
    return dict(row) if row is not None else None
