"""AegisFlow Stage 1（基础设施 / 存储层 / 两套 MCP Server）独立复验。

覆盖范围严格限定 Stage 1 产出：

* ``backend/app/config.py``：DATA_MODEL §2、SPEC §1.6.3 锁定的常量；
* ``backend/app/db/postgres.py`` + ``init.sql``：10 张表、``vector`` 扩展、``vector(1536)``
  列、generated stored 的 ``tsvector``、HNSW / GIN 索引、``volatility`` CHECK 约束，
  以及"带 1536 维向量的写入可回滚、不污染库"；
* ``backend/app/db/redis_client.py``：分布式锁（并发互斥 / token 校验 / 异常释放 / TTL）、
  ZSET 滑动窗口限流、语义缓存版本失效、SSE 事件缓冲与 ``Last-Event-ID`` 补发；
* 两套 MCP Server：真实 MCP 协议的 ``initialize`` + ``list_tools`` 契约、模块级
  ``TOOL_POLICIES`` 与 SPEC §1.9.1、SPEC §1.9.2 的一致性、以及工具行为冒烟。

环境约定（见 ``_default_host``）：容器内默认用 compose 服务名（``postgres`` / ``redis`` /
``mcp-it-ops`` / ``mcp-industrial``），宿主机默认 ``127.0.0.1``，统一可用 ``AEGIS_TEST_HOST``
覆盖。任何服务不可达的用例一律 ``pytest.skip``，因此无 Docker 环境也能正常 collect。
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import importlib.util
import json
import os
import socket
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

# ============================================================================ 环境探测与双默认

TEN_STAGE1_TABLES: tuple[str, ...] = (
    "domains",
    "sessions",
    "memories",
    "knowledge_documents",
    "knowledge_chunks",
    "saga_transactions",
    "saga_steps",
    "artifact_blobs",
    "run_traces",
    "eval_runs",
)

IT_OPS_TOOLS: tuple[str, ...] = (
    "get_service_metrics",
    "fetch_service_logs",
    "create_incident_ticket",
    "cancel_incident_ticket",
    "scale_deployment",
    "apply_config_patch",
    "rollback_config_patch",
)

INDUSTRIAL_TOOLS: tuple[str, ...] = (
    "read_sensor_telemetry",
    "check_safety_interlock",
    "log_inspection_event",
    "delete_inspection_event",
    "set_well_valve_state",
)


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

# ``app.config.settings`` 是 import 时解析一次的模块级单例，所以在 import app.* 之前先把默认
# 连接参数落进环境变量（setdefault 不覆盖外部显式传入的值），保证测试与被测模块连同一目标。
os.environ.setdefault(
    "DATABASE_URL", f"postgresql+asyncpg://aegis:aegis_pass@{_PG_HOST}:5432/aegisflow"
)
os.environ.setdefault("REDIS_URL", f"redis://{_REDIS_HOST}:6379/0")
os.environ.setdefault("MCP_IT_OPS_URL", f"http://{_IT_OPS_HOST}:8101/mcp")
os.environ.setdefault("MCP_INDUSTRIAL_URL", f"http://{_INDUSTRIAL_HOST}:8102/mcp")

try:  # 依赖缺失（如宿主机 python3.9 无 sqlalchemy）时不让 collect 直接失败，改为逐用例 skip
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


def _require_app_modules(what: str) -> None:
    """后端依赖缺失时跳过，并在 skip 原因里写清缺的是什么。"""
    if _APP_IMPORT_ERROR is not None:
        pytest.skip(f"{what} 依赖未安装（{_APP_IMPORT_ERROR!r}）：需在装好后端依赖的容器内运行")


def _database_url() -> str:
    if app_settings is not None:
        return app_settings.DATABASE_URL
    return os.environ["DATABASE_URL"]


def _asyncpg_dsn() -> str:
    """asyncpg 只认 ``postgresql://``，剥掉 SQLAlchemy 的 ``+asyncpg`` 方言后缀。"""
    return _database_url().replace("postgresql+asyncpg://", "postgresql://")


def _mcp_url(kind: str) -> str:
    if app_settings is not None:
        return app_settings.MCP_IT_OPS_URL if kind == "it_ops" else app_settings.MCP_INDUSTRIAL_URL
    key = "MCP_IT_OPS_URL" if kind == "it_ops" else "MCP_INDUSTRIAL_URL"
    return os.environ[key]


def _repo_root() -> Path | None:
    """定位仓库根（用于读 ``mcp_servers/*/server.py``）：环境变量 → 相对本文件 → 容器挂载点。"""
    override = os.environ.get("AEGIS_REPO_ROOT", "").strip()
    if override and (Path(override) / "mcp_servers").is_dir():
        return Path(override)
    for candidate in (Path(__file__).resolve().parents[2], Path("/repo"), Path.cwd().parent):
        if (candidate / "mcp_servers").is_dir():
            return candidate
    return None


def _as_str(value: Any) -> str:
    """asyncpg 对内部 ``"char"`` 类型（如 attgenerated）返回 bytes，统一归一为 str。"""
    if isinstance(value, (bytes, bytearray)):
        return value.decode()
    return "" if value is None else str(value)


# ============================================================================ fixture


