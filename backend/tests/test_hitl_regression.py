"""Stage 5 缺陷 A/B 确定性回归：HITL 执行语义与生效参数 single source of truth。

只使用真实 PostgreSQL、Redis、两套 MCP 目录与真实 AsyncPostgresSaver；
LLM/Embedding 用确定性剧本替身，阀门/普通工具返回由 stub MCP caller 注入，
避免测试依赖真实 LLM 措辞或改写模拟设备状态。
"""

from __future__ import annotations

import copy
import json
import logging
import uuid
from typing import Any

import pytest
import pytest_asyncio
from backend_support import (  # noqa: F401
    Stage3Harness,
    assert_events_contract,
    assert_terminal_run_complete,
    events_as_pairs,
    graph_state,
    llm_result,
    make_harness,
    parse_sse_response,
    post_chat_stream,
    tc,
    wait_tasks,
)
from langchain_core.messages import AIMessage, ToolMessage

from app.core.graph.builder import (
    HITL_EXECUTED_MARKER,
    _strip_runtime_notice,
    build_hitl_executed_notice,
)
from app.core.ports import canonical_json
from app.core.saga.coordinator import (
    HitlDecision,
    HitlResolution,
    ToolOutcome,
    ToolStatus,
)
from app.core.saga.policy import RiskLevel, get_tool_policy

VALVE_TOOL = "set_well_valve_state"
VALVE_PROPOSED_ARGS = {
    "node_id": "well-03",
    "target_state": "CLOSED",
    "reason": "3 号井口超压处置",
}
VALVE_EFFECTIVE_ARGS = {
    "node_id": "well-03",
    "target_state": "THROTTLED_50",
    "reason": "3 号井口超压处置",
}


def _valve_policy() -> Any:
    return get_tool_policy("industrial_scada", VALVE_TOOL)


def _valve_result(target_state: str = "CLOSED") -> dict[str, Any]:
    """模拟真实 MCP 执行成功返回：固定携带 requires_hitl/risk_level/impact_diff 静态元数据。"""
    return {
        "node_id": "well-03",
        "target_state": target_state,
        "previous_state": "OPEN",
        "current_state": target_state,
        "post_state": target_state,
        "executed_at": "2026-12-17T08:00:00Z",
        "requires_hitl": True,
        "risk_level": "IRREVERSIBLE",
        "compensate_tool": None,
        "impact_diff": {
            "target_entity": "well-03",
            "current_value": "OPEN",
            "proposed_value": {"target_state": target_state},
            "risk_description": "IRREVERSIBLE: requires human approval",
        },
    }


def _make_outcome(
    *,
    status: ToolStatus = ToolStatus.SUCCEEDED,
    result: dict[str, Any] | None = None,
    effective_args: dict[str, Any] | None = None,
    resolution: HitlResolution | None = None,
    tool_name: str = VALVE_TOOL,
) -> ToolOutcome:
    return ToolOutcome(
        tx_id=str(uuid.uuid4()),
        tool_name=tool_name,
        status=status,
        result=result,
        effective_args=effective_args,
        hitl_resolution=resolution,
    )


@pytest_asyncio.fixture
async def stage5_harness(pg: Any, redis: Any) -> Any:
    h = await make_harness(pg=pg, redis=redis)
    try:
        yield h
    finally:
        await h.cleanup()


