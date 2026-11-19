"""SSE 事件名常量与 Redis Stream 桥接工具（DATA_MODEL §2、API_SSE §3）。

固定 9 种事件名（不得新增 / 改名）：``session_init`` / ``node_update`` / ``token_delta`` /
``tool_call`` / ``context_compact`` / ``hitl_interrupt`` / ``saga_rollback`` / ``ui_block`` /
``run_complete``。图节点与协调器通过 ``EventPublisher`` 把事件写入 Redis Stream
``aegis:stream:{thread_id}``；HTTP 层用 :func:`tail_stream` 阻塞读取并转成
``event: <type>\\ndata: <json>\\n\\n`` 文本，实现 SSE → Redis → HTTP 的流式桥接。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from app.db.redis_client import get_redis, stream_key

EVENT_SESSION_INIT = "session_init"
EVENT_NODE_UPDATE = "node_update"
EVENT_TOKEN_DELTA = "token_delta"
EVENT_TOOL_CALL = "tool_call"
EVENT_CONTEXT_COMPACT = "context_compact"
EVENT_HITL_INTERRUPT = "hitl_interrupt"
EVENT_SAGA_ROLLBACK = "saga_rollback"
EVENT_UI_BLOCK = "ui_block"
EVENT_RUN_COMPLETE = "run_complete"

SSE_EVENT_NAMES: frozenset[str] = frozenset(
    {
        EVENT_SESSION_INIT,
        EVENT_NODE_UPDATE,
        EVENT_TOKEN_DELTA,
        EVENT_TOOL_CALL,
        EVENT_CONTEXT_COMPACT,
        EVENT_HITL_INTERRUPT,
        EVENT_SAGA_ROLLBACK,
        EVENT_UI_BLOCK,
        EVENT_RUN_COMPLETE,
    }
)

# 当前这一条 HTTP SSE 流可以正常结束的事件：一次运行完成，或图被 HITL 挂起
TERMINAL_EVENTS: frozenset[str] = frozenset({EVENT_RUN_COMPLETE, EVENT_HITL_INTERRUPT})


def format_sse(entry_id: str, event: str, data: str) -> str:
    """把一条 Redis Stream 事件渲染为 SSE 文本（带 ``id:`` 支持 Last-Event-ID）。"""
    return f"id: {entry_id}\nevent: {event}\ndata: {data}\n\n"


async def latest_stream_id(thread_id: str) -> str:
    """返回线程事件流的末尾 entry id；流不存在时返回 ``0-0``。"""
    entries = await get_redis().xrevrange(stream_key(thread_id), max="+", min="-", count=1)
    if not entries:
        return "0-0"
    return str(entries[0][0])


async def tail_stream(
    thread_id: str,
    *,
    after_id: str,
    is_finished: Any,
    block_ms: int = 500,
    max_events: int = 10_000,
) -> AsyncIterator[tuple[str, str, str]]:
    """从 ``after_id`` 之后阻塞读取事件流，产出 ``(entry_id, event, data)``。

    * 读到 ``run_complete`` / ``hitl_interrupt`` 立即结束（本次 HTTP 流结束）；
    * 后台运行任务已结束且流中不再有新事件时结束（例如图异常终止：不伪造事件）；
    * ``is_finished`` 是一个无参可调用对象（通常是 ``task.done``）。
    """
    key = stream_key(thread_id)
    client = get_redis()
    last = after_id or "0-0"
    yielded = 0
    while yielded < max_events:
        entries = await client.xread({key: last}, block=block_ms, count=100)
        if not entries:
            if is_finished():
                # 任务已结束：再做一次非阻塞读取，防止漏掉"刚写完事件就结束"的竞态
                entries = await client.xread({key: last}, count=100)
                if not entries:
                    return
            else:
                continue
        for _stream_name, items in entries:
            for entry_id, fields in items:
                last = str(entry_id)
                event = str(fields.get("event", "message"))
                data = str(fields.get("data", ""))
                yielded += 1
                yield last, event, data
                if event in TERMINAL_EVENTS:
                    return


def dumps_event_data(data: dict[str, Any]) -> str:
    """确定性序列化事件 data（与 redis_client.publish_stream_event 一致）。"""
    return json.dumps(data, ensure_ascii=False, sort_keys=True)