@pytest.fixture
async def pg_conn():
    """真实 PostgreSQL 连接（asyncpg 直连，与 ``psql`` 看到的是同一个库）。"""
    asyncpg = pytest.importorskip("asyncpg")
    dsn = _asyncpg_dsn()
    try:
        conn = await asyncpg.connect(dsn, timeout=5)
    except Exception as exc:
        pytest.skip(f"PostgreSQL 不可达（host={urlparse(dsn).hostname}）：{exc}")
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def redis_client():
    """真实 Redis 客户端（复用被测模块的懒加载单例，确保测的就是源码那份连接参数）。"""
    _require_app_modules("Redis 原子层")
    client = redis_ops.get_redis()
    try:
        await client.ping()
    except Exception as exc:
        pytest.skip(f"Redis 不可达（REDIS_URL={app_settings.REDIS_URL}）：{exc}")
    yield client


@pytest.fixture(autouse=True)
async def _close_app_clients():
    """每个用例结束后归还连接池，避免资源告警干扰后续用例。"""
    yield
    if redis_ops is not None:
        with contextlib.suppress(Exception):
            await redis_ops.close_redis()
    if postgres_db is not None:
        with contextlib.suppress(Exception):
            await postgres_db.dispose_engine()


@contextlib.asynccontextmanager
async def _mcp_session(kind: str) -> AsyncIterator[Any]:
    """按真实 MCP 协议（streamable HTTP）建立会话并完成 initialize。"""
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    url = _mcp_url(kind)
    parsed = urlparse(url)
    try:
        with contextlib.closing(
            socket.create_connection((parsed.hostname, parsed.port or 80), timeout=3)
        ):
            pass
    except OSError as exc:
        pytest.skip(f"MCP Server 不可达（{url}）：{exc}")

    _preflight_mcp_endpoint(url)

    async with streamablehttp_client(url) as (read_stream, write_stream, _get_session_id):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session


def _preflight_mcp_endpoint(url: str) -> None:
    """用最小 ``initialize`` 请求确认端点接受该 URL 的 Host 头。

    FastMCP 默认开启 DNS rebinding 保护且只放行 localhost 系 Host，若 Server 未放宽
    ``transport_security``，后端容器以 compose 服务名访问就会拿到 421——这里把它变成
    一条可读的失败信息，而不是让客户端抛出难读的 ExceptionGroup。
    """
    httpx = pytest.importorskip("httpx")
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "aegisflow-stage1-qa", "version": "0.1.0"},
        },
    }
    try:
        response = httpx.post(
            url,
            json=payload,
            timeout=10,
            headers={"Accept": "application/json, text/event-stream"},
        )
    except httpx.HTTPError as exc:
        pytest.skip(f"MCP Server 不可达（{url}）：{exc}")
    assert response.status_code == 200, (
        f"期望 {url} 上的 MCP initialize 返回 200，实际 {response.status_code} "
        f"{response.text[:120]!r}——SPEC §1.4.1、SPEC §1.4.2 要求后端容器以该服务名访问 MCP Server，"
        "Host 头被拒会让 Stage 3 的全部工具调用失败"
    )


# ============================================================================ MCP 结果解析


def _payload(result: Any) -> dict[str, Any]:
    """把 ``CallToolResult`` 解成 Python dict：优先 JSON 文本，其次 ``structuredContent``。"""
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text:
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                return {"_raw_text": text}
            return decoded if isinstance(decoded, dict) else {"_value": decoded}
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        # FastMCP 对 dict 返回值可能包一层 {"result": {...}}，两种形态都接受
        inner = structured.get("result")
        return inner if isinstance(inner, dict) and len(structured) == 1 else structured
    return {}


