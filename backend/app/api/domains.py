"""行业场景接口（API_SSE §2：/domains 与辅助接口 /domains/{domain_id}/tools）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text

from app.api.common import ensure_domain
from app.core.errors import PolicyNotFound
from app.core.saga.policy import list_domain_policies
from app.db import postgres as postgres_db

router = APIRouter(prefix="/api/v1", tags=["domains"])

_LIST_DOMAINS_SQL = """
SELECT domain_id, display_name, description, system_prefix, mcp_endpoint, created_at
FROM domains
ORDER BY domain_id ASC
"""


def _tools_for(domain_id: str) -> list[dict[str, Any]]:
    try:
        return [policy.model_dump(mode="json") for policy in list_domain_policies(domain_id)]
    except PolicyNotFound:
        return []


@router.get("/domains")
async def list_domains(request: Request) -> dict[str, Any]:
    """从数据库读取 domain 配置，并从后端唯一策略真源 ``TOOL_POLICIES`` 注册表附带工具列表。"""
    async with postgres_db.async_session_factory() as session:
        rows = (await session.execute(text(_LIST_DOMAINS_SQL))).mappings().all()
    domains = [
        {
            "domain_id": row["domain_id"],
            "display_name": row["display_name"],
            "description": row["description"],
            "tools": _tools_for(row["domain_id"]),
        }
        for row in rows
    ]
    return {"domains": domains}


@router.get("/domains/{domain_id}/tools")
async def domain_tools(domain_id: str, request: Request) -> dict[str, Any]:
    """辅助接口：单独获取某 domain 的 ToolPolicy 列表。"""
    await ensure_domain(domain_id)
    return {"domain_id": domain_id, "tools": _tools_for(domain_id)}
