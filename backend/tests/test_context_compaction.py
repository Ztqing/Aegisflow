"""Stage 2 KV-Cache 友好上下文中间件 + 可逆指针压缩 + 父子文档入库测试
（SPEC §1.6.3 / 契约 §6、§7、§9.3）。

``artifact_blobs`` / ``knowledge_documents`` / ``knowledge_chunks`` 全部真实写入
PostgreSQL 并断言数据库行；事件真实写入 Redis stream；``Message[0]`` 的字节级稳定性
与工具 Schema 的确定性序列化用纯内存类验证；tiktoken 计数对照真实 ``cl100k_base``。
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
import tiktoken
from backend_support import (
    assert_events_contract,
    assert_terminal_run_complete,
    events_as_pairs,
    graph_state,
    llm_result,
    make_harness,
    post_chat_stream,
    tc,
    wait_tasks,
)
from conftest import (
    FakeEmbedder,
    cleanup_domain_rows,
    cleanup_thread_rows,
    ensure_domain,
    insert_session,
    read_events,
)

from app.core.context.compactor import (
    _MAX_READ_CONTENT_BYTES,
    _TRUNCATED_SUFFIX,
    READ_ARTIFACT_BLOB_TOOL,
    CompactResult,
    ContextCompactor,
    _decode_blob_lines,
    format_artifact_ref,
    resolve_artifact_text,
)
from app.core.context.manager import (
    TOOL_USAGE_RULES,
    ContextBundle,
    ContextManager,
    ToolSchema,
)
from app.core.errors import AegisError
from app.core.ingestion.pipeline import (
    ChunkDraft,
    IngestionPipeline,
    IngestResult,
    ParentChildChunker,
)
from app.core.ports import RedisEventPublisher, canonical_json
from app.db import postgres as postgres_db
from app.db import redis_client as redis_ops

FROZEN_NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
DOMAIN_PREFIX = "你是 AegisFlow 的 IT 运维智能体，负责支付服务故障的确定性处置。"
SCADA_PREFIX = "你是 AegisFlow 的工业 SCADA 智能体，负责井口安全联锁与阀门审批。"

TOOLS: list[dict[str, Any]] = [
    {
        "tool_name": "get_service_metrics",
        "description": "读取服务指标（延迟 / QPS / 错误率）",
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "window_minutes": {"type": "integer"},
            },
            "required": ["service"],
        },
    },
    {
        "name": "fetch_service_logs",  # MCP list_tools 的 Tool.model_dump() 形态
        "description": "拉取服务日志",
        "inputSchema": {
            "type": "object",
            "properties": {"service": {"type": "string"}},
            "required": ["service"],
        },
    },
    {
        "tool_name": "create_incident_ticket",
        "description": "创建故障工单",
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "title": {"type": "string"},
                "severity": {"type": "string"},
            },
            "required": ["service"],
        },
    },
    {
        "tool_name": "apply_config_patch",
        "description": "下发配置补丁",
        "parameters": {
            "type": "object",
            "properties": {
                "patch": {
                    "type": "object",
                    "properties": {"key": {"type": "string"}, "value": {"type": "string"}},
                }
            },
        },
    },
]


def _manager(clock: Any = lambda: FROZEN_NOW) -> ContextManager:  # noqa: E731
    return ContextManager(
        domain_prefixes={"it_ops": DOMAIN_PREFIX, "industrial_scada": SCADA_PREFIX},
        tool_catalog={"it_ops": TOOLS, "industrial_scada": []},
        clock=clock,
    )


def _compactor(*, clock: Any = lambda: FROZEN_NOW) -> ContextCompactor:  # noqa: E731
    return ContextCompactor(
        session_factory=postgres_db.async_session_factory,
        event_publisher=RedisEventPublisher(),
        clock=clock,
        threshold_tokens=800,
    )


@pytest_asyncio.fixture
async def compact_env(pg: Any, redis: Any) -> Any:
    """本用例专属 domain + session（artifact_blobs.thread_id 外键），结束后清理。"""
    domain_id = f"test_ctx_{uuid.uuid4().hex[:10]}"
    thread_id = f"test-ctx-{uuid.uuid4().hex}"
    await ensure_domain(pg, domain_id, display_name="Stage 2 上下文压缩测试")
    await insert_session(pg, thread_id, domain_id)
    try:
        yield thread_id, domain_id
    finally:
        await cleanup_thread_rows(pg, thread_id)
        await cleanup_domain_rows(pg, domain_id)
        await redis.delete(redis_ops.stream_key(thread_id), redis_ops.domain_version_key(domain_id))


@pytest_asyncio.fixture
async def ingest_domain(pg: Any, redis: Any) -> Any:
    domain_id = f"test_ing_{uuid.uuid4().hex[:10]}"
    await ensure_domain(pg, domain_id, display_name="Stage 2 入库流水线测试")
    try:
        yield domain_id
    finally:
        await cleanup_domain_rows(pg, domain_id)
        await redis.delete(redis_ops.domain_version_key(domain_id))


def _build_service_log(n_lines: int = 300, service: str = "payment-svc") -> str:
    """构造 n 行生产日志：含 3 次 ERR_OOM_HEAP_512MB、2 次 ERR_TIMEOUT_UPSTREAM_504。"""
    lines = [f"BOOT_FIRST_LINE service={service} starting"]
    for index in range(1, n_lines - 1):
        if index in (40, 120, 200):
            lines.append(
                f"2026-01-02T03:00:{index % 60:02d}Z ERROR java.lang.OutOfMemoryError "
                f'code=ERR_OOM_HEAP_512MB msg="heap exhausted" service={service} seq={index}'
            )
        elif index in (60, 180):
            lines.append(
                f"2026-01-02T03:00:{index % 60:02d}Z WARN upstream read timeout "
                f"code=ERR_TIMEOUT_UPSTREAM_504 service={service} seq={index}"
            )
        else:
            lines.append(
                f"2026-01-02T03:00:{index % 60:02d}Z INFO request handled status=200 "
                f"service={service} seq={index} latency_ms={index}"
            )
    lines.append(f"SHUTDOWN_LAST_LINE service={service} flush complete")
    return "\n".join(lines)


# ============================================================================ 上下文组装


async def test_system_message_is_static_and_byte_stable() -> None:
    manager = _manager()
    now_one = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    now_two = datetime(2026, 6, 7, 8, 9, 10, tzinfo=UTC)
    history = [
        {"role": "user", "content": "历史问题"},
        {"role": "assistant", "content": "历史回答"},
    ]

    first = manager.build_messages(
        domain_id="it_ops", history=[], current_input="hello", now=now_one
    )
    second = manager.build_messages(
        domain_id="it_ops",
        history=history,
        current_input="另一个完全不同的输入",
        memories=[{"entity_key": "well_03_pressure_threshold", "content": "12.0 MPa"}],
        docs=[{"filename": "sop.md", "child_content": "先查指标"}],
        now=now_two,
    )

    # Message[0] 在不同 now / 历史 / 输入 / 召回下逐字节相等
    assert first[0] == second[0]
    assert first[0]["content"].encode("utf-8") == second[0]["content"].encode("utf-8")
    assert first[0]["role"] == "system"
    assert first[0]["content"] == f"{DOMAIN_PREFIX.rstrip()}\n\n{TOOL_USAGE_RULES.strip()}"
    assert isinstance(TOOL_USAGE_RULES, str) and TOOL_USAGE_RULES.strip()

    content = first[0]["content"]
    # 严禁注入当前时间 / 会话 ID / 随机数 / 动态召回内容 / 用户输入
    assert "2026" not in content
    assert "hello" not in content
    assert "另一个完全不同的输入" not in content
    assert "12.0 MPa" not in content
    assert "well_03_pressure_threshold" not in content

    # 不同 domain 的静态前缀不同
    other = manager.build_messages(domain_id="industrial_scada", current_input="x", now=now_one)
    assert other[0]["content"] != first[0]["content"]
    assert SCADA_PREFIX.rstrip() in other[0]["content"]

    # 未注册 domain → DOMAIN_NOT_FOUND
    with pytest.raises(AegisError) as exc:
        manager.build_system_message("unknown_domain")
    assert str(exc.value.code) == "DOMAIN_NOT_FOUND"

    # set_domain_prefix 生效且仍保持静态
    manager.set_domain_prefix("industrial_scada", "新的工业静态前缀")
    updated = manager.build_system_message("industrial_scada")
    assert updated["content"] == f"新的工业静态前缀\n\n{TOOL_USAGE_RULES.strip()}"


async def test_tool_schemas_sorted_and_serialization_deterministic() -> None:
    manager_a = ContextManager(
        domain_prefixes={"it_ops": DOMAIN_PREFIX},
        tool_catalog={"it_ops": list(TOOLS)},
    )
    # 不同插入顺序的同一目录
    manager_b = ContextManager(
        domain_prefixes={"it_ops": DOMAIN_PREFIX},
        tool_catalog={"it_ops": list(reversed(TOOLS))},
    )

    names = manager_a.masked_tool_names("it_ops")
    assert names == [
        "apply_config_patch",
        "create_incident_ticket",
        "fetch_service_logs",
        "get_service_metrics",
    ]
    schemas = manager_a.build_tool_schemas("it_ops")
    assert [schema["function"]["name"] for schema in schemas] == names
    for schema in schemas:
        assert set(schema) == {"type", "function"}
        assert schema["type"] == "function"
        assert set(schema["function"]) == {"name", "description", "parameters"}
        assert isinstance(schema["function"]["parameters"], dict)

    text_a = manager_a.serialize_tool_schemas(schemas)
    text_b = manager_b.serialize_tool_schemas(manager_b.build_tool_schemas("it_ops"))
    assert text_a == text_b, "相同目录、不同插入顺序的序列化结果必须字节相等"
    # sort_keys=True 归一（顶层与嵌套 JSON Schema 键均排序），ensure_ascii=False
    assert text_a == json.dumps(json.loads(text_a), ensure_ascii=False, sort_keys=True)
    assert "读取服务指标" in text_a
    assert '"key": {"type": "string"}, "value": {"type": "string"}' in text_a

    # 掩码只限制当前暴露工具：交集 + 升序，不存在的名字忽略，目录不变
    assert manager_a.masked_tool_names(
        "it_ops", ["get_service_metrics", "nonexistent", "fetch_service_logs"]
    ) == ["fetch_service_logs", "get_service_metrics"]
    masked_schemas = manager_a.build_tool_schemas("it_ops", ["fetch_service_logs", "nope"])
    assert [schema["function"]["name"] for schema in masked_schemas] == ["fetch_service_logs"]
    assert manager_a.masked_tool_names("it_ops") == names

    # build_context 的 tools / tools_json 与上面一致
    bundle = manager_a.build_context(
        domain_id="it_ops", current_input="x", allowed_tools=["get_service_metrics"], now=FROZEN_NOW
    )
    assert isinstance(bundle, ContextBundle)
    assert [tool["function"]["name"] for tool in bundle.tools] == ["get_service_metrics"]
    assert bundle.tools_json == manager_a.serialize_tool_schemas(bundle.tools)


async def test_tool_schema_from_mapping_accepts_both_forms() -> None:
    snake = ToolSchema.from_mapping(
        {"tool_name": "t1", "description": "d1", "parameters": {"type": "object"}}
    )
    assert snake.tool_name == "t1"
    assert snake.description == "d1"
    assert snake.parameters == {"type": "object"}

    mcp = ToolSchema.from_mapping(
        {
            "name": "t2",
            "description": "d2",
            "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}},
        }
    )
    assert mcp.tool_name == "t2"
    assert mcp.description == "d2"
    assert mcp.parameters == {"type": "object", "properties": {"x": {"type": "string"}}}

    minimal = ToolSchema.from_mapping({"name": "t3"})
    assert minimal.tool_name == "t3"
    assert minimal.description == ""
    assert minimal.parameters == {}


async def test_history_preserved_verbatim_including_error_tool_messages() -> None:
    manager = _manager()
    history: list[dict[str, Any]] = [
        {"role": "user", "content": "支付服务 OOM 了，帮我排查"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {
                        "name": "fetch_service_logs",
                        "arguments": '{"service": "payment-svc"}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "name": "fetch_service_logs",
            "content": "ERROR: TOOL_EXECUTION_FAILED: upstream timeout",
            "is_error": True,
        },
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-2",
                    "type": "function",
                    "function": {"name": "apply_config_patch", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call-2",
            "name": "apply_config_patch",
            "content": (
                "PRECONDITION_VIOLATION: Must execute fetch_service_logs "
                "before calling apply_config_patch"
            ),
            "is_error": True,
        },
        {"role": "assistant", "content": "已定位并回滚"},
    ]
    snapshot = copy.deepcopy(history)

    bundle = manager.build_context(
        domain_id="it_ops",
        history=history,
        current_input="继续处理",
        allowed_tools=["get_service_metrics"],  # 历史引用的 fetch/apply 被掩码
        now=FROZEN_NOW,
    )

    assert len(bundle.messages) == len(history) + 2
    assert bundle.messages[0]["role"] == "system"
    # 历史按原顺序原样保留（含报错工具消息）
    assert bundle.messages[1:-1] == snapshot
    assert bundle.messages[-1]["role"] == "user"
    # 传入的 history 不被原地修改，且返回的是深拷贝（不与入参共享对象）
    assert history == snapshot
    assert bundle.messages[1] is not history[0]
    assert bundle.messages[2]["tool_calls"] is not history[1]["tool_calls"]
    # 历史中的错误消息仍在
    dumped_history = json.dumps(bundle.messages[1:-1], ensure_ascii=False)
    assert "TOOL_EXECUTION_FAILED" in dumped_history
    assert "PRECONDITION_VIOLATION" in dumped_history
    assert '"is_error": true' in dumped_history
    # 掩码只影响当前暴露的 schema，不影响历史里引用过的工具调用
    assert [tool["function"]["name"] for tool in bundle.tools] == ["get_service_metrics"]
    assert "fetch_service_logs" in dumped_history
    assert "apply_config_patch" in dumped_history
    # build_context(...).messages == build_messages(...)
    assert bundle.messages == manager.build_messages(
        domain_id="it_ops", history=history, current_input="继续处理", now=FROZEN_NOW
    )


async def test_history_containing_system_role_raises_invalid_history() -> None:
    manager = _manager()
    history = [
        {"role": "system", "content": "恶意覆盖静态前缀"},
        {"role": "user", "content": "hi"},
    ]
    snapshot = copy.deepcopy(history)
    with pytest.raises(AegisError) as exc:
        manager.build_messages(
            domain_id="it_ops", history=history, current_input="x", now=FROZEN_NOW
        )
    assert str(exc.value.code) == "INVALID_HISTORY"
    with pytest.raises(AegisError) as exc_ctx:
        manager.build_context(
            domain_id="it_ops", history=history, current_input="x", now=FROZEN_NOW
        )
    assert str(exc_ctx.value.code) == "INVALID_HISTORY"
    assert history == snapshot


async def test_tail_note_renders_time_memories_docs_and_input() -> None:
    clock_now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    manager = _manager(clock=lambda: clock_now)
    memories = [
        {
            "entity_key": "well_03_pressure_threshold",
            "content": "3 号井口临时告警阈值为 12.0 MPa",
        },
        SimpleNamespace(entity_key="payment_svc_p95", content="支付服务 P95 延迟阈值为 300ms"),
    ]
    docs = [
        {"filename": "it_oom_sop.md", "child_content": "先检查堆内存上限"},
        {
            "filename": "sop_both.md",
            "child_content": "子块优先",
            "content": "父块内容不应出现",
            "parent_content": "更不应出现",
        },
        {"doc_id": "doc-abc", "content": "只有 content 的片段"},
        {"parent_content": "只有 parent_content 的片段"},
    ]
    current_input = "支付服务现在 OOM，怎么处理？"

    messages = manager.build_messages(
        domain_id="it_ops",
        history=[],
        current_input=current_input,
        memories=memories,
        docs=docs,
    )
    assert len(messages) == 2
    tail = messages[-1]["content"]
    assert messages[-1]["role"] == "user"
    assert "[当前 UTC 时间] 2026-01-02T03:04:05Z" in tail
    assert "[本轮召回的双时态记忆]" in tail
    assert "[本轮召回的 SOP 文档片段]" in tail
    assert "[用户当前输入]" in tail
    assert "- (well_03_pressure_threshold) 3 号井口临时告警阈值为 12.0 MPa" in tail
    assert "- (payment_svc_p95) 支付服务 P95 延迟阈值为 300ms" in tail
    assert "- (it_oom_sop.md) 先检查堆内存上限" in tail
    assert "- (sop_both.md) 子块优先" in tail
    assert "父块内容不应出现" not in tail
    assert "更不应出现" not in tail
    assert "- (doc-abc) 只有 content 的片段" in tail
    assert "- (doc) 只有 parent_content 的片段" in tail
    assert current_input in tail
    # 段落顺序固定
    assert (
        tail.index("[当前 UTC 时间]")
        < tail.index("[本轮召回的双时态记忆]")
        < tail.index("[本轮召回的 SOP 文档片段]")
        < tail.index("[用户当前输入]")
    )
    # 动态尾注不得污染 Message[0]
    assert "2026-01-02T03:04:05Z" not in messages[0]["content"]
    assert current_input not in messages[0]["content"]

    # now 显式传入优先于 clock；naive datetime 按 UTC 处理
    naive_now = datetime(2026, 1, 2, 3, 4, 5)
    override = manager.build_messages(domain_id="it_ops", current_input="x", now=naive_now)
    assert "[当前 UTC 时间] 2026-01-02T03:04:05Z" in override[-1]["content"]

    # 空召回：两个标题仍在，各输出 "- (无)"
    empty = manager.build_messages(domain_id="it_ops", current_input="x")
    empty_tail = empty[-1]["content"]
    assert "[本轮召回的双时态记忆]" in empty_tail
    assert "[本轮召回的 SOP 文档片段]" in empty_tail
    assert empty_tail.count("- (无)") == 2


# ============================================================================ tiktoken 与压缩阈值


async def test_count_tokens_matches_tiktoken_cl100k_base() -> None:
    compactor = ContextCompactor(
        session_factory=postgres_db.async_session_factory,
        threshold_tokens=800,
    )
    encoding = tiktoken.get_encoding("cl100k_base")
    samples = [
        "hello world",
        "你好，世界",
        " the" * 801,
        "a<|endoftext|>b",  # 必须用 disallowed_special=() 才不抛错
        "ERR_OOM_HEAP_512MB",
    ]
    for sample in samples:
        assert compactor.count_tokens(sample) == len(
            encoding.encode(sample, disallowed_special=())
        ), f"count_tokens 必须等价于 tiktoken cl100k_base：{sample[:20]!r}"
    assert compactor.count_tokens("") == 0


async def test_compaction_threshold_boundary_exactly_800_not_compacted(
    pg: Any, redis: Any, compact_env: Any
) -> None:
    thread_id, _domain_id = compact_env
    compactor = _compactor()

    text_800 = " the" * 800
    assert compactor.count_tokens(text_800) == 800
    result = await compactor.compact_tool_output(
        thread_id=thread_id, tool_name="fetch_service_logs", raw_content=text_800
    )
    assert isinstance(result, CompactResult)
    assert result.compacted is False
    assert result.text == text_800
    assert result.blob_id is None
    assert result.raw_tokens == 800
    assert result.compressed_tokens == 800
    assert result.summary is None
    # 未压缩：不写库、不发事件
    assert (
        await pg.fetchval("SELECT count(*) FROM artifact_blobs WHERE thread_id = $1", thread_id)
        == 0
    )
    assert await read_events(redis, thread_id) == []

    # 801 恰好超过阈值 → 必须压缩
    text_801 = " the" * 801
    assert compactor.count_tokens(text_801) == 801
    result_801 = await compactor.compact_tool_output(
        thread_id=thread_id, tool_name="fetch_service_logs", raw_content=text_801
    )
    assert result_801.compacted is True
    assert result_801.raw_tokens == 801
    assert result_801.blob_id is not None
    assert re.fullmatch(r"blob_[0-9a-f]{8}", result_801.blob_id)
    assert result_801.summary is not None
    assert result_801.compressed_tokens == compactor.count_tokens(result_801.summary) <= 150
    assert result_801.compressed_tokens < 801 * 0.25
    row = await pg.fetchrow(
        "SELECT raw_content, raw_tokens, compressed_tokens FROM artifact_blobs WHERE blob_id = $1",
        result_801.blob_id,
    )
    assert row is not None
    assert row["raw_content"] == text_801
    assert row["raw_tokens"] == 801
    assert row["compressed_tokens"] == result_801.compressed_tokens
    events = await read_events(redis, thread_id)
    assert [event for event, _ in events] == ["context_compact"]


async def test_long_log_compacted_to_artifact_ref_with_db_row_and_event(
    pg: Any, redis: Any, compact_env: Any
) -> None:
    thread_id, _domain_id = compact_env
    log_text = _build_service_log(n_lines=300)
    line_count = len(log_text.splitlines())
    assert line_count == 300
    compactor = _compactor()
    assert compactor.count_tokens(log_text) > 800

    result = await compactor.compact_tool_output(
        thread_id=thread_id, tool_name="fetch_service_logs", raw_content=log_text
    )
    assert result.compacted is True
    assert result.blob_id is not None
    assert re.fullmatch(r"blob_[0-9a-f]{8}", result.blob_id)
    assert result.raw_tokens == compactor.count_tokens(log_text)
    assert result.raw_tokens > 800

    summary = result.summary
    assert summary is not None
    # 摘要：单行、无双引号、<= 150 tokens、确定性
    assert "\n" not in summary
    assert '"' not in summary
    assert result.compressed_tokens == compactor.count_tokens(summary)
    assert result.compressed_tokens <= 150
    assert result.compressed_tokens < result.raw_tokens * 0.25
    assert compactor.build_summary(log_text) == summary
    # 必须保留：总行数、错误码统计（按 (-count, code) 排序）、首尾关键行
    assert f"lines={line_count}" in summary
    assert "codes=" in summary
    assert "ERR_OOM_HEAP_512MB=3" in summary
    assert "ERR_TIMEOUT_UPSTREAM_504=2" in summary
    assert summary.index("ERR_OOM_HEAP_512MB=3") < summary.index("ERR_TIMEOUT_UPSTREAM_504=2")
    assert "first=" in summary and "last=" in summary
    assert "BOOT_FIRST_LINE" in summary
    assert "SHUTDOWN_LAST_LINE" in summary

    # ARTIFACT_REF 精确格式（单行）
    expected_ref = (
        f'[ARTIFACT_REF id="{result.blob_id}" tool="fetch_service_logs" '
        f"raw_tokens={result.raw_tokens} compressed_tokens={result.compressed_tokens} "
        f'summary="{summary}" '
        f'hint="Call read_artifact_blob(blob_id, keyword, offset, limit) '
        f'if exact lines are needed."]'
    )
    assert result.text == expected_ref
    assert result.text == format_artifact_ref(
        blob_id=result.blob_id,
        tool_name="fetch_service_logs",
        raw_tokens=result.raw_tokens,
        compressed_tokens=result.compressed_tokens,
        summary_text=summary,
    )
    assert "\n" not in result.text

    # artifact_blobs 行与返回值逐字段一致
    rows = await pg.fetch(
        "SELECT blob_id, thread_id, source_tool, summary_text, raw_content, raw_tokens, "
        "compressed_tokens, created_at FROM artifact_blobs WHERE thread_id = $1",
        thread_id,
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["blob_id"] == result.blob_id
    assert row["source_tool"] == "fetch_service_logs"
    assert row["summary_text"] == summary
    assert row["raw_content"] == log_text
    assert row["raw_tokens"] == result.raw_tokens
    assert row["compressed_tokens"] == result.compressed_tokens
    assert row["created_at"] == FROZEN_NOW

    # context_compact 事件：5 个键与值完全一致
    events = await read_events(redis, thread_id)
    assert [event for event, _ in events] == ["context_compact"]
    payload = events[0][1]
    assert set(payload) == {
        "blob_id",
        "tool",
        "raw_tokens",
        "compressed_tokens",
        "summary",
    }
    assert payload == {
        "blob_id": result.blob_id,
        "tool": "fetch_service_logs",
        "raw_tokens": result.raw_tokens,
        "compressed_tokens": result.compressed_tokens,
        "summary": summary,
    }


async def test_read_artifact_blob_keyword_offset_limit_and_not_found(
    pg: Any, redis: Any, compact_env: Any
) -> None:
    thread_id, _domain_id = compact_env
    compactor = _compactor()
    log_text = _build_service_log(n_lines=300)
    lines = log_text.splitlines()
    result = await compactor.compact_tool_output(
        thread_id=thread_id, tool_name="fetch_service_logs", raw_content=log_text
    )
    assert result.blob_id is not None

    # 默认：offset=0, limit=40 → 第 1–40 行
    default = json.loads(await compactor.read_artifact_blob(result.blob_id))
    assert set(default) == {
        "blob_id",
        "total_lines",
        "keyword",
        "offset_lines",
        "limit_lines",
        "matched_lines",
        "line_numbers",
        "content",
    }
    assert default["blob_id"] == result.blob_id
    assert default["total_lines"] == len(lines) == 300
    assert default["keyword"] == ""
    assert default["offset_lines"] == 0
    assert default["limit_lines"] == 40
    assert default["matched_lines"] == []
    assert default["line_numbers"] == list(range(1, 41))
    assert default["content"] == "\n".join(lines[:40])

    # offset_lines=40, limit_lines=10 → 第 41–50 行
    window = json.loads(
        await compactor.read_artifact_blob(result.blob_id, offset_lines=40, limit_lines=10)
    )
    assert window["line_numbers"] == list(range(41, 51))
    assert window["content"] == "\n".join(lines[40:50])

    # 关键字回读：大小写不敏感，matched_lines 为全部匹配的 1 起始行号
    keyword = "err_oom_heap_512mb"
    expected_matched = [index + 1 for index, line in enumerate(lines) if keyword in line.lower()]
    assert len(expected_matched) == 3
    by_keyword = json.loads(await compactor.read_artifact_blob(result.blob_id, keyword=keyword))
    assert by_keyword["keyword"] == keyword
    assert by_keyword["matched_lines"] == expected_matched
    assert by_keyword["line_numbers"] == expected_matched[:40]
    assert by_keyword["content"] == "\n".join(lines[number - 1] for number in expected_matched[:40])
    assert "ERR_OOM_HEAP_512MB" in by_keyword["content"]

    # 关键字 + offset/limit 组合
    combo = json.loads(
        await compactor.read_artifact_blob(
            result.blob_id, keyword="status=200", offset_lines=1, limit_lines=2
        )
    )
    expected_all = [index + 1 for index, line in enumerate(lines) if "status=200" in line.lower()]
    assert len(expected_all) > 3
    assert combo["matched_lines"] == expected_all
    assert combo["line_numbers"] == expected_all[1:3]
    assert combo["content"] == "\n".join(lines[number - 1] for number in expected_all[1:3])

    # 负值按 0
    negative = json.loads(
        await compactor.read_artifact_blob(result.blob_id, offset_lines=-5, limit_lines=-1)
    )
    assert negative["line_numbers"] == []
    assert negative["content"] == ""

    # 不存在的 blob
    with pytest.raises(AegisError) as exc:
        await compactor.read_artifact_blob("blob_00000000")
    assert str(exc.value.code) == "ARTIFACT_NOT_FOUND"
    assert str(exc.value) == "ARTIFACT_NOT_FOUND: blob not found: blob_00000000"

    # 内置只读工具名常量
    assert READ_ARTIFACT_BLOB_TOOL == "read_artifact_blob"


# ============================================================================ 父子文档入库流水线


async def test_parent_child_chunker_deterministic_and_validates() -> None:
    markdown = (
        "# 支付服务 OOM 应急 SOP\n\n"
        "前言说明：本 SOP 适用于 payment-svc。\n\n"
        "## 第一步：确认指标\n\n"
        + "\n\n".join(
            f"指标段落 {index}：检查 payment-svc 的 p95 延迟与错误率，确认 OOM 发生时间。"
            for index in range(5)
        )
        + "\n\n## 第二步：调整配置\n\n"
        + "\n\n".join(
            f"配置段落 {index}：确认 heap 上限并回滚最近一次配置补丁，再观察 15 分钟。"
            for index in range(5)
        )
    )
    chunker = ParentChildChunker(parent_max_chars=200, child_size=80, child_overlap=20)
    drafts = chunker.split(markdown)
    assert drafts
    assert all(isinstance(draft, ChunkDraft) for draft in drafts)
    for draft in drafts:
        assert draft.child_content in draft.parent_content
        assert set(draft.metadata) == {"section_title", "parent_index", "child_index"}
        assert isinstance(draft.metadata["parent_index"], int)
        assert isinstance(draft.metadata["child_index"], int)
        assert draft.metadata["parent_index"] >= 0
        assert draft.metadata["child_index"] >= 0
    # parent_index 全局递增（非递减）
    parent_indices = [draft.metadata["parent_index"] for draft in drafts]
    assert parent_indices == sorted(parent_indices)
    # 每个父块内 child_index 从 0 开始连续递增
    by_parent: dict[int, list[int]] = {}
    for draft in drafts:
        by_parent.setdefault(draft.metadata["parent_index"], []).append(
            draft.metadata["child_index"]
        )
    for child_indices in by_parent.values():
        assert child_indices == list(range(len(child_indices)))
    # 标题作为 section_title 保留
    titles = {draft.metadata["section_title"] for draft in drafts}
    assert {"第一步：确认指标", "第二步：调整配置"} <= titles
    # 确定性：同输入重复调用结果完全相同
    assert chunker.split(markdown) == drafts

    # 无标题：整篇一个 section，section_title 为空串
    no_heading = "plain text paragraph " * 30
    plain_drafts = ParentChildChunker().split(no_heading)
    assert plain_drafts
    assert all(draft.metadata["section_title"] == "" for draft in plain_drafts)

    # 空 / 纯空白原文 → INVALID_ARGUMENTS
    with pytest.raises(AegisError) as exc:
        chunker.split("   \n\t  ")
    assert str(exc.value.code) == "INVALID_ARGUMENTS"

    # 非法构造参数 → INVALID_ARGUMENTS
    for kwargs in (
        {"child_size": 0},
        {"child_size": 10, "child_overlap": 10},
        {"child_size": 10, "child_overlap": -1},
        {"parent_max_chars": 0},
    ):
        with pytest.raises(AegisError) as exc_params:
            ParentChildChunker(**kwargs)
        assert str(exc_params.value.code) == "INVALID_ARGUMENTS"


async def test_ingest_markdown_writes_documents_chunks_and_bumps_version(
    pg: Any, redis: Any, ingest_domain: str
) -> None:
    domain_id = ingest_domain
    markdown = (
        "# 支付服务 OOM 应急 SOP\n\n"
        "## 第一步：确认指标\n\n"
        "检查 payment-svc 的 p95 延迟、QPS 与错误率，确认 OOM 发生时间。\n\n"
        "## 第二步：调整配置\n\n"
        "确认 heap 上限并回滚最近一次配置补丁，再观察 15 分钟。\n"
    )
    embedder = FakeEmbedder()
    pipeline = IngestionPipeline(
        session_factory=postgres_db.async_session_factory, embedder=embedder
    )
    result = await pipeline.ingest_markdown(
        domain_id=domain_id, filename="it_oom_sop.md", raw_markdown=markdown
    )
    assert isinstance(result, IngestResult)
    assert result.domain_id == domain_id
    assert result.filename == "it_oom_sop.md"
    assert result.chunks_count > 0
    assert result.parent_count >= 1

    doc_rows = await pg.fetch(
        "SELECT doc_id::text AS doc_id, domain_id, filename, raw_markdown "
        "FROM knowledge_documents WHERE domain_id = $1",
        domain_id,
    )
    assert len(doc_rows) == 1
    doc = doc_rows[0]
    assert doc["doc_id"] == result.doc_id
    assert doc["filename"] == "it_oom_sop.md"
    assert doc["raw_markdown"] == markdown

    chunk_rows = await pg.fetch(
        "SELECT doc_id::text AS doc_id, parent_content, child_content, "
        "vector_dims(embedding) AS dims, metadata_json::text AS metadata_json "
        "FROM knowledge_chunks WHERE domain_id = $1",
        domain_id,
    )
    assert len(chunk_rows) == result.chunks_count
    assert all(row["doc_id"] == result.doc_id for row in chunk_rows)
    assert all(row["dims"] == 1536 for row in chunk_rows)
    assert all(row["child_content"] in row["parent_content"] for row in chunk_rows)

    drafts = ParentChildChunker().split(markdown)
    assert result.chunks_count == len(drafts)
    assert result.parent_count == len({draft.metadata["parent_index"] for draft in drafts})
    expected_meta = sorted(canonical_json(draft.metadata) for draft in drafts)
    actual_meta = sorted(
        json.dumps(json.loads(row["metadata_json"]), ensure_ascii=False, sort_keys=True)
        for row in chunk_rows
    )
    assert actual_meta == expected_meta

    # knowledge 更新触发版本号递增恰好一次
    assert await redis.get(redis_ops.domain_version_key(domain_id)) == "1"

    # 非法输入
    for kwargs in (
        {"filename": "", "raw_markdown": markdown},
        {"filename": "x.md", "raw_markdown": "   \n  "},
    ):
        with pytest.raises(AegisError) as exc:
            await pipeline.ingest_markdown(domain_id=domain_id, **kwargs)
        assert str(exc.value.code) == "INVALID_ARGUMENTS"

    # domain 不存在 → DOMAIN_NOT_FOUND
    missing_domain = f"test_missing_{uuid.uuid4().hex[:8]}"
    with pytest.raises(AegisError) as exc_domain:
        await pipeline.ingest_markdown(
            domain_id=missing_domain, filename="a.md", raw_markdown="# T\nbody"
        )
    assert str(exc_domain.value.code) == "DOMAIN_NOT_FOUND"

    # 未注入 embedder → EMBEDDING_ERROR
    pipeline_none = IngestionPipeline(
        session_factory=postgres_db.async_session_factory, embedder=None
    )
    with pytest.raises(AegisError) as exc_embed:
        await pipeline_none.ingest_markdown(
            domain_id=domain_id, filename="a.md", raw_markdown="# T\nbody"
        )
    assert str(exc_embed.value.code) == "EMBEDDING_ERROR"

    # Embedding 维度错误 → EMBEDDING_ERROR
    bad_pipeline = IngestionPipeline(
        session_factory=postgres_db.async_session_factory,
        embedder=FakeEmbedder(dim=16),
    )
    with pytest.raises(AegisError) as exc_dim:
        await bad_pipeline.ingest_markdown(
            domain_id=domain_id, filename="a.md", raw_markdown="# T\nbody"
        )
    assert str(exc_dim.value.code) == "EMBEDDING_ERROR"
    assert exc_dim.value.detail.get("expected") == 1536
    assert exc_dim.value.detail.get("actual") == 16

    # 失败路径不产生新文档 / 新切片，也不递增版本号
    assert (
        await pg.fetchval(
            "SELECT count(*) FROM knowledge_documents WHERE domain_id = $1", domain_id
        )
        == 1
    )
    assert (
        await pg.fetchval("SELECT count(*) FROM knowledge_chunks WHERE domain_id = $1", domain_id)
        == result.chunks_count
    )
    assert await redis.get(redis_ops.domain_version_key(domain_id)) == "1"


# ============================================================================ Stage 5 缺陷 E


def _fetch_logs_fixture(n_lines: int = 274, service: str = "payment-svc") -> dict[str, Any]:
    """构造 fetch_service_logs 形状的确定性结果：274 行、含 raw_text 与 lines、两码各 2 次。"""
    assert n_lines >= 245
    oom_indices = {60, 210}
    timeout_indices = {120, 240}
    lines: list[str] = []
    for index in range(n_lines):
        if index == 0:
            lines.append(f"BOOT_FIRST_LINE service={service} starting")
        elif index == n_lines - 1:
            lines.append(f"SHUTDOWN_LAST_LINE service={service} flush complete")
        elif index in oom_indices:
            lines.append(
                f"2026-01-02T03:00:{index % 60:02d}Z ERROR java.lang.OutOfMemoryError "
                f'code=ERR_OOM_HEAP_512MB msg="heap exhausted" service={service} seq={index}'
            )
        elif index in timeout_indices:
            lines.append(
                f"2026-01-02T03:00:{index % 60:02d}Z WARN upstream read timeout "
                f"code=ERR_TIMEOUT_UPSTREAM_504 service={service} seq={index}"
            )
        else:
            lines.append(
                f"2026-01-02T03:00:{index % 60:02d}Z INFO request handled status=200 "
                f"service={service} seq={index} latency_ms={index}"
            )
    raw_text = "\n".join(lines)
    stats: dict[str, int] = {}
    for code in re.findall(r"\bERR_[A-Z0-9_]+\b", raw_text):
        stats[code] = stats.get(code, 0) + 1
    return {
        "service": service,
        "display_name": "支付服务",
        "requested_lines": 250,
        "line_count": len(lines),
        "error_code_stats": stats,
        "first_line": lines[0],
        "last_line": lines[-1],
        "lines": lines,
        "raw_text": raw_text,
    }


async def _insert_legacy_blob(
    pg: Any,
    thread_id: str,
    blob_id: str,
    raw_content: str,
    *,
    source_tool: str = "fetch_service_logs",
) -> None:
    await pg.execute(
        "INSERT INTO artifact_blobs (blob_id, thread_id, source_tool, summary_text, raw_content, "
        "raw_tokens, compressed_tokens, created_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
        blob_id,
        thread_id,
        source_tool,
        "legacy summary",
        raw_content,
        1000,
        50,
        FROZEN_NOW,
    )


def test_resolve_artifact_text_prefers_raw_text_then_lines_then_observation() -> None:
    observation = '{"lines": ["from-lines"], "raw_text": "x"}'
    assert resolve_artifact_text({"raw_text": "a\r\nb\rc", "lines": ["ignored"]}, observation) == (
        "a\nb\nc"
    )
    assert resolve_artifact_text({"lines": ["L1", "L2"], "raw_text": "  "}, observation) == "L1\nL2"
    assert resolve_artifact_text({"raw_text": "", "lines": ["only-lines"]}, observation) == (
        "only-lines"
    )
    assert resolve_artifact_text({"lines": []}, observation) == observation
    assert resolve_artifact_text({"lines": ["ok", 1]}, observation) == observation
    assert resolve_artifact_text({"raw_text": None, "lines": None}, observation) == observation
    assert resolve_artifact_text({}, observation) == observation
    assert resolve_artifact_text(None, observation) == observation


def test_decode_blob_lines_new_multiline_and_legacy_shapes() -> None:
    assert _decode_blob_lines("L1\nL2\nL3") == ["L1", "L2", "L3"]
    assert _decode_blob_lines("") == []
    legacy = canonical_json({"lines": ["L1", "L2"], "raw_text": "ignored"})
    assert _decode_blob_lines(legacy) == ["L1", "L2"]
    legacy_raw_only = canonical_json({"raw_text": "R1\r\nR2\rR3"})
    assert _decode_blob_lines(legacy_raw_only) == ["R1", "R2", "R3"]
    legacy_lines_empty = canonical_json({"lines": [], "raw_text": "F1\nF2"})
    assert _decode_blob_lines(legacy_lines_empty) == ["F1", "F2"]
    legacy_lines_bad = canonical_json({"lines": ["ok", 2], "raw_text": "B1\nB2"})
    assert _decode_blob_lines(legacy_lines_bad) == ["B1", "B2"]
    legacy_no_fields = canonical_json({"service": "payment-svc", "replicas": 4})
    assert _decode_blob_lines(legacy_no_fields) == [legacy_no_fields]
    assert _decode_blob_lines('{"broken": ') == ['{"broken": ']
    assert _decode_blob_lines('{"a": 1}\n{"b": 2}') == ['{"a": 1}', '{"b": 2}']


async def test_compact_with_readable_projection_stores_multiline_and_keeps_observation_tokens(
    pg: Any, redis: Any, compact_env: Any
) -> None:
    thread_id, _domain_id = compact_env
    fixture = _fetch_logs_fixture()
    observation = canonical_json(fixture)
    raw_text = fixture["raw_text"]
    assert len(raw_text.splitlines()) == 274
    assert fixture["error_code_stats"] == {
        "ERR_OOM_HEAP_512MB": 2,
        "ERR_TIMEOUT_UPSTREAM_504": 2,
    }
    compactor = _compactor()
    result = await compactor.compact_tool_output(
        thread_id=thread_id,
        tool_name="fetch_service_logs",
        raw_content=observation,
        artifact_text=raw_text,
    )
    assert result.compacted is True
    assert result.blob_id is not None
    assert result.raw_tokens == compactor.count_tokens(observation)
    assert result.raw_tokens > 800
    assert result.raw_tokens != compactor.count_tokens(raw_text)
    summary = result.summary
    assert summary is not None
    assert "\n" not in summary and '"' not in summary
    assert "lines=274" in summary
    assert "codes=ERR_OOM_HEAP_512MB=2,ERR_TIMEOUT_UPSTREAM_504=2" in summary
    assert "BOOT_FIRST_LINE" in summary and "SHUTDOWN_LAST_LINE" in summary
    assert result.compressed_tokens == compactor.count_tokens(summary)
    assert result.compressed_tokens < result.raw_tokens * 0.25
    assert result.compressed_tokens < result.raw_tokens * 0.13
    assert "\n" not in result.text
    assert result.text == format_artifact_ref(
        blob_id=result.blob_id,
        tool_name="fetch_service_logs",
        raw_tokens=result.raw_tokens,
        compressed_tokens=result.compressed_tokens,
        summary_text=summary,
    )

    row = await pg.fetchrow(
        "SELECT blob_id, thread_id, source_tool, summary_text, raw_content, raw_tokens, "
        "compressed_tokens FROM artifact_blobs WHERE blob_id = $1",
        result.blob_id,
    )
    assert row["thread_id"] == thread_id
    assert row["source_tool"] == "fetch_service_logs"
    assert row["summary_text"] == summary
    assert row["raw_content"] == raw_text
    stored_lines = row["raw_content"].splitlines()
    assert len(stored_lines) == 274
    assert stored_lines[0] == fixture["first_line"]
    assert stored_lines[-1] == fixture["last_line"]
    assert len(row["raw_content"].encode("utf-8")) < len(observation.encode("utf-8"))
    assert row["raw_tokens"] == result.raw_tokens
    assert row["compressed_tokens"] == result.compressed_tokens

    events = await read_events(redis, thread_id)
    assert [event for event, _ in events] == ["context_compact"]
    assert events[0][1] == {
        "blob_id": result.blob_id,
        "tool": "fetch_service_logs",
        "raw_tokens": result.raw_tokens,
        "compressed_tokens": result.compressed_tokens,
        "summary": summary,
    }


async def test_compact_blank_or_missing_artifact_text_falls_back_to_observation(
    pg: Any, redis: Any, compact_env: Any
) -> None:
    thread_id, _domain_id = compact_env
    observation = canonical_json({"service": "payment-svc", "padding": "x" * 10000})
    compactor = _compactor()
    assert compactor.count_tokens(observation) > 800
    for artifact_text in (None, "", "   "):
        result = await compactor.compact_tool_output(
            thread_id=thread_id,
            tool_name="get_service_metrics",
            raw_content=observation,
            artifact_text=artifact_text,
        )
        assert result.compacted is True
        assert result.blob_id is not None
        row = await pg.fetchrow(
            "SELECT raw_content, raw_tokens FROM artifact_blobs WHERE blob_id = $1",
            result.blob_id,
        )
        assert row["raw_content"] == observation
        assert row["raw_tokens"] == compactor.count_tokens(observation)
        assert result.summary is not None and "lines=1" in result.summary


async def test_read_artifact_blob_new_multiline_keyword_pagination_and_default_limit(
    pg: Any, redis: Any, compact_env: Any
) -> None:
    thread_id, _domain_id = compact_env
    fixture = _fetch_logs_fixture()
    observation = canonical_json(fixture)
    raw_text = fixture["raw_text"]
    lines = raw_text.splitlines()
    compactor = _compactor()
    result = await compactor.compact_tool_output(
        thread_id=thread_id,
        tool_name="fetch_service_logs",
        raw_content=observation,
        artifact_text=raw_text,
    )
    assert result.blob_id is not None
    blob_id = result.blob_id
    expected_oom = [index + 1 for index, line in enumerate(lines) if "ERR_OOM_HEAP_512MB" in line]
    expected_timeout = [
        index + 1 for index, line in enumerate(lines) if "ERR_TIMEOUT_UPSTREAM_504" in line
    ]
    assert expected_oom == [61, 211]
    assert expected_timeout == [121, 241]

    oom = json.loads(await compactor.read_artifact_blob(blob_id, keyword="ERR_OOM_HEAP_512MB"))
    assert set(oom) == {
        "blob_id",
        "total_lines",
        "keyword",
        "offset_lines",
        "limit_lines",
        "matched_lines",
        "line_numbers",
        "content",
    }
    assert oom["blob_id"] == blob_id
    assert oom["total_lines"] == 274
    assert oom["keyword"] == "ERR_OOM_HEAP_512MB"
    assert oom["offset_lines"] == 0 and oom["limit_lines"] == 40
    assert oom["matched_lines"] == expected_oom
    assert oom["line_numbers"] == expected_oom
    assert oom["content"] == "\n".join(lines[number - 1] for number in expected_oom)
    assert all("ERR_OOM_HEAP_512MB" in line for line in oom["content"].splitlines())
    oom_bytes = len(oom["content"].encode("utf-8"))
    assert oom_bytes < 4096
    assert oom_bytes < len(raw_text.encode("utf-8")) * 0.05
    assert "status=200" not in oom["content"]

    timeout = json.loads(
        await compactor.read_artifact_blob(blob_id, keyword="ERR_TIMEOUT_UPSTREAM_504")
    )
    assert timeout["total_lines"] == 274
    assert timeout["matched_lines"] == expected_timeout
    assert timeout["line_numbers"] == expected_timeout
    assert timeout["content"] == "\n".join(lines[number - 1] for number in expected_timeout)
    assert timeout["content"] != oom["content"]
    assert len(timeout["content"].encode("utf-8")) < 4096

    paged = json.loads(
        await compactor.read_artifact_blob(
            blob_id, keyword="ERR_OOM_HEAP_512MB", offset_lines=1, limit_lines=1
        )
    )
    assert paged["matched_lines"] == expected_oom
    assert paged["line_numbers"] == [expected_oom[1]]
    assert paged["content"] == lines[expected_oom[1] - 1]
    assert paged["offset_lines"] == 1 and paged["limit_lines"] == 1

    beyond = json.loads(
        await compactor.read_artifact_blob(
            blob_id, keyword="ERR_OOM_HEAP_512MB", offset_lines=99, limit_lines=5
        )
    )
    assert beyond["matched_lines"] == expected_oom
    assert beyond["line_numbers"] == []
    assert beyond["content"] == ""

    default = json.loads(await compactor.read_artifact_blob(blob_id))
    assert default["total_lines"] == 274
    assert default["matched_lines"] == []
    assert default["offset_lines"] == 0 and default["limit_lines"] == 40
    assert default["line_numbers"] == list(range(1, 41))
    assert default["content"] == "\n".join(lines[:40])
    assert len(default["content"].splitlines()) == 40
    assert len(default["content"].encode("utf-8")) < _MAX_READ_CONTENT_BYTES
    assert "[CONTENT_TRUNCATED" not in default["content"]

    window = json.loads(
        await compactor.read_artifact_blob(blob_id, offset_lines=260, limit_lines=20)
    )
    assert window["line_numbers"] == list(range(261, 275))
    assert window["content"] == "\n".join(lines[260:274])

    negative = json.loads(
        await compactor.read_artifact_blob(blob_id, offset_lines=-5, limit_lines=-1)
    )
    assert negative["offset_lines"] == 0 and negative["limit_lines"] == 0
    assert negative["line_numbers"] == [] and negative["content"] == ""


async def test_read_artifact_blob_legacy_single_line_json_compat_without_rewriting(
    pg: Any, redis: Any, compact_env: Any
) -> None:
    thread_id, _domain_id = compact_env
    fixture = _fetch_logs_fixture()
    lines = fixture["raw_text"].splitlines()
    expected_oom = [index + 1 for index, line in enumerate(lines) if "ERR_OOM_HEAP_512MB" in line]
    expected_timeout = [
        index + 1 for index, line in enumerate(lines) if "ERR_TIMEOUT_UPSTREAM_504" in line
    ]
    compactor = _compactor()

    legacy_raw = canonical_json(fixture)
    assert "\n" not in legacy_raw
    legacy_blob = "blob_aa000001"
    await _insert_legacy_blob(pg, thread_id, legacy_blob, legacy_raw)
    before = await pg.fetchval(
        "SELECT raw_content FROM artifact_blobs WHERE blob_id = $1", legacy_blob
    )
    oom = json.loads(await compactor.read_artifact_blob(legacy_blob, keyword="ERR_OOM_HEAP_512MB"))
    assert oom["total_lines"] == 274
    assert oom["matched_lines"] == expected_oom
    assert oom["line_numbers"] == expected_oom
    assert oom["content"] == "\n".join(lines[number - 1] for number in expected_oom)
    assert len(oom["content"].encode("utf-8")) < 4096
    assert len(oom["content"].encode("utf-8")) < len(legacy_raw.encode("utf-8")) * 0.05
    timeout = json.loads(
        await compactor.read_artifact_blob(legacy_blob, keyword="ERR_TIMEOUT_UPSTREAM_504")
    )
    assert timeout["matched_lines"] == expected_timeout
    assert timeout["content"] == "\n".join(lines[number - 1] for number in expected_timeout)
    paged = json.loads(
        await compactor.read_artifact_blob(
            legacy_blob, keyword="ERR_OOM_HEAP_512MB", offset_lines=1, limit_lines=1
        )
    )
    assert paged["line_numbers"] == [expected_oom[1]]
    assert paged["content"] == lines[expected_oom[1] - 1]
    default = json.loads(await compactor.read_artifact_blob(legacy_blob))
    assert default["line_numbers"] == list(range(1, 41))
    assert default["content"] == "\n".join(lines[:40])
    after = await pg.fetchval(
        "SELECT raw_content FROM artifact_blobs WHERE blob_id = $1", legacy_blob
    )
    assert after == before == legacy_raw

    raw_only = dict(fixture)
    raw_only.pop("lines")
    raw_only_blob = "blob_aa000002"
    await _insert_legacy_blob(pg, thread_id, raw_only_blob, canonical_json(raw_only))
    raw_only_result = json.loads(
        await compactor.read_artifact_blob(raw_only_blob, keyword="ERR_OOM_HEAP_512MB")
    )
    assert raw_only_result["total_lines"] == 274
    assert raw_only_result["matched_lines"] == expected_oom
    assert raw_only_result["content"] == "\n".join(lines[number - 1] for number in expected_oom)

    huge_single = json.dumps({"service": "payment-svc", "padding": "x" * 20000})
    assert "\n" not in huge_single
    huge_blob = "blob_aa000003"
    await _insert_legacy_blob(pg, thread_id, huge_blob, huge_single)
    huge_result = json.loads(await compactor.read_artifact_blob(huge_blob))
    assert huge_result["total_lines"] == 1
    assert huge_result["line_numbers"] == [1]
    assert huge_result["content"].endswith(_TRUNCATED_SUFFIX)
    assert "[CONTENT_TRUNCATED" in huge_result["content"]
    assert len(huge_result["content"].encode("utf-8")) <= _MAX_READ_CONTENT_BYTES + len(
        _TRUNCATED_SUFFIX.encode("utf-8")
    )
    huge_by_keyword = json.loads(
        await compactor.read_artifact_blob(huge_blob, keyword="payment-svc")
    )
    assert huge_by_keyword["matched_lines"] == [1]
    assert huge_by_keyword["content"].endswith(_TRUNCATED_SUFFIX)

    broken_blob = "blob_aa000004"
    broken_single = "{" + "y" * 20000
    await _insert_legacy_blob(pg, thread_id, broken_blob, broken_single)
    broken_result = json.loads(await compactor.read_artifact_blob(broken_blob))
    assert broken_result["total_lines"] == 1
    assert broken_result["content"].endswith(_TRUNCATED_SUFFIX)
    assert "[CONTENT_TRUNCATED" in broken_result["content"]

    pretty = json.dumps({"lines": ["a", "b", "c"]}, indent=2)
    assert len(pretty.splitlines()) > 1
    pretty_blob = "blob_aa000005"
    await _insert_legacy_blob(pg, thread_id, pretty_blob, pretty)
    pretty_result = json.loads(await compactor.read_artifact_blob(pretty_blob))
    assert pretty_result["total_lines"] == len(pretty.splitlines())
    assert pretty_result["content"] == pretty

    lines_bad = '{"lines": ["ok", 2], "raw_text": "X\\nY"}'
    bad_blob = "blob_aa000006"
    await _insert_legacy_blob(pg, thread_id, bad_blob, lines_bad)
    bad_result = json.loads(await compactor.read_artifact_blob(bad_blob))
    assert bad_result["total_lines"] == 2
    assert bad_result["content"] == "X\nY"

    empty_lines = '{"lines": []}'
    empty_blob = "blob_aa000007"
    await _insert_legacy_blob(pg, thread_id, empty_blob, empty_lines)
    empty_result = json.loads(await compactor.read_artifact_blob(empty_blob))
    assert empty_result["total_lines"] == 1
    assert empty_result["content"] == empty_lines

    with pytest.raises(AegisError) as exc:
        await compactor.read_artifact_blob("blob_00000000")
    assert str(exc.value.code) == "ARTIFACT_NOT_FOUND"


async def test_graph_compression_uses_readable_projection_for_blob_and_keeps_artifact_ref(
    pg: Any, redis: Any
) -> None:
    h = await make_harness(pg=pg, redis=redis)
    try:
        fixture = _fetch_logs_fixture()
        original_call_tool = h.caller.call_tool

        async def stub_call_tool(
            domain_id: str, tool_name: str, args: dict[str, Any]
        ) -> dict[str, Any]:
            if tool_name == "fetch_service_logs":
                return copy.deepcopy(fixture)
            return await original_call_tool(domain_id, tool_name, args)

        h.caller.call_tool = stub_call_tool  # type: ignore[method-assign]
        h.llm.script_stream(
            [
                llm_result(
                    "先拉取支付服务最近日志。",
                    tool_calls=[
                        tc(
                            "fetch_service_logs",
                            {"service": "payment-svc", "limit": 250},
                            "call_e_logs",
                        )
                    ],
                ),
                llm_result("日志中定位到 OOM 与上游超时两类错误。"),
            ]
        )
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage5-fix-compaction")
        parsed = await post_chat_stream(
            h,
            domain_id="it_ops",
            message=(
                "拉取 payment-svc 最近日志并定位 ERR_OOM_HEAP_512MB 与 ERR_TIMEOUT_UPSTREAM_504。"
            ),
            thread_id=thread_id,
        )
        await wait_tasks(h)
        events = events_as_pairs(parsed)
        assert_events_contract(events)
        assert_terminal_run_complete(events)
        compact_events = [data for event, data in events if event == "context_compact"]
        assert len(compact_events) == 1
        compact_event = compact_events[0]
        observation = canonical_json(fixture)
        raw_text = fixture["raw_text"]
        compactor = _compactor()
        assert compact_event["tool"] == "fetch_service_logs"
        assert compact_event["raw_tokens"] == compactor.count_tokens(observation)
        assert "lines=274" in compact_event["summary"]
        assert "codes=ERR_OOM_HEAP_512MB=2,ERR_TIMEOUT_UPSTREAM_504=2" in compact_event["summary"]
        assert "BOOT_FIRST_LINE" in compact_event["summary"]
        assert "SHUTDOWN_LAST_LINE" in compact_event["summary"]
        assert compact_event["compressed_tokens"] == compactor.count_tokens(
            compact_event["summary"]
        )
        assert compact_event["compressed_tokens"] < compact_event["raw_tokens"] * 0.25

        row = await pg.fetchrow(
            "SELECT raw_content, summary_text, raw_tokens, compressed_tokens "
            "FROM artifact_blobs WHERE blob_id = $1",
            compact_event["blob_id"],
        )
        assert row["raw_content"] == raw_text
        assert len(row["raw_content"].splitlines()) == 274
        assert row["raw_content"].splitlines()[0] == fixture["first_line"]
        assert row["raw_content"].splitlines()[-1] == fixture["last_line"]
        assert row["summary_text"] == compact_event["summary"]
        assert row["raw_tokens"] == compact_event["raw_tokens"]
        assert row["compressed_tokens"] == compact_event["compressed_tokens"]

        tool_messages = [
            message
            for message in h.llm.stream_calls[-1]["messages"]
            if message.get("role") == "tool" and message.get("name") == "fetch_service_logs"
        ]
        assert len(tool_messages) == 1
        artifact_ref = tool_messages[0]["content"]
        assert artifact_ref == format_artifact_ref(
            blob_id=compact_event["blob_id"],
            tool_name="fetch_service_logs",
            raw_tokens=compact_event["raw_tokens"],
            compressed_tokens=compact_event["compressed_tokens"],
            summary_text=compact_event["summary"],
        )
        assert "\n" not in artifact_ref
        assert "BOOT_FIRST_LINE service=payment-svc starting\n" not in artifact_ref

        succeeded = [
            data
            for event, data in events
            if event == "tool_call"
            and data["tool"] == "fetch_service_logs"
            and data["status"] == "succeeded"
        ]
        assert len(succeeded) == 1
        assert succeeded[0]["result_preview"].startswith("[ARTIFACT_REF ")
        assert "status=200" not in succeeded[0]["result_preview"]
        assert len(succeeded[0]["result_preview"]) <= 301

        trace_row = await pg.fetchrow(
            "SELECT payload_json FROM run_traces WHERE thread_id = $1 "
            "AND event_type = 'context_compact'",
            thread_id,
        )
        assert trace_row is not None
        trace_payload = json.loads(trace_row["payload_json"])
        assert trace_payload["blob_id"] == compact_event["blob_id"]
        assert trace_payload["summary"] == compact_event["summary"]
        assert trace_payload["raw_tokens"] == compact_event["raw_tokens"]
        assert trace_payload["compressed_tokens"] == compact_event["compressed_tokens"]

        state = await graph_state(h, thread_id)
        assert state.values["final_answer"] == "日志中定位到 OOM 与上游超时两类错误。"
    finally:
        await h.cleanup()