async def _call_ok(session: Any, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await session.call_tool(tool, args or {})
    assert not result.isError, f"期望 {tool} 成功执行，实际返回 isError=True：{_payload(result)}"
    return _payload(result)


# ============================================================================ 1. 配置常量契约


class TestConfigContract:
    """config.py 的默认值必须是 SPEC 锁定的规范值（任何漂移都会影响锁/限流/缓存的实测行为）。"""

    def test_spec_locked_constants(self) -> None:
        _require_app_modules("app.config")
        expected = {
            "LOCK_TTL_SEC": 30,
            "RATE_LIMIT_WINDOW_SEC": 60,
            "SSE_STREAM_TTL_SEC": 3600,
            "SEMANTIC_CACHE_TTL_SEC": 600,
            "REDIS_KEY_PREFIX": "aegis:",
            "EMBEDDING_DIM": 1536,
            "MAX_AGENT_STEPS": 12,
            "RATE_LIMIT_RPM": 60,
            "COMPACT_THRESHOLD_TOKENS": 800,
        }
        actual = {name: getattr(app_settings, name) for name in expected}
        assert actual == expected, (
            f"期望 DATA_MODEL §2 与 SPEC §1.6.3 常量 {expected}，实际 {actual}"
        )

    def test_database_and_redis_urls_are_async(self) -> None:
        _require_app_modules("app.config")
        assert app_settings.DATABASE_URL.startswith("postgresql+asyncpg://"), (
            f"期望异步驱动 DSN 前缀 postgresql+asyncpg://，实际 {app_settings.DATABASE_URL}"
        )
        assert app_settings.REDIS_URL.startswith("redis://"), (
            f"期望 REDIS_URL 以 redis:// 开头，实际 {app_settings.REDIS_URL}"
        )


# ============================================================================ 2. PostgreSQL


class TestPostgresSchema:
    """DATA_MODEL §1 的 DDL 落地结果：表、扩展、列类型、索引与约束必须逐项吻合。"""

    async def test_health_check_returns_true(self) -> None:
        _require_app_modules("app.db.postgres")
        healthy = await postgres_db.check_database_health()
        assert healthy is True, (
            f"期望 check_database_health() 返回 True，实际 {healthy}"
            f"（DATABASE_URL={_database_url()}）"
        )

    async def test_select_one_round_trip(self, pg_conn: Any) -> None:
        assert await pg_conn.fetchval("SELECT 1") == 1

    async def test_public_schema_has_exactly_ten_tables(self, pg_conn: Any) -> None:
        rows = await pg_conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        )
        actual = {row["table_name"] for row in rows}
        assert actual == set(TEN_STAGE1_TABLES), (
            f"期望 public schema 恰好 10 张表 {sorted(TEN_STAGE1_TABLES)}，"
            f"实际 {sorted(actual)}（缺失 {sorted(set(TEN_STAGE1_TABLES) - actual)}，"
            f"多出 {sorted(actual - set(TEN_STAGE1_TABLES))}）"
        )

    async def test_vector_extension_installed(self, pg_conn: Any) -> None:
        rows = await pg_conn.fetch("SELECT extname, extversion FROM pg_extension")
        extensions = {row["extname"]: row["extversion"] for row in rows}
        assert "vector" in extensions, f"期望 pg_extension 含 vector，实际只有 {sorted(extensions)}"

    async def test_memories_embedding_is_vector_1536(self, pg_conn: Any) -> None:
        actual = await pg_conn.fetchval(
            "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "WHERE a.attrelid = 'memories'::regclass AND a.attname = 'embedding'"
        )
        assert actual == "vector(1536)", (
            f"期望 memories.embedding 类型为 vector(1536)，实际 {actual}"
        )

    async def test_memories_content_tsv_is_generated_stored(self, pg_conn: Any) -> None:
        row = await pg_conn.fetchrow(
            "SELECT format_type(a.atttypid, a.atttypmod) AS col_type, a.attgenerated AS generated, "
            "pg_get_expr(d.adbin, d.adrelid) AS expr "
            "FROM pg_attribute a "
            "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
            "WHERE a.attrelid = 'memories'::regclass AND a.attname = 'content_tsv'"
        )
        assert row is not None, "期望 memories.content_tsv 列存在，实际未找到"
        assert row["col_type"] == "tsvector", (
            f"期望 content_tsv 类型为 tsvector，实际 {row['col_type']}"
        )
        generated = _as_str(row["generated"])
        assert generated == "s", (
            f"期望 content_tsv 是 GENERATED ALWAYS ... STORED（pg_attribute.attgenerated='s'），"
            f"实际 {generated!r}"
        )
        expr = str(row["expr"] or "")
        assert "to_tsvector(" in expr and "content" in expr, (
            f"期望生成表达式含 to_tsvector(..., content)，实际 {expr}"
        )
        assert "'simple'" in expr, f"期望 tsvector 使用 simple 词法配置，实际表达式 {expr}"

    async def test_memories_indexes_match_spec(self, pg_conn: Any) -> None:
        rows = await pg_conn.fetch(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'memories'"
        )
        indexes = {row["indexname"]: row["indexdef"] for row in rows}
        custom = {name: ddl for name, ddl in indexes.items() if not name.endswith("_pkey")}
        expected = {
            "idx_memories_domain_entity",
            "idx_memories_valid_window",
            "idx_memories_tsv",
            "idx_memories_embedding",
        }
        assert set(custom) == expected, (
            f"期望 memories 上有 4 个自定义索引 {sorted(expected)}，实际 {sorted(custom)}"
        )
        embedding_ddl = custom["idx_memories_embedding"]
        assert "using hnsw" in embedding_ddl.lower(), (
            f"期望 idx_memories_embedding 为 HNSW 索引，实际 DDL：{embedding_ddl}"
        )
        assert "using gin" in custom["idx_memories_tsv"].lower(), (
            f"期望 idx_memories_tsv 为 GIN 索引，实际 DDL：{custom['idx_memories_tsv']}"
        )

    async def test_knowledge_chunks_indexes_match_spec(self, pg_conn: Any) -> None:
        rows = await pg_conn.fetch(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'knowledge_chunks'"
        )
        custom = {
            row["indexname"]: row["indexdef"]
            for row in rows
            if not row["indexname"].endswith("_pkey")
        }
        expected = {"idx_chunks_domain", "idx_chunks_tsv", "idx_chunks_embedding"}
        assert set(custom) == expected, (
            f"期望 knowledge_chunks 上有 3 个自定义索引 {sorted(expected)}，实际 {sorted(custom)}"
        )
        assert "using hnsw" in custom["idx_chunks_embedding"].lower(), (
            f"期望 idx_chunks_embedding 为 HNSW 索引，实际 DDL：{custom['idx_chunks_embedding']}"
        )
        assert "using gin" in custom["idx_chunks_tsv"].lower(), (
            f"期望 idx_chunks_tsv 为 GIN 索引，实际 DDL：{custom['idx_chunks_tsv']}"
        )

    async def test_memories_volatility_check_constraint(self, pg_conn: Any) -> None:
        rows = await pg_conn.fetch(
            "SELECT conname, pg_get_constraintdef(oid) AS definition FROM pg_constraint "
            "WHERE conrelid = 'memories'::regclass AND contype = 'c'"
        )
        definitions = [row["definition"] for row in rows]
        hit = [ddl for ddl in definitions if "volatility" in ddl]
        assert hit, f"期望 memories 上存在含 volatility 的 CHECK 约束，实际约束集合 {definitions}"
        joined = " ".join(hit)
        assert "PERSISTENT" in joined and "EVOLVING" in joined, (
            f"期望 CHECK 约束同时枚举 PERSISTENT 与 EVOLVING，实际 {joined}"
        )

    async def test_insert_memory_with_vector_rolls_back(self, pg_conn: Any) -> None:
        """事务内写入一条 1536 维向量的 memories，回滚后库内行数必须不变（不污染数据）。"""
        before_memories = await pg_conn.fetchval("SELECT count(*) FROM memories")
        domain_id = f"qa_tx_{uuid.uuid4().hex[:8]}"
        vector_literal = "[" + ",".join(["0.01"] * 1536) + "]"

        class _Rollback(Exception):
            """显式回滚哨兵。"""

        try:
            async with pg_conn.transaction():
                await pg_conn.execute(
                    "INSERT INTO domains (domain_id, display_name, description, system_prefix, "
                    "mcp_endpoint) VALUES ($1, $2, $3, $4, $5)",
                    domain_id,
                    "QA 事务回滚验证",
                    "仅用于复验的事务内临时数据",
                    "QA 静态前缀",
                    "http://qa:8101/mcp",
                )
                await pg_conn.execute(
                    "INSERT INTO memories (domain_id, entity_key, volatility, content, embedding) "
                    "VALUES ($1, $2, $3, $4, $5::vector)",
                    domain_id,
                    "qa_tx_entity",
                    "EVOLVING",
                    "QA 复验：1536 维向量写入后回滚",
                    vector_literal,
                )
                inside = await pg_conn.fetchval("SELECT count(*) FROM memories")
                dims = await pg_conn.fetchval(
                    "SELECT vector_dims(embedding) FROM memories WHERE domain_id = $1", domain_id
                )
                assert inside == before_memories + 1, (
                    f"期望事务内可见新增 1 行（{before_memories + 1}），实际 {inside}"
                )
                assert dims == 1536, f"期望 pgvector 收到 1536 维向量，实际 vector_dims={dims}"
                raise _Rollback
        except _Rollback:
            pass

        after_memories = await pg_conn.fetchval("SELECT count(*) FROM memories")
        leftovers = await pg_conn.fetchval(
            "SELECT count(*) FROM domains WHERE domain_id = $1", domain_id
        )
        assert after_memories == before_memories, (
            f"期望回滚后 memories 行数保持 {before_memories}，实际 {after_memories}（数据被污染）"
        )
        assert leftovers == 0, f"期望回滚后临时 domain 不残留，实际仍有 {leftovers} 行"

    async def test_get_session_yields_usable_session(self) -> None:
        _require_app_modules("app.db.postgres")
        pytest.importorskip("sqlalchemy")
        from sqlalchemy import text

        sessions = postgres_db.get_session()
        session = await sessions.__anext__()
        try:
            result = await session.execute(text("SELECT 1"))
            assert result.scalar_one() == 1
        finally:
            with contextlib.suppress(Exception):
                await sessions.aclose()


