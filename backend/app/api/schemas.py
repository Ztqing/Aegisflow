"""API 请求体模型（API_SSE §2 锁定字段）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatStreamRequest(BaseModel):
    """``POST /api/v1/chat/stream`` 请求体。"""

    model_config = ConfigDict(extra="ignore")

    thread_id: str | None = None
    domain_id: str
    message: str
    as_of: datetime | None = None


class ResumeRequest(BaseModel):
    """``POST /api/v1/chat/{thread_id}/resume`` 请求体（人工审批决策）。"""

    model_config = ConfigDict(extra="ignore")

    decision: Literal["approve", "edit", "reject"]
    edited_args: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None


class ForkRequest(BaseModel):
    """``POST /api/v1/chat/{thread_id}/fork`` 请求体。"""

    model_config = ConfigDict(extra="ignore")

    checkpoint_id: str
    override_message: str | None = None
    override_args: dict[str, Any] = Field(default_factory=dict)


class EvalRunRequest(BaseModel):
    """``POST /api/v1/evals/run`` 请求体。"""

    model_config = ConfigDict(extra="ignore")

    domain_id: Literal["all", "it_ops", "industrial_scada"] = "all"
