"""LangGraph 图状态定义（SPEC §1.7.1，字段严格锁定）。

``AgentState`` 只包含 SPEC §1.7.1 列出的 11 个字段，不额外增加键；请求级的动态输入
（例如历史时间点 ``as_of``）通过 LangGraph 的运行时上下文 :class:`GraphContext` 传入，
不污染检查点中的状态结构。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, TypedDict

from langchain_core.messages import BaseMessage, HumanMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """图状态（SPEC §1.7.1 逐字段对齐）。"""

    thread_id: str
    domain_id: str
    tx_id: str
    messages: Annotated[list[BaseMessage], add_messages]
    retrieved_memories: list[dict]
    retrieved_docs: list[dict]
    executed_tools: list[str]
    step_count: int
    saga_failed: bool
    rollback_report: list[dict]
    final_answer: str | None


@dataclass(frozen=True)
class GraphContext:
    """一次图执行的运行时上下文（不写入 checkpoint）。

    ``as_of``：历史时间点查询的时间锚；``None`` 表示查询当前有效记忆。
    """

    as_of: datetime | None = None
    request_id: str | None = None


def initial_state(
    *,
    thread_id: str,
    domain_id: str,
    tx_id: str,
    message: str,
) -> dict[str, Any]:
    """构造一轮新对话的初始状态（非消息字段在此显式复位）。"""
    return {
        "thread_id": thread_id,
        "domain_id": domain_id,
        "tx_id": tx_id,
        "messages": [HumanMessage(content=message)],
        "retrieved_memories": [],
        "retrieved_docs": [],
        "executed_tools": [],
        "step_count": 0,
        "saga_failed": False,
        "rollback_report": [],
        "final_answer": None,
    }
