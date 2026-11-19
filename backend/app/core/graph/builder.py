"""LangGraph 状态机编排（SPEC §1.7.2）：节点、条件边、HITL interrupt 与 Saga 回滚。

拓扑::

    START → context_loader → agent_planner
      agent_planner ─┬─(步数上限)──→ final_responder → memory_writer → END
                     ├─(有 tool_calls)→ tool_executor
                     │                   ├─(还有未答工具)→ tool_executor（逐个执行，重放安全）
                     │                   ├─(saga_failed)→ saga_rollback_node → agent_planner
                     │                   └─(全部完成)→ agent_planner
                     └─(最终回答)→ memory_writer

**interrupt 重放安全**：LangGraph 在 ``interrupt()`` 恢复后会从节点开头重放该节点。本实现保证：

1. ``tool_executor`` 每次调用只处理**一个**未应答的工具调用（AI 消息里多个工具调用通过
   ``tool_executor → tool_executor`` 自环逐个推进，每个 superstep 有独立 checkpoint），
   因此后一个工具触发中断时，不会重放已经执行过的前一个工具；
2. ``interrupt()`` 之前的代码只有确定性前置校验与影响面构造（``execute_tool`` 对
   IRREVERSIBLE 只返回 ``HITL_REQUIRED``，不取锁、不调 MCP、不写库），真正有副作用的
   ``suspend_for_hitl`` 通过会话状态做幂等：仅在会话不处于 ``INTERRUPTED`` 时执行一次；
   ``resume_hitl`` / MCP 执行 / SSE / 压缩全部位于 ``interrupt()`` 之后，只在恢复时执行一次；
3. ``node_update`` 的 running 事件与 ``run_traces`` 的 ``node_started`` 行以
   ``(thread_id, checkpoint_id, node_name, event_type)`` 做持久化去重，重放不重复发事件；
4. ``saga_rollback_node`` 调用的 ``rollback_transaction`` 是幂等重入：事务已
   ``ROLLED_BACK`` / ``FAILED`` 时只从 ``saga_steps`` 重建报告，不重复调用补偿 MCP、
   不重复发布 ``saga_rollback`` 事件。

**checkpoint_id 口径**：节点内 ``runtime.execution_info.checkpoint_id`` 是该节点开始执行
时所在的真实 LangGraph 根 checkpoint id（状态快照 = 本节点输入），用作 ``node_update`` 的
Fork 锚点与 ``run_traces.checkpoint_id``；从该锚点 Fork 可以带 ``override_args`` 重放本节点。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy import text

from app.config import settings
from app.core.context.compactor import (
    READ_ARTIFACT_BLOB_TOOL,
    ContextCompactor,
    resolve_artifact_text,
)
from app.core.context.manager import ContextManager
from app.core.errors import AegisError, ErrorCode
from app.core.graph.state import AgentState, GraphContext
from app.core.knowledge.retriever import KnowledgeRetriever
from app.core.llm import LLMResult, OpenAICompatibleLLM, content_to_text
from app.core.logging import log_event
from app.core.memory.engine import MemoryEngine
from app.core.memory.schemas import MemoryCandidate
from app.core.ports import (
    Clock,
    EventPublisher,
    SessionFactory,
    canonical_json,
    ensure_utc,
    utcnow,
)
from app.core.saga.coordinator import (
    HitlDecision,
    SagaCoordinator,
    ToolOutcome,
    ToolStatus,
)
from app.core.saga.policy import RiskLevel, ToolPolicy, get_tool_policy
from app.core.stream import (
    EVENT_CONTEXT_COMPACT,
    EVENT_HITL_INTERRUPT,
    EVENT_NODE_UPDATE,
    EVENT_RUN_COMPLETE,
    EVENT_TOKEN_DELTA,
    EVENT_TOOL_CALL,
    EVENT_UI_BLOCK,
)
from app.core.tracing import TraceRecorder
from app.db.postgres import async_session_factory

logger = logging.getLogger(__name__)

_MAX_TRANSCRIPT_CHARS = 6000
_MAX_FACTS_PER_TURN = 5
_MAX_PREVIEW_CHARS = 300
HITL_EXECUTED_MARKER = "HITL_APPROVED_AND_EXECUTED"

_MEMORY_EXTRACTION_SYSTEM_PROMPT = """你是 AegisFlow 的双时态记忆抽取器。请从本轮对话中抽取\
值得跨会话长期记住的、关于当前行业场景的新事实或状态变化（例如告警阈值、硬件设计极限、\
服务配置、经确认的处置结论）。

规则：
1. 只抽取两类内容：① 用户在对话中明确告知、确认或要求记住的事实/决定；② 写操作工具执行成功
   所确认的状态变更。只读工具返回的时序读数、联锁状态、日志内容属于观测值，不是长期记忆，
   不要抽取；助手自己的推测与复述也不要抽取。
2. 已知记忆里已经存在的同一事实不要重复输出；若事实内容发生变化，输出新内容并沿用
   同一个 entity_key。
3. entity_key 用小写英文下划线的规范标识（如 well_03_pressure_threshold）。
4. volatility：长期不变的物理极限/红线用 PERSISTENT；会随审批、配置或时间变化的用 EVOLVING。
5. content 用一句完整的中文陈述事实本身，不要包含"用户说"之类的转述。
6. 没有可抽取的事实时输出 {"facts": []}。

