"""聊天、恢复、Fork 与轨迹接口（API_SSE §2、API_SSE §3）。

SSE 流式桥接模型：

1. HTTP 入口先做限流、domain / 会话校验，创建（或复用）``sessions`` 行与新的
   ``saga_transactions`` 事务，并记录当前 Redis Stream ``aegis:stream:{thread_id}`` 的末尾
   entry id；
2. 用独立后台任务驱动 ``graph.astream(...)``：节点把 ``session_init`` / ``node_update`` /
   ``token_delta`` / ``tool_call`` / ``ui_block`` / ``context_compact`` / ``hitl_interrupt`` /
   ``saga_rollback`` / ``run_complete`` 写入 Redis Stream。HTTP 客户端断开不会中断运行；
3. HTTP 响应是 ``text/event-stream`` 生成器：从记录的末尾 id 之后阻塞读取 Redis Stream
   （``XREAD BLOCK``），逐条渲染为 ``id:`` / ``event:`` / ``data:`` 文本，读到
   ``run_complete`` 或 ``hitl_interrupt`` 结束（或后台任务结束且无新事件）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import ValidationError
from sqlalchemy import text

from app.api.common import ensure_domain, fetch_session, get_container
from app.api.errors import error_response
from app.api.schemas import ChatStreamRequest, ForkRequest, ResumeRequest
from app.core.errors import AegisError, ErrorCode
from app.core.graph.builder import _pending_tool_calls
from app.core.llm import content_to_text
from app.core.logging import log_event
from app.core.ports import ensure_utc
from app.core.saga.coordinator import HitlDecision
from app.core.stream import format_sse, latest_stream_id, tail_stream
from app.db import postgres as postgres_db
from app.db import redis_client as redis_ops

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["chat"])

_SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

_INSERT_SESSION_SQL = """
INSERT INTO sessions (thread_id, domain_id, title, status)
VALUES (:thread_id, :domain_id, :title, 'ACTIVE')
ON CONFLICT (thread_id) DO NOTHING
"""

_UPDATE_SESSION_STATUS_SQL = """
UPDATE sessions SET status = :status, updated_at = NOW() WHERE thread_id = :thread_id
"""

# Checkpointer 表位于独立的 langgraph schema（见 app.runtime.create_container 的说明）；
# Fork 克隆在事务内先 SET LOCAL search_path，之后的未限定表名（checkpoints 等）都解析到
# langgraph schema，业务表（sessions）仍在 public。
_CHECKPOINT_EXISTS_SQL = """
SELECT 1 AS found
FROM langgraph.checkpoints
WHERE thread_id = :thread_id AND checkpoint_ns = '' AND checkpoint_id = :checkpoint_id
LIMIT 1
"""

_SET_FORK_SEARCH_PATH_SQL = "SET LOCAL search_path TO langgraph, public"

_TX_STATUS_SQL = """
SELECT status FROM saga_transactions WHERE tx_id = CAST(:tx_id AS uuid)
"""

# ---- Fork：按父链递归复制 checkpoints / checkpoint_writes，并复制 checkpoint_blobs ----
_CLONE_CHECKPOINTS_SQL = """
WITH RECURSIVE chain AS (
    SELECT checkpoint_ns, checkpoint_id, parent_checkpoint_id
    FROM checkpoints
    WHERE thread_id = :source_thread_id
      AND checkpoint_ns = ''
      AND checkpoint_id = :checkpoint_id
    UNION ALL
    SELECT c.checkpoint_ns, c.checkpoint_id, c.parent_checkpoint_id
    FROM checkpoints c
    JOIN chain ch
      ON c.checkpoint_ns = ch.checkpoint_ns
     AND c.checkpoint_id = ch.parent_checkpoint_id
    WHERE c.thread_id = :source_thread_id
)
INSERT INTO checkpoints
    (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, type, checkpoint, metadata)
SELECT :target_thread_id, c.checkpoint_ns, c.checkpoint_id, c.parent_checkpoint_id,
       c.type, c.checkpoint, c.metadata