# ============================================================================ 3. Redis 分布式锁


class TestRedisLock:
    """DATA_MODEL §2：``SET NX EX 30`` + Lua 校验 token 释放；并发互斥是 Stage 1 的破坏性实验。"""

    DOMAIN = "it_ops"
    ENTITY = "payment_svc"

    @pytest.fixture
    async def clean_lock(self, redis_client: Any):
        key = redis_ops.lock_key(self.DOMAIN, self.ENTITY)
        await redis_client.delete(key)
        try:
            yield key
        finally:
            await redis_client.delete(key)

    async def test_two_concurrent_requests_exactly_one_wins(
        self, redis_client: Any, clean_lock: str
    ) -> None:
        """两个并发协程同时申请同一把锁，必须恰好一个拿到 token、另一个得到 None。"""
        start = asyncio.Event()

        async def attempt() -> str | None:
            await start.wait()
            return await redis_ops.acquire_lock(self.DOMAIN, self.ENTITY)

        tasks = [asyncio.create_task(attempt()) for _ in range(2)]
        await asyncio.sleep(0)  # 让两个协程都阻塞在 start.wait() 上，确保同时发起申请
        start.set()
        results = await asyncio.gather(*tasks)

        winners = [token for token in results if token is not None]
        assert len(winners) == 1, (
            "期望两个并发协程恰好一个抢到锁（另一个返回 None），"
            f"实际成功数 {len(winners)}：{results}"
        )
        assert winners[0] != "", "期望锁 token 为非空字符串"
        assert await redis_ops.release_lock(self.DOMAIN, self.ENTITY, winners[0]) is True, (
            "期望持有者用自身 token 释放成功（返回 True）"
        )

    async def test_release_with_wrong_token_returns_false_and_keeps_key(
        self, redis_client: Any, clean_lock: str
    ) -> None:
        token = await redis_ops.acquire_lock(self.DOMAIN, self.ENTITY)
        assert token is not None, "前置条件失败：期望首次抢锁成功，实际返回 None"

        released = await redis_ops.release_lock(self.DOMAIN, self.ENTITY, "not-the-owner-token")
        assert released is False, f"期望错误 token 释放返回 False，实际 {released}"
        assert await redis_client.exists(clean_lock) == 1, (
            "期望错误 token 释放后锁键仍存在（Lua 校验未通过不得 DEL）"
        )

        assert await redis_ops.release_lock(self.DOMAIN, self.ENTITY, token) is True, (
            "期望正确 token 释放返回 True"
        )
        assert await redis_client.exists(clean_lock) == 0, "期望正确 token 释放后锁键消失"

    async def test_redis_lock_context_manager_releases_on_exception(
        self, redis_client: Any, clean_lock: str
    ) -> None:
        with pytest.raises(RuntimeError):
            async with redis_ops.redis_lock(self.DOMAIN, self.ENTITY) as token:
                assert token is not None, f"期望上下文内拿到锁 token，实际 {token}"
                raise RuntimeError("模拟写工具执行中抛错")

        assert await redis_client.exists(clean_lock) == 0, (
            "期望 redis_lock 在异常路径也释放锁（try/finally），实际锁键仍存在"
        )

    async def test_lock_ttl_is_about_30s(self, redis_client: Any, clean_lock: str) -> None:
        token = await redis_ops.acquire_lock(self.DOMAIN, self.ENTITY)
        assert token is not None, "前置条件失败：期望抢锁成功，实际返回 None"
        ttl = await redis_client.ttl(clean_lock)
        assert 25 <= ttl <= 30, f"期望锁 TTL 落在 30s 附近（25–30s），实际 {ttl}s"