严格只输出一个 JSON 对象，格式为：
{"facts": [{"entity_key": "lower_snake_case", "volatility": "PERSISTENT|EVOLVING",
            "content": "..."}]}"""


# ============================================================================ 依赖与工具函数


@dataclass
class GraphDependencies:
    """图编排所需的全量依赖（全部通过构造注入，便于测试替换）。"""

    llm: OpenAICompatibleLLM
    memory_engine: MemoryEngine
    knowledge_retriever: KnowledgeRetriever
    context_manager: ContextManager
    compactor: ContextCompactor
    coordinator: SagaCoordinator
    event_publisher: EventPublisher
    trace_recorder: TraceRecorder
    session_factory: SessionFactory = async_session_factory
    clock: Clock = utcnow
    max_steps: int = field(default_factory=lambda: settings.MAX_AGENT_STEPS)


def build_run_config(thread_id: str, *, max_steps: int | None = None) -> dict[str, Any]:
    """构造 LangGraph 运行配置：线程 id + 足够大的递归上限（防止多工具循环提前触发）。"""
    steps = max_steps if max_steps is not None else settings.MAX_AGENT_STEPS
    return {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": max(50, int(steps) * 8 + 10),
    }


def _content_text(content: Any) -> str:
    return content_to_text(content)


def _last_human_text(messages: Sequence[BaseMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return _content_text(message.content)
    return ""


def _last_ai_message(messages: Sequence[BaseMessage]) -> AIMessage | None:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message
    return None


def _last_ai_text(messages: Sequence[BaseMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            text_value = _content_text(message.content).strip()
            if text_value:
                return text_value
    return ""


def _pending_tool_calls(messages: Sequence[BaseMessage]) -> list[dict[str, Any]]:
    """返回最后一条 AI 消息中尚未收到 ToolMessage 的工具调用（按原顺序）。

    仅当最后一条 AI 消息带 ``tool_calls`` 时才算"待执行"；若其后已出现新的无工具调用
    AI 消息（最终回答），视为没有待执行调用。
    """
    last_ai: AIMessage | None = None
    last_ai_index = -1
    for index in range(len(messages) - 1, -1, -1):
        candidate = messages[index]
        if isinstance(candidate, AIMessage):
            last_ai = candidate
            last_ai_index = index
            break
    if last_ai is None or not last_ai.tool_calls:
        return []
    answered: set[str] = set()
    for message in messages[last_ai_index + 1 :]:
        if isinstance(message, ToolMessage):
            answered.add(message.tool_call_id)
    pending: list[dict[str, Any]] = []
    for call in last_ai.tool_calls:
        call_id = str(call.get("id") or "")
        if call_id in answered:
            continue
        args = call.get("args")
        pending.append(
            {
                "id": call_id,
                "name": str(call.get("name") or ""),
                "args": dict(args) if isinstance(args, Mapping) else {},
            }
        )
    return pending


def _to_openai_message(message: BaseMessage) -> dict[str, Any]:
    """把 LangChain 消息转换为 ContextManager 约定的 OpenAI Chat dict 形态。"""
    if isinstance(message, HumanMessage):
        return {"role": "user", "content": _content_text(message.content)}
    if isinstance(message, AIMessage):
        payload: dict[str, Any] = {
            "role": "assistant",
            "content": _content_text(message.content),
        }
        if message.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": str(call.get("id") or ""),
                    "type": "function",
                    "function": {
                        "name": str(call.get("name") or ""),
                        "arguments": canonical_json(call.get("args") or {}),
                    },
                }
                for call in message.tool_calls
            ]
        return payload
    if isinstance(message, ToolMessage):
        payload = {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": _content_text(message.content),
        }
        if message.name:
            payload["name"] = message.name
        return payload
    return {"role": "user", "content": _content_text(message.content)}


def _preview(text_value: str, limit: int = _MAX_PREVIEW_CHARS) -> str:
    if len(text_value) <= limit:
        return text_value
    return text_value[:limit] + "…"


def _coerce_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_ARTIFACT_REF_ID_PATTERN = re.compile(r'^\[ARTIFACT_REF id="(blob_[0-9a-f]{8})"')


def _state_from_payload(payload: Any) -> tuple[bool, Any]:
    """从工具结果 dict 中读取当前状态字段；返回 ``(found, value)``。"""
    if not isinstance(payload, Mapping):
        return False, None
    for key in ("valve_state", "current_state", "current_value"):
        if key in payload and payload[key] is not None:
            return True, payload[key]
    nested = payload.get("content")
    if isinstance(nested, str) and nested.strip().startswith("{"):
        try:
            return _state_from_payload(json.loads(nested))
        except json.JSONDecodeError:
            return False, None
    return False, None


def _parse_facts_json(raw_text: str) -> list[dict[str, Any]]:
    """宽容解析 LLM 输出的 ``{"facts": [...]}`` JSON（允许代码围栏与前后解释文本）。"""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                parsed = None
    if isinstance(parsed, Mapping):
        facts = parsed.get("facts")
        if isinstance(facts, list):
            return [item for item in facts if isinstance(item, Mapping)]
        if isinstance(parsed.get("entity_key"), str):
            return [parsed]
        return []
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, Mapping)]
    return []


# ================================================================= HITL 运行时结果视图（缺陷 A）


def _notice_scalar(value: Any) -> str:
    """说明文本中的标量展示：字符串原样，其余用确定性 JSON 表示。"""
    if isinstance(value, str):
        return value
    return canonical_json(value)


def build_hitl_executed_notice(tool_name: str, outcome: ToolOutcome, policy: ToolPolicy) -> str:
    """仅当「本次由人工 approve/edit 恢复」且「工具 SUCCEEDED」且「策略 IRREVERSIBLE」时
    返回确定性说明，否则返回空串。

    判定只读控制面证据 ``outcome.hitl_resolution`` 与 ``outcome.status``，
    绝不读取工具返回体里的 ``requires_hitl`` / ``risk_level`` 字段。
    """
    resolution = outcome.hitl_resolution
    if resolution is None:
        return ""
    if outcome.status is not ToolStatus.SUCCEEDED:
        return ""
    if policy.risk_level is not RiskLevel.IRREVERSIBLE:
        return ""
    result: Mapping[str, Any] = outcome.result if isinstance(outcome.result, Mapping) else {}
    current_state = result.get("current_state")
    if current_state is None:
        found, fallback_value = _state_from_payload(result)
        current_state = fallback_value if found else "unknown"
    previous_state = result.get("previous_state")
    executed_at = result.get("executed_at")
    effective_args = outcome.effective_args if outcome.effective_args is not None else {}
    segments = [
        f"{HITL_EXECUTED_MARKER}: decision={resolution.decision}; tool={tool_name}; "
        f"人工审批已生效，工具已实际执行成功； current_state={_notice_scalar(current_state)};"
    ]
    if previous_state is not None:
        segments.append(f" previous_state={_notice_scalar(previous_state)};")
    if executed_at is not None:
        segments.append(f" executed_at={_notice_scalar(executed_at)};")
    segments.append(
        f" effective_args={canonical_json(dict(effective_args))}；"
        "返回体中的 requires_hitl、risk_level、impact_diff、compensate_tool "
        "是工具的静态审批元数据，"
        "不代表当前仍在等待审批，请以 current_state、previous_state、post_state、executed_at 为准。"
        "本次调用已完成，不得再次调用同一工具或再次请求人工审批，不得声称操作仍待审批或未执行。"
    )
    return "".join(segments)


def _strip_runtime_notice(content: str) -> str:
    """把 ToolMessage.content 剥离前置运行时说明，还原供解析的 observation/ARTIFACT_REF。"""
    if not content.startswith(HITL_EXECUTED_MARKER):
        return content
    separator = content.find("\n\n")
    if separator == -1:
        return ""
    return content[separator + 2 :]


# ============================================================================ 图编排


class AgentGraph:
    """编译后的 LangGraph 状态机（带 ``AsyncPostgresSaver`` 持久化）。"""

    def __init__(
        self,
        deps: GraphDependencies,
        *,
        checkpointer: BaseCheckpointSaver | None = None,
    ) -> None:
        self._deps = deps
        self._graph: CompiledStateGraph = self._compile(checkpointer)

    @property
    def graph(self) -> CompiledStateGraph:
        return self._graph

    # ------------------------------------------------------------------ 编译

    def _compile(self, checkpointer: BaseCheckpointSaver | None) -> CompiledStateGraph:
        workflow: StateGraph = StateGraph(AgentState, context_schema=GraphContext)
        workflow.add_node("context_loader", self._context_loader)
        workflow.add_node("agent_planner", self._agent_planner)
        workflow.add_node("tool_executor", self._tool_executor)
        workflow.add_node("saga_rollback_node", self._saga_rollback_node)
        workflow.add_node("final_responder", self._final_responder)
        workflow.add_node("memory_writer", self._memory_writer)

        workflow.add_edge(START, "context_loader")
        workflow.add_edge("context_loader", "agent_planner")
        workflow.add_conditional_edges(
            "agent_planner",
            self._route_after_planner,
            {
                "final_responder": "final_responder",
                "tool_executor": "tool_executor",
                "memory_writer": "memory_writer",
            },
        )
        workflow.add_conditional_edges(
            "tool_executor",
            self._route_after_tool_executor,
            {
                "saga_rollback_node": "saga_rollback_node",
                "tool_executor": "tool_executor",
                "agent_planner": "agent_planner",
            },
        )
        workflow.add_edge("saga_rollback_node", "agent_planner")
        workflow.add_edge("final_responder", "memory_writer")
        workflow.add_edge("memory_writer", END)
        return workflow.compile(checkpointer=checkpointer)

    # ------------------------------------------------------------------ 路由

    def _route_after_planner(
        self, state: AgentState
    ) -> Literal["final_responder", "tool_executor", "memory_writer"]:
        if int(state.get("step_count") or 0) >= self._deps.max_steps:
            return "final_responder"
        last_ai = _last_ai_message(state["messages"])
        if last_ai is not None and last_ai.tool_calls and not state.get("saga_failed"):
            return "tool_executor"
        return "memory_writer"

    def _route_after_tool_executor(
        self, state: AgentState
    ) -> Literal["saga_rollback_node", "tool_executor", "agent_planner"]:
        if state.get("saga_failed"):
            return "saga_rollback_node"
        if _pending_tool_calls(state["messages"]):
            return "tool_executor"
        return "agent_planner"

    # ------------------------------------------------------------------ 轨迹 / 事件公共逻辑

    @staticmethod
    def _checkpoint_id(runtime: Runtime[GraphContext] | None) -> str:
        if runtime is None:
            return ""
        execution_info = getattr(runtime, "execution_info", None)
        checkpoint_id = getattr(execution_info, "checkpoint_id", None)
        return str(checkpoint_id) if checkpoint_id else ""

    async def _enter_node(
        self, state: AgentState, runtime: Runtime[GraphContext], node_name: str
    ) -> float:
        """节点入口：持久化去重地记录 node_started 并发送 ``node_update: running``。"""
        deps = self._deps
        thread_id = state["thread_id"]
        tx_id = state["tx_id"]
        checkpoint_id = self._checkpoint_id(runtime)
        already = await deps.trace_recorder.exists(
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            node_name=node_name,
            event_type="node_started",
        )
        if not already:
            await deps.trace_recorder.record(
                thread_id=thread_id,
                checkpoint_id=checkpoint_id,
                node_name=node_name,
                event_type="node_started",
                payload={"tx_id": tx_id, "status": "running"},
                latency_ms=0,
            )
            await deps.event_publisher.publish(
                thread_id,
                EVENT_NODE_UPDATE,
                {
                    "checkpoint_id": checkpoint_id,
                    "node": node_name,
                    "status": "running",
                    "latency_ms": 0,
                },
            )
        log_event(logger, "node_started", thread_id=thread_id, tx_id=tx_id, node=node_name)
        return time.perf_counter()

    async def _complete_node(
        self,
        state: AgentState,
        runtime: Runtime[GraphContext],
        node_name: str,
        started_at: float,
        *,
        result: LLMResult | None = None,
        payload: Mapping[str, Any] | None = None,
        latency_ms: int | None = None,
    ) -> int:
        """节点出口：写 ``node_completed`` 轨迹（含 token 计数）并发送 ``node_update: done``。"""
        deps = self._deps
        thread_id = state["thread_id"]
        tx_id = state["tx_id"]
        checkpoint_id = self._checkpoint_id(runtime)
        elapsed_ms = (
            max(0, int(latency_ms))
            if latency_ms is not None
            else max(0, int((time.perf_counter() - started_at) * 1000))
        )
        body: dict[str, Any] = {"tx_id": tx_id, "status": "done"}
        body.update(dict(payload or {}))
        await deps.trace_recorder.record(
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            node_name=node_name,
            event_type="node_completed",
            payload=body,
            latency_ms=elapsed_ms,
            prompt_tokens=result.prompt_tokens if result is not None else 0,
            cached_tokens=result.cached_tokens if result is not None else 0,
            completion_tokens=result.completion_tokens if result is not None else 0,
        )
        await deps.event_publisher.publish(
            thread_id,
            EVENT_NODE_UPDATE,
            {
                "checkpoint_id": checkpoint_id,
                "node": node_name,
                "status": "done",
                "latency_ms": elapsed_ms,
            },
        )
        log_event(
            logger,
            "node_completed",
            thread_id=thread_id,
            tx_id=tx_id,
            node=node_name,
            latency_ms=elapsed_ms,
            prompt_tokens=result.prompt_tokens if result is not None else 0,
            completion_tokens=result.completion_tokens if result is not None else 0,
        )
        return elapsed_ms

    async def _trace_event(
        self,
        state: AgentState,
        runtime: Runtime[GraphContext] | None,
        node_name: str,
        event_type: str,
        payload: Mapping[str, Any],
    ) -> None:
        body: dict[str, Any] = {"tx_id": state["tx_id"]}
        body.update(dict(payload))
        await self._deps.trace_recorder.record(
            thread_id=state["thread_id"],
            checkpoint_id=self._checkpoint_id(runtime),
            node_name=node_name,
            event_type=event_type,
            payload=body,
            latency_ms=0,
        )

    # ------------------------------------------------------------------ context_loader

    async def _context_loader(
        self, state: AgentState, runtime: Runtime[GraphContext]
    ) -> dict[str, Any]:
        """并行召回当前 domain 的双时态记忆（支持 as_of）与父子知识片段。"""
        started = await self._enter_node(state, runtime, "context_loader")
        deps = self._deps
        query = _last_human_text(state["messages"]).strip()
        context = runtime.context if runtime is not None else None
        as_of = context.as_of if context is not None else None
        if as_of is not None:
            as_of = ensure_utc(as_of)

        memories: list[dict[str, Any]] = []
        docs: list[dict[str, Any]] = []
        errors: list[str] = []
        if query:
            memory_result, docs_result = await asyncio.gather(
                deps.memory_engine.retrieve_memories(
                    state["domain_id"], query, as_of=as_of, top_k=5
                ),
                deps.knowledge_retriever.retrieve(state["domain_id"], query, top_k=4),
                return_exceptions=True,
            )
            if isinstance(memory_result, BaseException):
                errors.append(f"memory:{type(memory_result).__name__}")
                log_event(
                    logger,
                    "memory_retrieval_failed",
                    level=logging.WARNING,
                    thread_id=state["thread_id"],
                    tx_id=state["tx_id"],
                    node="context_loader",
                    error=type(memory_result).__name__,
                )
            else:
                memories = [hit.model_dump(mode="json") for hit in memory_result]
            if isinstance(docs_result, BaseException):
                errors.append(f"knowledge:{type(docs_result).__name__}")
                log_event(
                    logger,
                    "knowledge_retrieval_failed",
                    level=logging.WARNING,
                    thread_id=state["thread_id"],
                    tx_id=state["tx_id"],
                    node="context_loader",
                    error=type(docs_result).__name__,
                )
            else:
                docs = list(docs_result)

        await self._complete_node(
            state,
            runtime,
            "context_loader",
            started,
            payload={
                "memories": len(memories),
                "docs": len(docs),
                "as_of": as_of.isoformat() if as_of is not None else None,
                "errors": errors,
            },
        )
        return {"retrieved_memories": memories, "retrieved_docs": docs}

    # ------------------------------------------------------------------ agent_planner

    async def _agent_planner(
        self, state: AgentState, runtime: Runtime[GraphContext]
    ) -> dict[str, Any]:
        """用 ContextManager 的稳定前缀与确定性工具 Schema 调 LLM，流式推送 token_delta。"""
        started = await self._enter_node(state, runtime, "agent_planner")
        deps = self._deps
        max_steps = deps.max_steps
        if int(state["step_count"]) >= max_steps:
            # 安全网：步数上限已到，不再调用 LLM，交给 final_responder 强制收敛
            await self._complete_node(
                state,
                runtime,
                "agent_planner",
                started,
                payload={"step_limit_reached": True, "step_count": int(state["step_count"])},
            )
            return {}

        tools_enabled = not bool(state["saga_failed"])
        history = [_to_openai_message(message) for message in state["messages"]]
        bundle = deps.context_manager.build_context(
            domain_id=state["domain_id"],
            history=history,
            current_input=_last_human_text(state["messages"]),
            memories=state["retrieved_memories"],
            docs=state["retrieved_docs"],
            allowed_tools=None if tools_enabled else [],
            now=deps.clock(),
        )
        thread_id = state["thread_id"]
        publisher = deps.event_publisher

        async def _on_delta(delta: str) -> None:
            await publisher.publish(thread_id, EVENT_TOKEN_DELTA, {"delta": delta})

        result = await deps.llm.stream_chat(
            bundle.messages,
            tools=bundle.tools if tools_enabled else None,
            on_delta=_on_delta,
        )
        new_step = int(state["step_count"]) + 1
        ai_message = AIMessage(
            content=result.content,
            tool_calls=[
                {
                    "name": call["name"],
                    "args": call["args"],
                    "id": call["id"],
                    "type": "tool_call",
                }
                for call in result.tool_calls
            ],
        )
        update: dict[str, Any] = {"messages": [ai_message], "step_count": new_step}
        if not result.tool_calls:
            update["final_answer"] = result.content
        await self._complete_node(
            state,
            runtime,
            "agent_planner",
            started,
            result=result,
            payload={
                "step_count": new_step,
                "tool_calls": [call["name"] for call in result.tool_calls],
                "has_final_answer": not result.tool_calls,
                "tools_enabled": tools_enabled,
            },
        )
        return update

    # ------------------------------------------------------------------ tool_executor

    async def _tool_executor(
        self, state: AgentState, runtime: Runtime[GraphContext]
    ) -> dict[str, Any]:
        """每次调用只执行一个待应答的工具调用（interrupt 重放安全的关键）。"""
        started = await self._enter_node(state, runtime, "tool_executor")
        deps = self._deps
        thread_id = state["thread_id"]
        domain_id = state["domain_id"]
        tx_id = state["tx_id"]
        executed = list(state["executed_tools"])
        pending = _pending_tool_calls(state["messages"])
        if not pending:
            await self._complete_node(
                state,
                runtime,
                "tool_executor",
                started,
                payload={"executed": False, "reason": "no pending tool calls"},
            )
            return {}

        call = pending[0]
        tool_name = call["name"]
        args = dict(call["args"])

        if tool_name == READ_ARTIFACT_BLOB_TOOL:
            return await self._execute_builtin_artifact_read(
                state, runtime, started, call, executed
            )

        policy = get_tool_policy(domain_id, tool_name)
        risk_level = policy.risk_level
        risk_value = risk_level.value
        is_irreversible = risk_level is RiskLevel.IRREVERSIBLE

        async def _emit_tool(
            status: str, preview: str, event_args: dict[str, Any] | None = None
        ) -> None:
            payload = {
                "tool": tool_name,
                "risk_level": risk_value,
                "args": event_args if event_args is not None else args,
                "status": status,
                "result_preview": preview,
            }
            await deps.event_publisher.publish(thread_id, EVENT_TOOL_CALL, payload)
            await self._trace_event(state, runtime, "tool_executor", EVENT_TOOL_CALL, payload)

        outcome: ToolOutcome
        if not is_irreversible:
            await _emit_tool("started", "")
            try:
                outcome = await deps.coordinator.execute_tool(
                    tx_id=tx_id,
                    tool_name=tool_name,
                    args=args,
                    executed_tools=executed,
                    current_value=await self._infer_current_value(state["messages"]),
                )
            except Exception as exc:
                await _emit_tool("failed", _preview(f"{type(exc).__name__}: {exc}"))
                raise
        else:
            # ---- interrupt 之前：只有无副作用的确定性校验与影响面构造（可安全重放） ----
            outcome = await deps.coordinator.execute_tool(
                tx_id=tx_id,
                tool_name=tool_name,
                args=args,
                executed_tools=executed,
                current_value=await self._infer_current_value(state["messages"]),
            )
            if outcome.status is ToolStatus.HITL_REQUIRED:
                request = outcome.hitl_request
                if request is None:
                    raise AegisError(
                        ErrorCode.INVALID_ARGUMENTS,
                        f"IRREVERSIBLE tool {tool_name} did not produce a HITL request",
                    )
                payload = request.to_payload()
                # 幂等挂起：恢复时节点会重放，会话已 INTERRUPTED 时不再重复发事件
                if await self._should_suspend(thread_id):
                    await deps.coordinator.suspend_for_hitl(tx_id=tx_id, hitl_request=request)
                    await self._trace_event(
                        state, runtime, "tool_executor", EVENT_HITL_INTERRUPT, payload
                    )
                # 首次执行在此抛出 GraphInterrupt 挂起；恢复时返回人工决策并继续往下走
                decision_payload = interrupt(payload)
                try:
                    decision = HitlDecision.model_validate(decision_payload)
                except ValidationError as exc:
                    raise AegisError(
                        ErrorCode.INVALID_HITL_DECISION,
                        "invalid HITL decision payload: expected approve, edit or reject",
                    ) from exc
                # ---- interrupt 之后：真正执行（或拒绝回滚），只在恢复时运行一次 ----
                outcome = await deps.coordinator.resume_hitl(
                    tx_id=tx_id,
                    tool_name=tool_name,
                    args=args,
                    decision=decision,
                    executed_tools=executed,
                    current_value=await self._infer_current_value(state["messages"]),
                )
                if outcome.status is not ToolStatus.REJECTED:
                    await _emit_tool(
                        "started",
                        "",
                        event_args=(
                            dict(outcome.effective_args)
                            if outcome.effective_args is not None
                            else args
                        ),
                    )
            else:
                # 前置校验未通过等确定性结果：不触发 HITL
                await _emit_tool("started", "")

        return await self._finish_tool_call(
            state, runtime, started, call, outcome, executed, effective_args=outcome.effective_args
        )

    async def _finish_tool_call(
        self,
        state: AgentState,
        runtime: Runtime[GraphContext],
        started: float,
        call: dict[str, Any],
        outcome: ToolOutcome,
        executed: list[str],
        *,
        effective_args: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """处理工具执行结果：压缩、事件、观测消息与 saga_failed 标记。

        ``effective_args`` 为执行层盖章的实际生效参数（人工 edit 合并后）；
        ``None`` 时回退模型原提议 ``call["args"]``（仅未进入执行的分支）。
        """
        deps = self._deps
        thread_id = state["thread_id"]
        tool_name = call["name"]
        tool_call_id = call["id"]
        policy = get_tool_policy(state["domain_id"], tool_name)
        risk_level = policy.risk_level
        risk_value = risk_level.value
        status = outcome.status
        observation = outcome.observation or ""

        async def _emit_final(status_value: str, preview: str) -> None:
            payload = {
                "tool": tool_name,
                "risk_level": risk_value,
                "args": (
                    dict(effective_args) if effective_args is not None else dict(call["args"])
                ),
                "status": status_value,
                "result_preview": preview,
            }
            await deps.event_publisher.publish(thread_id, EVENT_TOOL_CALL, payload)
            await self._trace_event(state, runtime, "tool_executor", EVENT_TOOL_CALL, payload)

        if status is ToolStatus.SUCCEEDED:
            result = outcome.result or {}
            artifact_text = resolve_artifact_text(
                result if isinstance(result, Mapping) else None, observation
            )
            compact = await deps.compactor.compact_tool_output(
                thread_id=thread_id,
                tool_name=tool_name,
                raw_content=observation,
                artifact_text=artifact_text,
            )
            base_content = compact.text
            notice = build_hitl_executed_notice(tool_name, outcome, policy)
            model_content = f"{notice}\n\n{base_content}" if notice else base_content
            if notice:
                log_event(
                    logger,
                    "hitl_approved_executed",
                    thread_id=thread_id,
                    tx_id=state["tx_id"],
                    node="tool_executor",
                    tool=tool_name,
                    decision=(
                        outcome.hitl_resolution.decision
                        if outcome.hitl_resolution is not None
                        else ""
                    ),
                    effective_args=dict(effective_args) if effective_args is not None else {},
                )
            if compact.compacted:
                await self._trace_event(
                    state,
                    runtime,
                    "tool_executor",
                    EVENT_CONTEXT_COMPACT,
                    {
                        "blob_id": compact.blob_id,
                        "tool": tool_name,
                        "raw_tokens": compact.raw_tokens,
                        "compressed_tokens": compact.compressed_tokens,
                        "summary": compact.summary,
                    },
                )
            ui_block = result.get("ui_block") if isinstance(result, Mapping) else None
            if (
                isinstance(ui_block, Mapping)
                and ui_block.get("block_type")
                and ui_block.get("title") is not None
            ):
                ui_payload = {
                    "block_type": str(ui_block.get("block_type")),
                    "title": str(ui_block.get("title")),
                    "payload": dict(ui_block.get("payload") or {}),
                }
                await deps.event_publisher.publish(thread_id, EVENT_UI_BLOCK, ui_payload)
                await self._trace_event(state, runtime, "tool_executor", EVENT_UI_BLOCK, ui_payload)
            await _emit_final("succeeded", _preview(base_content))
            update: dict[str, Any] = {
                "messages": [
                    ToolMessage(content=model_content, tool_call_id=tool_call_id, name=tool_name)
                ]
            }
            if tool_name not in executed:
                update["executed_tools"] = [*executed, tool_name]
            await self._complete_node(
                state,
                runtime,
                "tool_executor",
                started,
                payload={
                    "tool": tool_name,
                    "status": status.value,
                    "compacted": compact.compacted,
                    "step_id": outcome.step_id,
                },
            )
            return update

        await _emit_final("failed", _preview(observation or status.value))
        if risk_level is not RiskLevel.READ and status in (ToolStatus.FAILED, ToolStatus.REJECTED):
            # 写操作终态失败 / HITL 拒绝：不在此写 ToolMessage，由 saga_rollback_node 把
            # 回滚报告作为工具观测写入 messages（并补齐其余未执行调用的取消消息）
            report_steps = (
                [step.model_dump(mode="json") for step in outcome.rollback_report.steps]
                if outcome.rollback_report is not None
                else []
            )
            await self._complete_node(
                state,
                runtime,
                "tool_executor",
                started,
                payload={
                    "tool": tool_name,
                    "status": status.value,
                    "error_code": outcome.error_code,
                    "saga_failed": True,
                },
            )
            return {"saga_failed": True, "rollback_report": report_steps}

        # 护栏拦截 / 锁冲突 / 只读工具失败：把确定性观测注入模型上下文，不触发回滚
        await self._complete_node(
            state,
            runtime,
            "tool_executor",
            started,
            payload={"tool": tool_name, "status": status.value, "error_code": outcome.error_code},
        )
        return {
            "messages": [
                ToolMessage(
                    content=observation or status.value,
                    tool_call_id=tool_call_id,
                    name=tool_name,
                )
            ]
        }

    async def _execute_builtin_artifact_read(
        self,
        state: AgentState,
        runtime: Runtime[GraphContext],
        started: float,
        call: dict[str, Any],
        executed: list[str],
    ) -> dict[str, Any]:
        """内置系统级只读工具 ``read_artifact_blob``（不经过 MCP / Saga）。"""
        deps = self._deps
        thread_id = state["thread_id"]
        tool_name = READ_ARTIFACT_BLOB_TOOL
        tool_call_id = call["id"]
        args = dict(call["args"])

        async def _emit(status: str, preview: str) -> None:
            payload = {
                "tool": tool_name,
                "risk_level": RiskLevel.READ.value,
                "args": args,
                "status": status,
                "result_preview": preview,
            }
            await deps.event_publisher.publish(thread_id, EVENT_TOOL_CALL, payload)
            await self._trace_event(state, runtime, "tool_executor", EVENT_TOOL_CALL, payload)

        await _emit("started", "")
        try:
            content = await deps.compactor.read_artifact_blob(
                str(args.get("blob_id") or ""),
                keyword=str(args.get("keyword") or ""),
                offset_lines=_coerce_int(args.get("offset_lines"), 0),
                limit_lines=_coerce_int(args.get("limit_lines"), 40),
            )
        except Exception as exc:
            message = (
                str(exc)
                if isinstance(exc, AegisError)
                else f"{ErrorCode.TOOL_EXECUTION_FAILED.value}: {type(exc).__name__}: {exc}"
            )
            await _emit("failed", _preview(message))
            await self._complete_node(
                state,
                runtime,
                "tool_executor",
                started,
                payload={"tool": tool_name, "status": "FAILED"},
            )
            return {
                "messages": [
                    ToolMessage(content=message, tool_call_id=tool_call_id, name=tool_name)
                ]
            }
        await _emit("succeeded", _preview(content))
        update: dict[str, Any] = {
            "messages": [ToolMessage(content=content, tool_call_id=tool_call_id, name=tool_name)]
        }
        if tool_name not in executed:
            update["executed_tools"] = [*executed, tool_name]
        await self._complete_node(
            state,
            runtime,
            "tool_executor",
            started,
            payload={"tool": tool_name, "status": "SUCCEEDED"},
        )
        return update

    async def _infer_current_value(self, messages: Sequence[BaseMessage]) -> Any:
        """从最近的工具结果（含被压缩成 ARTIFACT_REF 的结果）尽力推断当前值，供 HITL 影响面展示。"""
        for message in reversed(messages):
            if not isinstance(message, ToolMessage):
                continue
            raw = _strip_runtime_notice(_content_text(message.content)).strip()
            parsed: Any = None
            if raw.startswith("{"):
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    parsed = None
            elif raw.startswith("[ARTIFACT_REF"):
                match = _ARTIFACT_REF_ID_PATTERN.match(raw)
                if match is not None:
                    try:
                        blob_json = await self._deps.compactor.read_artifact_blob(
                            match.group(1), offset_lines=0, limit_lines=5
                        )
                        parsed = json.loads(blob_json)
                    except Exception:
                        parsed = None
            found, value = _state_from_payload(parsed)
            if found:
                return value
        return None

    async def _should_suspend(self, thread_id: str) -> bool:
        """会话尚未标记 INTERRUPTED 时才需要执行挂起副作用（重放时跳过）。"""
        async with self._deps.session_factory() as session:
            result = await session.execute(
                text("SELECT status FROM sessions WHERE thread_id = :thread_id"),
                {"thread_id": thread_id},
            )
            row = result.first()
        if row is None:
            return True
        return str(row[0]) != "INTERRUPTED"

    # ------------------------------------------------------------------ saga_rollback_node

    async def _saga_rollback_node(
        self, state: AgentState, runtime: Runtime[GraphContext]
    ) -> dict[str, Any]:
        """取得 / 重放幂等回滚报告，并作为工具观测写入 messages。"""
        started = await self._enter_node(state, runtime, "saga_rollback_node")
        deps = self._deps
        tx_id = state["tx_id"]
        report = await deps.coordinator.rollback_transaction(tx_id, reason="SAGA_ROLLBACK_REPLAY")
        steps_view = [
            {
                "tool": step.tool_name,
                "compensate_tool": step.compensate_tool,
                "status": step.status,
                "step_order": step.step_order,
                "error": step.error,
            }
            for step in report.steps
        ]
        report_text = canonical_json(
            {
                "tx_id": report.tx_id,
                "status": report.status,
                "reason": report.reason,
                "steps": steps_view,
            }
        )
        messages: list[BaseMessage] = []
        pending = _pending_tool_calls(state["messages"])
        for index, call in enumerate(pending):
            if index == 0:
                content = f"{report.reason}\n\nSAGA_ROLLBACK_REPORT: {report_text}"
            else:
                content = (
                    "TOOL_CALL_CANCELLED: saga rollback triggered by an earlier failing tool call; "
                    f"{call['name']} was not executed."
                )
            messages.append(
                ToolMessage(content=content, tool_call_id=call["id"], name=call["name"])
            )
        update: dict[str, Any] = {"rollback_report": steps_view}
        if messages:
            update["messages"] = messages
        await self._complete_node(
            state,
            runtime,
            "saga_rollback_node",
            started,
            payload={"tx_id": tx_id, "status": report.status, "steps": steps_view},
        )
        return update

    # ------------------------------------------------------------------ final_responder

    async def _final_responder(
        self, state: AgentState, runtime: Runtime[GraphContext]
    ) -> dict[str, Any]:
        """达到 MAX_AGENT_STEPS 后强制收敛：禁用工具、说明步数上限并给出最终回答。"""
        started = await self._enter_node(state, runtime, "final_responder")
        deps = self._deps
        max_steps = deps.max_steps
        history = [_to_openai_message(message) for message in state["messages"]]
        # 达到上限的那一步模型可能刚发出尚未执行的工具调用：补齐取消观测，并写入返回的
        # update["messages"]（位于被取消的 AIMessage 之后、最终 AIMessage 之前）。只写局部
        # history 会让 checkpoint 里留下没有 ToolMessage 应答的 assistant.tool_calls，同线程
        # 下一轮 agent_planner 会因 OpenAI 历史非法而 run_failed（INVALID_OPENAI_HISTORY）。
        aborted_messages: list[ToolMessage] = [
            ToolMessage(
                content=(
                    "TOOL_CALL_ABORTED: not executed because the agent reached MAX_AGENT_STEPS"
                ),
                tool_call_id=call["id"],
                name=call["name"] or None,
            )
            for call in _pending_tool_calls(state["messages"])
        ]
        for aborted in aborted_messages:
            history.append(_to_openai_message(aborted))
        bundle = deps.context_manager.build_context(
            domain_id=state["domain_id"],
            history=history,
            current_input=_last_human_text(state["messages"]),
            memories=state["retrieved_memories"],
            docs=state["retrieved_docs"],
            allowed_tools=[],
            now=deps.clock(),
        )
        instruction = {
            "role": "user",
            "content": (
                f"[系统强制收敛] 本次运行已达到最大步数上限 MAX_AGENT_STEPS={max_steps}，"
                "禁止再调用任何工具。请基于已有工具结果与上下文给出简洁的最终结论，"
                "并明确说明已达到步数上限。"
            ),
        }
        thread_id = state["thread_id"]
        publisher = deps.event_publisher

        async def _on_delta(delta: str) -> None:
            await publisher.publish(thread_id, EVENT_TOKEN_DELTA, {"delta": delta})

        result = await deps.llm.stream_chat(
            [*bundle.messages, instruction], tools=None, on_delta=_on_delta
        )
        content = result.content.strip() or (
            f"已达到最大步数上限（MAX_AGENT_STEPS={max_steps}），已停止继续调用工具。"
        )
        update: dict[str, Any] = {
            "messages": [*aborted_messages, AIMessage(content=content)],
            "final_answer": content,
        }
        await self._complete_node(
            state,
            runtime,
            "final_responder",
            started,
            result=result,
            payload={"step_limit_reached": True, "max_steps": max_steps},
        )
        return update

    # ------------------------------------------------------------------ memory_writer

    async def _memory_writer(
        self, state: AgentState, runtime: Runtime[GraphContext]
    ) -> dict[str, Any]:
        """LLM 结构化抽取新事实 → MemoryEngine 入库 → 提交 Saga → 汇总 run_complete。"""
        started = await self._enter_node(state, runtime, "memory_writer")
        deps = self._deps
        thread_id = state["thread_id"]
        domain_id = state["domain_id"]
        tx_id = state["tx_id"]
        checkpoint_id = self._checkpoint_id(runtime)

        extraction_result: LLMResult | None = None
        candidates: list[MemoryCandidate] = []
        memory_results: list[dict[str, Any]] = []
        extraction_error: str | None = None
        try:
            candidates, extraction_result = await self._extract_candidates(state)
            if candidates:
                report = await deps.memory_engine.upsert_memories(
                    domain_id, candidates, source_thread=thread_id
                )
                memory_results = [item.model_dump(mode="json") for item in report.results]
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # 记忆抽取 / 入库失败不得破坏本轮回复：记录告警后继续收尾
            extraction_error = type(exc).__name__
            log_event(
                logger,
                "memory_writer_failed",
                level=logging.WARNING,
                thread_id=thread_id,
                tx_id=tx_id,
                node="memory_writer",
                error=extraction_error,
                error_detail=str(exc)[:300],
            )

        committed = False
        commit_error: str | None = None
        try:
            await deps.coordinator.commit_transaction(tx_id)
            committed = True
        except Exception as exc:
            commit_error = str(getattr(exc, "code", type(exc).__name__))
            log_event(
                logger,
                "saga_commit_skipped",
                level=logging.WARNING,
                thread_id=thread_id,
                tx_id=tx_id,
                node="memory_writer",
                code=commit_error,
                error_detail=str(exc)[:300],
            )

        await self._set_session_status(thread_id, "COMPLETED")

        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        prompt_tokens = extraction_result.prompt_tokens if extraction_result is not None else 0
        cached_tokens = extraction_result.cached_tokens if extraction_result is not None else 0
        completion_tokens = (
            extraction_result.completion_tokens if extraction_result is not None else 0
        )
        await deps.trace_recorder.record(
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            node_name="memory_writer",
            event_type="node_completed",
            payload={
                "tx_id": tx_id,
                "status": "done",
                "facts_extracted": len(candidates),
                "memory_results": memory_results,
                "committed": committed,
                "commit_error": commit_error,
                "extraction_error": extraction_error,
            },
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            completion_tokens=completion_tokens,
        )
        await deps.event_publisher.publish(
            thread_id,
            EVENT_NODE_UPDATE,
            {
                "checkpoint_id": checkpoint_id,
                "node": "memory_writer",
                "status": "done",
                "latency_ms": latency_ms,
            },
        )

        # 从持久化 trace 汇总本次事务（含中断前、可能由另一进程写入的记录）
        totals = await deps.trace_recorder.token_totals(thread_id=thread_id, tx_id=tx_id)
        run_complete_payload = totals.to_payload()
        await deps.trace_recorder.record(
            thread_id=thread_id,
            checkpoint_id=checkpoint_id,
            node_name="memory_writer",
            event_type="run_complete",
            payload={"tx_id": tx_id, **run_complete_payload},
            latency_ms=0,
        )
        await deps.event_publisher.publish(thread_id, EVENT_RUN_COMPLETE, run_complete_payload)
        log_event(
            logger,
            "run_complete",
            thread_id=thread_id,
            tx_id=tx_id,
            node="memory_writer",
            **run_complete_payload,
        )
        final_answer = state.get("final_answer") or _last_ai_text(state["messages"])
        return {"final_answer": final_answer}

    async def _extract_candidates(
        self, state: AgentState
    ) -> tuple[list[MemoryCandidate], LLMResult | None]:
        """从本轮对话中结构化抽取候选事实（只取最后一条用户消息之后的内容）。"""
        deps = self._deps
        messages = state["messages"]
        start = 0
        for index in range(len(messages) - 1, -1, -1):
            if isinstance(messages[index], HumanMessage):
                start = index
                break
        lines: list[str] = []
        for message in messages[start:]:
            text_value = _content_text(message.content)
            if isinstance(message, HumanMessage):
                lines.append(f"用户：{text_value[:1500]}")
            elif isinstance(message, AIMessage):
                if text_value:
                    lines.append(f"助手：{text_value[:1500]}")
                for call in message.tool_calls or []:
                    lines.append(
                        f"助手调用工具：{call.get('name')}("
                        f"{canonical_json(call.get('args') or {})[:400]})"
                    )
            elif isinstance(message, ToolMessage):
                tool_label = message.name or "tool"
                try:
                    policy = get_tool_policy(state["domain_id"], tool_label)
                    if policy.risk_level is RiskLevel.READ:
                        tool_label += "，只读观测"
                    else:
                        tool_label += "，写操作结果"
                except AegisError:
                    tool_label += "，只读观测"
                lines.append(f"工具结果（{tool_label}）：{text_value[:800]}")
        transcript = "\n".join(lines)[:_MAX_TRANSCRIPT_CHARS]
        known_lines = [
            f"- ({item.get('entity_key')}) {item.get('content')}"
            for item in state.get("retrieved_memories", [])
            if isinstance(item, Mapping)
        ]
        rollback_note = (
            "注意：本轮写操作已触发 Saga 回滚，所有写操作均未生效，不得把被回滚的操作记录为事实；\n"
            "只抽取用户明确告知且与回滚无关的长期事实。\n"
            if state.get("saga_failed")
            else ""
        )
        user_prompt = (
            f"场景 domain_id：{state['domain_id']}\n"
            + rollback_note
            + "已知记忆：\n"
            + ("\n".join(known_lines) if known_lines else "- (无)")
            + "\n\n本轮对话：\n"
            + (transcript or "(空)")
            + '\n\n请输出 JSON：{"facts": [...]}'
        )
        result = await deps.llm.invoke(
            [
                {"role": "system", "content": _MEMORY_EXTRACTION_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.0,
        )
        raw_facts = _parse_facts_json(result.content)
        known_pairs = {
            (str(item.get("entity_key")), str(item.get("content") or "").strip())
            for item in state.get("retrieved_memories", [])
            if isinstance(item, Mapping)
        }
        candidates: list[MemoryCandidate] = []
        for raw in raw_facts:
            try:
                candidate = MemoryCandidate.model_validate(raw)
            except ValidationError:
                continue
            if (candidate.entity_key, candidate.content.strip()) in known_pairs:
                continue
            candidates.append(candidate)
            if len(candidates) >= _MAX_FACTS_PER_TURN:
                break
        return candidates, result

    async def _set_session_status(self, thread_id: str, status: str) -> None:
        async with self._deps.session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE sessions SET status = :status, updated_at = :now "
                        "WHERE thread_id = :thread_id"
                    ),
                    {
                        "status": status,
                        "now": ensure_utc(self._deps.clock()),
                        "thread_id": thread_id,
                    },
                )


def build_agent_graph(
    deps: GraphDependencies, *, checkpointer: BaseCheckpointSaver | None = None
) -> AgentGraph:
    """工厂函数：编译带持久化 checkpointer 的 ``AgentGraph``。"""
    return AgentGraph(deps, checkpointer=checkpointer)


__all__ = [
    "AgentGraph",
    "GraphDependencies",
    "build_agent_graph",
    "build_run_config",
]
