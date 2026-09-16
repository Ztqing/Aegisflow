"""knowledge_chunks 父子文档混合检索（向量 + 全文 RRF，父块召回）。

与 :class:`app.core.memory.engine.MemoryEngine` 相同的 RRF 口径（``k = 60``，两侧各取
Top 20，1 起始 ``ROW_NUMBER()`` 打破并列按 id 升序），但面向 ``knowledge_chunks``：

* 向量侧：``embedding <=> CAST(:query_vec AS vector)`` 升序；
* 全文侧：``child_tsv @@ plainto_tsquery('simple', :query)`` 且按 ``ts_rank`` 降序；
* 召回结果按父块（``doc_id`` + ``metadata.parent_index``）去重，返回父块完整
  ``parent_content`` 与得分最高的子块 ``child_content``，供 ContextManager 尾注渲染。

全部 SQL 参数化（``:param``），用户输入不进入 SQL 文本。
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.core.ports import Embedder, SessionFactory, validate_embedding_vectors, vector_literal
from app.db.postgres import async_session_factory

_RRF_CHUNK_SQL = """
WITH filtered AS (
    SELECT c.chunk_id, c.doc_id, c.domain_id, c.parent_content, c.child_content,
           c.metadata_json, c.embedding, c.child_tsv, d.filename
    FROM knowledge_chunks c
    JOIN knowledge_documents d ON d.doc_id = c.doc_id
    WHERE c.domain_id = :domain_id
),
vec_ranked AS (
    SELECT chunk_id,
           ROW_NUMBER() OVER (
               ORDER BY embedding <=> CAST(:query_vec AS vector) ASC, chunk_id ASC
           ) AS rank_vec
    FROM filtered
    ORDER BY embedding <=> CAST(:query_vec AS vector) ASC, chunk_id ASC
    LIMIT 20
),
fts_ranked AS (
    SELECT chunk_id,
           ROW_NUMBER() OVER (
               ORDER BY ts_rank(child_tsv, plainto_tsquery('simple', :query)) DESC, chunk_id ASC
           ) AS rank_fts
    FROM filtered
    WHERE child_tsv @@ plainto_tsquery('simple', :query)
    ORDER BY ts_rank(child_tsv, plainto_tsquery('simple', :query)) DESC, chunk_id ASC
    LIMIT 20
)
SELECT f.chunk_id::text AS chunk_id, f.doc_id::text AS doc_id, f.domain_id,
       f.filename, f.parent_content, f.child_content, f.metadata_json,
       COALESCE(1.0 / (60 + v.rank_vec), 0)
       + COALESCE(1.0 / (60 + ft.rank_fts), 0) AS score
FROM filtered f
LEFT JOIN vec_ranked v ON v.chunk_id = f.chunk_id
LEFT JOIN fts_ranked ft ON ft.chunk_id = f.chunk_id
WHERE v.chunk_id IS NOT NULL OR ft.chunk_id IS NOT NULL
ORDER BY score DESC, f.chunk_id ASC
LIMIT :limit_rows
"""


class KnowledgeHit(BaseModel):
    """一条父块召回结果（含最佳匹配子块与 RRF 得分）。"""

    model_config = ConfigDict(frozen=True)

    chunk_id: str
    doc_id: str
    domain_id: str
    filename: str
    parent_content: str
    child_content: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _decode_metadata(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


class KnowledgeRetriever:
    """``knowledge_chunks`` 的 RRF 混合检索与父块召回。"""

    RRF_K: int = 60
    RRF_TOP_N: int = 20

    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        embedder: Embedder | None = None,
        candidate_multiplier: int = 3,
    ) -> None:
        self._session_factory = session_factory
        self._embedder = embedder
        self._candidate_multiplier = max(1, int(candidate_multiplier))

    async def retrieve(
        self,
        domain_id: str,
        query: str,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """检索与 ``query`` 最相关的至多 ``top_k`` 个父块（按 RRF 得分降序）。

        返回值为可直接写入图状态 / JSON 的 dict 列表：``chunk_id / doc_id / domain_id /
        filename / parent_content / child_content / metadata / score``。
        """
        if top_k <= 0 or not query or not query.strip():
            return []
        if self._embedder is None:
            return []
        vectors = validate_embedding_vectors(
            await self._embedder.embed([query]), expected_count=1
        )
        query_vec = vector_literal(vectors[0])
        limit_rows = max(top_k * self._candidate_multiplier, top_k)
        params: dict[str, Any] = {
            "domain_id": domain_id,
            "query": query,
            "query_vec": query_vec,
            "limit_rows": int(limit_rows),
        }
        async with self._session_factory() as session:
            rows = (await session.execute(text(_RRF_CHUNK_SQL), params)).mappings().all()

        # 父块召回：同一 (doc_id, parent_index) 只保留得分最高的子块，但保留父块全文
        hits: list[KnowledgeHit] = []
        seen_parents: set[tuple[str, str]] = set()
        for row in rows:
            metadata = _decode_metadata(row["metadata_json"])
            parent_key = (str(row["doc_id"]), str(metadata.get("parent_index", row["chunk_id"])))
            if parent_key in seen_parents:
                continue
            seen_parents.add(parent_key)
            hits.append(
                KnowledgeHit(
                    chunk_id=str(row["chunk_id"]),
                    doc_id=str(row["doc_id"]),
                    domain_id=str(row["domain_id"]),
                    filename=str(row["filename"]),
                    parent_content=str(row["parent_content"]),
                    child_content=str(row["child_content"]),
                    metadata=metadata,
                    score=float(row["score"]),
                )
            )
            if len(hits) >= top_k:
                break
        return [hit.to_dict() for hit in hits]
