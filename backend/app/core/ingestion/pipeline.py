"""父子文档切片入库流水线（Parent-Child RAG / SPEC §1.9.3 / 契约 §7）。

* ``ParentChildChunker``：确定性 Markdown 切片 —— 按标题行分 section，section 超长时按空行
  段落贪心拼成父块（单段超限硬切），每个父块再滑窗切成 child 子块，子块必为父块的连续子串；
* ``IngestionPipeline``：事务外批量算 Embedding，单事务写 ``knowledge_documents`` 与
  ``knowledge_chunks``，提交后递增一次 domain 版本号（knowledge 更新同样使语义缓存失效）。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.errors import AegisError, EmbeddingError, ErrorCode
from app.core.ports import (
    Clock,
    Embedder,
    SessionFactory,
    canonical_json,
    ensure_utc,
    utcnow,
    validate_embedding_vectors,
    vector_literal,
)
from app.db import redis_client as redis_ops
from app.db.postgres import async_session_factory

_HEADING_PATTERN = re.compile(r"^#{1,6}\s+(.*)$")
_PARAGRAPH_SPLIT_PATTERN = re.compile(r"\n\s*\n")

_CHECK_DOMAIN_SQL = """
SELECT 1 FROM domains WHERE domain_id = :domain_id
"""

_INSERT_DOCUMENT_SQL = """
INSERT INTO knowledge_documents (domain_id, filename, raw_markdown, created_at)
VALUES (:domain_id, :filename, :raw_markdown, :now)
RETURNING doc_id::text AS doc_id
"""

_INSERT_CHUNK_SQL = """
INSERT INTO knowledge_chunks
  (doc_id, domain_id, parent_content, child_content, embedding, metadata_json)
VALUES
  (CAST(:doc_id AS uuid), :domain_id, :parent_content, :child_content,
   CAST(:embedding AS vector), CAST(:metadata_json AS jsonb))