def _install_valve_stub(h: Stage3Harness, *, fail: bool = False) -> dict[str, Any]:
    """拦截阀门工具（可模拟失败），其余工具仍走真实 MCP 记录器。"""
    original_call_tool = h.caller.call_tool
    state: dict[str, Any] = {"calls": []}

    async def stub_call_tool(
        domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if tool_name == "read_sensor_telemetry":
            state["calls"].append({"tool": tool_name, "args": copy.deepcopy(dict(args))})
            return {
                "node_id": str(args.get("node_id") or "well-03"),
                "pressure_max": 12.73,
                "window_minutes": int(args.get("window_minutes") or 5),
            }
        if tool_name == "check_safety_interlock":
            state["calls"].append({"tool": tool_name, "args": copy.deepcopy(dict(args))})
            return {"node_id": str(args.get("node_id") or "well-03"), "interlock_ok": True}
        if tool_name != VALVE_TOOL:
            return await original_call_tool(domain_id, tool_name, args)
        state["valve_calls"].append(copy.deepcopy(dict(args)))
        if fail:
            raise RuntimeError("stub valve mcp failure")
        target_state = str(args.get("target_state") or "CLOSED")
        return _valve_result(target_state)

    h.caller.call_tool = stub_call_tool  # type: ignore[method-assign]
    state["valve_calls"] = []
    return state


def _install_generic_stub(h: Stage3Harness, results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """所有工具都走确定性 stub（用于普通 READ/WRITE 负向断言，不触碰真实 MCP 状态）。"""
    original_call_tool = h.caller.call_tool
    state: dict[str, Any] = {"calls": []}

    async def stub_call_tool(
        domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        if tool_name not in results:
            return await original_call_tool(domain_id, tool_name, args)
        state["calls"].append((domain_id, tool_name, copy.deepcopy(dict(args))))
        return copy.deepcopy(results[tool_name])

    h.caller.call_tool = stub_call_tool  # type: ignore[method-assign]
    return state


def _script_hitl_flow(h: Stage3Harness, final_answer: str) -> None:
    h.llm.script_stream(
        [
            llm_result(
                "先读取井口遥测。",
                tool_calls=[
                    tc(
                        "read_sensor_telemetry",
                        {"node_id": "well-03", "window_minutes": 5},
                        "call_fix_telemetry",
                    )
                ],
                prompt=100,
                cached=20,
                completion=10,
            ),
            llm_result(
                "",
                tool_calls=[
                    tc("check_safety_interlock", {"node_id": "well-03"}, "call_fix_interlock")
                ],
                prompt=110,
                cached=25,
                completion=11,
            ),
            llm_result(
                "",
                tool_calls=[tc(VALVE_TOOL, dict(VALVE_PROPOSED_ARGS), "call_fix_valve")],
                prompt=120,
                cached=30,
                completion=12,
            ),
            llm_result(final_answer, prompt=130, cached=35, completion=13),
        ]
    )
    h.llm.invoke_tokens = (40, 5, 8)
    h.llm.script_invoke([[]])


async def _start_hitl_turn(h: Stage3Harness, thread_id: str) -> list[tuple[str, Any]]:
    parsed = await post_chat_stream(
        h,
        domain_id="industrial_scada",
        message="3 号井口压力升高，请检查联锁并申请关阀。",
        thread_id=thread_id,
    )
    await wait_tasks(h)
    events = events_as_pairs(parsed)
    assert_events_contract(events)
    assert events[-1][0] == "hitl_interrupt"
    return events


async def _resume(
    h: Stage3Harness, thread_id: str, payload: dict[str, Any]
) -> list[tuple[str, Any]]:
    response = await h.client.post(
        f"/api/v1/chat/{thread_id}/resume",
        json=payload,
        headers={"x-client-id": h.new_client_id("stage5-fix")},
    )
    assert response.status_code == 200, response.text
    parsed = parse_sse_response(response)
    await wait_tasks(h)
    events = events_as_pairs(parsed)
    assert_events_contract(events)
    return events


def _tool_events(events: list[tuple[str, Any]], tool: str) -> list[dict[str, Any]]:
    return [data for event, data in events if event == "tool_call" and data["tool"] == tool]


def _checkpoint_tool_messages(state_values: dict[str, Any], tool_name: str) -> list[str]:
    return [
        message.content if isinstance(message.content, str) else str(message.content)
        for message in state_values["messages"]
        if isinstance(message, ToolMessage) and message.name == tool_name
    ]


def _checkpoint_ai_tool_calls(state_values: dict[str, Any], tool_name: str) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for message in state_values["messages"]:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                if call.get("name") == tool_name:
                    calls.append(dict(call.get("args") or {}))
    return calls


async def _trace_tool_rows(pg: Any, thread_id: str, tool_name: str) -> list[dict[str, Any]]:
    rows = await pg.fetch(
        "SELECT payload_json FROM run_traces WHERE thread_id = $1 "
        "AND event_type = 'tool_call' ORDER BY trace_id ASC",
        thread_id,
    )
    payloads = [json.loads(row["payload_json"]) for row in rows]
    return [payload for payload in payloads if payload.get("tool") == tool_name]


# ============================================================ 纯函数：HitlDecision.effective_args


class TestHitlDecisionEffectiveArgs:
    def test_approve_and_reject_equal_original_without_mutation(self) -> None:
        original = dict(VALVE_PROPOSED_ARGS)
        for decision in ("approve", "reject"):
            parsed = HitlDecision(decision=decision)
            effective = parsed.effective_args(original)
            assert effective == VALVE_PROPOSED_ARGS
            assert effective is not original
            assert original == VALVE_PROPOSED_ARGS

    def test_edit_shallow_merges_and_preserves_untouched_keys(self) -> None:
        original = dict(VALVE_PROPOSED_ARGS)
        parsed = HitlDecision(
            decision="edit", edited_args={"target_state": "THROTTLED_50", "extra": 1}
        )
        effective = parsed.effective_args(original)
        assert effective == {
            "node_id": "well-03",
            "target_state": "THROTTLED_50",
            "reason": "3 号井口超压处置",
            "extra": 1,
        }
        assert original == VALVE_PROPOSED_ARGS
        assert parsed.edited_args == {"target_state": "THROTTLED_50", "extra": 1}


# ==================================================================== 纯函数：运行时结果说明


class TestHitlExecutedNoticePure:
    def test_approve_success_contains_marker_semantics_state_and_args(self) -> None:
        result = _valve_result("CLOSED")
        outcome = _make_outcome(
            result=result,
            effective_args=dict(VALVE_PROPOSED_ARGS),
            resolution=HitlResolution(decision="approve"),
        )
        notice = build_hitl_executed_notice(VALVE_TOOL, outcome, _valve_policy())
        assert notice.startswith(HITL_EXECUTED_MARKER)
        assert "decision=approve" in notice
        assert f"tool={VALVE_TOOL}" in notice
        assert "人工审批已生效" in notice
        assert "工具已实际执行成功" in notice
        assert "current_state=CLOSED" in notice
        assert "previous_state=OPEN" in notice
        assert "executed_at=2026-12-17T08:00:00Z" in notice
        assert f"effective_args={canonical_json(VALVE_PROPOSED_ARGS)}" in notice
        assert "requires_hitl" in notice
        assert "静态审批元数据" in notice
        assert "不得再次调用同一工具或再次请求人工审批" in notice
        assert "\n" not in notice

    def test_edit_success_carries_effective_args_and_decision(self) -> None:
        result = _valve_result("THROTTLED_50")
        outcome = _make_outcome(
            result=result,
            effective_args=dict(VALVE_EFFECTIVE_ARGS),
            resolution=HitlResolution(
                decision="edit", edited_args={"target_state": "THROTTLED_50"}
            ),
        )
        notice = build_hitl_executed_notice(VALVE_TOOL, outcome, _valve_policy())
        assert notice.startswith(HITL_EXECUTED_MARKER)
        assert "decision=edit" in notice
        assert "current_state=THROTTLED_50" in notice
        assert f"effective_args={canonical_json(VALVE_EFFECTIVE_ARGS)}" in notice
        assert '"target_state": "THROTTLED_50"' in notice

    def test_failed_with_resolution_has_no_notice(self) -> None:
        outcome = _make_outcome(
            status=ToolStatus.FAILED,
            result=_valve_result("THROTTLED_50"),
            effective_args=dict(VALVE_EFFECTIVE_ARGS),
            resolution=HitlResolution(
                decision="edit", edited_args={"target_state": "THROTTLED_50"}
            ),
        )
        assert build_hitl_executed_notice(VALVE_TOOL, outcome, _valve_policy()) == ""

    def test_reject_or_plain_success_without_resolution_has_no_notice(self) -> None:
        outcome = _make_outcome(
            status=ToolStatus.SUCCEEDED,
            result=_valve_result("CLOSED"),
            effective_args=dict(VALVE_PROPOSED_ARGS),
            resolution=None,
        )
        assert build_hitl_executed_notice(VALVE_TOOL, outcome, _valve_policy()) == ""

    def test_result_requires_hitl_flag_is_not_used_as_decision_source(self) -> None:
        result_without_flag = _valve_result("CLOSED")
        result_without_flag["requires_hitl"] = False
        without_resolution = _make_outcome(
            result=result_without_flag,
            effective_args=dict(VALVE_PROPOSED_ARGS),
            resolution=None,
        )
        assert build_hitl_executed_notice(VALVE_TOOL, without_resolution, _valve_policy()) == ""
        with_resolution = _make_outcome(
            result=result_without_flag,
            effective_args=dict(VALVE_PROPOSED_ARGS),
            resolution=HitlResolution(decision="approve"),
        )
        assert build_hitl_executed_notice(VALVE_TOOL, with_resolution, _valve_policy()).startswith(
            HITL_EXECUTED_MARKER
        )

    def test_non_irreversible_policy_has_no_notice(self) -> None:
        for domain_id, tool_name in (
            ("it_ops", "get_service_metrics"),
            ("industrial_scada", "log_inspection_event"),
        ):
            policy = get_tool_policy(domain_id, tool_name)
            assert policy.risk_level is not RiskLevel.IRREVERSIBLE
            outcome = _make_outcome(
                result={"ok": True},
                effective_args={},
                resolution=HitlResolution(decision="approve"),
                tool_name=tool_name,
            )
            assert build_hitl_executed_notice(tool_name, outcome, policy) == ""

    def test_missing_current_state_falls_back_to_state_payload_or_unknown(self) -> None:
        fallback_result = _valve_result("CLOSED")
        fallback_result.pop("current_state")
        fallback_result["valve_state"] = "THROTTLED_50"
        outcome = _make_outcome(
            result=fallback_result,
            effective_args=dict(VALVE_PROPOSED_ARGS),
            resolution=HitlResolution(decision="approve"),
        )
        notice = build_hitl_executed_notice(VALVE_TOOL, outcome, _valve_policy())
        assert "current_state=THROTTLED_50" in notice
        empty_outcome = _make_outcome(
            result={},
            effective_args=dict(VALVE_PROPOSED_ARGS),
            resolution=HitlResolution(decision="approve"),
        )
        empty_notice = build_hitl_executed_notice(VALVE_TOOL, empty_outcome, _valve_policy())
        assert empty_notice.startswith(HITL_EXECUTED_MARKER)
        assert "current_state=unknown" in empty_notice
        assert "previous_state=" not in empty_notice
        assert "executed_at=" not in empty_notice
        assert f"effective_args={canonical_json(VALVE_PROPOSED_ARGS)}" in empty_notice

    def test_strip_runtime_notice_restores_observation_and_artifact_ref(self) -> None:
        base = canonical_json(_valve_result("CLOSED"))
        notice = build_hitl_executed_notice(
            VALVE_TOOL,
            _make_outcome(
                result=_valve_result("CLOSED"),
                effective_args=dict(VALVE_PROPOSED_ARGS),
                resolution=HitlResolution(decision="approve"),
            ),
            _valve_policy(),
        )
        assert _strip_runtime_notice(f"{notice}\n\n{base}") == base
        artifact_ref = '[ARTIFACT_REF id="blob_deadbeef" tool="x"]'
        assert _strip_runtime_notice(f"{notice}\n\n{artifact_ref}") == artifact_ref
        assert _strip_runtime_notice(base) == base
        assert _strip_runtime_notice(notice) == ""
        assert _strip_runtime_notice(f"prefix {HITL_EXECUTED_MARKER}") == (
            f"prefix {HITL_EXECUTED_MARKER}"
        )


# ============================================================================ 图集成：A + B


class TestHitlExecutedGraphIntegration:
    async def test_approve_success_injects_notice_keeps_raw_result_and_original_args(
        self, stage5_harness: Stage3Harness, pg: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        h = stage5_harness
        valve_stub = _install_valve_stub(h)
        _script_hitl_flow(h, "已按人工审批关闭 3 号井口阀门。")
        thread_id = h.new_thread_id("stage5-fix-approve")
        first_events = await _start_hitl_turn(h, thread_id)
        assert first_events[-1][1]["editable_args"] == VALVE_PROPOSED_ARGS
        before_state = await graph_state(h, thread_id)
        assert _checkpoint_tool_messages(before_state.values, VALVE_TOOL) == []

        with caplog.at_level(logging.INFO, logger="app.core.graph.builder"):
            events = await _resume(
                h,
                thread_id,
                {"decision": "approve", "edited_args": {}, "reason": "安全科批准"},
            )
        assert_terminal_run_complete(events)
        assert [d["status"] for d in _tool_events(events, VALVE_TOOL)] == [
            "started",
            "succeeded",
        ]
        for data in _tool_events(events, VALVE_TOOL):
            assert data["args"] == VALVE_PROPOSED_ARGS
            assert HITL_EXECUTED_MARKER not in data["result_preview"]
        assert valve_stub["valve_calls"] == [VALVE_PROPOSED_ARGS]

        state = await graph_state(h, thread_id)
        messages = _checkpoint_tool_messages(state.values, VALVE_TOOL)
        assert len(messages) == 1
        content = messages[0]
        assert content.startswith(HITL_EXECUTED_MARKER)
        assert "decision=approve" in content
        assert "人工审批已生效" in content
        assert "工具已实际执行成功" in content
        assert "current_state=CLOSED" in content
        assert f"effective_args={canonical_json(VALVE_PROPOSED_ARGS)}" in content
        assert json.loads(_strip_runtime_notice(content)) == _valve_result("CLOSED")

        next_planner_messages = h.llm.stream_calls[-1]["messages"]
        next_tool_messages = [
            m
            for m in next_planner_messages
            if m.get("role") == "tool" and m.get("name") == VALVE_TOOL
        ]
        assert len(next_tool_messages) == 1
        assert next_tool_messages[0]["content"] == content

        memory_prompt = h.llm.invoke_calls[-1]["messages"][-1]["content"]
        marker_pos = memory_prompt.index(HITL_EXECUTED_MARKER)
        tool_label_pos = memory_prompt.index("工具结果（set_well_valve_state，写操作结果）：")
        assert tool_label_pos < marker_pos
        assert marker_pos - tool_label_pos < 800
        assert f"effective_args={canonical_json(VALVE_PROPOSED_ARGS)}" in memory_prompt

        records = [r for r in caplog.records if r.getMessage() == "hitl_approved_executed"]
        assert len(records) == 1
        assert records[0].decision == "approve"  # type: ignore[attr-defined]
        assert records[0].tool == VALVE_TOOL  # type: ignore[attr-defined]
        assert records[0].effective_args == VALVE_PROPOSED_ARGS  # type: ignore[attr-defined]
        assert records[0].thread_id == thread_id  # type: ignore[attr-defined]

        tx_id = first_events[0][1]["tx_id"]
        step = await pg.fetchrow(
            "SELECT args_json, result_json FROM saga_steps WHERE tx_id = $1 "
            "AND tool_name = 'set_well_valve_state'",
            uuid.UUID(tx_id),
        )
        assert json.loads(step["args_json"]) == VALVE_PROPOSED_ARGS
        assert json.loads(step["result_json"]) == _valve_result("CLOSED")

        trace_rows = await _trace_tool_rows(pg, thread_id, VALVE_TOOL)
        assert [row["status"] for row in trace_rows] == ["started", "succeeded"]
        for row in trace_rows:
            assert set(row.keys()) == {
                "tool",
                "risk_level",
                "args",
                "status",
                "result_preview",
                "tx_id",
            }
            assert row["args"] == VALVE_PROPOSED_ARGS
            assert HITL_EXECUTED_MARKER not in row["result_preview"]
        all_event_types = await pg.fetch(
            "SELECT DISTINCT event_type FROM run_traces WHERE thread_id = $1", thread_id
        )
        assert "hitl_approved_executed" not in {row["event_type"] for row in all_event_types}

        trace_api = await h.client.get(f"/api/v1/threads/{thread_id}/trace")
        assert trace_api.status_code == 200
        body = trace_api.json()
        api_valve = [
            t
            for t in body["traces"]
            if t["event_type"] == "tool_call" and t["payload"].get("tool") == VALVE_TOOL
        ]
        assert [t["payload"]["status"] for t in api_valve] == ["started", "succeeded"]
        assert all(t["payload"]["args"] == VALVE_PROPOSED_ARGS for t in api_valve)
        assert body["saga_tx"]["status"] == "COMMITTED"
        assert body["saga_steps"][0]["args"] == VALVE_PROPOSED_ARGS

    async def test_edit_success_uses_effective_args_on_all_outlets_and_preserves_proposal(
        self, stage5_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage5_harness
        valve_stub = _install_valve_stub(h)
        _script_hitl_flow(h, "已按人工修改后的参数节流执行。")
        thread_id = h.new_thread_id("stage5-fix-edit")
        first_events = await _start_hitl_turn(h, thread_id)
        tx_id = first_events[0][1]["tx_id"]
        assert first_events[-1][1]["editable_args"] == VALVE_PROPOSED_ARGS

        events = await _resume(
            h,
            thread_id,
            {
                "decision": "edit",
                "edited_args": {"target_state": "THROTTLED_50"},
                "reason": "适度节流而非全关",
            },
        )
        assert_terminal_run_complete(events)
        valve_events = _tool_events(events, VALVE_TOOL)
        assert [(d["status"], d["args"]) for d in valve_events] == [
            ("started", VALVE_EFFECTIVE_ARGS),
            ("succeeded", VALVE_EFFECTIVE_ARGS),
        ]
        assert valve_events[0]["args"] == valve_events[1]["args"]
        assert valve_events[1]["args"]["target_state"] == "THROTTLED_50"
        assert valve_events[1]["args"]["node_id"] == "well-03"
        assert valve_events[1]["args"]["reason"] == "3 号井口超压处置"
        assert HITL_EXECUTED_MARKER not in valve_events[1]["result_preview"]
        assert valve_stub["valve_calls"] == [VALVE_EFFECTIVE_ARGS]

        # 模型原提议保留在 checkpoint 的 AIMessage.tool_calls 与审批事件 editable_args
        state = await graph_state(h, thread_id)
        ai_calls = _checkpoint_ai_tool_calls(state.values, VALVE_TOOL)
        assert len(ai_calls) == 1
        assert ai_calls[0]["target_state"] == "CLOSED"
        assert ai_calls[0] == VALVE_PROPOSED_ARGS
        messages = _checkpoint_tool_messages(state.values, VALVE_TOOL)
        assert len(messages) == 1
        content = messages[0]
        assert content.startswith(HITL_EXECUTED_MARKER)
        assert "decision=edit" in content
        assert "current_state=THROTTLED_50" in content
        assert f"effective_args={canonical_json(VALVE_EFFECTIVE_ARGS)}" in content
        assert json.loads(_strip_runtime_notice(content)) == _valve_result("THROTTLED_50")
        next_tool_messages = [
            m
            for m in h.llm.stream_calls[-1]["messages"]
            if m.get("role") == "tool" and m.get("name") == VALVE_TOOL
        ]
        assert next_tool_messages[0]["content"] == content
        memory_prompt = h.llm.invoke_calls[-1]["messages"][-1]["content"]
        assert HITL_EXECUTED_MARKER in memory_prompt
        assert "effective_args=" in memory_prompt
        assert "THROTTLED_50" in memory_prompt

        step = await pg.fetchrow(
            "SELECT args_json, result_json FROM saga_steps WHERE tx_id = $1 "
            "AND tool_name = 'set_well_valve_state'",
            uuid.UUID(tx_id),
        )
        step_args = json.loads(step["args_json"])
        step_result = json.loads(step["result_json"])
        assert step_args == VALVE_EFFECTIVE_ARGS
        assert step_result == _valve_result("THROTTLED_50")
        assert step_args["target_state"] == "THROTTLED_50"

        trace_rows = await _trace_tool_rows(pg, thread_id, VALVE_TOOL)
        assert [row["status"] for row in trace_rows] == ["started", "succeeded"]
        assert trace_rows[0]["args"] == trace_rows[1]["args"] == step_args

        trace_api = await h.client.get(f"/api/v1/threads/{thread_id}/trace")
        assert trace_api.status_code == 200
        body = trace_api.json()
        api_valve = [
            t
            for t in body["traces"]
            if t["event_type"] == "tool_call" and t["payload"].get("tool") == VALVE_TOOL
        ]
        assert [t["payload"]["status"] for t in api_valve] == ["started", "succeeded"]
        assert all(t["payload"]["args"] == VALVE_EFFECTIVE_ARGS for t in api_valve)
        assert api_valve[1]["payload"]["args"] == body["saga_steps"][0]["args"]
        assert body["saga_steps"][0]["result"]["current_state"] == "THROTTLED_50"
        assert body["saga_tx"]["status"] == "COMMITTED"

    async def test_reject_has_no_marker_no_succeeded_and_keeps_original_args(
        self, stage5_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage5_harness
        valve_stub = _install_valve_stub(h)
        _script_hitl_flow(h, "人工拒绝关阀，未执行该操作。")
        thread_id = h.new_thread_id("stage5-fix-reject")
        first_events = await _start_hitl_turn(h, thread_id)
        tx_id = first_events[0][1]["tx_id"]
        events = await _resume(
            h,
            thread_id,
            {
                "decision": "reject",
                "edited_args": {},
                "reason": "下游管网承载率 95%，不安全",
            },
        )
        assert_terminal_run_complete(events)
        names = [event for event, _ in events]
        assert "saga_rollback" in names
        assert valve_stub["valve_calls"] == []

        valve_events = _tool_events(events, VALVE_TOOL)
        assert [d["status"] for d in valve_events] == ["failed"]
        assert valve_events[0]["args"] == VALVE_PROPOSED_ARGS
        assert "HITL_REJECTED" in valve_events[0]["result_preview"]
        rollback = [data for event, data in events if event == "saga_rollback"]
        assert len(rollback) == 1
        assert "HITL_REJECTED" in rollback[0]["reason"]
        assert "下游管网承载率 95%" in rollback[0]["reason"]

        state = await graph_state(h, thread_id)
        messages = _checkpoint_tool_messages(state.values, VALVE_TOOL)
        assert len(messages) == 1
        content = messages[0]
        assert "HITL_REJECTED" in content
        assert "SAGA_ROLLBACK_REPORT" in content
        assert HITL_EXECUTED_MARKER not in content
        next_tool_messages = [
            m
            for m in h.llm.stream_calls[-1]["messages"]
            if m.get("role") == "tool" and m.get("name") == VALVE_TOOL
        ]
        assert HITL_EXECUTED_MARKER not in next_tool_messages[0]["content"]
        assert "HITL_REJECTED" in next_tool_messages[0]["content"]

        trace_rows = await _trace_tool_rows(pg, thread_id, VALVE_TOOL)
        assert [row["status"] for row in trace_rows] == ["failed"]
        assert trace_rows[0]["args"] == VALVE_PROPOSED_ARGS
        assert "HITL_REJECTED" in trace_rows[0]["result_preview"]
        assert HITL_EXECUTED_MARKER not in json.dumps(trace_rows, ensure_ascii=False)
        tx_row = await pg.fetchrow(
            "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1",
            uuid.UUID(tx_id),
        )
        assert tx_row["status"] == "ROLLED_BACK"
        assert "HITL_REJECTED" in tx_row["error_message"]
        step_count = await pg.fetchval(
            "SELECT COUNT(*) FROM saga_steps WHERE tx_id = $1", uuid.UUID(tx_id)
        )
        assert step_count == 0
        memory_prompt = h.llm.invoke_calls[-1]["messages"][-1]["content"]
        assert HITL_EXECUTED_MARKER not in memory_prompt

    async def test_edit_failure_reports_effective_args_and_never_emits_marker(
        self, stage5_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage5_harness
        valve_stub = _install_valve_stub(h, fail=True)
        _script_hitl_flow(h, "阀门执行失败，事务已回滚。")
        thread_id = h.new_thread_id("stage5-fix-edit-fail")
        first_events = await _start_hitl_turn(h, thread_id)
        tx_id = first_events[0][1]["tx_id"]
        events = await _resume(
            h,
            thread_id,
            {
                "decision": "edit",
                "edited_args": {"target_state": "THROTTLED_50"},
                "reason": "适度节流而非全关",
            },
        )
        assert_terminal_run_complete(events)
        names = [event for event, _ in events]
        assert "saga_rollback" in names
        assert valve_stub["valve_calls"] == [VALVE_EFFECTIVE_ARGS] * 3

        valve_events = _tool_events(events, VALVE_TOOL)
        assert [d["status"] for d in valve_events] == ["started", "failed"]
        assert valve_events[0]["args"] == VALVE_EFFECTIVE_ARGS
        assert valve_events[1]["args"] == VALVE_EFFECTIVE_ARGS
        assert valve_events[1]["args"]["target_state"] == "THROTTLED_50"
        assert "TOOL_EXECUTION_FAILED" in valve_events[1]["result_preview"]
        assert HITL_EXECUTED_MARKER not in json.dumps(events, ensure_ascii=False)

        state = await graph_state(h, thread_id)
        messages = _checkpoint_tool_messages(state.values, VALVE_TOOL)
        assert len(messages) == 1
        assert HITL_EXECUTED_MARKER not in messages[0]
        assert "SAGA_ROLLBACK_REPORT" in messages[0]
        assert "TOOL_EXECUTION_FAILED" in messages[0]
        ai_calls = _checkpoint_ai_tool_calls(state.values, VALVE_TOOL)
        assert ai_calls[0] == VALVE_PROPOSED_ARGS

        trace_rows = await _trace_tool_rows(pg, thread_id, VALVE_TOOL)
        assert [row["status"] for row in trace_rows] == ["started", "failed"]
        assert trace_rows[0]["args"] == trace_rows[1]["args"] == VALVE_EFFECTIVE_ARGS
        tx_row = await pg.fetchrow(
            "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1",
            uuid.UUID(tx_id),
        )
        assert tx_row["status"] == "ROLLED_BACK"
        assert "TOOL_EXECUTION_FAILED" in tx_row["error_message"]
        step_count = await pg.fetchval(
            "SELECT COUNT(*) FROM saga_steps WHERE tx_id = $1", uuid.UUID(tx_id)
        )
        assert step_count == 0

    async def test_infer_current_value_reads_through_runtime_notice_for_next_hitl(
        self, stage5_harness: Stage3Harness
    ) -> None:
        h = stage5_harness
        _install_valve_stub(h)
        h.llm.script_stream(
            [
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "read_sensor_telemetry",
                            {"node_id": "well-03", "window_minutes": 5},
                            "call_infer_telemetry",
                        )
                    ],
                ),
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "check_safety_interlock",
                            {"node_id": "well-03"},
                            "call_infer_interlock",
                        )
                    ],
                ),
                llm_result(
                    "",
                    tool_calls=[tc(VALVE_TOOL, dict(VALVE_PROPOSED_ARGS), "call_infer_v1")],
                ),
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            VALVE_TOOL,
                            {
                                "node_id": "well-03",
                                "target_state": "CLOSED",
                                "reason": "再次确认",
                            },
                            "call_infer_v2",
                        )
                    ],
                ),
            ]
        )
        thread_id = h.new_thread_id("stage5-fix-infer")
        first_events = await _start_hitl_turn(h, thread_id)
        assert first_events[-1][1]["impact_diff"]["current_value"] is None
        events = await _resume(
            h,
            thread_id,
            {
                "decision": "edit",
                "edited_args": {"target_state": "THROTTLED_50"},
                "reason": "适度节流而非全关",
            },
        )
        assert events[-1][0] == "hitl_interrupt", "第二次高危调用应再次挂起等待审批"
        second_hitl = events[-1][1]
        assert second_hitl["tool"] == VALVE_TOOL
        assert second_hitl["impact_diff"]["current_value"] == "THROTTLED_50"
        assert second_hitl["editable_args"]["target_state"] == "CLOSED"
        state = await graph_state(h, thread_id)
        contents = _checkpoint_tool_messages(state.values, VALVE_TOOL)
        assert len(contents) == 1
        assert contents[0].startswith(HITL_EXECUTED_MARKER)
        assert "current_state=THROTTLED_50" in contents[0]
        assert "TOOL_EXECUTION_FAILED" not in json.dumps(events, ensure_ascii=False)


