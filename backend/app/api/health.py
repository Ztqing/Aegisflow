"""健康检查接口（供容器 healthcheck 与运维排障，不泄露任何密钥）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text

from app.api.common import get_container
from app.db import postgres as postgres_db
from app.db import redis_client as redis_ops

router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    container = get_container(request)
    checks: dict[str, Any] = {}
    try:
        async with postgres_db.async_session_factory() as session:
            await session.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception:
        checks["database"] = False
    try:
        await redis_ops.get_redis().ping()
        checks["redis"] = True
    except Exception:
        checks["redis"] = False
    checks["mcp"] = {
        domain_id: container.mcp_registry.is_connected(domain_id)
        for domain_id in container.mcp_registry.domains()
    }
    checks["seed"] = "ok" if container.seed_error is None else "failed"
    status = "ok" if checks["database"] and checks["redis"] else "degraded"
    return {"status": status, "checks": checks, "seed_error": container.seed_error}