# ============================================================================ 4. Redis 滑动窗口限流


class TestRedisRateLimit:
    """DATA_MODEL §2：``ZREMRANGEBYSCORE`` → ``ZCARD`` → ``ZADD``，
    超限返回 retry_after_sec >= 1。"""

    @pytest.fixture
    async def client_id(self, redis_client: Any):
        cid = f"qa-rl-{uuid.uuid4().hex[:12]}"
        await redis_client.delete(redis_ops.rate_limit_key(cid))
        try:
            yield cid
        finally:
            await redis_client.delete(redis_ops.rate_limit_key(cid))

    async def test_fourth_request_rejected_with_retry_after(
        self, redis_client: Any, client_id: str
    ) -> None:
        results = [
            await redis_ops.check_rate_limit(client_id, limit=3, window_sec=60) for _ in range(4)
        ]
        allowed = [r.allowed for r in results]
        assert allowed == [True, True, True, False], (
            f"期望 limit=3 时前三次放行、第 4 次拒绝（[True,True,True,False]），实际 {allowed}"
        )
        remaining = [r.remaining for r in results[:3]]
        assert remaining == [2, 1, 0], f"期望前三次 remaining 依次为 2/1/0，实际 {remaining}"
        rejected = results[3]
        assert rejected.remaining == 0, f"期望被拒时 remaining=0，实际 {rejected.remaining}"
        assert rejected.retry_after_sec >= 1, (
            f"期望被拒时 retry_after_sec >= 1，实际 {rejected.retry_after_sec}"
        )
        assert rejected.limit == 3, f"期望回传 limit=3，实际 {rejected.limit}"

    async def test_rate_limit_key_has_window_ttl(self, redis_client: Any, client_id: str) -> None:
        first = await redis_ops.check_rate_limit(client_id, limit=3, window_sec=60)
        assert first.allowed is True, "前置条件失败：期望首次请求被放行"
        key = redis_ops.rate_limit_key(client_id)
        ttl = await redis_client.ttl(key)
        assert 0 < ttl <= 60, f"期望限流 ZSET 带 60s 窗口 TTL，实际 ttl={ttl}"
        assert await redis_client.zcard(key) == 1, (
            f"期望 ZSET 内有 1 条记录，实际 zcard={await redis_client.zcard(key)}"
        )


# ============================================================================ 5. 语义查询缓存


class TestSemanticCache:
    """DATA_MODEL §2：缓存内嵌版本号，``INCR aegis:ver:{domain}`` 一次完成批量失效。"""

    QUERY = "3 号井口超压应如何处理？"

    @pytest.fixture
    async def domain(self, redis_client: Any):
        domain_id = f"qa-cache-{uuid.uuid4().hex[:12]}"
        try:
            yield domain_id
        finally:
            await redis_client.delete(redis_ops.semantic_cache_key(domain_id, self.QUERY))
            await redis_client.delete(redis_ops.domain_version_key(domain_id))

    async def test_hit_then_version_bump_invalidates(self, redis_client: Any, domain: str) -> None:
        payload = {"answer": "先查联锁，再申请人工审批关阀", "sources": ["SOP-WELL-03"]}
        await redis_ops.set_semantic_cache(domain, self.QUERY, payload)
        assert await redis_ops.get_semantic_cache(domain, self.QUERY) == payload, (
            "期望写入后同一 query 命中缓存并返回原 payload"
        )

        new_version = await redis_ops.bump_domain_version(domain)
        assert new_version >= 1, f"期望版本号递增到 >=1，实际 {new_version}"
        assert await redis_ops.get_semantic_cache(domain, self.QUERY) is None, (
            f"期望 bump_domain_version 后立即未命中（旧条目 version={new_version - 1} 已失效），"
            "实际仍命中旧答案"
        )

    async def test_cross_domain_does_not_hit(self, redis_client: Any, domain: str) -> None:
        await redis_ops.set_semantic_cache(domain, self.QUERY, {"answer": "it_ops 场景答案"})
        other = f"{domain}-other"
        try:
            assert await redis_ops.get_semantic_cache(other, self.QUERY) is None, (
                "期望跨 domain 不串命中（key 与 payload 都含 domain），实际命中了其他场景缓存"
            )
        finally:
            await redis_client.delete(redis_ops.semantic_cache_key(other, self.QUERY))

    async def test_cache_ttl_is_about_600(self, redis_client: Any, domain: str) -> None:
        await redis_ops.set_semantic_cache(domain, self.QUERY, {"answer": "ttl 检查"})
        ttl = await redis_client.ttl(redis_ops.semantic_cache_key(domain, self.QUERY))
        assert 550 <= ttl <= 600, f"期望语义缓存 TTL 落在 600s 附近（550–600s），实际 {ttl}s"


