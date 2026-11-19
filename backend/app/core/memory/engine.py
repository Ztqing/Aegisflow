"""双时态 + 易变度分层记忆引擎（SPEC §1.6.1 / 契约 §4.2）。

三条不可违背的语义：

1. 版本链写入全部在**单个显式事务**内完成；``EVOLVING`` 演进先 ``INSERT`` 新行，
   再对旧行 ``UPDATE valid_to / superseded_by``，**严禁 DELETE 或覆盖原行**；
2. 混合检索严格使用 RRF ``k = 60``：向量侧与全文侧各取 Top 20 得到 **1 起始**的
   ``ROW_NUMBER()``，得分 = ``COALESCE(1/(60+rank_vec),0) + COALESCE(1/(60+rank_fts),0)``；
3. 全部 SQL 参数化（``:param``），任何用户输入都不进入 SQL 文本。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import EmbeddingError
from app.core.memory.schemas import (
    MemoryCandidate,
    MemoryHit,
    MemoryRecord,
    UpsertAction,
    UpsertItemResult,
    UpsertReport,
    Volatility,
    normalize_entity_key,
)
from app.core.ports import (
    Clock,
    Embedder,
    SessionFactory,
    ensure_utc,
    utcnow,
    validate_embedding_vectors,
    vector_literal,
)
from app.db import redis_client as redis_ops
from app.db.postgres import async_session_factory

# ---------------------------------------------------------------------------- SQL（全部参数化）

# 事务内按 entity_key 查现行记录；distance 为 pgvector 余弦距离（1 - distance = 余弦相似度）
_CURRENT_RECORDS_SQL = """
SELECT id::text AS id, volatility, content,
       embedding <=> CAST(:embedding AS vector) AS distance
FROM memories
WHERE domain_id = :domain_id
  AND entity_key = :entity_key
  AND valid_to IS NULL
ORDER BY valid_from DESC, id ASC
"""

_INSERT_MEMORY_SQL = """
INSERT INTO memories
  (domain_id, entity_key, volatility, content, embedding, valid_from, ingested_at, source_thread)
VALUES
  (:domain_id, :entity_key, :volatility, :content, CAST(:embedding AS vector),
   :valid_from, :ingested_at, :source_thread)
RETURNING id::text AS id
"""

# 关闭旧版本：只写 valid_to 与 superseded_by，绝不删除、绝不覆盖 content
_SUPERSEDE_SQL = """
UPDATE memories
SET valid_to = :now, superseded_by = CAST(:new_id AS uuid)
WHERE id = CAST(:old_id AS uuid)
"""

# RRF 混合检索（SPEC §1.6.1 契约 SQL 骨架，rank 为 1 起始的 ROW_NUMBER，两侧各 Top 20）
_RRF_RETRIEVE_SQL = """
WITH filtered AS (
    SELECT id, domain_id, entity_key, volatility, content, valid_from, valid_to,
           ingested_at, superseded_by, source_thread, content_tsv, embedding
    FROM memories
    WHERE domain_id = :domain_id
      AND (
        (CAST(:as_of AS TIMESTAMPTZ) IS NULL AND valid_to IS NULL)
        OR (
          CAST(:as_of AS TIMESTAMPTZ) IS NOT NULL
          AND valid_from <= CAST(:as_of AS TIMESTAMPTZ)
          AND (valid_to IS NULL OR valid_to > CAST(:as_of AS TIMESTAMPTZ))
        )
      )
),
vec_ranked AS (
    SELECT id,
           ROW_NUMBER() OVER (
               ORDER BY embedding <=> CAST(:query_vec AS vector) ASC, id ASC
           ) AS rank_vec
    FROM filtered
    ORDER BY embedding <=> CAST(:query_vec AS vector) ASC, id ASC
    LIMIT 20
),
fts_ranked AS (
    SELECT id,
           ROW_NUMBER() OVER (
               ORDER BY ts_rank(content_tsv, plainto_tsquery('simple', :query)) DESC, id ASC
           ) AS rank_fts
    FROM filtered
    WHERE content_tsv @@ plainto_tsquery('simple', :query)
    ORDER BY ts_rank(content_tsv, plainto_tsquery('simple', :query)) DESC, id ASC
    LIMIT 20
)
SELECT m.id::text AS id, m.domain_id, m.entity_key, m.volatility, m.content,
       m.valid_from, m.valid_to, m.ingested_at, m.superseded_by, m.source_thread,
       COALESCE(1.0 / (60 + v.rank_vec), 0)
       + COALESCE(1.0 / (60 + f.rank_fts), 0) AS score
