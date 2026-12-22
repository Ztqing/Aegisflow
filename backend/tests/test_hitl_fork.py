"""Stage 3 HITL interrupt 跨重启恢复与 Fork 持久化测试（SPEC §1.7.2、API_SSE §2、API_SSE §3）。"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest_asyncio
from backend_support import (  # noqa: F401
    Stage3Harness,
    assert_events_contract,
    assert_http_error,
    assert_terminal_run_complete,
    events_as_pairs,
    graph_state,
    llm_result,
    make_harness,
    parse_sse_response,
    post_chat_stream,
    read_checkpointer_count,
    tc,
    wait_tasks,
)
from conftest import read_events
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.core.graph.builder import HITL_EXECUTED_MARKER
from app.core.ports import canonical_json


def _industrial_tool_names() -> list[str]:
    return sorted(
        [
            "read_sensor_telemetry",
            "check_safety_interlock",
            "log_inspection_event",
            "delete_inspection_event",
            "set_well_valve_state",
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


class TestHitlResumeAcrossRestart:
    async def test_approve_after_runtime_restart_recovers_from_postgres(
        self, pg: Any, redis: Any
    ) -> None:
        h1 = await make_harness(pg=pg, redis=redis)
        h2: Stage3Harness | None = None
        thread_id = h1.new_thread_id("stage3-hitl-approve")
        try:
            h1.llm.script_stream(
                [
                    llm_result(
                        "先读取井口遥测。",
                        tool_calls=[
                            tc(
                                "read_sensor_telemetry",
                                {"node_id": "well-03", "window_minutes": 5},
                                "call_telemetry",
                            )
                        ],
                        prompt=100,
                        cached=20,
                        completion=10,
                    ),
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "check_safety_interlock",
                                {"node_id": "well-03"},
                                "call_interlock",
                            )
                        ],
                        prompt=110,
                        cached=25,
                        completion=11,
                    ),
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "set_well_valve_state",
                                {
                                    "node_id": "well-03",
                                    "target_state": "CLOSED",
                                    "reason": "3 号井口超压处置",
                                },
                                "call_valve",
                            )
                        ],
                        prompt=120,
                        cached=30,
                        completion=12,
                    ),
                ]
            )
            parsed1 = await post_chat_stream(
                h1,
                domain_id="industrial_scada",
                message="3 号井口压力升高，请检查联锁并申请关阀。",
                thread_id=thread_id,
                client_id=h1.new_client_id("qa-hitl1"),
            )
            await wait_tasks(h1)
            events1 = events_as_pairs(parsed1)
            names1 = assert_events_contract(events1)
            assert names1[0] == "session_init"
            assert names1[-1] == "hitl_interrupt", (
                f"首轮流应以 hitl_interrupt 结束，实际 {names1[-1]}"
            )
            assert "run_complete" not in names1
            intx = events1[0][1]["tx_id"]
            assert events1[0][1]["thread_id"] == thread_id
            hitl_data = events1[-1][1]
            assert hitl_data["tx_id"] == intx
            assert hitl_data["tool"] == "set_well_valve_state"
            assert hitl_data["risk_level"] == "IRREVERSIBLE"
            assert set(hitl_data["impact_diff"].keys()) == {
                "target_entity",
                "current_value",
                "proposed_value",
                "risk_description",
            }
            assert "IRREVERSIBLE" in hitl_data["impact_diff"]["risk_description"]
            assert hitl_data["editable_args"] == {
                "node_id": "well-03",
                "target_state": "CLOSED",
                "reason": "3 号井口超压处置",
            }
            assert h1.caller.names() == ["read_sensor_telemetry", "check_safety_interlock"]

            session_status = await pg.fetchval(
                "SELECT status FROM sessions WHERE thread_id = $1", thread_id
            )
            assert session_status == "INTERRUPTED"
            tx_status = await pg.fetchval(
                "SELECT status FROM saga_transactions WHERE tx_id = $1", uuid.UUID(intx)
            )
            assert tx_status == "RUNNING"
            step_rows = await pg.fetch(
                "SELECT tool_name, status FROM saga_steps WHERE tx_id = $1", uuid.UUID(intx)
            )
            assert [r["tool_name"] for r in step_rows] == []

            snapshot = await graph_state(h1, thread_id)
            assert snapshot.interrupts, "PG checkpointer 中应存在 pending interrupt"
            assert snapshot.values["tx_id"] == intx
            assert snapshot.values["step_count"] == 3
            assert int(await read_checkpointer_count(pg, thread_id)) >= 1

            # 挂起中禁止用 /chat/stream 绕过审批
            bypass = await h1.client.post(
                "/api/v1/chat/stream",
                json={
                    "thread_id": thread_id,
                    "domain_id": "industrial_scada",
                    "message": "绕过审批直接执行",
                },
                headers={"x-client-id": h1.new_client_id("qa-bypass")},
            )
            await assert_http_error(bypass, 409, "THREAD_INTERRUPTED")

            # 丢弃旧运行时对象，模拟进程/容器重启
            await h1.close_resources()
            assert h1.container.tasks == set()
            assert h1.registry is not None and not h1.registry.is_connected("industrial_scada")

            h2 = await make_harness(pg=pg, redis=redis)
            h2.track_thread(thread_id)
            h2.llm.script_stream(
                [
                    llm_result(
                        "阀门已关闭，处置完成。",
                        prompt=130,
                        cached=35,
                        completion=13,
                    )
                ]
            )
            h2.llm.invoke_tokens = (60, 12, 6)
            h2.llm.script_invoke([[]])

            resume_resp = await h2.client.post(
                f"/api/v1/chat/{thread_id}/resume",
                json={"decision": "approve", "edited_args": {}, "reason": "安全科批准"},
                headers={"x-client-id": h2.new_client_id("qa-hitl2")},
            )
            parsed2 = parse_sse_response(resume_resp)
            await wait_tasks(h2)
            events2 = events_as_pairs(parsed2)
            names2 = assert_events_contract(events2)
            run_complete = assert_terminal_run_complete(events2)
            assert "hitl_interrupt" not in names2, "恢复流不应重复发送 hitl_interrupt"
            assert any(event == "token_delta" for event in names2)

            # 新运行时仅调用一次不可逆工具；未重放之前的只读工具
            assert h2.caller.names() == ["set_well_valve_state"]
            assert h2.caller.calls[0][2]["target_state"] == "CLOSED"
            assert h2.caller.results[0]["current_state"] == "CLOSED"
            assert len(h2.llm.stream_calls) == 1
            recovered_messages = h2.llm.stream_calls[0]["messages"]
            assert any(
                m.get("role") == "tool" and m.get("name") == "set_well_valve_state"
                for m in recovered_messages
            ), "新 runtime 的 LLM 历史应包含从 PG checkpoint 恢复的 ToolMessage"
            assert h2.llm.stream_calls[0]["tools"] == _industrial_tool_names()

            # 跨重启 token 汇总：H1 的 3 次 planner + H2 的 1 次 planner + memory_writer
            assert run_complete["prompt_tokens"] == 100 + 110 + 120 + 130 + 60
            assert run_complete["cached_tokens"] == 20 + 25 + 30 + 35 + 12
            assert run_complete["completion_tokens"] == 10 + 11 + 12 + 13 + 6

            rows = await pg.fetch(
                "SELECT latency_ms, prompt_tokens, cached_tokens, completion_tokens "
                "FROM run_traces WHERE thread_id = $1",
                thread_id,
            )
            assert sum(int(r["prompt_tokens"]) for r in rows) == run_complete["prompt_tokens"]
            assert sum(int(r["cached_tokens"]) for r in rows) == run_complete["cached_tokens"]
            assert (
                sum(int(r["completion_tokens"]) for r in rows) == run_complete["completion_tokens"]
            )
            assert sum(int(r["latency_ms"]) for r in rows) == run_complete["total_latency_ms"]

            assert (
                await pg.fetchval("SELECT status FROM sessions WHERE thread_id = $1", thread_id)
                == "COMPLETED"
            )
            tx_row = await pg.fetchrow(
                "SELECT status FROM saga_transactions WHERE tx_id = $1", uuid.UUID(intx)
            )
            assert tx_row["status"] == "COMMITTED"
            steps = await pg.fetch(
                "SELECT tool_name, status, compensate_tool, result_json FROM saga_steps "
                "WHERE tx_id = $1 ORDER BY step_order ASC",
                uuid.UUID(intx),
            )
            assert [(r["tool_name"], r["status"]) for r in steps] == [
                ("set_well_valve_state", "EXECUTED")
            ]
            assert steps[0]["compensate_tool"] is None
            result_json = json.loads(steps[0]["result_json"])
            final_state = await graph_state(h2, thread_id)
            assert final_state.values["final_answer"] == "阀门已关闭，处置完成。"
            assert "current_state" in result_json or "post_state" in result_json

            # 已完成线程再次 resume 应返回 409
            again = await h2.client.post(
                f"/api/v1/chat/{thread_id}/resume",
                json={"decision": "approve"},
                headers={"x-client-id": h2.new_client_id("qa-hitl2-again")},
            )
            await assert_http_error(again, 409, "THREAD_NOT_INTERRUPTED")
        finally:
            if h2 is not None:
                await h2.cleanup()
            await h1.cleanup()

    async def test_reject_after_restart_rolls_back_once_and_commits_report(
        self, pg: Any, redis: Any
    ) -> None:
        h1 = await make_harness(pg=pg, redis=redis)
        h2: Stage3Harness | None = None
        thread_id = h1.new_thread_id("stage3-hitl-reject")
        try:
            h1.llm.script_stream(
                [
                    llm_result(
                        "读取井口遥测。",
                        tool_calls=[
                            tc(
                                "read_sensor_telemetry",
                                {"node_id": "well-03", "window_minutes": 5},
                                "call_r_telemetry",
                            )
                        ],
                        prompt=90,
                        cached=10,
                        completion=9,
                    ),
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "log_inspection_event",
                                {
                                    "node_id": "well-03",
                                    "finding": "3 号井口压力接近设计极限",
                                    "severity": "CRITICAL",
                                },
                                "call_r_log",
                            )
                        ],
                        prompt=95,
                        cached=11,
                        completion=10,
                    ),
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "check_safety_interlock",
                                {"node_id": "well-03"},
                                "call_r_interlock",
                            )
                        ],
                        prompt=100,
                        cached=12,
                        completion=11,
                    ),
                    llm_result(
                        "",
                        tool_calls=[
                            tc(
                                "set_well_valve_state",
                                {
                                    "node_id": "well-03",
                                    "target_state": "CLOSED",
                                    "reason": "超压关阀",
                                },
                                "call_r_valve",
                            )
                        ],
                        prompt=105,
                        cached=13,
                        completion=12,
                    ),
                ]
            )
            parsed1 = await post_chat_stream(
                h1,
                domain_id="industrial_scada",
                message="记录巡检并申请关阀。",
                thread_id=thread_id,
                client_id=h1.new_client_id("qa-reject1"),
            )
            await wait_tasks(h1)
            events1 = events_as_pairs(parsed1)
            names1 = assert_events_contract(events1)
            assert names1[-1] == "hitl_interrupt"
            tx_id = events1[0][1]["tx_id"]
            assert h1.caller.names() == [
                "read_sensor_telemetry",
                "log_inspection_event",
                "check_safety_interlock",
            ]
            pre_steps = await pg.fetch(
                "SELECT tool_name, status, compensate_tool FROM saga_steps WHERE tx_id = $1",
                uuid.UUID(tx_id),
            )
            assert [(r["tool_name"], r["status"]) for r in pre_steps] == [
                ("log_inspection_event", "EXECUTED")
            ]
            assert pre_steps[0]["compensate_tool"] == "delete_inspection_event"

            await h1.close_resources()
            h2 = await make_harness(pg=pg, redis=redis)
            h2.track_thread(thread_id)
            h2.llm.script_stream(
                [llm_result("人工拒绝关阀，已回滚巡检记录。", prompt=110, cached=14, completion=13)]
            )
            h2.llm.invoke_tokens = (70, 7, 14)
            h2.llm.script_invoke([[]])

            resume_resp = await h2.client.post(
                f"/api/v1/chat/{thread_id}/resume",
                json={
                    "decision": "reject",
                    "edited_args": {},
                    "reason": "下游管网承载率 95%，禁止关阀",
                },
                headers={"x-client-id": h2.new_client_id("qa-reject2")},
            )
            parsed2 = parse_sse_response(resume_resp)
            await wait_tasks(h2)
            events2 = events_as_pairs(parsed2)
            assert_events_contract(events2)
            run_complete = assert_terminal_run_complete(events2)

            rollback_events = [data for event, data in events2 if event == "saga_rollback"]
            assert len(rollback_events) == 1, "拒绝回滚应只发布一次 saga_rollback"
            rb = rollback_events[0]
            assert rb["tx_id"] == tx_id
            assert "HITL_REJECTED" in rb["reason"]
            assert "下游管网承载率 95%" in rb["reason"]
            assert rb["steps"] == [
                {
                    "tool": "log_inspection_event",
                    "compensate_tool": "delete_inspection_event",
                    "status": "COMPENSATED",
                }
            ]
            assert h2.caller.names() == ["delete_inspection_event"], (
                "拒绝后只应调用一次补偿工具，且绝不调用被拒绝的不可逆工具"
            )
            assert len(h2.llm.stream_calls) == 1
            assert h2.llm.stream_calls[0]["has_tools"] is False, "saga_failed 后 planner 应禁用工具"
            assert run_complete["prompt_tokens"] == 90 + 95 + 100 + 105 + 110 + 70
            assert run_complete["completion_tokens"] == 9 + 10 + 11 + 12 + 13 + 14

            assert (
                await pg.fetchval("SELECT status FROM sessions WHERE thread_id = $1", thread_id)
                == "COMPLETED"
            )
            tx_row = await pg.fetchrow(
                "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1",
                uuid.UUID(tx_id),
            )
            assert tx_row["status"] == "ROLLED_BACK"
            assert "HITL_REJECTED" in tx_row["error_message"]
            steps = await pg.fetch(
                "SELECT tool_name, status FROM saga_steps WHERE tx_id = $1", uuid.UUID(tx_id)
            )
            assert [(r["tool_name"], r["status"]) for r in steps] == [
                ("log_inspection_event", "COMPENSATED")
            ]

            # 整条 Redis 流（中断 + 恢复）契约合法，saga_rollback 只出现一次
            all_events = await read_events(redis, thread_id)
            assert_events_contract(all_events)
            rollback_all = [data for event, data in all_events if event == "saga_rollback"]
            hitl_all = [data for event, data in all_events if event == "hitl_interrupt"]
            assert len(rollback_all) == 1 and len(hitl_all) == 1

            # 显式幂等重入回滚：不重复补偿、不重复发事件、reason 取库中 error_message
            report = await h2.container.saga_coordinator.rollback_transaction(
                tx_id, reason="QA replay"
            )
            assert report.status == "ROLLED_BACK"
            assert report.reason.startswith("HITL_REJECTED")
            assert h2.caller.names() == ["delete_inspection_event"]
            again_events = await read_events(redis, thread_id)
            assert len([1 for event, _ in again_events if event == "saga_rollback"]) == 1
        finally:
            if h2 is not None:
                await h2.cleanup()
            await h1.cleanup()

    async def test_edit_decision_applies_edited_args_and_commits(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        h.llm.script_stream(
            [
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "read_sensor_telemetry",
                            {"node_id": "well-03", "window_minutes": 5},
                            "call_e_telemetry",
                        )
                    ],
                ),
                llm_result(
                    "",
                    tool_calls=[
                        tc("check_safety_interlock", {"node_id": "well-03"}, "call_e_interlock")
                    ],
                ),
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "set_well_valve_state",
                            {
                                "node_id": "well-03",
                                "target_state": "CLOSED",
                                "reason": "超压处置",
                            },
                            "call_e_valve",
                        )
                    ],
                ),
                llm_result("已按人工修改后的参数执行。", prompt=30, completion=6),
            ]
        )
        h.llm.invoke_tokens = (10, 0, 2)
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage3-hitl-edit")
        first = await post_chat_stream(
            h,
            domain_id="industrial_scada",
            message="请按规程处理 3 号井口。",
            thread_id=thread_id,
        )
        await wait_tasks(h)
        first_events = events_as_pairs(first)
        assert_events_contract(first_events)
        assert first_events[-1][0] == "hitl_interrupt"

        resume = await h.client.post(
            f"/api/v1/chat/{thread_id}/resume",
            json={
                "decision": "edit",
                "edited_args": {"target_state": "THROTTLED_50"},
                "reason": "适度节流而非全关",
            },
            headers={"x-client-id": h.new_client_id("qa-edit")},
        )
        parsed = parse_sse_response(resume)
        await wait_tasks(h)
        events = events_as_pairs(parsed)
        assert_events_contract(events)
        assert_terminal_run_complete(events)

        names = h.caller.names()
        assert names == [
            "read_sensor_telemetry",
            "check_safety_interlock",
            "set_well_valve_state",
        ]
        valve_args = h.caller.calls[-1][2]
        assert valve_args["target_state"] == "THROTTLED_50"
        assert valve_args["node_id"] == "well-03"
        assert valve_args["reason"] == "超压处置"
        assert h.caller.results[-1]["current_state"] == "THROTTLED_50"

        tx_id = first_events[0][1]["tx_id"]
        effective_args = {
            "node_id": "well-03",
            "target_state": "THROTTLED_50",
            "reason": "超压处置",
        }
        valve_events = [
            data
            for event, data in events
            if event == "tool_call" and data["tool"] == "set_well_valve_state"
        ]
        assert [(data["status"], data["args"]) for data in valve_events] == [
            ("started", effective_args),
            ("succeeded", effective_args),
        ]
        assert valve_events[0]["args"] == valve_events[1]["args"]

        row = await pg.fetchrow(
            "SELECT status, args_json, result_json FROM saga_steps WHERE tx_id = $1 "
            "AND tool_name = 'set_well_valve_state'",
            uuid.UUID(tx_id),
        )
        assert row is not None
        assert json.loads(row["args_json"])["target_state"] == "THROTTLED_50"
        assert json.loads(row["args_json"]) == effective_args
        assert json.loads(row["result_json"])["current_state"] == "THROTTLED_50"
        tx_status = await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1", uuid.UUID(tx_id)
        )
        assert tx_status == "COMMITTED"

        # B：run_traces 与 SSE 终态使用同一份人工生效参数
        trace_rows = await pg.fetch(
            "SELECT payload_json FROM run_traces WHERE thread_id = $1 "
            "AND event_type = 'tool_call' ORDER BY trace_id ASC",
            thread_id,
        )
        trace_valve = [
            json.loads(trace_row["payload_json"])
            for trace_row in trace_rows
            if json.loads(trace_row["payload_json"]).get("tool") == "set_well_valve_state"
        ]
        assert [item["status"] for item in trace_valve] == ["started", "succeeded"]
        assert all(item["args"] == effective_args for item in trace_valve)
        assert trace_valve[1]["args"] == json.loads(row["args_json"])

        # B：checkpoint 中的 AIMessage 保留模型原提议，ToolMessage 说明携带生效参数（A）
        final_state = await graph_state(h, thread_id)
        ai_valve_calls = [
            dict(call.get("args") or {})
            for message in final_state.values["messages"]
            if isinstance(message, AIMessage)
            for call in message.tool_calls
            if call.get("name") == "set_well_valve_state"
        ]
        assert len(ai_valve_calls) == 1
        assert ai_valve_calls[0]["target_state"] == "CLOSED"
        tool_messages = [
            message.content
            for message in final_state.values["messages"]
            if isinstance(message, ToolMessage) and message.name == "set_well_valve_state"
        ]
        assert len(tool_messages) == 1
        content = str(tool_messages[0])
        assert content.startswith(HITL_EXECUTED_MARKER)
        assert "decision=edit" in content
        assert "current_state=THROTTLED_50" in content
        assert f"effective_args={canonical_json(effective_args)}" in content
        base_observation = json.loads(content.split("\n\n", 1)[1])
        assert base_observation["current_state"] == "THROTTLED_50"
        assert base_observation["requires_hitl"] is True


class TestFork:
    async def test_fork_clones_checkpoint_chain_and_overrides_persistently(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        h.llm.script_stream(
            [
                llm_result(
                    "先查看支付服务指标。",
                    tool_calls=[
                        tc(
                            "get_service_metrics",
                            {"service": "payment-svc", "window_minutes": 5},
                            "call_fork_1",
                        )
                    ],
                ),
                llm_result("支付服务当前运行平稳。"),
            ]
        )
        h.llm.script_invoke([[]])
        original_message = "请查看支付服务指标。"
        thread_id = h.new_thread_id("stage3-fork-src")
        parsed = await post_chat_stream(
            h, domain_id="it_ops", message=original_message, thread_id=thread_id
        )
        await wait_tasks(h)
        assert_terminal_run_complete(events_as_pairs(parsed))

        trace_row = await pg.fetchrow(
            "SELECT checkpoint_id FROM run_traces WHERE thread_id = $1 "
            "AND node_name = 'tool_executor' AND event_type = 'node_started' "
            "AND checkpoint_id IS NOT NULL ORDER BY trace_id ASC LIMIT 1",
            thread_id,
        )
        assert trace_row is not None
        checkpoint_id = str(trace_row["checkpoint_id"])

        source_before = await graph_state(h, thread_id)
        assert source_before.values["executed_tools"] == ["get_service_metrics"]
        source_ckpt_count = int(await read_checkpointer_count(pg, thread_id))
        source_compare = await pg.fetch(
            "SELECT COUNT(*) AS n FROM langgraph.checkpoints WHERE thread_id = $1", thread_id
        )
        assert int(source_compare[0]["n"]) == source_ckpt_count

        # 父链（递归）用于断言新线程真实复制了完整祖先链
        chain_rows = await pg.fetch(
            """
            WITH RECURSIVE chain AS (
                SELECT checkpoint_ns, checkpoint_id, parent_checkpoint_id
                FROM langgraph.checkpoints
                WHERE thread_id = $1 AND checkpoint_ns = '' AND checkpoint_id = $2
                UNION ALL
                SELECT c.checkpoint_ns, c.checkpoint_id, c.parent_checkpoint_id
                FROM langgraph.checkpoints c
                JOIN chain ch ON c.checkpoint_ns = ch.checkpoint_ns
                    AND c.checkpoint_id = ch.parent_checkpoint_id
                WHERE c.thread_id = $1
            )
            SELECT checkpoint_id FROM chain
            """,
            thread_id,
            checkpoint_id,
        )
        chain_ids = {str(row["checkpoint_id"]) for row in chain_rows}
        assert chain_ids and checkpoint_id in chain_ids

        override_message = "请改用 42 分钟窗口重新分析。"
        fork_resp = await h.client.post(
            f"/api/v1/chat/{thread_id}/fork",
            json={
                "checkpoint_id": checkpoint_id,
                "override_message": override_message,
                "override_args": {"window_minutes": 42},
            },
        )
        assert fork_resp.status_code == 200, fork_resp.text
        fork_body = fork_resp.json()
        assert set(fork_body.keys()) == {"new_thread_id"}
        new_thread_id = str(fork_body["new_thread_id"])
        assert new_thread_id != thread_id
        h.track_thread(new_thread_id)

        new_session = await pg.fetchrow(
            "SELECT domain_id, title, status FROM sessions WHERE thread_id = $1", new_thread_id
        )
        assert new_session is not None
        assert new_session["domain_id"] == "it_ops"
        assert new_session["title"] == f"Fork of {thread_id}"
        assert new_session["status"] == "ACTIVE"

        new_ckpt_rows = await pg.fetch(
            "SELECT checkpoint_id FROM langgraph.checkpoints "
            "WHERE thread_id = $1 AND checkpoint_ns=''",
            new_thread_id,
        )
        new_ckpt_ids = {str(row["checkpoint_id"]) for row in new_ckpt_rows}
        assert len(new_ckpt_ids) > 0
        assert chain_ids <= new_ckpt_ids, "新线程应复制父 checkpoint 递归链"
        blobs_count = await pg.fetchval(
            "SELECT COUNT(*) FROM langgraph.checkpoint_blobs WHERE thread_id = $1", new_thread_id
        )
        assert int(blobs_count) > 0
        writes_count = await pg.fetchval(
            "SELECT COUNT(*) FROM langgraph.checkpoint_writes WHERE thread_id = $1", new_thread_id
        )
        assert int(writes_count) >= 0

        new_state = await graph_state(h, new_thread_id)
        new_messages = list(new_state.values["messages"])
        new_humans = [m for m in new_messages if isinstance(m, HumanMessage)]
        assert new_humans[-1].content == override_message
        new_tool_ai = next(
            m for m in reversed(new_messages) if isinstance(m, AIMessage) and m.tool_calls
        )
        assert new_tool_ai.tool_calls[0]["id"] == "call_fork_1"
        assert new_tool_ai.tool_calls[0]["args"] == {
            "service": "payment-svc",
            "window_minutes": 42,
        }, "override_args 应合并进克隆状态的工具调用参数并持久化"

        # 源线程状态/检查点未被破坏
        source_after = await graph_state(h, thread_id)
        source_messages = list(source_after.values["messages"])
        source_humans = [m for m in source_messages if isinstance(m, HumanMessage)]
        assert source_humans[-1].content == original_message
        source_tool_ai = next(
            m for m in reversed(source_messages) if isinstance(m, AIMessage) and m.tool_calls
        )
        assert source_tool_ai.tool_calls[0]["args"] == {
            "service": "payment-svc",
            "window_minutes": 5,
        }
        assert int(await read_checkpointer_count(pg, thread_id)) == source_ckpt_count

        # 源线程可以继续正常对话，且分叉线程状态保持不变
        h.llm.script_stream([llm_result("源线程第二轮回答正常。")])
        h.llm.script_invoke([[]])
        second = await post_chat_stream(
            h, domain_id="it_ops", message="继续观察。", thread_id=thread_id
        )
        await wait_tasks(h)
        second_events = events_as_pairs(second)
        assert_events_contract(second_events)
        assert_terminal_run_complete(second_events)
        new_state_after = await graph_state(h, new_thread_id)
        assert new_state_after.values["final_answer"] is None
        new_humans_after = [
            m for m in new_state_after.values["messages"] if isinstance(m, HumanMessage)
        ]
        assert new_humans_after[-1].content == override_message

    async def test_fork_unknown_checkpoint_and_unknown_thread_errors(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        h.llm.script_stream([llm_result("直接回答，不调用工具。")])
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage3-fork-err")
        parsed = await post_chat_stream(h, domain_id="it_ops", message="你好", thread_id=thread_id)
        await wait_tasks(h)
        assert_terminal_run_complete(events_as_pairs(parsed))

        source_ckpts = int(await read_checkpointer_count(pg, thread_id))
        sessions_before = int(
            await pg.fetchval(
                "SELECT COUNT(*) FROM sessions WHERE title = $1", f"Fork of {thread_id}"
            )
        )
        assert sessions_before == 0

        resp1 = await h.client.post(
            f"/api/v1/chat/{thread_id}/fork", json={"checkpoint_id": "no-such-checkpoint"}
        )
        await assert_http_error(resp1, 404, "CHECKPOINT_NOT_FOUND")

        resp2 = await h.client.post(f"/api/v1/chat/{thread_id}/fork", json={"checkpoint_id": "  "})
        await assert_http_error(resp2, 400, "INVALID_ARGUMENTS")

        resp3 = await h.client.post(
            "/api/v1/chat/no-such-thread-xyz/fork", json={"checkpoint_id": "whatever"}
        )
        await assert_http_error(resp3, 404, "THREAD_NOT_FOUND")

        assert int(await read_checkpointer_count(pg, thread_id)) == source_ckpts
        assert (
            int(
                await pg.fetchval(
                    "SELECT COUNT(*) FROM sessions WHERE title = $1", f"Fork of {thread_id}"
                )
            )
            == 0
        )

    async def test_fork_invalid_override_args_returns_400_and_cleans_partial_thread(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        """Fork 覆盖失败时清理 SQL 也必须定位 langgraph schema，且保留原始 400 错误。"""
        h = stage3_harness
        h.llm.script_stream([llm_result("直接回答，不调用工具。")])
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage3-fork-override-err")
        parsed = await post_chat_stream(h, domain_id="it_ops", message="你好", thread_id=thread_id)
        await wait_tasks(h)
        assert_terminal_run_complete(events_as_pairs(parsed))
        row = await pg.fetchrow(
            "SELECT checkpoint_id FROM run_traces WHERE thread_id = $1 "
            "AND checkpoint_id IS NOT NULL ORDER BY trace_id DESC LIMIT 1",
            thread_id,
        )
        assert row is not None
        checkpoint_id = str(row["checkpoint_id"])

        before_fork_threads = {
            str(r["thread_id"])
            for r in await pg.fetch(
                "SELECT DISTINCT thread_id FROM langgraph.checkpoints WHERE thread_id LIKE 'fork-%'"
            )
        }
        before_fork_blob_threads = {
            str(r["thread_id"])
            for r in await pg.fetch(
                "SELECT DISTINCT thread_id FROM langgraph.checkpoint_blobs "
                "WHERE thread_id LIKE 'fork-%'"
            )
        }
        before_fork_write_threads = {
            str(r["thread_id"])
            for r in await pg.fetch(
                "SELECT DISTINCT thread_id FROM langgraph.checkpoint_writes "
                "WHERE thread_id LIKE 'fork-%'"
            )
        }

        resp = await h.client.post(
            f"/api/v1/chat/{thread_id}/fork",
            json={"checkpoint_id": checkpoint_id, "override_args": {"window_minutes": 42}},
        )
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001 - 仅用于失败信息收集
            body = {"raw": resp.text}
        title = f"Fork of {thread_id}"[:255]
        orphan_rows = await pg.fetch(
            "SELECT thread_id FROM sessions WHERE title = $1 AND thread_id LIKE 'fork-%'", title
        )
        orphan_ids = [str(r["thread_id"]) for r in orphan_rows]
        orphan_ckpt_total = 0
        for orphan_id in orphan_ids:
            orphan_ckpt_total += int(await read_checkpointer_count(pg, orphan_id))
            h.track_thread(orphan_id)

        assert resp.status_code == 400 and body.get("code") == "INVALID_ARGUMENTS", (
            "期望 400 INVALID_ARGUMENTS 且无半成品分叉线程；实际 "
            f"status={resp.status_code}, body={body}, orphan_sessions={orphan_ids}, "
            f"orphan_checkpoints={orphan_ckpt_total}"
        )
        assert not orphan_ids and orphan_ckpt_total == 0, (
            f"Fork 覆盖失败后遗留半成品线程：sessions={orphan_ids}, checkpoints={orphan_ckpt_total}"
        )
        assert "override_args requires a tool call" in str(body.get("message", "")), (
            f"Fork 清理不得掩盖原始 400 错误信息：{body}"
        )
        after_fork_threads = {
            str(r["thread_id"])
            for r in await pg.fetch(
                "SELECT DISTINCT thread_id FROM langgraph.checkpoints WHERE thread_id LIKE 'fork-%'"
            )
        }
        after_fork_blob_threads = {
            str(r["thread_id"])
            for r in await pg.fetch(
                "SELECT DISTINCT thread_id FROM langgraph.checkpoint_blobs "
                "WHERE thread_id LIKE 'fork-%'"
            )
        }
        after_fork_write_threads = {
            str(r["thread_id"])
            for r in await pg.fetch(
                "SELECT DISTINCT thread_id FROM langgraph.checkpoint_writes "
                "WHERE thread_id LIKE 'fork-%'"
            )
        }
        assert after_fork_threads == before_fork_threads, "清理后残留 fork checkpoints"
        assert after_fork_blob_threads == before_fork_blob_threads, (
            "清理后残留 fork checkpoint_blobs"
        )
        assert after_fork_write_threads == before_fork_write_threads, (
            "清理后残留 fork checkpoint_writes"
        )
