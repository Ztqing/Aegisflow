"""Stage 3 后端 QA 公共夹具：真实 PG / Redis / MCP / Checkpointer + 确定性 LLM。

* ``ScriptedLLM``：剧本驱动的确定性 LLM 替身，记录每次调用的 messages / tools，
  并对传入的历史消息做 OpenAI 协议合法性校验（assistant 的每个 tool_call 必须被
  紧随其后的 tool 消息应答）。
* ``RecordingMcpCaller``：包装真实 ``McpRegistry``，记录全部调用与结果。
* ``Stage3Harness``：装配真实 ``AsyncPostgresSaver``（langgraph schema）、真实 Redis
  事件流、真实两套 MCP Server 与 FastAPI app（不经 lifespan，注入容器）；仅清理
  自己创建的 thread / domain / redis key / 分叉残留。
"""

from __future__ import annotations

import asyncio
import copy
import json
import uuid
from collections import deque
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import httpx
from conftest import (
    FakeEmbedder,
    asyncpg_dsn,
    cleanup_domain_rows,
    cleanup_thread_rows,
)
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import settings as app_settings
from app.core.context.compactor import ContextCompactor
from app.core.context.manager import ContextManager
from app.core.graph.builder import GraphDependencies, build_agent_graph
from app.core.ingestion.pipeline import IngestionPipeline
from app.core.knowledge.retriever import KnowledgeRetriever
from app.core.llm import LLMResult
from app.core.memory.engine import MemoryEngine
from app.core.ports import RedisEventPublisher, RedisLockManager
from app.core.saga.coordinator import SagaCoordinator
from app.core.stream import SSE_EVENT_NAMES
from app.core.tracing import TraceRecorder
from app.db import redis_client as redis_ops
from app.main import create_app
from app.mcp_client.registry import McpRegistry
from app.runtime import AppContainer

# ============================================================================ SSE 契约

