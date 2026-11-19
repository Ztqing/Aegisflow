"""知识库接口：上传（API_SSE §2）与辅助检索（目录注释中的 /knowledge/search）。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, Request, UploadFile

from app.api.common import ensure_domain, get_container
from app.core.errors import AegisError, ErrorCode

router = APIRouter(prefix="/api/v1", tags=["knowledge"])

_MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@router.post("/knowledge/upload")
async def upload_knowledge(
    request: Request,
    domain_id: Annotated[str, Form(description="行业场景 domain_id")],
    file: Annotated[UploadFile, File(description="UTF-8 编码的 Markdown / 文本文档")],
) -> dict[str, Any]:
    """上传 SOP / 规程文档：经 IngestionPipeline 做父子切片 + 真实 Embedding 入库。"""
    container = get_container(request)
    await ensure_domain(domain_id)
    filename = (file.filename or "").strip()
    if not filename:
        raise AegisError(ErrorCode.INVALID_ARGUMENTS, "file name must not be empty")
    raw_bytes = await file.read()
    if len(raw_bytes) > _MAX_UPLOAD_BYTES:
        raise AegisError(
            ErrorCode.INVALID_ARGUMENTS,
            f"file too large: max {_MAX_UPLOAD_BYTES} bytes",
        )
    try:
        raw_markdown = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AegisError(
            ErrorCode.INVALID_ARGUMENTS, "file must be UTF-8 encoded markdown/text"
        ) from exc
    result = await container.ingestion_pipeline.ingest_markdown(
        domain_id=domain_id, filename=filename, raw_markdown=raw_markdown
    )
    return {"doc_id": result.doc_id, "chunks_count": result.chunks_count}


@router.get("/knowledge/search")
async def search_knowledge(
    request: Request,
    domain_id: str = Query(..., description="行业场景 domain_id"),
    q: str = Query(..., min_length=1, description="检索查询"),
    top_k: int = Query(5, ge=1, le=20, description="返回的父块数量上限"),
) -> dict[str, Any]:
    """辅助接口：knowledge_chunks 向量 + 全文 RRF 混合检索，返回父块片段。"""
    await ensure_domain(domain_id)
    container = get_container(request)
    items = await container.knowledge_retriever.retrieve(domain_id, q, top_k=top_k)
    return {"domain_id": domain_id, "query": q, "items": items}
