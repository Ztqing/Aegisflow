"""Stage 2 三大核心引擎测试的公共夹具与确定性替身。

职责：

1. 在任何 ``app.*`` import 之前把 ``backend/`` 放进 ``sys.path``，并按 Stage 1 的
   双默认策略（容器内 compose 服务名 / 宿主机 ``127.0.0.1``，可用 ``AEGIS_TEST_HOST``
   覆盖）``setdefault`` ``DATABASE_URL`` / ``REDIS_URL`` 等环境变量；
2. 提供真实 PostgreSQL（asyncpg 直连）与真实 Redis 夹具，不可达时 ``pytest.skip``；
3. 提供按外键顺序清理本用例数据的 SQL helper（契约 §8.2）；
4. 提供确定性替身（``FakeEmbedder``）与向量构造工具（契约 §8.3 / §8.4）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
import pytest_asyncio

# ============================================================================ 环境探测与双默认

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _in_container() -> bool:
    """当前进程是否跑在容器里（是则可用 compose 服务名直连同一网络）。"""
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def _default_host(service: str) -> str:
    """服务主机名双默认：容器内用 compose 服务名，宿主机用 ``127.0.0.1``。

    ``AEGIS_TEST_HOST`` 优先于两者，用于从宿主机连远端测试环境。
    """
    override = os.environ.get("AEGIS_TEST_HOST", "").strip()
    if override:
        return override
    return service if _in_container() else "127.0.0.1"


_PG_HOST = _default_host("postgres")
_REDIS_HOST = _default_host("redis")
_IT_OPS_HOST = _default_host("mcp-it-ops")
_INDUSTRIAL_HOST = _default_host("mcp-industrial")

# ``app.config.settings`` 是 import 时解析一次的模块级单例：必须先把默认连接参数
# 落进环境变量（setdefault 不覆盖外部显式传入的值），再 import app.*。
os.environ.setdefault(
    "DATABASE_URL", f"postgresql+asyncpg://aegis:aegis_pass@{_PG_HOST}:5432/aegisflow"
)
os.environ.setdefault("REDIS_URL", f"redis://{_REDIS_HOST}:6379/0")
os.environ.setdefault("MCP_IT_OPS_URL", f"http://{_IT_OPS_HOST}:8101/mcp")
os.environ.setdefault("MCP_INDUSTRIAL_URL", f"http://{_INDUSTRIAL_HOST}:8102/mcp")

try:  # 依赖缺失时不让 collect 直接失败，改为逐用例 skip
    from app.config import settings as app_settings
    from app.db import postgres as postgres_db
    from app.db import redis_client as redis_ops
except Exception as exc:  # pragma: no cover - 仅在缺依赖的环境触发
    app_settings = None
    postgres_db = None
    redis_ops = None
    _APP_IMPORT_ERROR: Exception | None = exc
else:
    _APP_IMPORT_ERROR = None


def require_app_modules(what: str) -> None:
    """后端依赖缺失时跳过，并在 skip 原因里写清缺的是什么。"""
    if _APP_IMPORT_ERROR is not None:
        pytest.skip(f"{what} 依赖未安装（{_APP_IMPORT_ERROR!r}）：需在装好后端依赖的环境内运行")


def database_url() -> str:
    if app_settings is not None:
        return app_settings.DATABASE_URL
    return os.environ["DATABASE_URL"]


def asyncpg_dsn() -> str:
    """asyncpg 只认 ``postgresql://``，剥掉 SQLAlchemy 的 ``+asyncpg`` 方言后缀。"""
    return database_url().replace("postgresql+asyncpg://", "postgresql://")


# ============================================================================ 真实 PG / Redis 夹具


@pytest_asyncio.fixture
async def pg() -> AsyncIterator[Any]:
    """真实 PostgreSQL 连接（asyncpg 直连，用于种子数据、校验与清理）。"""
    asyncpg = pytest.importorskip("asyncpg")
    dsn = asyncpg_dsn()
    try:
        conn = await asyncpg.connect(dsn, timeout=5)
    except Exception as exc:
        pytest.skip(f"PostgreSQL 不可达（host={urlparse(dsn).hostname}）：{exc}")
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def redis() -> AsyncIterator[Any]:
    """真实 Redis 客户端（复用被测模块的懒加载单例）。"""
    require_app_modules("Redis 原子层")
    client = redis_ops.get_redis()
    try:
        await client.ping()
    except Exception as exc:
        pytest.skip(f"Redis 不可达（REDIS_URL={app_settings.REDIS_URL}）：{exc}")
    yield client


@pytest_asyncio.fixture(autouse=True)
async def _close_app_clients() -> AsyncIterator[None]:
    """每个用例结束后归还连接池与 Redis 连接，避免跨事件循环的池化连接告警。"""
    yield
    if redis_ops is not None:
        with contextlib.suppress(Exception):
            await redis_ops.close_redis()
    if postgres_db is not None:
        with contextlib.suppress(Exception):
            await postgres_db.dispose_engine()