class TestPlainToolsHaveNoNotice:
    async def test_read_tool_message_byte_identical_to_observation(
        self, stage5_harness: Stage3Harness
    ) -> None:
        h = stage5_harness
        read_result = {
            "service": "payment-svc",
            "replicas": 4,
            "status": "DEGRADED",
            "latency_p95_ms": 420,
            "window_minutes": 5,
        }
        stub = _install_generic_stub(h, {"get_service_metrics": read_result})
        args = {"service": "payment-svc", "window_minutes": 5}
        h.llm.script_stream(
            [
                llm_result(
                    "",
                    tool_calls=[tc("get_service_metrics", args, "call_plain_read")],
                ),
                llm_result("指标已读取。"),
            ]
        )
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage5-fix-plain-read")
        parsed = await post_chat_stream(
            h, domain_id="it_ops", message="查看支付服务指标。", thread_id=thread_id
        )
        await wait_tasks(h)
        events = events_as_pairs(parsed)
        assert_events_contract(events)
        assert_terminal_run_complete(events)
        assert stub["calls"] == [("it_ops", "get_service_metrics", args)]
        state = await graph_state(h, thread_id)
        messages = _checkpoint_tool_messages(state.values, "get_service_metrics")
        assert len(messages) == 1
        assert messages[0] == canonical_json(read_result)
        assert HITL_EXECUTED_MARKER not in messages[0]
        tool_events = _tool_events(events, "get_service_metrics")
        assert [(d["status"], d["args"]) for d in tool_events] == [
            ("started", args),
            ("succeeded", args),
        ]
        assert all(HITL_EXECUTED_MARKER not in d["result_preview"] for d in tool_events)

    async def test_write_reversible_tool_message_byte_identical_to_observation(
        self, stage5_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage5_harness
        telemetry_result = {"node_id": "well-03", "pressure_max": 12.73, "valve_state": "OPEN"}
        write_args = {"node_id": "well-03", "finding": "压力表读数偏高", "severity": "MINOR"}
        write_result = {
            "event_id": "INS-STUB-0001",
            "node_id": "well-03",
            "finding": "压力表读数偏高",
            "severity": "MINOR",
            "status": "LOGGED",
        }
        _install_generic_stub(
            h,
            {
                "read_sensor_telemetry": telemetry_result,
                "log_inspection_event": write_result,
            },
        )
        h.llm.script_stream(
            [
                llm_result(
                    "",
                    tool_calls=[
                        tc(
                            "read_sensor_telemetry",
                            {"node_id": "well-03", "window_minutes": 5},
                            "call_plain_write_read",
                        )
                    ],
                ),
                llm_result(
                    "",
                    tool_calls=[tc("log_inspection_event", write_args, "call_plain_write_log")],
                ),
                llm_result("巡检记录已写入。"),
            ]
        )
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage5-fix-plain-write")
        parsed = await post_chat_stream(
            h,
            domain_id="industrial_scada",
            message="读取遥测并记录巡检发现。",
            thread_id=thread_id,
        )
        await wait_tasks(h)
        events = events_as_pairs(parsed)
        assert_events_contract(events)
        assert_terminal_run_complete(events)
        state = await graph_state(h, thread_id)
        messages = _checkpoint_tool_messages(state.values, "log_inspection_event")
        assert len(messages) == 1
        assert messages[0] == canonical_json(write_result)
        assert HITL_EXECUTED_MARKER not in messages[0]
        write_events = _tool_events(events, "log_inspection_event")
        assert [(d["status"], d["args"]) for d in write_events] == [
            ("started", write_args),
            ("succeeded", write_args),
        ]
        assert all(HITL_EXECUTED_MARKER not in d["result_preview"] for d in write_events)
        tx_id = events[0][1]["tx_id"]
        step = await pg.fetchrow(
            "SELECT args_json, result_json FROM saga_steps WHERE tx_id = $1 "
            "AND tool_name = 'log_inspection_event'",
            uuid.UUID(tx_id),
        )
        assert json.loads(step["args_json"]) == write_args
        assert json.loads(step["result_json"]) == write_result