FROM checkpoints c
JOIN chain ch ON ch.checkpoint_ns = c.checkpoint_ns AND ch.checkpoint_id = c.checkpoint_id
WHERE c.thread_id = :source_thread_id
"""

_CLONE_BLOBS_SQL = """
INSERT INTO checkpoint_blobs (thread_id, checkpoint_ns, channel, version, type, blob)
SELECT :target_thread_id, checkpoint_ns, channel, version, type, blob
FROM checkpoint_blobs
WHERE thread_id = :source_thread_id
"""

_CLONE_WRITES_SQL = """
WITH RECURSIVE chain AS (
    SELECT checkpoint_ns, checkpoint_id, parent_checkpoint_id
    FROM checkpoints
    WHERE thread_id = :source_thread_id
      AND checkpoint_ns = ''
      AND checkpoint_id = :checkpoint_id
    UNION ALL
    SELECT c.checkpoint_ns, c.checkpoint_id, c.parent_checkpoint_id
    FROM checkpoints c
    JOIN chain ch
      ON c.checkpoint_ns = ch.checkpoint_ns
     AND c.checkpoint_id = ch.parent_checkpoint_id
    WHERE c.thread_id = :source_thread_id
)
INSERT INTO checkpoint_writes
    (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, blob, task_path)
SELECT :target_thread_id, w.checkpoint_ns, w.checkpoint_id, w.task_id, w.idx,
       w.channel, w.type, w.blob, w.task_path
FROM checkpoint_writes w
JOIN chain ch ON ch.checkpoint_ns = w.checkpoint_ns AND ch.checkpoint_id = w.checkpoint_id
WHERE w.thread_id = :source_thread_id
"""

_INSERT_FORK_SESSION_SQL = """
INSERT INTO sessions (thread_id, domain_id, title, status)
VALUES (:thread_id, :domain_id, :title, 'ACTIVE')
"""

_LATEST_TX_SQL = """
SELECT tx_id::text AS tx_id, thread_id, domain_id, status, error_message, created_at, updated_at
FROM saga_transactions
WHERE thread_id = :thread_id
ORDER BY created_at DESC, tx_id DESC
LIMIT 1
"""

_TX_STEPS_SQL = """
SELECT step_id, tx_id::text AS tx_id, step_order, tool_name, args_json, result_json,
       compensate_tool, compensate_args, status, executed_at
FROM saga_steps
WHERE tx_id = CAST(:tx_id AS uuid)
ORDER BY step_order ASC, step_id ASC
"""

_THREAD_BLOBS_SQL = """
SELECT blob_id, thread_id, source_tool, summary_text, raw_content, raw_tokens,
       compressed_tokens, created_at
