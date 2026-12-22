"""Stage 3 图编排 / SSE 契约 / 持久化 / 轨迹测试（SPEC §1.7、API_SSE §3、SPEC §1.12）。

只使用真实 PostgreSQL、Redis、两套 MCP Server 与真实 AsyncPostgresSaver；
LLM 与 Embedding 用确定性剧本替身（``ScriptedLLM`` / ``FakeEmbedder``）。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest_asyncio
from backend_support import (  # noqa: F401
    Stage3Harness,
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
from conftest import read_events
from langchain_core.messages import AIMessage, ToolMessage

from app.core.graph.state import AgentState


def _it_ops_tool_names() -> list[str]:
    return sorted(
        [
            "fetch_service_logs",
            "get_service_metrics",
            "create_incident_ticket",
            "cancel_incident_ticket",
            "scale_deployment",
            "apply_config_patch",
            "rollback_config_patch",
            "read_artifact_blob",
        ]
    )


@pytest_asyncio.fixture
async def stage3_harness(pg: Any, redis: Any) -> Any:
    h = await make_harness(pg=pg, redis=redis)
    try:
        yield h
    finally:
        await h.cleanup()


class TestAgentState:
    def test_agent_state_fields_exact_spec_7_1(self) -> None:
        expected = [
            "thread_id",
            "domain_id",
            "tx_id",
            "messages",
            "retrieved_memories",
            "retrieved_docs",
            "executed_tools",
            "step_count",
            "saga_failed",
            "rollback_report",
            "final_answer",
        ]
        assert list(AgentState.__annotations__.keys()) == expected


class TestSseContractAndPersistence:
    async def test_simple_turn_emits_strict_sse_events_persists_state_and_traces(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        h.llm.invoke_tokens = (40, 5, 8)
        h.llm.script_stream(
            [
                llm_result(
                    "我先查询支付服务指标。",
                    tool_calls=[
                        tc(
                            "get_service_metrics",
                            {"service": "payment-svc", "window_minutes": 5},
                            "call_metrics_1",
                        )
                    ],
                    prompt=100,
                    cached=20,
                    completion=10,
                ),
                llm_result(
                    "指标显示支付服务延迟偏高，建议排查。",
                    prompt=120,
                    cached=30,
                    completion=12,
                ),
            ]
        )
        h.llm.script_invoke([[]])

        thread_id = h.new_thread_id("stage3-simple")
        parsed = await post_chat_stream(
            h,
            domain_id="it_ops",
            message="支付服务现在怎么样？",
            thread_id=thread_id,
        )
        await wait_tasks(h)

        events = events_as_pairs(parsed)
        names = assert_events_contract(events)
        run_complete = assert_terminal_run_complete(events)

        # 9 种事件名中本条流应出现的基础集合
        assert {
            "session_init",
            "node_update",
            "token_delta",
            "tool_call",
            "ui_block",
            "run_complete",
        } <= set(names)
        assert "run_complete" == names[-1]
        assert set(names) <= {
            "session_init",
            "node_update",
            "token_delta",
            "tool_call",
            "context_compact",
            "hitl_interrupt",
            "saga_rollback",
            "ui_block",
            "run_complete",
        }

        # token_delta 拼接等于模型产出的文本
        deltas = "".join(data["delta"] for event, data in events if event == "token_delta")
        assert "我先查询支付服务指标。" in deltas
        assert "指标显示支付服务延迟偏高，建议排查。" in deltas

        # tool_call 事件：READ 工具 started -> succeeded
        tool_events = [data for event, data in events if event == "tool_call"]
        assert [(e["tool"], e["status"]) for e in tool_events] == [
            ("get_service_metrics", "started"),
            ("get_service_metrics", "succeeded"),
        ]
        assert all(e["risk_level"] == "READ" for e in tool_events)
        assert tool_events[0]["args"] == {"service": "payment-svc", "window_minutes": 5}
        assert tool_events[1]["result_preview"]

        # ui_block：metric_chart
        ui_blocks = [data for event, data in events if event == "ui_block"]
        assert len(ui_blocks) == 1
        assert ui_blocks[0]["block_type"] == "metric_chart"
        assert "payment-svc" in ui_blocks[0]["title"]
        assert isinstance(ui_blocks[0]["payload"], dict) and ui_blocks[0]["payload"]

        # run_complete 的 token/latency 与 trace 汇总一致
        assert run_complete["prompt_tokens"] == 100 + 120 + 40
        assert run_complete["cached_tokens"] == 20 + 30 + 5
        assert run_complete["completion_tokens"] == 10 + 12 + 8

        rows = await pg.fetch(
            """
            SELECT node_name, event_type, checkpoint_id, payload_json, latency_ms,
                   prompt_tokens, cached_tokens, completion_tokens
            FROM run_traces WHERE thread_id = $1 ORDER BY trace_id ASC
            """,
            thread_id,
        )
        assert rows, "run_traces 不应为空"
        assert sum(int(r["prompt_tokens"]) for r in rows) == run_complete["prompt_tokens"]
        assert sum(int(r["cached_tokens"]) for r in rows) == run_complete["cached_tokens"]
        assert sum(int(r["completion_tokens"]) for r in rows) == run_complete["completion_tokens"]
        assert sum(int(r["latency_ms"]) for r in rows) == run_complete["total_latency_ms"]

        event_types = {str(r["event_type"]) for r in rows}
        assert {
            "node_started",
            "node_completed",
            "tool_call",
            "ui_block",
            "run_complete",
        } <= event_types
        nodes_done = {str(r["node_name"]) for r in rows if str(r["event_type"]) == "node_completed"}
        assert {"context_loader", "agent_planner", "tool_executor", "memory_writer"} <= nodes_done

        # checkpoint_id 可关联真实 checkpoint
        checkpoint_ids = {str(r["checkpoint_id"]) for r in rows if r["checkpoint_id"]}
        assert checkpoint_ids, "node trace 应带真实 checkpoint_id"
        for checkpoint_id in checkpoint_ids:
            found = await pg.fetchval(
                "SELECT COUNT(*) FROM langgraph.checkpoints "
                "WHERE thread_id = $1 AND checkpoint_ns = '' AND checkpoint_id = $2",
                thread_id,
                checkpoint_id,
            )
            assert int(found) > 0, (
                f"run_traces.checkpoint_id={checkpoint_id} 在 langgraph.checkpoints 中不存在"
            )

        init_data = events[0][1]
        assert init_data["thread_id"] == thread_id
        assert init_data["domain_id"] == "it_ops"
        tx_id = init_data["tx_id"]

        # trace 中的 run_complete 行 payload 与 SSE 一致
        rc_rows = [r for r in rows if str(r["event_type"]) == "run_complete"]
        assert len(rc_rows) == 1
        rc_payload = json.loads(rc_rows[0]["payload_json"])
        assert rc_payload["tx_id"] == tx_id
        for key in ("prompt_tokens", "cached_tokens", "completion_tokens", "total_latency_ms"):
            assert rc_payload[key] == run_complete[key]

        # 会话与事务状态
        session = await pg.fetchrow("SELECT status FROM sessions WHERE thread_id = $1", thread_id)
        assert session["status"] == "COMPLETED"
        tx = await pg.fetchrow(
            "SELECT status, domain_id FROM saga_transactions WHERE tx_id = $1", uuid.UUID(tx_id)
        )
        assert tx["status"] == "COMMITTED"
        assert tx["domain_id"] == "it_ops"

        # 持久化图状态：11 字段齐全、类型正确
        snapshot = await graph_state(h, thread_id)
        values = snapshot.values
        assert set(values.keys()) == set(AgentState.__annotations__.keys())
        assert values["thread_id"] == thread_id
        assert values["domain_id"] == "it_ops"
        assert values["tx_id"] == tx_id
        assert values["step_count"] == 2
        assert values["saga_failed"] is False
        assert values["rollback_report"] == []
        assert values["executed_tools"] == ["get_service_metrics"]
        assert isinstance(values["retrieved_memories"], list)
        assert isinstance(values["retrieved_docs"], list) and values["retrieved_docs"]
        assert isinstance(values["final_answer"], str)
        assert "指标显示支付服务延迟偏高" in values["final_answer"]
        roles = [type(m).__name__ for m in values["messages"]]
        assert roles == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]

        # 上下文契约：工具名按字母序、静态 system 前缀跨调用逐字节稳定
        calls = h.llm.stream_calls
        assert len(calls) == 2
        assert calls[0]["tools"] == _it_ops_tool_names()
        assert calls[0]["tools"] == sorted(calls[0]["tools"])
        first_system = calls[0]["messages"][0]
        second_system = calls[1]["messages"][0]
        assert first_system["role"] == "system"
        assert first_system["content"] == second_system["content"]
        assert thread_id not in first_system["content"]
        assert "IT 运维排障智能体" in first_system["content"]

    async def test_multi_tool_calls_sequential_compaction_and_trace_api(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        h.llm.script_stream(
            [
                llm_result(
                    "先收集指标与日志。",
                    tool_calls=[
                        tc(
                            "get_service_metrics",
                            {"service": "payment-svc", "window_minutes": 5},
                            "call_multi_1",
                        ),
                        tc(
                            "fetch_service_logs",
                            {"service": "payment-svc", "limit": 300},
                            "call_multi_2",
                        ),
                    ],
                    prompt=100,
                    cached=10,
                    completion=20,
                ),
                llm_result("已汇总指标与压缩后的日志指针。", prompt=150, cached=20, completion=30),
            ]
        )
        h.llm.script_invoke([[]])

        thread_id = h.new_thread_id("stage3-multi")
        parsed = await post_chat_stream(
            h, domain_id="it_ops", message="请同时看指标和日志。", thread_id=thread_id
        )
        await wait_tasks(h)
        events = events_as_pairs(parsed)
        names = assert_events_contract(events)
        assert "context_compact" in names
        assert_terminal_run_complete(events)

        # 工具按 AI 消息中的顺序逐个执行（自环）
        assert h.caller.names() == ["get_service_metrics", "fetch_service_logs"]

        tool_events = [data for event, data in events if event == "tool_call"]
        assert [(e["tool"], e["status"]) for e in tool_events] == [
            ("get_service_metrics", "started"),
            ("get_service_metrics", "succeeded"),
            ("fetch_service_logs", "started"),
            ("fetch_service_logs", "succeeded"),
        ]

        compact_events = [data for event, data in events if event == "context_compact"]
        # 阈值 800 tokens：指标 JSON 与 250+ 行日志都会被压缩为可逆指针
        assert len(compact_events) == 2
        assert [item["tool"] for item in compact_events] == [
            "get_service_metrics",
            "fetch_service_logs",
        ]
        for item in compact_events:
            assert item["raw_tokens"] > 800
            assert item["compressed_tokens"] < item["raw_tokens"]
            assert item["summary"]
        logs_compact = compact_events[1]

        snapshot = await graph_state(h, thread_id)
        values = snapshot.values
        assert values["executed_tools"] == ["get_service_metrics", "fetch_service_logs"]
        tool_messages = [m for m in values["messages"] if isinstance(m, ToolMessage)]
        assert [m.tool_call_id for m in tool_messages] == ["call_multi_1", "call_multi_2"]
        assert [m.name for m in tool_messages] == ["get_service_metrics", "fetch_service_logs"]
        assert "[ARTIFACT_REF " in tool_messages[0].content
        assert "[ARTIFACT_REF " in tool_messages[1].content
        assert compact_events[0]["blob_id"] in tool_messages[0].content
        assert logs_compact["blob_id"] in tool_messages[1].content

        response = await h.client.get(f"/api/v1/threads/{thread_id}/trace")
        assert response.status_code == 200
        trace = response.json()
        assert set(trace.keys()) == {"traces", "saga_tx", "saga_steps", "blobs"}
        assert isinstance(trace["traces"], list) and trace["traces"]
        trace_event_types = {row["event_type"] for row in trace["traces"]}
        assert {
            "node_started",
            "node_completed",
            "tool_call",
            "context_compact",
            "run_complete",
        } <= (trace_event_types)
        assert trace["saga_tx"] is not None
        assert trace["saga_tx"]["thread_id"] == thread_id
        assert trace["saga_tx"]["status"] == "COMMITTED"
        assert trace["saga_tx"]["domain_id"] == "it_ops"
        assert trace["saga_steps"] == []

        assert len(trace["blobs"]) == 2
        blobs_by_id = {blob["blob_id"]: blob for blob in trace["blobs"]}
        assert set(blobs_by_id.keys()) == {item["blob_id"] for item in compact_events}
        blob = blobs_by_id[logs_compact["blob_id"]]
        assert blob["thread_id"] == thread_id
        assert blob["source_tool"] == "fetch_service_logs"
        assert blob["raw_tokens"] == logs_compact["raw_tokens"]
        assert blob["compressed_tokens"] == logs_compact["compressed_tokens"]
        assert blob["summary_text"] == logs_compact["summary"]
        assert "ERR_OOM_HEAP_512MB" in blob["raw_content"]
        assert "ERR_TIMEOUT_UPSTREAM_504" in blob["raw_content"]
        metrics_blob = blobs_by_id[compact_events[0]["blob_id"]]
        assert metrics_blob["source_tool"] == "get_service_metrics"
        assert "ui_block" in metrics_blob["raw_content"]

    async def test_context_loader_bitemporal_as_of_and_docs(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        h.llm.script_stream(
            [
                llm_result("现行阈值是 12.0 MPa。", prompt=10, completion=5),
                llm_result("七天前的阈值是 10.0 MPa。", prompt=10, completion=5),
            ]
        )
        h.llm.script_invoke([[], []])

        question = "3 号井口压力告警阈值是多少？"
        current_thread = h.new_thread_id("stage3-now")
        past_thread = h.new_thread_id("stage3-past")
        as_of_dt = datetime.now(UTC) - timedelta(days=7)
        await post_chat_stream(
            h, domain_id="industrial_scada", message=question, thread_id=current_thread
        )
        await wait_tasks(h)
        await post_chat_stream(
            h,
            domain_id="industrial_scada",
            message=question,
            thread_id=past_thread,
            as_of=as_of_dt.isoformat(),
        )
        await wait_tasks(h)

        assert len(h.llm.stream_calls) == 2
        current_tail = h.llm.stream_calls[0]["messages"][-1]["content"]
        past_tail = h.llm.stream_calls[1]["messages"][-1]["content"]

        # 现行：命中 12.0 + 持久极限 15.0，不含旧的 10.0
        assert "12.0 MPa" in current_tail
        assert "15.0 MPa" in current_tail
        assert "3 号井口安全告警阈值为 10.0 MPa" not in current_tail
        # 7 天前：命中 10.0 + 持久极限 15.0，不含现行 12.0
        assert "3 号井口安全告警阈值为 10.0 MPa" in past_tail
        assert "15.0 MPa" in past_tail
        assert "12.0 MPa" not in past_tail
        # 静态 system 前缀跨 turn 逐字节稳定
        assert (
            h.llm.stream_calls[0]["messages"][0]["content"]
            == h.llm.stream_calls[1]["messages"][0]["content"]
        )

        current_state = (await graph_state(h, current_thread)).values
        past_state = (await graph_state(h, past_thread)).values
        current_contents = {item["content"] for item in current_state["retrieved_memories"]}
        past_contents = {item["content"] for item in past_state["retrieved_memories"]}
        assert "经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa" in current_contents
        assert any("15.0 MPa" in content for content in current_contents)
        assert "3 号井口安全告警阈值为 10.0 MPa" not in current_contents
        assert "3 号井口安全告警阈值为 10.0 MPa" in past_contents
        assert any("15.0 MPa" in content for content in past_contents)
        assert "经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa" not in past_contents
        assert current_state["retrieved_docs"]
        assert any(
            doc["filename"] == "industrial_scada_well_03_overpressure_sop.md"
            for doc in past_state["retrieved_docs"]
        )

        # trace 记录 context_loader 的 as_of 参数（当前为 null，历史为传入时间）
        rows_now = await pg.fetch(
            "SELECT payload_json FROM run_traces WHERE thread_id = $1 "
            "AND node_name = 'context_loader' AND event_type = 'node_completed'",
            current_thread,
        )
        rows_past = await pg.fetch(
            "SELECT payload_json FROM run_traces WHERE thread_id = $1 "
            "AND node_name = 'context_loader' AND event_type = 'node_completed'",
            past_thread,
        )
        assert len(rows_now) == 1 and len(rows_past) == 1
        assert json.loads(rows_now[0]["payload_json"])["as_of"] is None
        stored_as_of = datetime.fromisoformat(json.loads(rows_past[0]["payload_json"])["as_of"])
        assert abs((stored_as_of - as_of_dt).total_seconds()) < 1.0

    async def test_precondition_violation_blocks_before_any_mcp_call(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        h.llm.script_stream(
            [
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "create_incident_ticket",
                            {
                                "service": "payment-svc",
                                "title": "跳过指标直接建工单",
                                "severity": "P2",
                                "summary": "测试护栏",
                            },
                            "call_pre_1",
                        )
                    ],
                ),
                llm_result("前置检查缺失，已按确定性护栏提示补查。", prompt=20, completion=5),
            ]
        )
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage3-precond")
        parsed = await post_chat_stream(
            h, domain_id="it_ops", message="直接创建故障工单", thread_id=thread_id
        )
        await wait_tasks(h)
        events = events_as_pairs(parsed)
        assert_events_contract(events)
        assert_terminal_run_complete(events)

        assert h.caller.calls == [], "前置校验不通过时严禁调用 MCP"
        tool_events = [data for event, data in events if event == "tool_call"]
        assert tool_events[-1]["status"] == "failed"
        assert "PRECONDITION_VIOLATION" in tool_events[-1]["result_preview"]
        assert "get_service_metrics" in tool_events[-1]["result_preview"]

        snapshot = await graph_state(h, thread_id)
        tool_messages = [m for m in snapshot.values["messages"] if isinstance(m, ToolMessage)]
        assert len(tool_messages) == 1
        assert tool_messages[0].content.startswith("PRECONDITION_VIOLATION")
        assert "get_service_metrics" in tool_messages[0].content
        assert snapshot.values["executed_tools"] == []
        assert snapshot.values["saga_failed"] is False

        steps = await pg.fetchval(
            "SELECT COUNT(*) FROM saga_steps WHERE tx_id = "
            "(SELECT tx_id FROM saga_transactions WHERE thread_id = $1)",
            thread_id,
        )
        assert int(steps) == 0
        tx_status = await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE thread_id = $1", thread_id
        )
        assert tx_status == "COMMITTED"


class TestSagaAutoRollback:
    async def test_write_failure_rolls_back_lifo_once_with_real_mcp_and_sse_contract(
        self, stage3_harness: Stage3Harness, pg: Any, redis: Any
    ) -> None:
        h = stage3_harness
        baseline = await h.registry.call_tool(
            "it_ops", "get_service_metrics", {"service": "payment-svc", "window_minutes": 5}
        )
        replicas_before = int(baseline["replicas"])
        h.llm.script_stream(
            [
                llm_result(
                    "先查指标与日志。",
                    tool_calls=[
                        tc(
                            "get_service_metrics",
                            {"service": "payment-svc", "window_minutes": 5},
                            "call_rb_metrics",
                        ),
                        tc(
                            "fetch_service_logs",
                            {"service": "payment-svc", "limit": 300},
                            "call_rb_logs",
                        ),
                    ],
                    prompt=100,
                    cached=20,
                    completion=10,
                ),
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "create_incident_ticket",
                            {
                                "service": "payment-svc",
                                "title": "支付服务延迟劣化",
                                "severity": "P1",
                                "summary": "P95 延迟升高",
                            },
                            "call_rb_ticket",
                        ),
                        tc(
                            "scale_deployment",
                            {"service": "payment-svc", "replicas": replicas_before + 2},
                            "call_rb_scale",
                        ),
                    ],
                    prompt=110,
                    cached=25,
                    completion=11,
                ),
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "apply_config_patch",
                            {"service": "payment-svc", "patch": {}, "simulate_failure": True},
                            "call_rb_patch",
                        )
                    ],
                    prompt=120,
                    cached=30,
                    completion=12,
                ),
                llm_result(
                    "配置补丁失败，已按 LIFO 逆序回滚扩容与工单。",
                    prompt=130,
                    cached=35,
                    completion=13,
                ),
            ]
        )
        h.llm.invoke_tokens = (40, 5, 8)
        h.llm.script_invoke([[]])

        thread_id = h.new_thread_id("stage3-auto-rollback")
        parsed = await post_chat_stream(
            h,
            domain_id="it_ops",
            message="查指标、建工单、扩容并下发配置补丁。",
            thread_id=thread_id,
        )
        await wait_tasks(h)
        events = events_as_pairs(parsed)
        names = assert_events_contract(events)
        run_complete = assert_terminal_run_complete(events)
        assert "saga_rollback" in names and "context_compact" in names
        tx_id = events[0][1]["tx_id"]

        rollback_events = [data for event, data in events if event == "saga_rollback"]
        assert len(rollback_events) == 1
        rollback = rollback_events[0]
        assert rollback["tx_id"] == tx_id
        assert "TOOL_EXECUTION_FAILED" in rollback["reason"]
        assert "apply_config_patch" in rollback["reason"]
        assert rollback["steps"] == [
            {
                "tool": "scale_deployment",
                "compensate_tool": "scale_deployment",
                "status": "COMPENSATED",
            },
            {
                "tool": "create_incident_ticket",
                "compensate_tool": "cancel_incident_ticket",
                "status": "COMPENSATED",
            },
        ]

        # 真实 MCP 调用顺序：apply 按 max_retries=2 共试 3 次，补偿 LIFO 且各一次
        names_called = h.caller.names()
        assert names_called == [
            "get_service_metrics",
            "fetch_service_logs",
            "create_incident_ticket",
            "scale_deployment",
            "apply_config_patch",
            "apply_config_patch",
            "apply_config_patch",
            "scale_deployment",
            "cancel_incident_ticket",
        ], f"MCP 调用顺序不符：{names_called}"
        compensation_calls = h.caller.calls[-2:]
        assert compensation_calls[0][1] == "scale_deployment"
        assert compensation_calls[0][2] == {"service": "payment-svc", "replicas": replicas_before}
        assert compensation_calls[1][1] == "cancel_incident_ticket"
        assert compensation_calls[1][2]["ticket_id"]

        assert h.llm.stream_calls[-1]["has_tools"] is False
        snapshot = await graph_state(h, thread_id)
        assert snapshot.values["saga_failed"] is True
        assert snapshot.values["final_answer"].startswith("配置补丁失败")
        assert [step["tool"] for step in snapshot.values["rollback_report"]] == [
            "scale_deployment",
            "create_incident_ticket",
        ]

        tx_row = await pg.fetchrow(
            "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1",
            uuid.UUID(tx_id),
        )
        assert tx_row["status"] == "ROLLED_BACK"
        assert "apply_config_patch failed after 3 attempts" in tx_row["error_message"]
        step_rows = await pg.fetch(
            "SELECT step_order, tool_name, status, compensate_tool, compensate_args "
            "FROM saga_steps WHERE tx_id = $1 ORDER BY step_order ASC",
            uuid.UUID(tx_id),
        )
        assert [
            (int(r["step_order"]), r["tool_name"], r["status"], r["compensate_tool"])
            for r in step_rows
        ] == [
            (1, "create_incident_ticket", "COMPENSATED", "cancel_incident_ticket"),
            (2, "scale_deployment", "COMPENSATED", "scale_deployment"),
        ]
        assert json.loads(step_rows[1]["compensate_args"]) == {
            "service": "payment-svc",
            "replicas": replicas_before,
        }
        assert (
            await pg.fetchval("SELECT status FROM sessions WHERE thread_id = $1", thread_id)
            == "COMPLETED"
        )

        # 真实外部系统状态已恢复
        restored = await h.registry.call_tool(
            "it_ops", "get_service_metrics", {"service": "payment-svc", "window_minutes": 5}
        )
        assert int(restored["replicas"]) == replicas_before

        # 幂等重入：事务已 ROLLED_BACK，再次回滚不重复补偿、不重复发事件
        calls_before = len(h.caller.calls)
        report = await h.container.saga_coordinator.rollback_transaction(tx_id, reason="QA replay")
        assert report.status == "ROLLED_BACK"
        assert report.reason.startswith("TOOL_EXECUTION_FAILED: apply_config_patch failed")
        assert len(h.caller.calls) == calls_before
        all_events = await read_events(redis, thread_id)
        assert len([1 for event, _ in all_events if event == "saga_rollback"]) == 1

        # token 汇总一致
        assert run_complete["prompt_tokens"] == 100 + 110 + 120 + 130 + 40
        assert run_complete["cached_tokens"] == 20 + 25 + 30 + 35 + 5
        assert run_complete["completion_tokens"] == 10 + 11 + 12 + 13 + 8


class TestMaxAgentSteps:
    async def test_max_steps_forces_final_responder_without_new_tools(
        self, pg: Any, redis: Any
    ) -> None:
        h = await make_harness(max_steps=2, pg=pg, redis=redis)
        try:
            h.llm.script_stream(
                [
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "get_service_metrics",
                                {"service": "payment-svc", "window_minutes": 5},
                                "call_step_1",
                            )
                        ],
                        prompt=10,
                        cached=1,
                        completion=2,
                    ),
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "get_service_metrics",
                                {"service": "payment-svc", "window_minutes": 15},
                                "call_step_2",
                            )
                        ],
                        prompt=11,
                        cached=1,
                        completion=3,
                    ),
                    llm_result(
                        "已达到最大步数上限，基于已有观测给出结论。",
                        prompt=12,
                        cached=2,
                        completion=4,
                    ),
                ]
            )
            h.llm.invoke_tokens = (5, 0, 1)
            h.llm.script_invoke([[]])
            thread_id = h.new_thread_id("stage3-maxsteps")
            parsed = await post_chat_stream(
                h, domain_id="it_ops", message="持续查询指标直到上限", thread_id=thread_id
            )
            await wait_tasks(h)
            events = events_as_pairs(parsed)
            assert_events_contract(events)
            run_complete = assert_terminal_run_complete(events)
            assert "final_responder" in {
                data["node"] for event, data in events if event == "node_update"
            }

            # 只执行了第 1 个工具；超过上限后的工具调用不再执行
            assert h.caller.names() == ["get_service_metrics"]
            snapshot = await graph_state(h, thread_id)
            values = snapshot.values
            assert values["step_count"] == 2
            assert values["executed_tools"] == ["get_service_metrics"]
            assert "步数上限" in (values["final_answer"] or "")

            calls = h.llm.stream_calls
            assert len(calls) == 3
            # 前两次为带工具的 agent_planner，第三次为 final_responder（禁用工具）
            assert calls[0]["has_tools"] is True and calls[1]["has_tools"] is True
            assert calls[2]["has_tools"] is False and calls[2]["tools"] == []
            assert "MAX_AGENT_STEPS=2" in calls[2]["messages"][-1]["content"]
            assert run_complete["prompt_tokens"] == 10 + 11 + 12 + 5
            assert run_complete["completion_tokens"] == 2 + 3 + 4 + 1

            traces = await pg.fetch(
                "SELECT node_name, event_type, payload_json FROM run_traces "
                "WHERE thread_id = $1 AND node_name = 'final_responder' "
                "AND event_type = 'node_completed'",
                thread_id,
            )
            assert len(traces) == 1
            payload = json.loads(traces[0]["payload_json"])
            assert payload["step_limit_reached"] is True
            assert payload["max_steps"] == 2
        finally:
            await h.cleanup()

    async def test_max_steps_aborted_tool_calls_are_answered_for_next_turn(
        self, pg: Any, redis: Any
    ) -> None:
        """两轮对话：MAX_AGENT_STEPS 取消的 tool_calls 必须补 ToolMessage 写入 state。"""
        h = await make_harness(max_steps=2, pg=pg, redis=redis)
        try:
            h.llm.script_stream(
                [
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "get_service_metrics",
                                {"service": "payment-svc", "window_minutes": 5},
                                "call_abort_1",
                            )
                        ],
                    ),
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "get_service_metrics",
                                {"service": "payment-svc", "window_minutes": 15},
                                "call_abort_2",
                            )
                        ],
                    ),
                    llm_result("已达到步数上限，停止调用工具。"),
                    # 第二轮若历史合法时会用到的剧本
                    llm_result("第二轮正常回答。"),
                ]
            )
            h.llm.script_invoke([[], []])
            thread_id = h.new_thread_id("stage3-maxsteps-twoturn")
            first = await post_chat_stream(
                h, domain_id="it_ops", message="第一轮：持续查指标", thread_id=thread_id
            )
            await wait_tasks(h)
            first_events = events_as_pairs(first)
            assert_terminal_run_complete(first_events)

            snapshot = await graph_state(h, thread_id)
            messages = list(snapshot.values["messages"])
            tool_ai: AIMessage | None = None
            tool_ai_index = -1
            for index in range(len(messages) - 1, -1, -1):
                candidate = messages[index]
                if isinstance(candidate, AIMessage) and candidate.tool_calls:
                    tool_ai = candidate
                    tool_ai_index = index
                    break
            assert tool_ai is not None
            answered = {
                m.tool_call_id for m in messages[tool_ai_index + 1 :] if isinstance(m, ToolMessage)
            }
            missing = [c["id"] for c in tool_ai.tool_calls if c["id"] not in answered]
            aborted = [
                m
                for m in messages
                if isinstance(m, ToolMessage) and m.tool_call_id == "call_abort_2"
            ]
            assert len(aborted) == 1, "被取消的 tool_call 应恰有一条 TOOL_CALL_ABORTED 观测"
            assert aborted[0].content.startswith("TOOL_CALL_ABORTED")
            assert aborted[0].name == "get_service_metrics"

            # 第二轮：同一 thread 发新消息
            second = await post_chat_stream(
                h, domain_id="it_ops", message="第二轮：继续分析", thread_id=thread_id
            )
            await wait_tasks(h)
            second_names = [event for _id, event, _data in second]
            second_completed = second_names and second_names[-1] == "run_complete"

            failed_rows = await pg.fetch(
                "SELECT payload_json FROM run_traces WHERE thread_id = $1 "
                "AND event_type = 'run_failed'",
                thread_id,
            )
            failed_errors = [json.loads(r["payload_json"]).get("error") for r in failed_rows]
            session_status = await pg.fetchval(
                "SELECT status FROM sessions WHERE thread_id = $1", thread_id
            )
            assert not missing, (
                "MAX_AGENT_STEPS 强制收敛后 state.messages 缺少被取消 tool_calls 的 ToolMessage："
                f"{missing}（消息角色序列={[type(m).__name__ for m in messages]}）"
            )
            assert second_completed and not failed_rows and session_status == "COMPLETED", (
                "同 thread 第二轮对话失败：second_events="
                f"{second_names}, run_failed={failed_errors}, session={session_status}"
            )
            final_state = await graph_state(h, thread_id)
            assert final_state.values["final_answer"] == "第二轮正常回答。"
            assert len(h.llm.stream_calls) == 4, "第二轮应重新进入 agent_planner 并正常调用一次 LLM"
            assert any(event == "run_complete" for event in second_names), (
                "第二轮 SSE 必须产出终态 run_complete"
            )
        finally:
            await h.cleanup()