# ============================================================================ 6. SSE 事件缓冲


class TestSseEventBuffer:
    """DATA_MODEL §2、API_SSE §3：entry id 与 SSE ``id`` 严格一致，``Last-Event-ID`` 精确补发。"""

    @pytest.fixture
    async def thread_id(self, redis_client: Any):
        tid = f"qa-thread-{uuid.uuid4().hex[:12]}"
        try:
            yield tid
        finally:
            await redis_client.delete(redis_ops.stream_key(tid))

    async def test_publish_then_read_all_three_events(
        self, redis_client: Any, thread_id: str
    ) -> None:
        payloads = [
            ("token", {"delta": "正在读取"}),
            ("tool_call", {"tool_name": "get_service_metrics"}),
            ("done", {"status": "COMPLETED"}),
        ]
        entry_ids: list[str] = []
        for event_name, payload in payloads:
            entry_ids.append(
                await redis_ops.publish_stream_event(thread_id, event_name, data=payload)
            )
        assert len(set(entry_ids)) == 3, f"期望三条事件 entry id 互不相同，实际 {entry_ids}"

        events = await redis_ops.read_stream_events(thread_id)
        assert [e.id for e in events] == entry_ids, (
            f"期望读取顺序与 entry id 一致 {entry_ids}，实际 {[e.id for e in events]}"
        )
        raw_entries = await redis_client.xrange(redis_ops.stream_key(thread_id))
        raw_ids = [str(entry_id) for entry_id, _ in raw_entries]
        assert [e.id for e in events] == raw_ids, (
            f"期望事件 id 字段与 Redis entry id 严格相等 {raw_ids}，实际 {[e.id for e in events]}"
        )
        expected_events = [name for name, _ in payloads]
        assert [e.event for e in events] == expected_events, (
            f"期望 event 字段依次 {expected_events}，实际 {[e.event for e in events]}"
        )
        for entry, (_, payload) in zip(events, payloads, strict=True):
            assert json.loads(entry.data) == payload, (
                f"期望事件 {entry.id} 的 data 还原为 {payload}，实际 {entry.data}"
            )

    async def test_last_event_id_replays_only_newer_event(
        self, redis_client: Any, thread_id: str
    ) -> None:
        ids = [
            await redis_ops.publish_stream_event(thread_id, f"e{i}", data={"idx": i})
            for i in range(3)
        ]
        replay = await redis_ops.read_stream_events(thread_id, last_event_id=ids[1])
        assert len(replay) == 1, (
            f"期望携带 last_event_id={ids[1]} 时只补发其后 1 条，实际 {len(replay)} 条"
        )
        assert replay[0].id == ids[2], f"期望补发最后一条 {ids[2]}，实际 {replay[0].id}"
        assert json.loads(replay[0].data) == {"idx": 2}, (
            f"期望补发数据 idx=2，实际 {replay[0].data}"
        )

    async def test_stream_ttl_is_about_3600(self, redis_client: Any, thread_id: str) -> None:
        await redis_ops.publish_stream_event(thread_id, "token", data={"delta": "ttl"})
        ttl = await redis_client.ttl(redis_ops.stream_key(thread_id))
        assert 3500 <= ttl <= 3600, (
            f"期望 SSE stream TTL 落在 3600s 附近（3500–3600s），实际 {ttl}s"
        )


# ============================================================================ 7. MCP 工具清单


IT_OPS_TOOL_ARGS: dict[str, set[str]] = {
    "get_service_metrics": {"service", "window_minutes"},
    "fetch_service_logs": {"service", "limit"},
    "create_incident_ticket": {"service", "title", "severity", "summary"},
    "cancel_incident_ticket": {"ticket_id"},
    "scale_deployment": {"service", "replicas"},
    "apply_config_patch": {"service", "patch", "simulate_failure"},
    "rollback_config_patch": {"patch_id"},
}

INDUSTRIAL_TOOL_ARGS: dict[str, set[str]] = {
    "read_sensor_telemetry": {"node_id", "window_minutes"},
    "check_safety_interlock": {"node_id"},
    "log_inspection_event": {"node_id", "finding", "severity"},
    "delete_inspection_event": {"event_id"},
    "set_well_valve_state": {"node_id", "target_state", "reason"},
}