FROM artifact_blobs
WHERE thread_id = :thread_id
ORDER BY created_at ASC, blob_id ASC
"""


# ============================================================================ 公共


def _client_id(request: Request) -> str:
    header = request.headers.get("x-client-id")
    if header and header.strip():
        return header.strip()[:128]
    if request.client is not None and request.client.host:
        return str(request.client.host)[:128]
    return "anonymous"


async def _enforce_rate_limit(request: Request) -> JSONResponse | None:
    """Redis ZSET 滑动窗口限流；超限返回 429 + Retry-After。"""
    result = await redis_ops.check_rate_limit(_client_id(request))
    if result.allowed:
        return None
    return error_response(
        ErrorCode.RATE_LIMIT_EXCEEDED.value,
        "rate limit exceeded",
        {"limit": result.limit, "retry_after_sec": result.retry_after_sec},
        status_code=429,
        headers={"Retry-After": str(result.retry_after_sec)},
    )


def _sse_response(thread_id: str, *, after_id: str, task: Any) -> StreamingResponse:
    async def _event_generator() -> AsyncIterator[str]:
        async for entry_id, event, data in tail_stream(
            thread_id, after_id=after_id, is_finished=task.done
        ):
            yield format_sse(entry_id, event, data)

    return StreamingResponse(
        _event_generator(), media_type="text/event-stream", headers=_SSE_HEADERS
    )


async def _insert_session(thread_id: str, domain_id: str, message: str) -> None:
    title = " ".join(message.split())[:80] or "New Session"
    async with postgres_db.async_session_factory() as session:
        async with session.begin():
            await session.execute(
                text(_INSERT_SESSION_SQL),
                {"thread_id": thread_id, "domain_id": domain_id, "title": title},
            )


async def _set_session_status(thread_id: str, status: str) -> None:
    async with postgres_db.async_session_factory() as session:
        async with session.begin():
            await session.execute(
                text(_UPDATE_SESSION_STATUS_SQL),
                {"status": status, "thread_id": thread_id},
            )


# ============================================================================ /chat/stream


@router.post("/chat/stream")
async def chat_stream(payload: ChatStreamRequest, request: Request) -> Any:
    """发起（或继续）一轮对话，返回 ``text/event-stream``。"""
    limited = await _enforce_rate_limit(request)
    if limited is not None:
        return limited
    container = get_container(request)

    if not payload.message or not payload.message.strip():
        raise AegisError(ErrorCode.INVALID_ARGUMENTS, "message must not be empty")
    await ensure_domain(payload.domain_id)

    thread_id = (payload.thread_id or "").strip() or uuid.uuid4().hex
    if len(thread_id) > 128:
        raise AegisError(ErrorCode.INVALID_ARGUMENTS, "thread_id must be <= 128 characters")

    existing = await fetch_session(thread_id)
    if existing is not None and existing["domain_id"] != payload.domain_id:
        raise AegisError(
            ErrorCode.INVALID_ARGUMENTS,
            f"thread {thread_id} belongs to domain {existing['domain_id']}",
        )
    if existing is not None:
        # 挂起中的 HITL 线程必须走 /resume，禁止用新消息绕过人工审批
        snapshot = await container.graph.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        if snapshot.interrupts or (
            existing["status"] == "INTERRUPTED" and bool(snapshot.next)
        ):
            raise AegisError(
                "THREAD_INTERRUPTED",
                f"thread {thread_id} is waiting for a HITL decision; "
                f"call /api/v1/chat/{thread_id}/resume",
            )
        await _set_session_status(thread_id, "ACTIVE")
    else:
        await _insert_session(thread_id, payload.domain_id, payload.message)

    tx_id = await container.saga_coordinator.begin_transaction(
        thread_id=thread_id, domain_id=payload.domain_id
    )
    as_of = ensure_utc(payload.as_of) if payload.as_of is not None else None
    # 先记录流末尾，再启动后台任务，确保只推送本次运行产生的事件
    after_id = await latest_stream_id(thread_id)
    task = container.launch(
        container.run_turn(
            thread_id=thread_id,
            domain_id=payload.domain_id,
            tx_id=tx_id,
            message=payload.message,
            as_of=as_of,
        ),
        name=f"chat-turn-{thread_id}",
    )
    log_event(
        logger,
        "chat_stream_started",
        thread_id=thread_id,
        tx_id=tx_id,
        node="chat_stream",
        domain_id=payload.domain_id,
    )
    return _sse_response(thread_id, after_id=after_id, task=task)


# ============================================================================ /resume


@router.post("/chat/{thread_id}/resume")
async def chat_resume(thread_id: str, payload: ResumeRequest, request: Request) -> Any:
    """提交人工审批决策，从 PostgreSQL checkpoint 恢复同一事务并继续推送 SSE。"""
    limited = await _enforce_rate_limit(request)
    if limited is not None:
        return limited
    container = get_container(request)

    session_row = await fetch_session(thread_id)
    if session_row is None:
        raise AegisError("THREAD_NOT_FOUND", f"thread not found: {thread_id}")

    snapshot = await container.graph.aget_state({"configurable": {"thread_id": thread_id}})
    if not snapshot.interrupts:
        raise AegisError(
            "THREAD_NOT_INTERRUPTED", f"thread {thread_id} has no pending interrupt to resume"
        )
    values: dict[str, Any] = dict(snapshot.values or {})
    tx_id = str(values.get("tx_id") or "")
    domain_id = str(values.get("domain_id") or session_row["domain_id"])
    if not tx_id:
        raise AegisError(
            ErrorCode.SAGA_TRANSACTION_NOT_FOUND,
            f"thread {thread_id} has no saga transaction in its checkpoint",
        )
    decision = {
        "decision": payload.decision,
        "edited_args": dict(payload.edited_args or {}),
        "reason": payload.reason,
    }
    try:
        HitlDecision.model_validate(decision)
    except ValidationError as exc:
        raise AegisError(
            ErrorCode.INVALID_HITL_DECISION,
            "invalid HITL decision payload: expected approve, edit or reject",
        ) from exc

    async with postgres_db.async_session_factory() as db_session:
        row = (await db_session.execute(text(_TX_STATUS_SQL), {"tx_id": tx_id})).first()
    if row is None or str(row[0]) != "RUNNING":
        raise AegisError(
            ErrorCode.SAGA_TRANSACTION_NOT_ACTIVE,
            f"transaction {tx_id} is not RUNNING",
        )

    after_id = await latest_stream_id(thread_id)
    task = container.launch(
        container.run_resume(
            thread_id=thread_id, domain_id=domain_id, tx_id=tx_id, decision=decision
        ),
        name=f"chat-resume-{thread_id}",
    )
    log_event(
        logger,
        "chat_resume_started",
        thread_id=thread_id,
        tx_id=tx_id,
        node="chat_resume",
        decision=payload.decision,
    )
    return _sse_response(thread_id, after_id=after_id, task=task)


# ============================================================================ /fork


async def _apply_fork_overrides(container: Any, new_thread_id: str, payload: ForkRequest) -> None:
    """在克隆出的新线程快照上应用 override_message / override_args（持久化新 checkpoint）。"""
    config = {"configurable": {"thread_id": new_thread_id}}
    snapshot = await container.graph.aget_state(config)
    messages: list[BaseMessage] = list((snapshot.values or {}).get("messages") or [])
    if not messages:
        raise AegisError(
            ErrorCode.INVALID_ARGUMENTS, "cloned snapshot has no messages to override"
        )
    updates: list[BaseMessage] = []
    if payload.override_message is not None:
        last_human = next(
            (message for message in reversed(messages) if isinstance(message, HumanMessage)),
            None,
        )
        if last_human is None:
            raise AegisError(
                ErrorCode.INVALID_ARGUMENTS, "cloned snapshot has no user message to override"
            )
        updates.append(HumanMessage(content=payload.override_message, id=last_human.id))
    if payload.override_args:
        last_ai = next(
            (
                message
                for message in reversed(messages)
                if isinstance(message, AIMessage) and message.tool_calls
            ),
            None,
        )
        if last_ai is None:
            raise AegisError(
                ErrorCode.INVALID_ARGUMENTS,
                "override_args requires a tool call in the cloned snapshot",
            )
        pending = _pending_tool_calls(messages)
        target_id = (
            pending[0]["id"]
            if pending
            else str(last_ai.tool_calls[-1].get("id") or "")
        )
        new_calls: list[dict[str, Any]] = []
        for call in last_ai.tool_calls:
            args = dict(call.get("args") or {})
            if str(call.get("id") or "") == target_id:
                args.update(dict(payload.override_args))
            new_calls.append(
                {
                    "name": call.get("name"),
                    "args": args,
                    "id": call.get("id"),
                    "type": "tool_call",
                }
            )
        updates.append(
            AIMessage(
                content=content_to_text(last_ai.content), id=last_ai.id, tool_calls=new_calls
            )
        )
    if updates:
        await container.graph.aupdate_state(config, {"messages": updates})


@router.post("/chat/{thread_id}/fork")
async def chat_fork(thread_id: str, payload: ForkRequest, request: Request) -> dict[str, Any]:
    """基于 checkpoint_id 将检查点历史持久化克隆到新 thread，并可选应用覆盖项。"""
    container = get_container(request)
    session_row = await fetch_session(thread_id)
    if session_row is None:
        raise AegisError("THREAD_NOT_FOUND", f"thread not found: {thread_id}")
    checkpoint_id = (payload.checkpoint_id or "").strip()
    if not checkpoint_id:
        raise AegisError(ErrorCode.INVALID_ARGUMENTS, "checkpoint_id must not be empty")

    async with postgres_db.async_session_factory() as db_session:
        exists = (
            await db_session.execute(
                text(_CHECKPOINT_EXISTS_SQL),
                {"thread_id": thread_id, "checkpoint_id": checkpoint_id},
            )
        ).first()
    if exists is None:
        raise AegisError(
            "CHECKPOINT_NOT_FOUND",
            f"checkpoint {checkpoint_id} not found for thread {thread_id}",
        )

    new_thread_id = f"fork-{uuid.uuid4().hex}"
    params = {
        "source_thread_id": thread_id,
        "target_thread_id": new_thread_id,
        "checkpoint_id": checkpoint_id,
    }
    async with postgres_db.async_session_factory() as db_session:
        async with db_session.begin():
            await db_session.execute(text(_SET_FORK_SEARCH_PATH_SQL))
            await db_session.execute(text(_CLONE_CHECKPOINTS_SQL), params)
            await db_session.execute(text(_CLONE_BLOBS_SQL), params)
            await db_session.execute(text(_CLONE_WRITES_SQL), params)
            await db_session.execute(
                text(_INSERT_FORK_SESSION_SQL),
                {
                    "thread_id": new_thread_id,
                    "domain_id": session_row["domain_id"],
                    "title": f"Fork of {thread_id}"[:255],
                },
            )

    try:
        await _apply_fork_overrides(container, new_thread_id, payload)
    except Exception:
        # 覆盖失败时清理刚创建的分叉会话与检查点，避免留下半成品线程。
        # 清理走业务连接池（默认 search_path=public），必须先 SET LOCAL search_path 指向
        # langgraph，否则 DELETE FROM checkpoints 会报 relation does not exist 并掩盖原始
        # 400 错误（sessions 仍在 public，search_path 的第二个条目可解析到）。
        async with postgres_db.async_session_factory() as db_session:
            async with db_session.begin():
                await db_session.execute(text(_SET_FORK_SEARCH_PATH_SQL))
                for statement in (
                    "DELETE FROM checkpoints WHERE thread_id = :thread_id",
                    "DELETE FROM checkpoint_blobs WHERE thread_id = :thread_id",
                    "DELETE FROM checkpoint_writes WHERE thread_id = :thread_id",
                    "DELETE FROM sessions WHERE thread_id = :thread_id",
                ):
                    await db_session.execute(text(statement), {"thread_id": new_thread_id})
        raise

    log_event(
        logger,
        "thread_forked",
        thread_id=new_thread_id,
        node="chat_fork",
        source_thread_id=thread_id,
        checkpoint_id=checkpoint_id,
        override_message=payload.override_message is not None,
        override_args=bool(payload.override_args),
    )
    return {"new_thread_id": new_thread_id}


# ============================================================================ /trace


@router.get("/threads/{thread_id}/trace")
async def thread_trace(thread_id: str, request: Request) -> dict[str, Any]:
    """返回线程的轨迹、最近一次 Saga 事务与步骤、以及压缩大对象。"""
    session_row = await fetch_session(thread_id)
    if session_row is None:
        raise AegisError("THREAD_NOT_FOUND", f"thread not found: {thread_id}")
    container = get_container(request)
    traces = await container.trace_recorder.list_traces(thread_id)

    async with postgres_db.async_session_factory() as db_session:
        tx_row = (
            await db_session.execute(text(_LATEST_TX_SQL), {"thread_id": thread_id})
        ).mappings().first()
        saga_tx: dict[str, Any] | None = None
        saga_steps: list[dict[str, Any]] = []
        if tx_row is not None:
            saga_tx = {
                "tx_id": str(tx_row["tx_id"]),
                "thread_id": tx_row["thread_id"],
                "domain_id": tx_row["domain_id"],
                "status": tx_row["status"],
                "error_message": tx_row["error_message"],
                "created_at": tx_row["created_at"].isoformat(),
                "updated_at": tx_row["updated_at"].isoformat(),
            }
            step_rows = (
                await db_session.execute(text(_TX_STEPS_SQL), {"tx_id": str(tx_row["tx_id"])})
            ).mappings().all()
            for step in step_rows:
                saga_steps.append(
                    {
                        "step_id": int(step["step_id"]),
                        "tx_id": str(step["tx_id"]),
                        "step_order": int(step["step_order"]),
                        "tool_name": step["tool_name"],
                        "args": step["args_json"],
                        "result": step["result_json"],
                        "compensate_tool": step["compensate_tool"],
                        "compensate_args": step["compensate_args"],
                        "status": step["status"],
                        "executed_at": step["executed_at"].isoformat(),
                    }
                )
        blob_rows = (
            await db_session.execute(text(_THREAD_BLOBS_SQL), {"thread_id": thread_id})
        ).mappings().all()
        blobs = [
            {
                "blob_id": blob["blob_id"],
                "thread_id": blob["thread_id"],
                "source_tool": blob["source_tool"],
                "summary_text": blob["summary_text"],
                "raw_content": blob["raw_content"],
                "raw_tokens": int(blob["raw_tokens"]),
                "compressed_tokens": int(blob["compressed_tokens"]),
                "created_at": blob["created_at"].isoformat(),
            }
            for blob in blob_rows
        ]
    return {"traces": traces, "saga_tx": saga_tx, "saga_steps": saga_steps, "blobs": blobs}