SPEC_EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "session_init": ("thread_id", "tx_id", "domain_id"),
    "node_update": ("checkpoint_id", "node", "status", "latency_ms"),
    "token_delta": ("delta",),
    "tool_call": ("tool", "risk_level", "args", "status", "result_preview"),
    "context_compact": ("blob_id", "tool", "raw_tokens", "compressed_tokens", "summary"),
    "hitl_interrupt": ("tx_id", "tool", "risk_level", "impact_diff", "editable_args"),
    "saga_rollback": ("tx_id", "reason", "steps"),
    "ui_block": ("block_type", "title", "payload"),
    "run_complete": (
        "prompt_tokens",
        "cached_tokens",
        "completion_tokens",
        "total_latency_ms",
    ),
}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_uuid_text(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def assert_event_contract(event: str, data: dict[str, Any]) -> None:
    """逐字段按 API_SSE §3 校验单条 SSE 事件的 event 名与 data 结构/类型。"""
    assert event in SSE_EVENT_NAMES, f"未知 SSE event 类型：{event!r}（API_SSE §3 仅 9 种）"
    assert isinstance(data, dict), f"{event} data 必须是 JSON object，实际 {type(data).__name__}"
    expected = SPEC_EVENT_FIELDS[event]
    assert set(data.keys()) == set(expected), (
        f"{event} data 字段必须恰为 {sorted(expected)}，实际 {sorted(data.keys())}"
    )
    if event == "session_init":
        assert isinstance(data["thread_id"], str) and data["thread_id"]
        assert _is_uuid_text(data["tx_id"]), f"session_init.tx_id 应为 uuid: {data['tx_id']!r}"
        assert isinstance(data["domain_id"], str) and data["domain_id"]
    elif event == "node_update":
        assert isinstance(data["checkpoint_id"], str)
        assert isinstance(data["node"], str) and data["node"]
        assert data["status"] in {"running", "done"}
        assert _is_int(data["latency_ms"]) and data["latency_ms"] >= 0
    elif event == "token_delta":
        assert isinstance(data["delta"], str) and data["delta"] != ""
    elif event == "tool_call":
        assert isinstance(data["tool"], str) and data["tool"]
        assert data["risk_level"] in {"READ", "WRITE_REVERSIBLE", "IRREVERSIBLE"}
        assert isinstance(data["args"], dict)
        assert data["status"] in {"started", "succeeded", "failed"}
        assert isinstance(data["result_preview"], str)
    elif event == "context_compact":
        assert isinstance(data["blob_id"], str) and data["blob_id"].startswith("blob_")
        assert isinstance(data["tool"], str) and data["tool"]
        assert _is_int(data["raw_tokens"]) and data["raw_tokens"] > 0
        assert _is_int(data["compressed_tokens"]) and data["compressed_tokens"] >= 0
        assert isinstance(data["summary"], str)
    elif event == "hitl_interrupt":
        assert _is_uuid_text(data["tx_id"])
        assert isinstance(data["tool"], str) and data["tool"]
        assert data["risk_level"] == "IRREVERSIBLE"
        assert isinstance(data["impact_diff"], dict) and data["impact_diff"]
        assert isinstance(data["editable_args"], dict)
    elif event == "saga_rollback":
        assert _is_uuid_text(data["tx_id"])
        assert isinstance(data["reason"], str) and data["reason"]
        assert isinstance(data["steps"], list)
        for step in data["steps"]:
            assert isinstance(step, dict)
            assert set(step.keys()) == {"tool", "compensate_tool", "status"}, (
                f"saga_rollback.steps 元素字段应为 tool/compensate_tool/status，实际 {step}"
            )
            assert isinstance(step["tool"], str)
            assert isinstance(step["compensate_tool"], str)
            assert isinstance(step["status"], str)
    elif event == "ui_block":
        assert data["block_type"] in {"metric_chart", "alert_card"}
        assert isinstance(data["title"], str) and data["title"]
        assert isinstance(data["payload"], dict)
    elif event == "run_complete":
        for key in ("prompt_tokens", "cached_tokens", "completion_tokens", "total_latency_ms"):
            assert _is_int(data[key]) and data[key] >= 0, f"run_complete.{key} 应为非负整数"


def assert_events_contract(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    for event, data in events:
        assert_event_contract(event, data)
    return [event for event, _ in events]


def parse_sse_body(text: str) -> list[tuple[str, str, dict[str, Any]]]:
    """解析 ``format_sse`` 产出的原始 SSE 文本，返回 ``(entry_id, event, data)`` 列表。"""
    result: list[tuple[str, str, dict[str, Any]]] = []
    blocks = [block for block in text.strip().split("\n\n") if block.strip()]
    for block in blocks:
        lines = block.splitlines()
        assert len(lines) == 3, f"每条 SSE 事件应为 id/event/data 三行，实际：{lines!r}"
        prefixes = ("id: ", "event: ", "data: ")
        for line, prefix in zip(lines, prefixes, strict=True):
            assert line.startswith(prefix), f"SSE 行格式非法（期望 {prefix!r}）：{line!r}"
        entry_id = lines[0][len("id: ") :]
        event = lines[1][len("event: ") :]
        data = json.loads(lines[2][len("data: ") :])
        assert_event_contract(event, data)
        result.append((entry_id, event, data))
    return result


def parse_sse_response(response: httpx.Response) -> list[tuple[str, str, dict[str, Any]]]:
    assert response.status_code == 200, (
        f"期望 200 SSE，实际 {response.status_code}: {response.text}"
    )
    content_type = response.headers.get("content-type", "")
    assert content_type.startswith("text/event-stream"), f"content-type 非 SSE：{content_type!r}"
    assert "no-cache" in response.headers.get("cache-control", "")
    return parse_sse_body(response.text)


def events_as_pairs(
    parsed: list[tuple[str, str, dict[str, Any]]],
) -> list[tuple[str, dict[str, Any]]]:
    return [(event, data) for _entry_id, event, data in parsed]


def assert_terminal_run_complete(events: list[tuple[str, Any]]) -> dict[str, Any]:
    names = [event for event, _ in events]
    assert names, "事件流为空"
    assert names[0] == "session_init", f"首事件应为 session_init，实际 {names[0]}"
    assert names.count("run_complete") == 1, (
        f"run_complete 应恰好 1 次，实际 {names.count('run_complete')}"
    )
    assert names[-1] == "run_complete", f"run_complete 必须是终态事件，实际末尾 {names[-1]}"
    return events[-1][1]


# ============================================================================ 确定性 LLM


def llm_result(
    content: str = "",
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    prompt: int = 0,
    cached: int = 0,
    completion: int = 0,
) -> LLMResult:
    return LLMResult(
        content=content,
        tool_calls=list(tool_calls or []),
        prompt_tokens=prompt,
        cached_tokens=cached,
        completion_tokens=completion,
    )


def tc(name: str, args: dict[str, Any], call_id: str) -> dict[str, Any]:
    return {"name": name, "args": dict(args), "id": call_id, "type": "tool_call"}


def validate_openai_history(messages: list[dict[str, Any]]) -> None:
    """按 OpenAI Chat Completions 约束校验：assistant.tool_calls 必须紧跟对应 tool 消息。"""
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.get("role") == "assistant" and message.get("tool_calls"):
            pending = {str(call.get("id")) for call in message["tool_calls"]}
            cursor = index + 1
            while cursor < len(messages) and messages[cursor].get("role") == "tool":
                pending.discard(str(messages[cursor].get("tool_call_id")))
                cursor += 1
            if pending:
                next_role = messages[cursor].get("role") if cursor < len(messages) else "END"
                raise AssertionError(
                    "INVALID_OPENAI_HISTORY: assistant tool_calls without tool responses: "
                    f"{sorted(pending)} (next role={next_role})"
                )
            index = cursor
        else:
            index += 1


class ScriptedLLM:
    """剧本驱动 LLM：按队列返回 ``LLMResult``，记录全部入参并校验历史协议。"""

    def __init__(
        self,
        *,
        stream: list[LLMResult] | None = None,
        invoke: list[Any] | None = None,
        validate_history: bool = True,
        invoke_tokens: tuple[int, int, int] = (0, 0, 0),
    ) -> None:
        self.stream_script: deque[LLMResult] = deque(stream or [])
        self.invoke_script: deque[Any] = deque(invoke or [])
        self.stream_calls: list[dict[str, Any]] = []
        self.invoke_calls: list[dict[str, Any]] = []
        self.validate_history = validate_history
        self.invoke_tokens = invoke_tokens

    def script_stream(self, results: list[LLMResult]) -> None:
        self.stream_script = deque(results)

    def script_invoke(self, facts_list: list[Any]) -> None:
        self.invoke_script = deque(facts_list)

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        on_delta: Any = None,
    ) -> LLMResult:
        snapshot = copy.deepcopy(list(messages))
        if self.validate_history:
            validate_openai_history(snapshot)
        tool_names = [item["function"]["name"] for item in tools] if tools else []
        self.stream_calls.append(
            {"messages": snapshot, "tools": tool_names, "has_tools": tools is not None}
        )
        if not self.stream_script:
            raise AssertionError("unexpected LLM stream_chat call: stream_script 已耗尽")
        result = self.stream_script.popleft()
        content = result.content or ""
        if on_delta is not None and content:
            mid = max(1, len(content) // 2)
            for chunk in (content[:mid], content[mid:]):
                if chunk:
                    await on_delta(chunk)
        return result

    async def invoke(
        self, messages: list[dict[str, Any]], *, temperature: float | None = None
    ) -> LLMResult:
        self.invoke_calls.append(
            {"messages": copy.deepcopy(list(messages)), "temperature": temperature}
        )
        facts: Any = self.invoke_script.popleft() if self.invoke_script else []
        content = (
            facts if isinstance(facts, str) else json.dumps({"facts": facts}, ensure_ascii=False)
        )
        prompt_tokens, cached_tokens, completion_tokens = self.invoke_tokens
        return LLMResult(
            content=content,
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            completion_tokens=completion_tokens,
        )


class RecordingMcpCaller:
    """包装真实 ``McpRegistry``：真实执行工具并记录顺序、参数、结果与错误。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.results: list[Any] = []
        self.errors: list[str | None] = []

    async def call_tool(
        self, domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((domain_id, tool_name, copy.deepcopy(dict(args))))
        try:
            result = await self.inner.call_tool(domain_id, tool_name, dict(args))
        except Exception as exc:
            self.results.append(None)
            self.errors.append(f"{type(exc).__name__}: {exc}")
            raise
        self.results.append(result)
        self.errors.append(None)
        return result

    def names(self) -> list[str]:
        return [name for _domain, name, _args in self.calls]

    def reset(self) -> None:
        self.calls.clear()
        self.results.clear()
        self.errors.clear()


async def _no_sleep(_seconds: float) -> None:
    return None


# ============================================================================ Harness

_CHECKPOINT_KWARGS: dict[str, Any] = {
    "autocommit": True,
    "prepare_threshold": 0,
    "row_factory": dict_row,
    "options": "-csearch_path=langgraph,public",
}


async def cleanup_checkpointer_rows(pg: Any, thread_id: str) -> None:
    await pg.execute("DELETE FROM langgraph.checkpoint_writes WHERE thread_id = $1", thread_id)
    await pg.execute("DELETE FROM langgraph.checkpoint_blobs WHERE thread_id = $1", thread_id)
    await pg.execute("DELETE FROM langgraph.checkpoints WHERE thread_id = $1", thread_id)


class Stage3Harness:
    """一套独立运行时（含进程内 FastAPI app），可关闭资源模拟重启。"""

    def __init__(self) -> None:
        self.pg: Any = None
        self.redis: Any = None
        self.client: httpx.AsyncClient | None = None
        self.app: Any = None
        self.container: Any = None
        self.registry: McpRegistry | None = None
        self.caller: RecordingMcpCaller | None = None
        self.llm: ScriptedLLM | None = None
        self.embedder: FakeEmbedder | None = None
        self.pool: AsyncConnectionPool | None = None
        self.thread_ids: list[str] = []
        self.domain_ids: list[str] = []
        self.client_ids: list[str] = []
        self.resources_closed = False
        self.cleaned = False

    # ---- 登记与命名
    def track_thread(self, thread_id: str) -> str:
        if thread_id not in self.thread_ids:
            self.thread_ids.append(thread_id)
        return thread_id

    def new_thread_id(self, prefix: str = "stage3") -> str:
        return self.track_thread(f"{prefix}-{uuid.uuid4().hex}")

    def track_domain(self, domain_id: str) -> str:
        if domain_id not in self.domain_ids:
            self.domain_ids.append(domain_id)
        return domain_id

    def new_domain_id(self, prefix: str = "qa-domain") -> str:
        return self.track_domain(f"{prefix}-{uuid.uuid4().hex[:12]}")

    def new_client_id(self, prefix: str = "qa-client") -> str:
        client_id = f"{prefix}-{uuid.uuid4().hex[:12]}"
        self.client_ids.append(client_id)
        return client_id

    # ---- 资源释放（不删测试数据，用于模拟进程重启）
    async def close_resources(self) -> None:
        if self.resources_closed:
            return
        self.resources_closed = True
        if self.client is not None:
            with suppress(Exception):
                await self.client.aclose()
        if self.registry is not None:
            with suppress(Exception):
                await self.registry.stop()
        if self.pool is not None:
            with suppress(Exception):
                await self.pool.close()

    # ---- 清理本 harness 创建的全部数据并释放资源
    async def cleanup(self) -> None:
        if self.cleaned:
            await self.close_resources()
            return
        self.cleaned = True
        await self.close_resources()
        if self.registry is not None:
            with suppress(Exception):
                await self.registry.stop()
        if self.pool is not None:
            with suppress(Exception):
                await self.pool.close()
        if self.pg is not None:
            # 找到因失败 fork 遗留的分叉线程（title = "Fork of <source>"）
            discovered: list[str] = []
            for source in list(self.thread_ids):
                title = f"Fork of {source}"[:255]
                rows = await self.pg.fetch(
                    "SELECT thread_id FROM sessions WHERE thread_id LIKE 'fork-%' AND title = $1",
                    title,
                )
                discovered.extend(str(row["thread_id"]) for row in rows)
            for thread_id in dict.fromkeys(discovered + list(self.thread_ids)):
                if self.redis is not None:
                    with suppress(Exception):
                        await self.redis.delete(redis_ops.stream_key(thread_id))
                with suppress(Exception):
                    await cleanup_thread_rows(self.pg, thread_id)
                with suppress(Exception):
                    await cleanup_checkpointer_rows(self.pg, thread_id)
            for domain_id in self.domain_ids:
                with suppress(Exception):
                    await cleanup_domain_rows(self.pg, domain_id)
                if self.redis is not None:
                    with suppress(Exception):
                        await self.redis.delete(f"{app_settings.REDIS_KEY_PREFIX}ver:{domain_id}")
        if self.redis is not None:
            for client_id in self.client_ids:
                with suppress(Exception):
                    await self.redis.delete(redis_ops.rate_limit_key(client_id))


async def make_harness(
    llm: ScriptedLLM | None = None,
    *,
    max_steps: int | None = None,
    start_mcp: bool = True,
    pg: Any = None,
    redis: Any = None,
) -> Stage3Harness:
    """装配真实 PG/Redis/两套 MCP Server/AsyncPostgresSaver 的测试运行时。"""
    h = Stage3Harness()
    h.pg = pg
    h.redis = redis
    h.llm = llm if llm is not None else ScriptedLLM()
    h.embedder = FakeEmbedder()

    h.registry = McpRegistry()
    if start_mcp:
        await h.registry.start()
    h.caller = RecordingMcpCaller(h.registry)

    conninfo = asyncpg_dsn()
    async with await AsyncConnection.connect(conninfo, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
    h.pool = AsyncConnectionPool(
        conninfo=conninfo, max_size=5, open=False, kwargs=dict(_CHECKPOINT_KWARGS)
    )
    await h.pool.open(wait=True, timeout=15.0)
    saver = AsyncPostgresSaver(h.pool)
    await saver.setup()

    memory_engine = MemoryEngine(embedder=h.embedder)
    knowledge_retriever = KnowledgeRetriever(embedder=h.embedder)
    ingestion_pipeline = IngestionPipeline(embedder=h.embedder)
    publisher = RedisEventPublisher()
    lock_manager = RedisLockManager()
    compactor = ContextCompactor(event_publisher=publisher)
    context_manager = ContextManager()
    trace_recorder = TraceRecorder()
    coordinator = SagaCoordinator(
        mcp_caller=h.caller,
        lock_manager=lock_manager,
        event_publisher=publisher,
        sleep=_no_sleep,
    )
    local_settings = (
        app_settings.model_copy(update={"MAX_AGENT_STEPS": max_steps})
        if max_steps is not None
        else app_settings
    )
    deps = GraphDependencies(
        llm=h.llm,
        memory_engine=memory_engine,
        knowledge_retriever=knowledge_retriever,
        context_manager=context_manager,
        compactor=compactor,
        coordinator=coordinator,
        event_publisher=publisher,
        trace_recorder=trace_recorder,
        max_steps=local_settings.MAX_AGENT_STEPS,
    )
    agent_graph = build_agent_graph(deps, checkpointer=saver)
    h.container = AppContainer(
        settings=local_settings,
        mcp_registry=h.registry,
        embedder=h.embedder,
        llm=h.llm,
        memory_engine=memory_engine,
        knowledge_retriever=knowledge_retriever,
        ingestion_pipeline=ingestion_pipeline,
        compactor=compactor,
        context_manager=context_manager,
        event_publisher=publisher,
        lock_manager=lock_manager,
        saga_coordinator=coordinator,
        trace_recorder=trace_recorder,
        checkpointer_pool=h.pool,
        checkpointer=saver,
        agent_graph=agent_graph,
    )
    if start_mcp:
        await h.container.refresh_tool_catalog()
    h.app = create_app()
    h.app.state.container = h.container
    h.client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=h.app, raise_app_exceptions=False),
        base_url="http://testserver",
    )
    return h


async def wait_tasks(h: Stage3Harness, timeout: float = 10.0) -> None:
    """等待 harness 容器内所有后台图运行任务结束（捕获流结束后的收尾竞态）。"""
    tasks = list(h.container.tasks)
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=timeout)


async def graph_state(h: Stage3Harness, thread_id: str) -> Any:
    return await h.container.graph.aget_state({"configurable": {"thread_id": thread_id}})


async def post_chat_stream(
    h: Stage3Harness,
    *,
    domain_id: str,
    message: str,
    thread_id: str | None = None,
    as_of: str | None = None,
    client_id: str | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    payload: dict[str, Any] = {"domain_id": domain_id, "message": message}
    if thread_id is not None:
        payload["thread_id"] = thread_id
    if as_of is not None:
        payload["as_of"] = as_of
    response = await h.client.post(
        "/api/v1/chat/stream",
        json=payload,
        headers={"x-client-id": client_id or h.new_client_id()},
    )
    return parse_sse_response(response)


async def assert_http_error(
    response: httpx.Response, status_code: int, code: str
) -> dict[str, Any]:
    body = response.json()
    assert response.status_code == status_code, (
        f"期望 HTTP {status_code} {code}，实际 {response.status_code}: {body}"
    )
    assert set(body.keys()) == {"code", "message", "detail"}, f"错误体字段不符：{body}"
    assert body["code"] == code, f"期望错误码 {code}，实际 {body['code']}"
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["detail"], dict)
    return body


async def read_checkpointer_count(pg: Any, thread_id: str) -> int:
    row = await pg.fetchrow(
        "SELECT COUNT(*) AS n FROM langgraph.checkpoints WHERE thread_id = $1", thread_id
    )
    return int(row["n"])


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()
