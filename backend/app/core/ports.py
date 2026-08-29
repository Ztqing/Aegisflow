"""端口协议（依赖注入接口）、时间与确定性序列化工具（Stage 2 契约 §3）。

核心引擎不直接创建外部客户端：Embedding、MCP、事件发布、分布式锁一律通过
Protocol 注入，默认实现复用 ``app.db.redis_client`` 的原子操作层，便于单测
用确定性替身替换而不启动 FastAPI / LangGraph。
"""

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import EmbeddingError
from app.db import redis_client as redis_ops

Clock = Callable[[], datetime]
"""返回 timezone-aware UTC 时间的时钟；默认 ``utcnow``。"""

Sleeper = Callable[[float], Awaitable[None]]
"""异步等待函数；默认 ``asyncio.sleep``。"""

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
"""产出 ``AsyncSession`` 异步上下文管理器的会话工厂；默认 ``async_session_factory``。"""


def utcnow() -> datetime:
    """当前 UTC 时间（timezone-aware）。"""
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    """naive datetime 视为 UTC；aware datetime 统一换算到 UTC。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def canonical_json(value: Any) -> str:
    """确定性 JSON：``ensure_ascii=False`` + ``sort_keys=True``（KV-Cache 字节稳定）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def vector_literal(values: Sequence[float]) -> str:
    """pgvector 文本字面量：``"[v0,v1,...]"``，SQL 内一律 ``CAST(:emb AS vector)``。"""
    return "[" + ",".join(f"{float(value):.6f}" for value in values) + "]"


def validate_embedding_vectors(
    vectors: Sequence[Sequence[float]],
    *,
    expected_count: int,
    expected_dim: int | None = None,
) -> list[list[float]]:
    """校验 Embedding 端口返回值：条数、维度与有限性，任何不符都抛 ``EmbeddingError``。"""
    dim = expected_dim if expected_dim is not None else settings.EMBEDDING_DIM
    count = len(vectors)
    if count != expected_count:
        raise EmbeddingError(
            f"embedding count mismatch: expected {expected_count}, got {count}",
            detail={"expected": expected_count, "actual": count},
        )
    validated: list[list[float]] = []
    for vector in vectors:
        try:
            values = [float(value) for value in vector]
        except (TypeError, ValueError) as exc:
            raise EmbeddingError(
                "embedding vector is not a sequence of numbers",
                detail={"expected": dim, "actual": None, "reason": "not-a-vector"},
            ) from exc
        if len(values) != dim:
            raise EmbeddingError(
                f"embedding dimension mismatch: expected {dim}, got {len(values)}",
                detail={"expected": dim, "actual": len(values)},
            )
        if any(not math.isfinite(value) for value in values):
            raise EmbeddingError(
                f"embedding contains non-finite values: expected dimension {dim}",
                detail={"expected": dim, "actual": len(values), "reason": "non-finite"},
            )
        validated.append(values)
    return validated


@runtime_checkable
class Embedder(Protocol):
    """OpenAI 兼容 Embedding 服务的端口。"""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """返回与 ``texts`` 一一对应的向量（每条长度 == ``settings.EMBEDDING_DIM``）。"""
        ...


@runtime_checkable
class McpCaller(Protocol):
    """MCP 工具调用端口：成功返回 JSON object；失败（超时 / 业务错误 / MCP 错误）抛异常。"""

    async def call_tool(
        self, domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]: ...


@runtime_checkable
class EventPublisher(Protocol):
    """SSE 事件发布端口：真实实现写 Redis stream ``aegis:stream:{thread_id}``。"""

    async def publish(self, thread_id: str, event: str, data: dict[str, Any]) -> Any: ...


@runtime_checkable
class LockManager(Protocol):
    """写工具分布式锁端口：key 全名 ``aegis:lock:{domain_id}:{entity_key}``。"""

    async def acquire(self, domain_id: str, entity_key: str, ttl: int = 30) -> str | None: ...

    async def release(self, domain_id: str, entity_key: str, token: str) -> bool: ...


class RedisEventPublisher:
    """默认事件发布器：委托 ``redis_client.publish_stream_event``。"""

    async def publish(self, thread_id: str, event: str, data: dict[str, Any]) -> Any:
        return await redis_ops.publish_stream_event(thread_id, event, data)


class RedisLockManager:
    """默认锁管理器：``SET key token NX EX ttl`` + Lua 校验 token 后释放。"""

    async def acquire(
        self, domain_id: str, entity_key: str, ttl: int = settings.LOCK_TTL_SEC
    ) -> str | None:
        return await redis_ops.acquire_lock(domain_id, entity_key, ttl=ttl)

    async def release(self, domain_id: str, entity_key: str, token: str) -> bool:
        return await redis_ops.release_lock(domain_id, entity_key, token)