class TestMcpToolCatalog:
    """两套 Server 必须走真实 MCP 协议暴露恰好 7 / 5 个工具，且 inputSchema 为 object。

    会话在用例体内用 ``async with`` 开关：MCP 客户端内部是 anyio TaskGroup，进入与退出
    必须在同一个 asyncio Task 内完成，放在 pytest fixture 里跨 yield 会报
    "Attempted to exit cancel scope in a different task"。
    """

    async def test_it_ops_exposes_exactly_seven_tools(self) -> None:
        async with _mcp_session("it_ops") as session:
            listed = await session.list_tools()
            names = sorted(tool.name for tool in listed.tools)
            assert names == sorted(IT_OPS_TOOLS), (
                f"期望 it_ops 恰好 7 个工具 {sorted(IT_OPS_TOOLS)}，实际 {names}"
                f"（缺失 {sorted(set(IT_OPS_TOOLS) - set(names))}，"
                f"多出 {sorted(set(names) - set(IT_OPS_TOOLS))}）"
            )

    async def test_it_ops_tool_input_schemas(self) -> None:
        async with _mcp_session("it_ops") as session:
            listed = await session.list_tools()
            for tool in listed.tools:
                schema = tool.inputSchema or {}
                assert schema.get("type") == "object", (
                    f"期望 {tool.name} 的 inputSchema.type='object'，实际 {schema.get('type')!r}"
                )
                properties = set((schema.get("properties") or {}).keys())
                expected = IT_OPS_TOOL_ARGS[tool.name]
                assert properties == expected, (
                    f"期望 {tool.name} 的入参字段 {sorted(expected)}，实际 {sorted(properties)}"
                )
                assert tool.description, f"期望 {tool.name} 带 description，实际为空"

    async def test_industrial_exposes_exactly_five_tools(self) -> None:
        async with _mcp_session("industrial") as session:
            listed = await session.list_tools()
            names = sorted(tool.name for tool in listed.tools)
            assert names == sorted(INDUSTRIAL_TOOLS), (
                f"期望 industrial 恰好 5 个工具 {sorted(INDUSTRIAL_TOOLS)}，实际 {names}"
                f"（缺失 {sorted(set(INDUSTRIAL_TOOLS) - set(names))}，"
                f"多出 {sorted(set(names) - set(INDUSTRIAL_TOOLS))}）"
            )

    async def test_industrial_tool_input_schemas(self) -> None:
        async with _mcp_session("industrial") as session:
            listed = await session.list_tools()
            for tool in listed.tools:
                schema = tool.inputSchema or {}
                assert schema.get("type") == "object", (
                    f"期望 {tool.name} 的 inputSchema.type='object'，实际 {schema.get('type')!r}"
                )
                properties = set((schema.get("properties") or {}).keys())
                expected = INDUSTRIAL_TOOL_ARGS[tool.name]
                assert properties == expected, (
                    f"期望 {tool.name} 的入参字段 {sorted(expected)}，实际 {sorted(properties)}"
                )
                assert tool.description, f"期望 {tool.name} 带 description，实际为空"


# ========================================== 8. 策略契约（SPEC §1.9.1、§1.9.2）


IT_OPS_POLICY_SPEC: dict[str, dict[str, Any]] = {
    "get_service_metrics": {
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
    },
    "fetch_service_logs": {
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
    },
    "create_incident_ticket": {
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["get_service_metrics"],
        "compensate_tool": "cancel_incident_ticket",
    },
    "cancel_incident_ticket": {
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
    },
    "scale_deployment": {
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["get_service_metrics"],
        "compensate_tool": "scale_deployment",
    },
    "apply_config_patch": {
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["fetch_service_logs"],
        "compensate_tool": "rollback_config_patch",
    },
    "rollback_config_patch": {
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
    },
}

INDUSTRIAL_POLICY_SPEC: dict[str, dict[str, Any]] = {
    "read_sensor_telemetry": {
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
    },
    "check_safety_interlock": {
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
    },
    "log_inspection_event": {
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["read_sensor_telemetry"],
        "compensate_tool": "delete_inspection_event",
    },
    "delete_inspection_event": {
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
    },
    "set_well_valve_state": {
        "risk_level": "IRREVERSIBLE",
        "preconditions": ["read_sensor_telemetry", "check_safety_interlock"],
        "compensate_tool": None,
    },
}


