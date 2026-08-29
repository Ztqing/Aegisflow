"""双时态 + 易变度分层记忆引擎的数据模型（契约 §4.1）。"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.ports import ensure_utc

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_entity_key(entity_key: str) -> str:
    """规范化实体键：strip → lower → 非 ``[a-z0-9]`` 连续段折叠为单个 ``_`` → 去掉首尾 ``_``。"""
    normalized = _NON_ALNUM.sub("_", entity_key.strip().lower()).strip("_")
    if not normalized:
        raise ValueError("entity_key must contain at least one alphanumeric character")
    return normalized


class Volatility(StrEnum):
    """事实易变度分层：PERSISTENT 长期有效，EVOLVING 可被新版本替代。"""

    PERSISTENT = "PERSISTENT"
    EVOLVING = "EVOLVING"


class MemoryCandidate(BaseModel):
    """LLM 抽取出的一条候选事实（写入前做规范化与最小校验）。"""

    entity_key: str
    volatility: Volatility
    content: str
    valid_from: datetime | None = None

    @field_validator("entity_key")
    @classmethod
    def _normalize_entity_key(cls, value: str) -> str:
        return normalize_entity_key(value)

    @field_validator("content")
    @classmethod
    def _strip_content(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("content must not be empty or whitespace only")
        return stripped

    @field_validator("valid_from")
    @classmethod
    def _normalize_valid_from(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_utc(value)


class MemoryRecord(BaseModel):
    """memories 表的一行；时间字段一律为 aware UTC。"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    domain_id: str
    entity_key: str
    volatility: Volatility
    content: str
    valid_from: datetime
    valid_to: datetime | None
    ingested_at: datetime
    superseded_by: str | None
    source_thread: str | None


class MemoryHit(MemoryRecord):
    """混合检索命中：记录本体 + RRF 得分（保留原始精度）。"""

    score: float


class UpsertAction(StrEnum):
    INSERTED = "INSERTED"
    SUPERSEDED = "SUPERSEDED"
    SKIPPED_DUPLICATE = "SKIPPED_DUPLICATE"


class UpsertItemResult(BaseModel):
    """单条候选的写入结果；``SKIPPED_DUPLICATE`` 时 ``memory_id`` 为 None。"""

    entity_key: str
    action: UpsertAction
    memory_id: str | None = None
    superseded_ids: list[str] = Field(default_factory=list)


class UpsertReport(BaseModel):
    """一次批量写入的报告，``results`` 顺序与输入候选一一对应。"""

    domain_id: str
    results: list[UpsertItemResult] = Field(default_factory=list)