# ============================================================================ 数据准备 / 清理


async def ensure_domain(
    pg: Any,
    domain_id: str,
    *,
    display_name: str | None = None,
    description: str = "Stage 2 测试场景",
    system_prefix: str = "你是 AegisFlow 测试智能体，只依据召回事实与 SOP 作答。",
    mcp_endpoint: str = "http://mcp-it-ops:8101/mcp",
) -> None:
    """插入 ``domains`` 前置行（幂等；共享的 it_ops / industrial_scada 不被清理）。"""
    await pg.execute(
        """
        INSERT INTO domains (domain_id, display_name, description, system_prefix, mcp_endpoint)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (domain_id) DO NOTHING
        """,
        domain_id,
        display_name or domain_id,
        description,
        system_prefix,
        mcp_endpoint,
    )


async def insert_session(
    pg: Any,
    thread_id: str,
    domain_id: str,
    *,
    status: str = "ACTIVE",
    title: str = "stage2-test",
) -> None:
    """插入本用例专属的 ``sessions`` 行。"""
    await pg.execute(
        "INSERT INTO sessions (thread_id, domain_id, title, status) VALUES ($1, $2, $3, $4)",
        thread_id,
        domain_id,
        title,
        status,
    )


async def cleanup_thread_rows(pg: Any, thread_id: str) -> None:
    """按外键依赖顺序清理本用例 thread 相关行（契约 §8.2）。"""
    await pg.execute(
        "DELETE FROM saga_steps WHERE tx_id IN "
        "(SELECT tx_id FROM saga_transactions WHERE thread_id = $1)",
        thread_id,
    )
    await pg.execute("DELETE FROM saga_transactions WHERE thread_id = $1", thread_id)
    await pg.execute("DELETE FROM artifact_blobs WHERE thread_id = $1", thread_id)
    await pg.execute("DELETE FROM run_traces WHERE thread_id = $1", thread_id)
    await pg.execute("DELETE FROM sessions WHERE thread_id = $1", thread_id)


async def cleanup_domain_rows(pg: Any, domain_id: str) -> None:
    """按外键依赖顺序清理本用例自建的唯一 domain（绝不用于 it_ops / industrial_scada）。"""
    await pg.execute("DELETE FROM knowledge_chunks WHERE domain_id = $1", domain_id)
    await pg.execute("DELETE FROM knowledge_documents WHERE domain_id = $1", domain_id)
    # 同表自引用 FK（superseded_by）：单条语句删除该 domain 全部行
    await pg.execute("DELETE FROM memories WHERE domain_id = $1", domain_id)
    await pg.execute("DELETE FROM domains WHERE domain_id = $1", domain_id)


async def read_events(redis: Any, thread_id: str) -> list[tuple[str, dict[str, Any]]]:
    """读取 ``aegis:stream:{thread_id}`` 的事件，data 解析为 dict。"""
    events = await redis_ops.read_stream_events(thread_id)
    return [(event.event, json.loads(event.data) if event.data else {}) for event in events]


def unique_suffix(length: int = 10) -> str:
    return uuid.uuid4().hex[:length]


# ============================================================================ 确定性替身


def unit_vector(index: int = 0, dim: int = 1536) -> list[float]:
    """第 ``index`` 个标准基向量（非零、单位长度）。"""
    vector = [0.0] * dim
    vector[index] = 1.0
    return vector


def vector_with_cosine(cosine: float, dim: int = 1536) -> list[float]:
    """构造与 ``e0`` 余弦相似度精确为 ``cosine`` 的单位向量（在 e0-e1 平面内）。"""
    vector = [0.0] * dim
    vector[0] = cosine
    vector[1] = math.sqrt(max(0.0, 1.0 - cosine * cosine))
    return vector


def deterministic_vector(text: str, dim: int = 1536) -> list[float]:
    """由文本内容确定性地生成非零单位向量（同文本 → 同向量）。"""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    vector = [0.0] * dim
    for offset in (0, 4, 8):
        vector[int.from_bytes(digest[offset : offset + 4], "big") % dim] += 1.0
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]


class FakeEmbedder:
    """按端口 Protocol 实现的确定性 Embedding 替身（契约 §8.3）。

    * ``mapping`` 显式指定 文本 → 向量（用于精确控制相似度与 RRF 排名）；
    * 未命中 mapping 的文本走 ``deterministic_vector``（同文本 → 同向量）。
    """

    def __init__(
        self, mapping: dict[str, list[float]] | None = None, *, dim: int | None = None
    ) -> None:
        self.mapping = {key: list(value) for key, value in (mapping or {}).items()}
        self.dim = (
            dim if dim is not None else (app_settings.EMBEDDING_DIM if app_settings else 1536)
        )
        self.calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        vectors: list[list[float]] = []
        for text in texts:
            if text in self.mapping:
                vectors.append(list(self.mapping[text]))
            else:
                vectors.append(deterministic_vector(text, self.dim))
        return vectors