def _policies_from_ast(path: Path) -> list[dict[str, Any]]:
    """兜底路径：不执行 server.py（避免依赖 mcp SDK），直接从源码字面量读取 TOOL_POLICIES。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        target = getattr(node, "target", None)
        if isinstance(node, ast.AnnAssign) and getattr(target, "id", None) == "TOOL_POLICIES":
            return list(ast.literal_eval(node.value))
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", None) == "TOOL_POLICIES" for t in node.targets
        ):
            return list(ast.literal_eval(node.value))
    pytest.fail(f"期望 {path.name} 导出模块级 TOOL_POLICIES，实际未找到该赋值")


def _load_tool_policies(relative: str, module_name: str) -> list[dict[str, Any]]:
    """以 import 方式读取模块级 ``TOOL_POLICIES``；缺 mcp/uvicorn 时退回 AST 字面量解析。"""
    root = _repo_root()
    assert root is not None, (
        "期望能在仓库根找到 mcp_servers/ 目录（可用 AEGIS_REPO_ROOT 指定），实际未找到"
    )
    path = root / relative
    assert path.is_file(), f"期望源文件存在：{path}，实际不存在"

    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None, f"无法为 {path} 构建 import spec"
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except ImportError:
        sys.modules.pop(module_name, None)
        return _policies_from_ast(path)

    policies = getattr(module, "TOOL_POLICIES", None)
    assert isinstance(policies, list) and policies, (
        f"期望 {relative} 导出非空列表 TOOL_POLICIES，实际 {type(policies).__name__}"
    )
    return list(policies)


def _assert_policies_match_spec(
    relative: str, module_name: str, expected: dict[str, dict[str, Any]]
) -> None:
    policies = _load_tool_policies(relative, module_name)
    actual = {item["tool_name"]: item for item in policies}
    assert set(actual) == set(expected), (
        f"期望 {relative} 的 TOOL_POLICIES 恰好覆盖 {sorted(expected)}，实际 {sorted(actual)}"
    )
    for tool_name, contract in expected.items():
        policy = actual[tool_name]
        assert policy["risk_level"] == contract["risk_level"], (
            f"{tool_name}: 期望 risk_level={contract['risk_level']}，实际 {policy['risk_level']}"
        )
        assert sorted(policy["preconditions"]) == sorted(contract["preconditions"]), (
            f"{tool_name}: 期望 preconditions={contract['preconditions']}，"
            f"实际 {policy['preconditions']}"
        )
        assert policy["compensate_tool"] == contract["compensate_tool"], (
            f"{tool_name}: 期望 compensate_tool={contract['compensate_tool']!r}，"
            f"实际 {policy['compensate_tool']!r}"
        )


class TestToolPolicyContract:
    """SPEC §1.9.1、SPEC §1.9.2 是确定性护栏的唯一事实源，服务端策略常量不得与其漂移。"""

    def test_it_ops_policies_match_spec_9_1(self) -> None:
        _assert_policies_match_spec(
            "mcp_servers/it_ops_server/server.py", "stage1_it_ops_server", IT_OPS_POLICY_SPEC
        )

    def test_industrial_policies_match_spec_9_2(self) -> None:
        _assert_policies_match_spec(
            "mcp_servers/industrial_scada_server/server.py",
            "stage1_industrial_server",
            INDUSTRIAL_POLICY_SPEC,
        )

    def test_policy_names_cover_exactly_the_spec_tool_catalog(self) -> None:
        it_ops = {
            item["tool_name"]
            for item in _load_tool_policies(
                "mcp_servers/it_ops_server/server.py", "stage1_it_ops_server_catalog"
            )
        }
        industrial = {
            item["tool_name"]
            for item in _load_tool_policies(
                "mcp_servers/industrial_scada_server/server.py", "stage1_industrial_server_catalog"
            )
        }
        assert it_ops == set(IT_OPS_TOOLS), (
            f"期望 it_ops 策略覆盖 SPEC §1.9.1 的 7 个工具，实际 {sorted(it_ops)}"
        )
        assert industrial == set(INDUSTRIAL_TOOLS), (
            f"期望 industrial 策略覆盖 SPEC §1.9.2 的 5 个工具，实际 {sorted(industrial)}"
        )


# ============================================================================ 9. 工具行为冒烟


class TestToolBehaviorSmoke:
    """工具行为冒烟：把 Stage 2–5 需要的线索（日志量、错误码、图表块、故障注入）真正吐出来。"""

    async def test_fetch_service_logs_returns_250_lines_with_error_codes(self) -> None:
        async with _mcp_session("it_ops") as session:
            payload = await _call_ok(session, "fetch_service_logs", {"service": "payment-svc"})
        line_count = payload.get("line_count", 0)
        assert line_count >= 250, (
            f"期望 fetch_service_logs 返回 line_count >= 250，实际 {line_count}"
        )
        raw_text = payload.get("raw_text", "")
        for code in ("ERR_OOM_HEAP_512MB", "ERR_TIMEOUT_UPSTREAM_504"):
            assert code in raw_text, f"期望日志原文含可回读错误码 {code}，实际未找到"
        stats = payload.get("error_code_stats", {})
        for code in ("ERR_OOM_HEAP_512MB", "ERR_TIMEOUT_UPSTREAM_504"):
            assert stats.get(code, 0) >= 1, (
                f"期望 error_code_stats 统计到 {code} 至少 1 次，实际 {stats.get(code)}"
            )

    async def test_get_service_metrics_returns_metric_chart_ui_block(self) -> None:
        async with _mcp_session("it_ops") as session:
            payload = await _call_ok(
                session,
                "get_service_metrics",
                {"service": "payment-svc", "window_minutes": 15},
            )
        ui_block = payload.get("ui_block") or {}
        assert ui_block.get("block_type") == "metric_chart", (
            f"期望 ui_block.block_type == 'metric_chart'，实际 {ui_block.get('block_type')!r}"
        )
        series = (payload.get("data") or {}).get("series") or []
        assert len(series) >= 12, f"期望时序至少 12 个采样点，实际 {len(series)}"

    @pytest.mark.parametrize(
        ("args", "case"),
        [
            ({"simulate_failure": True}, "simulate_failure=true"),
            ({"patch": {"bad_timeout": 1}}, "patch 含 bad_timeout"),
        ],
    )
    async def test_apply_config_patch_failure_injection(
        self, args: dict[str, Any], case: str
    ) -> None:
        async with _mcp_session("it_ops") as session:
            result = await session.call_tool(
                "apply_config_patch", {"service": "payment-svc", **args}
            )
        assert result.isError is True, (
            f"期望故障注入（{case}）返回 isError=True 以触发 Saga 回滚，"
            f"实际 isError={result.isError}"
        )

    async def test_unknown_compensation_targets_are_idempotent(self) -> None:
        async with _mcp_session("it_ops") as session:
            cancelled = await _call_ok(
                session, "cancel_incident_ticket", {"ticket_id": "INC-UNKNOWN"}
            )
        assert cancelled.get("cancelled") is False, (
            f"期望撤销不存在的工单返回 cancelled=False（幂等不抛错），实际 {cancelled}"
        )
        assert cancelled.get("status") == "NOT_FOUND", (
            f"期望状态为 NOT_FOUND，实际 {cancelled.get('status')!r}"
        )

        async with _mcp_session("industrial") as session:
            deleted = await _call_ok(
                session, "delete_inspection_event", {"event_id": "EVT-UNKNOWN"}
            )
        assert deleted.get("deleted") is False, (
            f"期望删除不存在的巡检记录返回 deleted=False（幂等不抛错），实际 {deleted}"
        )
        assert deleted.get("status") == "NOT_FOUND", (
            f"期望状态为 NOT_FOUND，实际 {deleted.get('status')!r}"
        )