FROM filtered m
LEFT JOIN vec_ranked v ON v.id = m.id
LEFT JOIN fts_ranked  f ON f.id = m.id
WHERE v.id IS NOT NULL OR f.id IS NOT NULL
ORDER BY score DESC, m.id ASC
LIMIT :top_k
"""

_TIMELINE_SQL = """
SELECT id::text AS id, domain_id, entity_key, volatility, content,
       valid_from, valid_to, ingested_at, superseded_by::text AS superseded_by, source_thread
FROM memories
WHERE domain_id = :domain_id
  AND entity_key = :entity_key
ORDER BY valid_from ASC, id ASC
"""


def _row_to_record(row: Mapping[str, Any]) -> dict[str, Any]:
    """把 SQL 行（时间均为 timestamptz）规整成 MemoryRecord 的构造字段。"""
    return {
        "id": str(row["id"]),
        "domain_id": row["domain_id"],
        "entity_key": row["entity_key"],
        "volatility": Volatility(row["volatility"]),
        "content": row["content"],
        "valid_from": ensure_utc(row["valid_from"]),
        "valid_to": ensure_utc(row["valid_to"]) if row["valid_to"] is not None else None,
        "ingested_at": ensure_utc(row["ingested_at"]),
        "superseded_by": (
            None if row["superseded_by"] is None else str(row["superseded_by"])
        ),
        "source_thread": row["source_thread"],
    }


class MemoryEngine:
    """双时态 + 易变度分层记忆引擎。"""

    DUPLICATE_SIMILARITY_THRESHOLD: float = 0.92
    # 以下两个常量与 SQL 中的字面量 60 / 20 一一对应（RRF 公式锁定为规范值）
    RRF_K: int = 60
    RRF_TOP_N: int = 20

    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        embedder: Embedder | None = None,
        clock: Clock = utcnow,
        bump_version: Callable[[str], Awaitable[int]] = redis_ops.bump_domain_version,
    ) -> None:
        self._session_factory = session_factory
        self._embedder = embedder
        self._clock = clock
        self._bump_version = bump_version

    # ------------------------------------------------------------------ 写入

    async def upsert_memories(
        self,
        domain_id: str,
        candidates: Sequence[MemoryCandidate | Mapping[str, Any]],
        *,
        source_thread: str | None = None,
    ) -> UpsertReport:
        """在单个 PostgreSQL 事务内写入一批候选事实并维护 EVOLVING 版本链。"""
        if not candidates:
            return UpsertReport(domain_id=domain_id, results=[])

        parsed = [MemoryCandidate.model_validate(candidate) for candidate in candidates]
        vectors = await self._embed([candidate.content for candidate in parsed])
        now = ensure_utc(self._clock())

        results: list[UpsertItemResult] = []
        async with self._session_factory() as session:
            async with session.begin():
                for candidate, vector in zip(parsed, vectors, strict=True):
                    results.append(
                        await self._upsert_one(
                            session,
                            domain_id=domain_id,
                            candidate=candidate,
                            vector=vector,
                            now=now,
                            source_thread=source_thread,
                        )
                    )

        # 提交后仅当确有写入时递增一次语义缓存版本号（全量跳过不递增）
        if any(item.action is not UpsertAction.SKIPPED_DUPLICATE for item in results):
            await self._bump_version(domain_id)
        return UpsertReport(domain_id=domain_id, results=results)

    async def _upsert_one(
        self,
        session: AsyncSession,
        *,
        domain_id: str,
        candidate: MemoryCandidate,
        vector: list[float],
        now: datetime,
        source_thread: str | None,
    ) -> UpsertItemResult:
        rows = (
            await session.execute(
                text(_CURRENT_RECORDS_SQL),
                {
                    "domain_id": domain_id,
                    "entity_key": candidate.entity_key,
                    "embedding": vector_literal(vector),
                },
            )
        ).mappings().all()

        if candidate.volatility is Volatility.PERSISTENT:
            # 与同 entity_key 的全部现行记录比对：任一相似度 >= 0.92 即视为重复事实跳过
            for row in rows:
                similarity = 1.0 - float(row["distance"])
                if similarity >= self.DUPLICATE_SIMILARITY_THRESHOLD:
                    return UpsertItemResult(
                        entity_key=candidate.entity_key,
                        action=UpsertAction.SKIPPED_DUPLICATE,
                    )
            new_id = await self._insert_memory(
                session,
                domain_id=domain_id,
                candidate=candidate,
                vector=vector,
                now=now,
                source_thread=source_thread,
            )
            return UpsertItemResult(
                entity_key=candidate.entity_key,
                action=UpsertAction.INSERTED,
                memory_id=new_id,
            )

        # EVOLVING：现行 EVOLVING 行视为将被演进关闭的旧版本；现行 PERSISTENT 行保持有效
        old_ids = [str(row["id"]) for row in rows if row["volatility"] == Volatility.EVOLVING.value]
        new_id = await self._insert_memory(
            session,
            domain_id=domain_id,
            candidate=candidate,
            vector=vector,
            now=now,
            source_thread=source_thread,
        )
        if not old_ids:
            return UpsertItemResult(
                entity_key=candidate.entity_key,
                action=UpsertAction.INSERTED,
                memory_id=new_id,
            )
        for old_id in old_ids:
            await session.execute(
                text(_SUPERSEDE_SQL),
                {"old_id": old_id, "new_id": new_id, "now": now},
            )
        return UpsertItemResult(
            entity_key=candidate.entity_key,
            action=UpsertAction.SUPERSEDED,
            memory_id=new_id,
            superseded_ids=old_ids,
        )

    async def _insert_memory(
        self,
        session: AsyncSession,
        *,
        domain_id: str,
        candidate: MemoryCandidate,
        vector: list[float],
        now: datetime,
        source_thread: str | None,
    ) -> str:
        valid_from = ensure_utc(candidate.valid_from) if candidate.valid_from is not None else now
        result = await session.execute(
            text(_INSERT_MEMORY_SQL),
            {
                "domain_id": domain_id,
                "entity_key": candidate.entity_key,
                "volatility": candidate.volatility.value,
                "content": candidate.content,
                "embedding": vector_literal(vector),
                "valid_from": valid_from,
                "ingested_at": now,
                "source_thread": source_thread,
            },
        )
        return str(result.scalar_one())

    # ------------------------------------------------------------------ 检索

    async def retrieve_memories(
        self,
        domain_id: str,
        query: str,
        as_of: datetime | None = None,
        top_k: int = 5,
    ) -> list[MemoryHit]:
        """RRF 混合检索（k=60）；``as_of=None`` 只查现行，否则查 ``[valid_from, valid_to)``。"""
        if top_k <= 0:
            return []
        vectors = await self._embed([query])
        query_vec = vector_literal(vectors[0])
        as_of_utc = ensure_utc(as_of) if as_of is not None else None
        params: dict[str, Any] = {
            "domain_id": domain_id,
            "query": query,
            "query_vec": query_vec,
            "as_of": as_of_utc,
            "top_k": int(top_k),
        }
        async with self._session_factory() as session:
            rows = (await session.execute(text(_RRF_RETRIEVE_SQL), params)).mappings().all()
        hits: list[MemoryHit] = []
        for row in rows:
            record = _row_to_record(row)
            hits.append(MemoryHit(**record, score=float(row["score"])))
        return hits

    async def get_timeline(self, domain_id: str, entity_key: str) -> list[MemoryRecord]:
        """返回某实体的全部版本（含已关闭行），按 ``valid_from ASC, id ASC``。"""
        normalized = normalize_entity_key(entity_key)
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    text(_TIMELINE_SQL),
                    {"domain_id": domain_id, "entity_key": normalized},
                )
            ).mappings().all()
        return [MemoryRecord(**_row_to_record(row)) for row in rows]

    # ------------------------------------------------------------------ Embedding 端口

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if self._embedder is None:
            raise EmbeddingError("embedder is not configured")
        vectors = await self._embedder.embed(list(texts))
        return validate_embedding_vectors(vectors, expected_count=len(texts))