"""


class ChunkDraft(BaseModel):
    """一个子切片：父块文本 + 子块文本 + 三键确定性 metadata。"""

    parent_content: str
    child_content: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class IngestResult(BaseModel):
    """一次入库的结果摘要。"""

    doc_id: str
    domain_id: str
    filename: str
    chunks_count: int
    parent_count: int


class ParentChildChunker:
    """确定性 Markdown 父子切片器（参数非法即 ``INVALID_ARGUMENTS``）。"""

    def __init__(
        self,
        *,
        parent_max_chars: int = 1200,
        child_size: int = 300,
        child_overlap: int = 50,
    ) -> None:
        if child_size <= 0:
            raise AegisError(ErrorCode.INVALID_ARGUMENTS, "child_size must be > 0")
        if child_overlap < 0 or child_overlap >= child_size:
            raise AegisError(
                ErrorCode.INVALID_ARGUMENTS,
                "child_overlap must satisfy 0 <= child_overlap < child_size",
            )
        if parent_max_chars < 1:
            raise AegisError(ErrorCode.INVALID_ARGUMENTS, "parent_max_chars must be >= 1")
        self._parent_max_chars = parent_max_chars
        self._child_size = child_size
        self._child_overlap = child_overlap

    def split(self, raw_markdown: str) -> list[ChunkDraft]:
        """把 Markdown 切成子切片草稿；空/纯空白原文 ``INVALID_ARGUMENTS``。"""
        normalized = raw_markdown.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not normalized:
            raise AegisError(ErrorCode.INVALID_ARGUMENTS, "markdown content must not be empty")

        drafts: list[ChunkDraft] = []
        parent_index = 0
        for section_title, section_text in self._split_sections(normalized):
            for parent in self._split_parents(section_text):
                start = 0
                child_index = 0
                while start < len(parent):
                    child = parent[start : start + self._child_size].strip()
                    if child:
                        drafts.append(
                            ChunkDraft(
                                parent_content=parent,
                                child_content=child,
                                metadata={
                                    "section_title": section_title,
                                    "parent_index": parent_index,
                                    "child_index": child_index,
                                },
                            )
                        )
                        child_index += 1
                    if start + self._child_size >= len(parent):
                        break
                    start += self._child_size - self._child_overlap
                parent_index += 1
        if not drafts:
            raise AegisError(
                ErrorCode.INVALID_ARGUMENTS, "markdown content produced no chunks"
            )
        return drafts

    def _split_sections(self, text_value: str) -> list[tuple[str, str]]:
        """按标题行分 section；首个标题前的前言 section 的标题为空串。"""
        sections: list[tuple[str, str]] = []
        current_title = ""
        current_lines: list[str] = []

        def flush() -> None:
            if not current_lines:
                return
            section_text = "\n".join(current_lines).strip()
            if section_text:
                sections.append((current_title, section_text))

        for line in text_value.split("\n"):
            heading = _HEADING_PATTERN.match(line)
            if heading is not None:
                flush()
                current_title = heading.group(1).strip()
                current_lines = [line]
            else:
                current_lines.append(line)
        flush()
        return sections

    def _split_parents(self, section_text: str) -> list[str]:
        """section 内按空行段落贪心拼成不超限的父块；单段超限时按父块上限硬切。"""
        if len(section_text) <= self._parent_max_chars:
            return [section_text]
        paragraphs = [
            paragraph.strip()
            for paragraph in _PARAGRAPH_SPLIT_PATTERN.split(section_text)
            if paragraph.strip()
        ]
        parents: list[str] = []
        buffer = ""
        for paragraph in paragraphs:
            if len(paragraph) > self._parent_max_chars:
                if buffer:
                    parents.append(buffer)
                    buffer = ""
                step = self._parent_max_chars
                pieces = [paragraph[i : i + step] for i in range(0, len(paragraph), step)]
                parents.extend(pieces[:-1])
                buffer = pieces[-1]
                continue
            if not buffer:
                buffer = paragraph
            elif len(buffer) + 2 + len(paragraph) <= self._parent_max_chars:
                buffer = f"{buffer}\n\n{paragraph}"
            else:
                parents.append(buffer)
                buffer = paragraph
        if buffer:
            parents.append(buffer)
        return [parent.strip() for parent in parents if parent.strip()]


class IngestionPipeline:
    """父子文档入库流水线（Embedding 走注入的端口，写入后递增 domain 版本号）。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        embedder: Embedder | None = None,
        chunker: ParentChildChunker | None = None,
        clock: Clock = utcnow,
        bump_version: Callable[[str], Awaitable[int]] = redis_ops.bump_domain_version,
    ) -> None:
        self._session_factory = session_factory
        self._embedder = embedder
        self._chunker = chunker if chunker is not None else ParentChildChunker()
        self._clock = clock
        self._bump_version = bump_version

    async def ingest_markdown(
        self,
        *,
        domain_id: str,
        filename: str,
        raw_markdown: str,
    ) -> IngestResult:
        """切分 → 事务外算向量 → 单事务写文档与子切片 → 递增 domain 版本号一次。"""
        clean_filename = filename.strip() if isinstance(filename, str) else ""
        if not clean_filename:
            raise AegisError(ErrorCode.INVALID_ARGUMENTS, "filename must not be empty")
        if not isinstance(raw_markdown, str) or not raw_markdown.strip():
            raise AegisError(ErrorCode.INVALID_ARGUMENTS, "raw_markdown must not be empty")
        if self._embedder is None:
            raise EmbeddingError("embedder is not configured")

        drafts = self._chunker.split(raw_markdown)
        vectors = validate_embedding_vectors(
            await self._embedder.embed([draft.child_content for draft in drafts]),
            expected_count=len(drafts),
        )

        now = ensure_utc(self._clock())
        async with self._session_factory() as session:
            async with session.begin():
                domain_exists = (
                    await session.execute(text(_CHECK_DOMAIN_SQL), {"domain_id": domain_id})
                ).first()
                if domain_exists is None:
                    raise AegisError(
                        ErrorCode.DOMAIN_NOT_FOUND, f"domain not found: {domain_id}"
                    )
                doc_id = str(
                    (
                        await session.execute(
                            text(_INSERT_DOCUMENT_SQL),
                            {
                                "domain_id": domain_id,
                                "filename": clean_filename,
                                "raw_markdown": raw_markdown,
                                "now": now,
                            },
                        )
                    ).scalar_one()
                )
                for draft, vector in zip(drafts, vectors, strict=True):
                    await session.execute(
                        text(_INSERT_CHUNK_SQL),
                        {
                            "doc_id": doc_id,
                            "domain_id": domain_id,
                            "parent_content": draft.parent_content,
                            "child_content": draft.child_content,
                            "embedding": vector_literal(vector),
                            "metadata_json": canonical_json(draft.metadata),
                        },
                    )

        await self._bump_version(domain_id)
        return IngestResult(
            doc_id=doc_id,
            domain_id=domain_id,
            filename=clean_filename,
            chunks_count=len(drafts),
            parent_count=len({draft.metadata["parent_index"] for draft in drafts}),
        )
