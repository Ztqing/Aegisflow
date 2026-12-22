"""Stage 2 双时态 + 易变度分层记忆引擎测试（SPEC §1.6.1 / 契约 §4、§9.1）。

全部写入 / 检索都走真实 PostgreSQL（SQLAlchemy 异步会话 + pgvector）与真实 Redis
（``aegis:ver:{domain_id}`` 版本号），禁止用内存字典伪造存储；仅 Embedding 使用
确定性替身 ``FakeEmbedder``（1536 维）。
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from conftest import (
    FakeEmbedder,
    cleanup_domain_rows,
    ensure_domain,
    vector_with_cosine,
)
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from app.core.errors import AegisError
from app.core.memory.engine import MemoryEngine
from app.core.memory.schemas import (
    MemoryCandidate,
    MemoryHit,
    MemoryRecord,
    UpsertAction,
    Volatility,
    normalize_entity_key,
)
from app.db import postgres as postgres_db
from app.db import redis_client as redis_ops

FROZEN_NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
THRESHOLD_ENTITY = "well_03_pressure_threshold"
LIMIT_ENTITY = "well_03_max_design_limit"


def _engine(
    embedder: Any,
    clock: Any = lambda: FROZEN_NOW,  # noqa: E731
) -> MemoryEngine:
    """不传 bump_version：走契约默认值（真实 Redis ``aegis:ver:{domain}``）。"""
    return MemoryEngine(
        session_factory=postgres_db.async_session_factory,
        embedder=embedder,
        clock=clock,
    )


@pytest_asyncio.fixture
async def mem_domain(pg: Any, redis: Any) -> Any:
    """每个用例自建唯一 domain，结束后按 FK 顺序清理（含 Redis 版本键）。"""
    domain_id = f"test_mem_{uuid.uuid4().hex[:10]}"
    await ensure_domain(pg, domain_id, display_name="Stage 2 记忆引擎测试")
    try:
        yield domain_id
    finally:
        await cleanup_domain_rows(pg, domain_id)
        await redis.delete(redis_ops.domain_version_key(domain_id))


# ============================================================================ 规范化 / 模型


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" Well 03 Pressure-Threshold ", "well_03_pressure_threshold"),
        ("well__03--pressure", "well_03_pressure"),
        ("__A B__", "a_b"),
        ("well_03", "well_03"),
        ("a-b/c.d", "a_b_c_d"),
    ],
)
def test_normalize_entity_key(raw: str, expected: str) -> None:
    assert normalize_entity_key(raw) == expected


def test_normalize_entity_key_rejects_empty() -> None:
    with pytest.raises(ValueError, match="alphanumeric"):
        normalize_entity_key(" --- ")


def test_memory_candidate_validates_and_normalizes() -> None:
    candidate = MemoryCandidate(
        entity_key=" Well 03 Pressure-Threshold ",
        volatility=Volatility.EVOLVING,
        content="  3 号井口安全告警阈值为 10.0 MPa  ",
    )
    assert candidate.entity_key == "well_03_pressure_threshold"
    assert candidate.content == "3 号井口安全告警阈值为 10.0 MPa"
    assert candidate.volatility is Volatility.EVOLVING
    assert candidate.valid_from is None

    with pytest.raises(ValidationError):
        MemoryCandidate(
            entity_key="well_03_pressure_threshold",
            volatility=Volatility.PERSISTENT,
            content="   ",
        )


# ============================================================================ 写入语义


async def test_persistent_duplicate_skipped_and_low_similarity_inserted(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    content = "well_03 max design limit 15.0 MPa"
    duplicate = "well_03 max design limit 15.0 MPa restated"
    distinct = "well_03 maintenance window is Sunday"
    embedder = FakeEmbedder(
        {
            content: vector_with_cosine(1.0),
            duplicate: vector_with_cosine(1.0),  # 与现行行余弦相似度 1.0 >= 0.92
            distinct: vector_with_cosine(0.0),  # 与现行行正交，相似度 ~0 < 0.92
        }
    )
    engine = _engine(embedder)
    version_key = redis_ops.domain_version_key(mem_domain)

    first = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=LIMIT_ENTITY,
                volatility=Volatility.PERSISTENT,
                content=content,
            )
        ],
    )
    assert first.domain_id == mem_domain
    assert len(first.results) == 1
    item = first.results[0]
    assert item.entity_key == LIMIT_ENTITY
    assert item.action == UpsertAction.INSERTED
    assert item.memory_id is not None
    assert item.superseded_ids == []
    assert await redis.get(version_key) == "1"
    assert (
        await pg.fetchval(
            "SELECT count(*) FROM memories WHERE domain_id = $1 AND entity_key = $2",
            mem_domain,
            LIMIT_ENTITY,
        )
        == 1
    )

    second = await engine.upsert_memories(
        mem_domain,
        [
            {
                "entity_key": LIMIT_ENTITY,
                "volatility": "PERSISTENT",
                "content": duplicate,
            }
        ],
    )
    skipped = second.results[0]
    assert skipped.action == UpsertAction.SKIPPED_DUPLICATE
    assert skipped.memory_id is None
    assert skipped.superseded_ids == []
    assert (
        await pg.fetchval(
            "SELECT count(*) FROM memories WHERE domain_id = $1 AND entity_key = $2",
            mem_domain,
            LIMIT_ENTITY,
        )
        == 1
    )
    # 全量跳过不递增版本号
    assert await redis.get(version_key) == "1"

    third = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=LIMIT_ENTITY,
                volatility=Volatility.PERSISTENT,
                content=distinct,
            )
        ],
    )
    inserted = third.results[0]
    assert inserted.action == UpsertAction.INSERTED
    assert inserted.memory_id is not None
    # PERSISTENT 不关闭任何现行记录：两行都 valid_to IS NULL
    rows = await pg.fetch(
        "SELECT id::text AS id, content, valid_to FROM memories "
        "WHERE domain_id = $1 AND entity_key = $2 ORDER BY valid_from ASC, id ASC",
        mem_domain,
        LIMIT_ENTITY,
    )
    assert len(rows) == 2
    assert {row["content"] for row in rows} == {content, distinct}
    assert all(row["valid_to"] is None for row in rows)
    assert await redis.get(version_key) == "2"


async def test_evolving_supersedes_previous_version_without_delete(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    t0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    t1 = datetime(2026, 1, 3, 4, 5, 6, 123456, tzinfo=UTC)
    old_content = "3 号井口安全告警阈值为 10.0 MPa"
    new_content = "经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa"
    now_box = [t0]
    embedder = FakeEmbedder(
        {
            old_content: vector_with_cosine(1.0),
            new_content: vector_with_cosine(0.2),
        }
    )
    engine = _engine(embedder, clock=lambda: now_box[0])

    first = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=THRESHOLD_ENTITY,
                volatility=Volatility.EVOLVING,
                content=old_content,
            )
        ],
        source_thread="thread-old",
    )
    old_id = first.results[0].memory_id
    assert first.results[0].action == UpsertAction.INSERTED
    assert old_id is not None

    now_box[0] = t1
    second = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=THRESHOLD_ENTITY,
                volatility=Volatility.EVOLVING,
                content=new_content,
            )
        ],
        source_thread="thread-new",
    )
    evolved = second.results[0]
    assert evolved.action == UpsertAction.SUPERSEDED
    assert evolved.superseded_ids == [old_id]
    assert evolved.memory_id is not None and evolved.memory_id != old_id
    new_id = evolved.memory_id

    # 旧行仍在库中（严禁物理删除），valid_to / superseded_by 已被同事务更新
    old_row = await pg.fetchrow(
        "SELECT id::text AS id, content, valid_from, valid_to, "
        "superseded_by::text AS superseded_by FROM memories WHERE id::text = $1",
        old_id,
    )
    assert old_row is not None, "EVOLVING 演进严禁物理删除旧行"
    assert old_row["content"] == old_content
    assert old_row["valid_to"] == t1
    assert old_row["superseded_by"] == new_id
    assert old_row["valid_from"] == t0

    new_row = await pg.fetchrow(
        "SELECT id::text AS id, valid_from, valid_to, ingested_at, source_thread "
        "FROM memories WHERE id::text = $1",
        new_id,
    )
    assert new_row is not None
    assert new_row["valid_to"] is None
    assert new_row["valid_from"] == t1
    assert new_row["ingested_at"] == t1
    assert new_row["source_thread"] == "thread-new"

    assert (
        await pg.fetchval(
            "SELECT count(*) FROM memories WHERE domain_id = $1 AND entity_key = $2",
            mem_domain,
            THRESHOLD_ENTITY,
        )
        == 2
    )
    assert await redis.get(redis_ops.domain_version_key(mem_domain)) == "2"


async def test_evolving_batch_failure_rolls_back_whole_version_chain(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    """同一批候选共享一个事务：后续候选失败时，先前的版本链写入必须整体回滚。"""
    t0 = FROZEN_NOW
    t1 = t0 + timedelta(days=1)
    old_content = "threshold old 10.0 MPa"
    new_content = "threshold new 12.0 MPa"
    now_box = [t0]
    engine = _engine(
        FakeEmbedder(
            {
                old_content: vector_with_cosine(1.0),
                new_content: vector_with_cosine(0.2),
            }
        ),
        clock=lambda: now_box[0],
    )
    seeded = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=THRESHOLD_ENTITY,
                volatility=Volatility.EVOLVING,
                content=old_content,
            )
        ],
    )
    old_id = seeded.results[0].memory_id
    assert old_id is not None
    assert await redis.get(redis_ops.domain_version_key(mem_domain)) == "1"

    now_box[0] = t1
    # 第二条候选的 entity_key 超过 VARCHAR(128)：在写入事务内（或模型校验时）必然失败
    bad_key = "k" * 129
    with pytest.raises((ValidationError, DBAPIError, AegisError)):
        await engine.upsert_memories(
            mem_domain,
            [
                MemoryCandidate(
                    entity_key=THRESHOLD_ENTITY,
                    volatility=Volatility.EVOLVING,
                    content=new_content,
                ),
                MemoryCandidate(
                    entity_key=bad_key,
                    volatility=Volatility.PERSISTENT,
                    content="invalid entity key length",
                ),
            ],
        )

    # 旧行必须保持"现行"（valid_to IS NULL），新行不得存在，版本号不变
    old_row = await pg.fetchrow(
        "SELECT valid_to, superseded_by::text AS superseded_by FROM memories WHERE id::text = $1",
        old_id,
    )
    assert old_row is not None
    assert old_row["valid_to"] is None
    assert old_row["superseded_by"] is None
    assert (
        await pg.fetchval(
            "SELECT count(*) FROM memories WHERE domain_id = $1 AND entity_key = $2",
            mem_domain,
            THRESHOLD_ENTITY,
        )
        == 1
    )
    assert await redis.get(redis_ops.domain_version_key(mem_domain)) == "1"


async def test_empty_candidates_returns_empty_report_without_bump(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    # embedder=None 也不应报错：空候选在连库 / 算 Embedding 之前直接返回
    engine = MemoryEngine(
        session_factory=postgres_db.async_session_factory,
        embedder=None,
        clock=lambda: FROZEN_NOW,
    )
    report = await engine.upsert_memories(mem_domain, [])
    assert report.domain_id == mem_domain
    assert report.results == []
    assert await redis.exists(redis_ops.domain_version_key(mem_domain)) == 0
    assert await pg.fetchval("SELECT count(*) FROM memories WHERE domain_id = $1", mem_domain) == 0


async def test_batch_bump_version_exactly_once(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    contents = ["fact one 1.0 MPa", "fact two 2.0 MPa", "fact three 3.0 MPa"]
    embedder = FakeEmbedder(
        {
            contents[0]: vector_with_cosine(1.0),
            contents[1]: vector_with_cosine(0.8),
            contents[2]: vector_with_cosine(0.5),
        }
    )
    engine = _engine(embedder)
    candidates = [
        MemoryCandidate(
            entity_key=f"batch_entity_{index}",
            volatility=Volatility.PERSISTENT,
            content=content,
        )
        for index, content in enumerate(contents)
    ]
    report = await engine.upsert_memories(mem_domain, candidates)
    assert [item.action for item in report.results] == [UpsertAction.INSERTED] * 3
    # 一次批量写入只 bump 一次
    assert await redis.get(redis_ops.domain_version_key(mem_domain)) == "1"

    # 再写一批全部重复（同实体 + 相同向量）→ 不 bump
    again = await engine.upsert_memories(mem_domain, candidates)
    assert [item.action for item in again.results] == [UpsertAction.SKIPPED_DUPLICATE] * 3
    assert await redis.get(redis_ops.domain_version_key(mem_domain)) == "1"


async def test_embedder_misconfiguration_raises_embedding_error(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    candidate = MemoryCandidate(
        entity_key="embed_entity",
        volatility=Volatility.PERSISTENT,
        content="some fact",
    )

    # 未注入 embedder
    engine_none = MemoryEngine(
        session_factory=postgres_db.async_session_factory,
        embedder=None,
        clock=lambda: FROZEN_NOW,
    )
    with pytest.raises(AegisError) as exc_none:
        await engine_none.upsert_memories(mem_domain, [candidate])
    assert str(exc_none.value.code) == "EMBEDDING_ERROR"
    assert str(exc_none.value).startswith("EMBEDDING_ERROR: ")

    # 维度不是 1536
    wrong_dim = FakeEmbedder({"some fact": [0.1] * 16})
    with pytest.raises(AegisError) as exc_dim:
        await _engine(wrong_dim).upsert_memories(mem_domain, [candidate])
    assert str(exc_dim.value.code) == "EMBEDDING_ERROR"
    assert exc_dim.value.detail.get("expected") == 1536
    assert exc_dim.value.detail.get("actual") == 16

    # 含 NaN
    nan_vector = [0.0] * 1536
    nan_vector[0] = float("nan")
    nan_embedder = FakeEmbedder({"some fact": nan_vector})
    with pytest.raises(AegisError) as exc_nan:
        await _engine(nan_embedder).upsert_memories(mem_domain, [candidate])
    assert str(exc_nan.value.code) == "EMBEDDING_ERROR"

    # 检索同样需要 embedder
    with pytest.raises(AegisError) as exc_retrieve:
        await engine_none.retrieve_memories(mem_domain, "some query")
    assert str(exc_retrieve.value.code) == "EMBEDDING_ERROR"

    # 失败不产生任何行、不 bump
    assert await pg.fetchval("SELECT count(*) FROM memories WHERE domain_id = $1", mem_domain) == 0
    assert await redis.exists(redis_ops.domain_version_key(mem_domain)) == 0


# ============================================================================ 双时态检索


async def test_retrieve_current_and_as_of_history_keep_persistent_fact(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    t0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    old_from = t0 - timedelta(days=14)
    old_content = "well_03 threshold old 10.0 MPa baseline"
    new_content = "well_03 threshold new 12.0 MPa updated"
    persistent_content = "well_03 design_limit 15.0 MPa hardware"
    query = "threshold"

    embedder = FakeEmbedder(
        {
            query: vector_with_cosine(1.0),
            old_content: vector_with_cosine(0.99),
            new_content: vector_with_cosine(0.98),
            persistent_content: vector_with_cosine(0.97),
        }
    )
    now_box = [t0]
    engine = _engine(embedder, clock=lambda: now_box[0])

    # 旧版本：valid_from = t0 - 14d（clock 仍为 t0，valid_to 暂为 NULL）
    seeded_old = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=THRESHOLD_ENTITY,
                volatility=Volatility.EVOLVING,
                content=old_content,
                valid_from=old_from,
            )
        ],
    )
    old_id = seeded_old.results[0].memory_id
    assert old_id is not None

    # PERSISTENT 事实：valid_from 同样落在过去，且永远现行
    seeded_persistent = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=LIMIT_ENTITY,
                volatility=Volatility.PERSISTENT,
                content=persistent_content,
                valid_from=old_from,
            )
        ],
    )
    persistent_id = seeded_persistent.results[0].memory_id
    assert persistent_id is not None

    # 新版本：clock=t0，valid_from=t0，旧行 valid_to=t0
    evolved = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key=THRESHOLD_ENTITY,
                volatility=Volatility.EVOLVING,
                content=new_content,
            )
        ],
    )
    new_id = evolved.results[0].memory_id
    assert evolved.results[0].action == UpsertAction.SUPERSEDED
    assert new_id is not None

    # 1) 当前查询（as_of=None）：只返回现行版本，旧版本不可见
    current = await engine.retrieve_memories(mem_domain, query, as_of=None, top_k=10)
    assert all(isinstance(hit, MemoryHit) for hit in current)
    assert {hit.content for hit in current} == {new_content, persistent_content}
    assert all(hit.valid_to is None for hit in current)
    assert new_id in {hit.id for hit in current}
    assert persistent_id in {hit.id for hit in current}
    assert old_id not in {hit.id for hit in current}
    assert all(hit.score > 0 for hit in current)

    # 2) 历史时间点：落在旧版本区间 [old_from, t0)
    historical = await engine.retrieve_memories(
        mem_domain, query, as_of=t0 - timedelta(days=7), top_k=10
    )
    assert {hit.content for hit in historical} == {old_content, persistent_content}
    old_hit = next(hit for hit in historical if hit.id == old_id)
    assert old_hit.valid_from == old_from
    assert old_hit.valid_to == t0
    assert new_id not in {hit.id for hit in historical}

    # 3) 半开区间左闭：as_of == valid_from 时旧版本可见、新版本不可见
    at_old_from = await engine.retrieve_memories(mem_domain, query, as_of=old_from, top_k=10)
    assert {hit.content for hit in at_old_from} == {old_content, persistent_content}

    # 4) 半开区间右开：as_of == valid_to（t0）时旧版本不可见、新版本可见
    at_t0 = await engine.retrieve_memories(mem_domain, query, as_of=t0, top_k=10)
    assert {hit.content for hit in at_t0} == {new_content, persistent_content}

    # 5) naive datetime 视为 UTC
    naive_historical = await engine.retrieve_memories(
        mem_domain, query, as_of=(t0 - timedelta(days=7)).replace(tzinfo=None), top_k=10
    )
    assert {hit.content for hit in naive_historical} == {old_content, persistent_content}

    # 6) top_k 限制与边界
    limited = await engine.retrieve_memories(mem_domain, query, as_of=None, top_k=1)
    assert len(limited) == 1
    assert limited[0].id == current[0].id
    assert await engine.retrieve_memories(mem_domain, query, as_of=None, top_k=0) == []


async def test_retrieve_domain_isolation(pg: Any, redis: Any, mem_domain: str) -> None:
    other_domain = f"test_mem_{uuid.uuid4().hex[:10]}"
    await ensure_domain(pg, other_domain, display_name="Stage 2 记忆隔离测试")
    try:
        content = "shared threshold fact 12.0 MPa"
        query = "threshold"
        embedder = FakeEmbedder(
            {
                content: vector_with_cosine(1.0),
                query: vector_with_cosine(1.0),
            }
        )
        engine = _engine(embedder)

        first = await engine.upsert_memories(
            mem_domain,
            [
                MemoryCandidate(
                    entity_key=THRESHOLD_ENTITY,
                    volatility=Volatility.PERSISTENT,
                    content=content,
                )
            ],
        )
        assert first.results[0].action == UpsertAction.INSERTED
        first_id = first.results[0].memory_id

        # 另一 domain 中同 entity_key + 同内容 + 同向量：去重仅在本 domain 生效 → 必须 INSERTED
        second = await engine.upsert_memories(
            other_domain,
            [
                MemoryCandidate(
                    entity_key=THRESHOLD_ENTITY,
                    volatility=Volatility.PERSISTENT,
                    content=content,
                )
            ],
        )
        assert second.results[0].action == UpsertAction.INSERTED
        second_id = second.results[0].memory_id
        assert second_id is not None and second_id != first_id

        hits_a = await engine.retrieve_memories(mem_domain, query, top_k=10)
        hits_b = await engine.retrieve_memories(other_domain, query, top_k=10)
        assert [hit.id for hit in hits_a] == [first_id]
        assert [hit.id for hit in hits_b] == [second_id]
        assert all(hit.domain_id == mem_domain for hit in hits_a)
        assert all(hit.domain_id == other_domain for hit in hits_b)

        timeline_a = await engine.get_timeline(mem_domain, THRESHOLD_ENTITY)
        timeline_b = await engine.get_timeline(other_domain, THRESHOLD_ENTITY)
        assert [record.id for record in timeline_a] == [first_id]
        assert [record.id for record in timeline_b] == [second_id]

        assert (
            await redis.get(redis_ops.domain_version_key(mem_domain)) == "1"
        )
        assert await redis.get(redis_ops.domain_version_key(other_domain)) == "1"
    finally:
        await cleanup_domain_rows(pg, other_domain)
        await redis.delete(redis_ops.domain_version_key(other_domain))


# ============================================================================ RRF 检索打分


async def test_rrf_exact_scores_rank_one_based_and_k_60(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    query = "needle"
    # 与 query 向量的余弦相似度决定 rank_vec（距离升序）
    rows = {
        "rrf_a": ("alpha bravo charlie", 1.0),
        "rrf_b": ("needle bravo", 0.8),
        "rrf_c": ("charlie delta", 0.5),
        "rrf_d": ("echo foxtrot", 0.0),
    }
    embedder = FakeEmbedder(
        {
            query: vector_with_cosine(1.0),
            **{content: vector_with_cosine(cosine) for content, cosine in rows.values()},
        }
    )
    engine = _engine(embedder)
    candidates = [
        MemoryCandidate(
            entity_key=entity_key,
            volatility=Volatility.PERSISTENT,
            content=content,
        )
        for entity_key, (content, _) in rows.items()
    ]
    report = await engine.upsert_memories(mem_domain, candidates)
    ids = {item.entity_key: item.memory_id for item in report.results}
    assert all(ids.values())

    hits = await engine.retrieve_memories(mem_domain, query, top_k=10)
    # rank_vec: a=1, b=2, c=3, d=4；rank_fts: 仅 b 匹配 "needle" → rank_fts=1
    expected_scores = {
        "rrf_b": 1.0 / (60 + 2) + 1.0 / (60 + 1),
        "rrf_a": 1.0 / (60 + 1),
        "rrf_c": 1.0 / (60 + 3),
        "rrf_d": 1.0 / (60 + 4),
    }
    expected_order = ["rrf_b", "rrf_a", "rrf_c", "rrf_d"]
    assert [hit.id for hit in hits] == [ids[key] for key in expected_order]
    for hit in hits:
        entity_key = next(key for key, value in ids.items() if value == hit.id)
        assert hit.score == pytest.approx(expected_scores[entity_key], abs=1e-12), (
            f"{entity_key} 的 RRF 得分必须严格等于 COALESCE(1/(60+rank_vec),0)"
            f" + COALESCE(1/(60+rank_fts),0)"
        )
    # 排序 score DESC
    assert [hit.score for hit in hits] == sorted((hit.score for hit in hits), reverse=True)


async def test_rrf_ties_are_broken_by_id_asc(pg: Any, redis: Any, mem_domain: str) -> None:
    query = "needle"
    content = "needle dupe identical"
    embedder = FakeEmbedder(
        {
            query: vector_with_cosine(1.0),
            content: vector_with_cosine(1.0),
        }
    )
    engine = _engine(embedder)
    report = await engine.upsert_memories(
        mem_domain,
        [
            MemoryCandidate(
                entity_key="rrf_tie_1",
                volatility=Volatility.PERSISTENT,
                content=content,
            ),
            MemoryCandidate(
                entity_key="rrf_tie_2",
                volatility=Volatility.PERSISTENT,
                content=content,
            ),
        ],
    )
    assert all(item.action == UpsertAction.INSERTED for item in report.results)
    db_ids = await pg.fetch(
        "SELECT id::text AS id FROM memories WHERE domain_id = $1 ORDER BY id ASC", mem_domain
    )
    ordered_ids = [row["id"] for row in db_ids]
    assert len(ordered_ids) == 2

    hits = await engine.retrieve_memories(mem_domain, query, top_k=10)
    assert [hit.id for hit in hits] == ordered_ids
    # 两侧均并列：id 较小者 rank_vec=rank_fts=1，较大者 rank=2
    assert hits[0].score == pytest.approx(1.0 / 61 + 1.0 / 61, abs=1e-12)
    assert hits[1].score == pytest.approx(1.0 / 62 + 1.0 / 62, abs=1e-12)


async def test_rrf_top_20_per_channel_limit_and_exclusion(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    """向量与全文各取 Top 20：第 21 个向量近邻不得获得向量分，两侧都不在前 20 不出现。"""
    query = "needle"
    total = 41
    mapping: dict[str, list[float]] = {query: vector_with_cosine(1.0)}
    candidates: list[MemoryCandidate] = []
    for index in range(1, total + 1):
        theta = (index - 1) * 0.03  # 距离随 index 单调递增，rank_vec == index
        vector = [0.0] * 1536
        vector[0] = math.cos(theta)
        vector[1] = math.sin(theta)
        # 第 22–41 行（共 20 行）匹配全文查询；第 1–21 行不匹配
        content = f"row{index:02d} " + ("needle" if index >= 22 else "plain")
        mapping[content] = vector
        candidates.append(
            MemoryCandidate(
                entity_key=f"rrf_row_{index:02d}",
                volatility=Volatility.PERSISTENT,
                content=content,
            )
        )
    embedder = FakeEmbedder(mapping)
    engine = _engine(embedder)
    report = await engine.upsert_memories(mem_domain, candidates)
    ids = {item.entity_key: item.memory_id for item in report.results}
    assert all(ids.values())

    hits = await engine.retrieve_memories(mem_domain, query, top_k=100)
    hit_ids = {hit.id for hit in hits}
    assert len(hits) == 40

    # 向量 Top 20（row01..row20）与全文 Top 20（row22..row41）都在；row21 两侧皆落榜 → 不出现
    for index in list(range(1, 21)) + list(range(22, 42)):
        assert ids[f"rrf_row_{index:02d}"] in hit_ids, f"row{index:02d} 应出现在结果中"
    assert ids["rrf_row_21"] not in hit_ids, "第 21 个向量近邻不在 Top 20，且无全文匹配，必须被排除"

    # 向量 Top 20 的得分严格为 1/(60+rank_vec)，且不含任何全文分
    for index in range(1, 21):
        hit = next(hit for hit in hits if hit.id == ids[f"rrf_row_{index:02d}"])
        assert hit.score == pytest.approx(1.0 / (60 + index), abs=1e-12)

    # 全文 Top 20 的得分严格为 1/(60+rank_fts)，rank_fts 恰为 1..20 的一个排列
    fts_ids = {ids[f"rrf_row_{index:02d}"] for index in range(22, 42)}
    fts_scores = sorted(hit.score for hit in hits if hit.id in fts_ids)
    expected_fts = sorted(1.0 / (60 + rank) for rank in range(1, 21))
    assert len(fts_scores) == 20
    for actual, expected in zip(fts_scores, expected_fts, strict=True):
        assert actual == pytest.approx(expected, abs=1e-12)

    # top_k 截断：取排序后的前 3 条；top_k=0 直接空列表
    top3 = await engine.retrieve_memories(mem_domain, query, top_k=3)
    assert [hit.id for hit in top3] == [hit.id for hit in hits[:3]]
    assert await engine.retrieve_memories(mem_domain, query, top_k=0) == []


# ============================================================================ 时间线


async def test_get_timeline_returns_all_versions_ascending(
    pg: Any, redis: Any, mem_domain: str
) -> None:
    contents = [
        "threshold version one 10.0 MPa",
        "threshold version two 11.0 MPa",
        "threshold version three 12.0 MPa",
    ]
    times = [
        datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC),
        datetime(2026, 1, 2, 0, 0, 0, tzinfo=UTC),
        datetime(2026, 1, 3, 0, 0, 0, tzinfo=UTC),
    ]
    now_box = [times[0]]
    embedder = FakeEmbedder(
        {content: vector_with_cosine(1.0 - 0.1 * index) for index, content in enumerate(contents)}
    )
    engine = _engine(embedder, clock=lambda: now_box[0])

    ids: list[str] = []
    for index, content in enumerate(contents):
        now_box[0] = times[index]
        report = await engine.upsert_memories(
            mem_domain,
            [
                MemoryCandidate(
                    entity_key=THRESHOLD_ENTITY,
                    volatility=Volatility.EVOLVING,
                    content=content,
                )
            ],
        )
        memory_id = report.results[0].memory_id
        assert memory_id is not None
        ids.append(memory_id)
        expected_action = UpsertAction.INSERTED if index == 0 else UpsertAction.SUPERSEDED
        assert report.results[0].action == expected_action

    # 传入未规范化写法，get_timeline 内部必须 normalize_entity_key
    timeline = await engine.get_timeline(mem_domain, " Well 03 Pressure-Threshold ")
    assert all(isinstance(record, MemoryRecord) for record in timeline)
    assert [record.id for record in timeline] == ids
    assert [record.content for record in timeline] == contents
    assert [record.valid_from for record in timeline] == times
    assert timeline[0].valid_to == times[1]
    assert timeline[1].valid_to == times[2]
    assert timeline[2].valid_to is None
    assert timeline[0].superseded_by == ids[1]
    assert timeline[1].superseded_by == ids[2]
    assert timeline[2].superseded_by is None
    assert all(record.entity_key == THRESHOLD_ENTITY for record in timeline)
