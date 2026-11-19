"""Stage 2 确定性护栏 + Saga 补偿事务引擎测试（SPEC §1.6.2 / 契约 §5、§9.2）。

PostgreSQL 与 Redis 全部真实执行 SQL / Lua（锁用真实 ``SET NX EX``、事件真实写入
``aegis:stream:{thread_id}``）；仅 MCP 工具调用使用可注入的确定性 ``FakeMcpCaller``，
重试退避用注入的假 sleep 免等待。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from app.core.errors import (
    AegisError,
    CompensateArgMissing,
    InvalidHitlDecision,
    PolicyNotFound,
    PreconditionViolation,
    SagaTransactionNotFound,
)
from app.core.ports import RedisEventPublisher, RedisLockManager, canonical_json
from app.core.saga.coordinator import (
    HitlRequest,
    RollbackReport,
    SagaCoordinator,
    ToolStatus,
    build_impact_diff,
)
from app.core.saga.policy import (
    INDUSTRIAL_SCADA_TOOL_POLICIES,
    IT_OPS_TOOL_POLICIES,
    TOOL_POLICIES,
    RiskLevel,
    ToolPolicy,
    get_tool_policy,
    list_domain_policies,
    missing_preconditions,
    resolve_compensate_args,
    resolve_target_entity,
    validate_preconditions,
)
from conftest import (
    cleanup_thread_rows,
    ensure_domain,
    insert_session,
    read_events,
)
from pydantic import ValidationError

from app.db import postgres as postgres_db
from app.db import redis_client as redis_ops

FROZEN_NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

# 策略注册表真源（SPEC §1.9.1、SPEC §1.9.2，含第 7 个 rollback_config_patch）
EXPECTED_IT_OPS: dict[str, tuple[str, list[str], str | None, dict[str, str]]] = {
    "get_service_metrics": ("READ", [], None, {}),
    "fetch_service_logs": ("READ", [], None, {}),
    "create_incident_ticket": (
        "WRITE_REVERSIBLE",
        ["get_service_metrics"],
        "cancel_incident_ticket",
        {"ticket_id": "result.ticket_id"},
    ),
    "cancel_incident_ticket": ("READ", [], None, {}),
    "scale_deployment": (
        "WRITE_REVERSIBLE",
        ["get_service_metrics"],
        "scale_deployment",
        {"service": "args.service", "replicas": "result.previous_replicas"},
    ),
    "apply_config_patch": (
        "WRITE_REVERSIBLE",
        ["fetch_service_logs"],
        "rollback_config_patch",
        {"patch_id": "result.patch_id"},
    ),
    "rollback_config_patch": ("READ", [], None, {}),
}

EXPECTED_INDUSTRIAL: dict[str, tuple[str, list[str], str | None, dict[str, str]]] = {
    "read_sensor_telemetry": ("READ", [], None, {}),
    "check_safety_interlock": ("READ", [], None, {}),
    "log_inspection_event": (
        "WRITE_REVERSIBLE",
        ["read_sensor_telemetry"],
        "delete_inspection_event",
        {"event_id": "result.event_id"},
    ),
    "delete_inspection_event": ("READ", [], None, {}),
    "set_well_valve_state": (
        "IRREVERSIBLE",
        ["read_sensor_telemetry", "check_safety_interlock"],
        None,
        {},
    ),
}


# ============================================================================ 确定性替身 / 夹具


class FakeMcpCaller:
    """记录全部调用；handler 抛异常即模拟工具失败（契约 §8.3）。"""

    def __init__(self, handlers: dict[str, Any] | None = None) -> None:
        self.handlers = dict(handlers or {})
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call_tool(
        self, domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((domain_id, tool_name, dict(args)))
        if tool_name not in self.handlers:
            raise AssertionError(f"unexpected MCP call: {domain_id}/{tool_name}")
        return self.handlers[tool_name](dict(args))


@dataclass
class ThreadEnv:
    thread_id: str
    domain_id: str
    locks: list[tuple[str, str]] = field(default_factory=list)

    def track_lock(self, entity_key: str) -> str:
        """登记本用例可能占用的锁实体，teardown 时清理对应 Redis key。"""
        self.locks.append((self.domain_id, entity_key))
        return entity_key


async def _make_env(pg: Any, domain_id: str) -> ThreadEnv:
    thread_id = f"test-saga-{uuid.uuid4().hex}"
    await ensure_domain(pg, domain_id)
    await insert_session(pg, thread_id, domain_id)
    return ThreadEnv(thread_id=thread_id, domain_id=domain_id)


async def _cleanup_env(pg: Any, redis: Any, env: ThreadEnv) -> None:
    await cleanup_thread_rows(pg, env.thread_id)
    await redis.delete(redis_ops.stream_key(env.thread_id))
    for domain_id, entity_key in env.locks:
        await redis.delete(redis_ops.lock_key(domain_id, entity_key))


@pytest_asyncio.fixture
async def it_ops_env(pg: Any, redis: Any) -> Any:
    env = await _make_env(pg, "it_ops")
    try:
        yield env
    finally:
        await _cleanup_env(pg, redis, env)


@pytest_asyncio.fixture
async def scada_env(pg: Any, redis: Any) -> Any:
    env = await _make_env(pg, "industrial_scada")
    try:
        yield env
    finally:
        await _cleanup_env(pg, redis, env)


async def _no_sleep(_seconds: float) -> None:
    return None


def _recording_sleeper() -> tuple[list[float], Any]:
    calls: list[float] = []

    async def sleeper(seconds: float) -> None:
        calls.append(seconds)

    return calls, sleeper


def _coordinator(caller: Any, sleeper: Any = _no_sleep) -> SagaCoordinator:
    """真实 PostgreSQL + 真实 Redis 锁 / 事件流；仅 MCP 与 sleep 注入替身。"""
    return SagaCoordinator(
        mcp_caller=caller,
        session_factory=postgres_db.async_session_factory,
        lock_manager=RedisLockManager(),
        event_publisher=RedisEventPublisher(),
        clock=lambda: FROZEN_NOW,
        sleep=sleeper,
    )


def _jsonb(value: Any) -> Any:
    """asyncpg 对 jsonb 返回文本，统一解析成 Python 对象。"""
    if isinstance(value, str):
        return json.loads(value)
    return value


def _it_ops_handlers(
    service: str,
    *,
    ticket_id: str = "INC-0001",
    previous_replicas: int = 1,
    patch_id: str = "PATCH-0001",
) -> dict[str, Any]:
    return {
        "get_service_metrics": lambda args: {
            "service": args.get("service"),
            "p95_ms": 120,
            "error_rate": 0.01,
        },
        "fetch_service_logs": lambda args: {"service": args.get("service"), "lines": 250},
        "create_incident_ticket": lambda args: {
            "ticket_id": ticket_id,
            "service": args.get("service"),
        },
        "cancel_incident_ticket": lambda args: {
            "cancelled": True,
            "ticket_id": args.get("ticket_id"),
        },
        "scale_deployment": lambda args: {
            "service": args.get("service"),
            "previous_replicas": previous_replicas,
        },
        "apply_config_patch": lambda args: {
            "patch_id": patch_id,
            "service": args.get("service"),
        },
        "rollback_config_patch": lambda args: {
            "restored": True,
            "patch_id": args.get("patch_id"),
        },
    }


# ============================================================================ 策略注册表 / 纯函数


def test_policy_registry_matches_spec_for_both_domains() -> None:
    assert set(TOOL_POLICIES) == {"it_ops", "industrial_scada"}
    assert len(IT_OPS_TOOL_POLICIES) == 7
    assert len(INDUSTRIAL_SCADA_TOOL_POLICIES) == 5
    for domain_id, expected in (
        ("it_ops", EXPECTED_IT_OPS),
        ("industrial_scada", EXPECTED_INDUSTRIAL),
    ):
        policies = TOOL_POLICIES[domain_id]
        assert set(policies) == set(expected)
        for tool_name, (risk, preconditions, compensate_tool, arg_map) in expected.items():
            policy = policies[tool_name]
            assert policy.tool_name == tool_name
            assert policy.domain_id == domain_id
            assert policy.risk_level == RiskLevel(risk)
            assert list(policy.preconditions) == preconditions
            assert policy.compensate_tool == compensate_tool
            assert policy.compensate_arg_map == arg_map
            assert policy.timeout_sec == 10
            assert policy.max_retries == 2
    assert get_tool_policy("it_ops", "rollback_config_patch").risk_level == RiskLevel.READ
    assert [p.tool_name for p in list_domain_policies("it_ops")] == sorted(EXPECTED_IT_OPS)
    assert [p.tool_name for p in list_domain_policies("industrial_scada")] == sorted(
        EXPECTED_INDUSTRIAL
    )


def test_policy_lookup_unknown_raises_policy_not_found() -> None:
    with pytest.raises(PolicyNotFound) as exc:
        get_tool_policy("it_ops", "not_a_tool")
    assert str(exc.value.code) == "POLICY_NOT_FOUND"
    assert str(exc.value).startswith("POLICY_NOT_FOUND: ")
    with pytest.raises(PolicyNotFound):
        list_domain_policies("unknown_domain")


def test_write_reversible_policy_requires_compensate_tool_and_bounds() -> None:
    with pytest.raises(ValidationError):
        ToolPolicy(
            tool_name="x",
            domain_id="it_ops",
            risk_level=RiskLevel.WRITE_REVERSIBLE,
        )
    with pytest.raises(ValidationError):
        ToolPolicy(tool_name="x", domain_id="it_ops", risk_level=RiskLevel.READ, timeout_sec=0)
    with pytest.raises(ValidationError):
        ToolPolicy(tool_name="x", domain_id="it_ops", risk_level=RiskLevel.READ, max_retries=-1)
    ok = ToolPolicy(
        tool_name="x",
        domain_id="it_ops",
        risk_level=RiskLevel.WRITE_REVERSIBLE,
        compensate_tool="undo_x",
    )
    assert ok.compensate_tool == "undo_x"
    with pytest.raises(ValidationError):
        ok.compensate_tool = "other"  # frozen model


def test_validate_preconditions_message_and_detail() -> None:
    policy = get_tool_policy("industrial_scada", "set_well_valve_state")
    assert missing_preconditions(policy, set()) == [
        "read_sensor_telemetry",
        "check_safety_interlock",
    ]
    assert missing_preconditions(policy, {"check_safety_interlock"}) == ["read_sensor_telemetry"]
    assert missing_preconditions(policy, {"read_sensor_telemetry", "check_safety_interlock"}) == []

    with pytest.raises(PreconditionViolation) as exc:
        validate_preconditions(policy, set())
    assert str(exc.value) == (
        "PRECONDITION_VIOLATION: Must execute read_sensor_telemetry, check_safety_interlock "
        "before calling set_well_valve_state"
    )
    assert str(exc.value.code) == "PRECONDITION_VIOLATION"
    assert exc.value.detail == {
        "missing": ["read_sensor_telemetry", "check_safety_interlock"],
        "tool_name": "set_well_valve_state",
    }
    assert exc.value.missing == ["read_sensor_telemetry", "check_safety_interlock"]
    assert exc.value.tool_name == "set_well_valve_state"

    # 满足时不抛
    validate_preconditions(policy, {"read_sensor_telemetry", "check_safety_interlock"})

    # 单项缺失
    with pytest.raises(PreconditionViolation) as exc_single:
        validate_preconditions(get_tool_policy("it_ops", "create_incident_ticket"), set())
    assert str(exc_single.value) == (
        "PRECONDITION_VIOLATION: Must execute get_service_metrics "
        "before calling create_incident_ticket"
    )

    # 去重且保持 policy 原顺序
    custom = ToolPolicy(
        tool_name="t",
        domain_id="it_ops",
        risk_level=RiskLevel.READ,
        preconditions=["a", "b", "a"],
    )
    assert missing_preconditions(custom, set()) == ["a", "b"]
    assert missing_preconditions(custom, {"b"}) == ["a"]


def test_resolve_compensate_args_paths_and_missing() -> None:
    scale = get_tool_policy("it_ops", "scale_deployment")
    args = {"service": "payment-svc", "replicas": 5}
    result = {"service": "payment-svc", "previous_replicas": 1}
    resolved = resolve_compensate_args(scale, args, result)
    assert resolved == {"service": "payment-svc", "replicas": 1}
    assert isinstance(resolved["replicas"], int), "补偿参数必须保留原值类型，不做字符串化"

    create = get_tool_policy("it_ops", "create_incident_ticket")
    assert resolve_compensate_args(create, {}, {"ticket_id": "INC-1"}) == {"ticket_id": "INC-1"}

    custom = ToolPolicy(
        tool_name="custom_write",
        domain_id="it_ops",
        risk_level=RiskLevel.WRITE_REVERSIBLE,
        compensate_tool="undo",
        compensate_arg_map={
            "patch_id": "result.data.patch_id",
            "service": "args.service",
            "nested_arg": "args.meta.region",
            "plain": "replicas",
        },
    )
    original = {"service": "payment-svc", "replicas": 3, "meta": {"region": "cn-north"}}
    nested_result = {"data": {"patch_id": "PATCH-9"}}
    assert resolve_compensate_args(custom, original, nested_result) == {
        "patch_id": "PATCH-9",
        "service": "payment-svc",
        "nested_arg": "cn-north",
        "plain": 3,
    }

    with pytest.raises(CompensateArgMissing) as exc:
        resolve_compensate_args(create, {}, {"other": 1})
    assert str(exc.value.code) == "COMPENSATE_ARG_MISSING"
    assert exc.value.detail.get("target_param") == "ticket_id"
    assert exc.value.detail.get("source") == "result.ticket_id"
    with pytest.raises(CompensateArgMissing):
        resolve_compensate_args(custom, {"service": "s"}, {"data": "not-a-mapping"})


def test_resolve_target_entity_precedence() -> None:
    policy = get_tool_policy("it_ops", "scale_deployment")
    assert (
        resolve_target_entity(
            policy, {"entity_key": "E1", "node_id": "N1", "service": "S1", "target_entity": "T1"}
        )
        == "E1"
    )
    assert resolve_target_entity(policy, {"node_id": "N1", "service": "S1"}) == "N1"
    assert resolve_target_entity(policy, {"service": "S1", "target_entity": "T1"}) == "S1"
    assert resolve_target_entity(policy, {"target_entity": "T1"}) == "T1"
    assert resolve_target_entity(policy, {"entity_key": "", "service": "S1"}) == "S1"
    assert resolve_target_entity(policy, {}) == "scale_deployment"
    assert resolve_target_entity(policy, {"service": "Payment-Svc"}) == "Payment-Svc"


def test_build_impact_diff_exact_keys() -> None:
    policy = get_tool_policy("industrial_scada", "set_well_valve_state")
    args = {"node_id": "well-03", "target_state": "CLOSED"}
    diff = build_impact_diff("industrial_scada", policy, args)
    assert set(diff) == {"target_entity", "current_value", "proposed_value", "risk_description"}
    assert diff["target_entity"] == "well-03"
    assert diff["current_value"] is None
    assert diff["proposed_value"] == args
    assert diff["risk_description"] == (
        "IRREVERSIBLE: irreversible tool 'set_well_valve_state' requires human approval"
    )
    with_current = build_impact_diff(
        "industrial_scada", policy, args, {"target_state": "OPEN"}
    )
    assert with_current["current_value"] == {"target_state": "OPEN"}


# ============================================================================ 前置拦截 / 锁


async def test_precondition_violation_blocks_before_mcp_lock_and_step(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    caller = FakeMcpCaller(_it_ops_handlers(service))
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args={"service": service, "title": "支付服务 OOM", "severity": "P2"},
        executed_tools=set(),
    )
    assert outcome.status == ToolStatus.PRECONDITION_VIOLATION
    assert outcome.error_code == "PRECONDITION_VIOLATION"
    assert outcome.observation == (
        "PRECONDITION_VIOLATION: Must execute get_service_metrics "
        "before calling create_incident_ticket"
    )
    assert outcome.attempts == 0
    assert outcome.result is None
    assert outcome.hitl_request is None
    assert outcome.rollback_report is None
    assert outcome.step_id is None
    # 严禁调用 MCP / 取锁 / 写 saga_steps / 发事件
    assert caller.calls == []
    assert await redis.exists(redis_ops.lock_key("it_ops", service)) == 0
    assert (
        await pg.fetchval(
            "SELECT count(*) FROM saga_steps WHERE tx_id = $1::uuid", tx_id
        )
        == 0
    )
    assert await read_events(redis, env.thread_id) == []
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "RUNNING"
    )


async def test_precondition_violation_lists_all_missing_in_policy_order(
    pg: Any, redis: Any, scada_env: ThreadEnv
) -> None:
    env = scada_env
    caller = FakeMcpCaller({})
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="industrial_scada")

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args={"node_id": "well-03", "target_state": "CLOSED"},
        executed_tools=set(),
    )
    assert outcome.status == ToolStatus.PRECONDITION_VIOLATION
    assert outcome.observation == (
        "PRECONDITION_VIOLATION: Must execute read_sensor_telemetry, check_safety_interlock "
        "before calling set_well_valve_state"
    )
    assert outcome.hitl_request is None, (
        "前置未满足时必须是 PRECONDITION_VIOLATION 而非 HITL_REQUIRED"
    )
    assert caller.calls == []
    assert await read_events(redis, env.thread_id) == []


async def test_lock_conflict_and_successful_release(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    caller = FakeMcpCaller(_it_ops_handlers(service))
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")
    args = {"service": service, "title": "支付服务 OOM", "severity": "P2"}

    # 真实 Redis 预占锁 → LOCK_CONFLICT，MCP 不被调用
    held = await redis_ops.acquire_lock("it_ops", service, ttl=30)
    assert held is not None
    conflict = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args=args,
        executed_tools={"get_service_metrics"},
    )
    assert conflict.status == ToolStatus.LOCK_CONFLICT
    assert conflict.error_code == "LOCK_CONFLICT"
    assert conflict.observation == f"LOCK_CONFLICT: lock held for it_ops:{service}"
    assert conflict.attempts == 0
    assert caller.calls == []
    assert await redis.exists(redis_ops.lock_key("it_ops", service)) == 1
    assert (
        await pg.fetchval("SELECT count(*) FROM saga_steps WHERE tx_id = $1::uuid", tx_id) == 0
    )

    # 释放预占锁后成功，且执行路径自己取的锁在 finally 中释放
    assert await redis_ops.release_lock("it_ops", service, held) is True
    success = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args=args,
        executed_tools={"get_service_metrics"},
    )
    assert success.status == ToolStatus.SUCCEEDED
    assert caller.calls == [("it_ops", "create_incident_ticket", args)]
    assert await redis.exists(redis_ops.lock_key("it_ops", service)) == 0

    # READ 工具不取锁：同实体锁被他人占用时仍成功，且不删他人的锁
    held_again = await redis_ops.acquire_lock("it_ops", service, ttl=30)
    assert held_again is not None
    read_outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="get_service_metrics",
        args={"service": service},
        executed_tools=set(),
    )
    assert read_outcome.status == ToolStatus.SUCCEEDED
    assert read_outcome.step_id is None
    assert await redis.exists(redis_ops.lock_key("it_ops", service)) == 1
    await redis_ops.release_lock("it_ops", service, held_again)
    # READ 不写 saga_steps
    assert (
        await pg.fetchval("SELECT count(*) FROM saga_steps WHERE tx_id = $1::uuid", tx_id) == 1
    )


# ============================================================================ 压栈 / 重试


async def test_write_steps_recorded_with_compensate_args(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    caller = FakeMcpCaller(
        _it_ops_handlers(service, ticket_id="INC-777", previous_replicas=2)
    )
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    read = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="get_service_metrics",
        args={"service": service},
        executed_tools=set(),
    )
    assert read.status == ToolStatus.SUCCEEDED
    assert read.step_id is None
    assert read.attempts == 1
    assert read.observation == canonical_json(read.result)
    assert caller.calls[-1] == ("it_ops", "get_service_metrics", {"service": service})

    create_args = {"service": service, "title": "支付服务 OOM", "severity": "P2"}
    created = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args=create_args,
        executed_tools={"get_service_metrics"},
    )
    assert created.status == ToolStatus.SUCCEEDED
    assert created.attempts == 1
    assert created.observation == canonical_json(created.result)

    scale_args = {"service": service, "replicas": 5}
    scaled = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="scale_deployment",
        args=scale_args,
        executed_tools={"get_service_metrics"},
    )
    assert scaled.status == ToolStatus.SUCCEEDED

    rows = await pg.fetch(
        "SELECT step_id, step_order, tool_name, args_json, result_json, compensate_tool, "
        "compensate_args, status FROM saga_steps WHERE tx_id = $1::uuid ORDER BY step_order ASC",
        tx_id,
    )
    assert len(rows) == 2
    first, second = rows
    assert (first["step_order"], first["tool_name"]) == (1, "create_incident_ticket")
    assert first["status"] == "EXECUTED"
    assert first["compensate_tool"] == "cancel_incident_ticket"
    assert _jsonb(first["compensate_args"]) == {"ticket_id": "INC-777"}
    assert _jsonb(first["args_json"]) == create_args
    assert _jsonb(first["result_json"]) == {
        "ticket_id": "INC-777",
        "service": service,
    }
    assert created.step_id == first["step_id"]

    assert (second["step_order"], second["tool_name"]) == (2, "scale_deployment")
    assert second["status"] == "EXECUTED"
    assert second["compensate_tool"] == "scale_deployment"
    # replicas 来自 result.previous_replicas（int 原值），service 来自 args.service
    assert _jsonb(second["compensate_args"]) == {"service": service, "replicas": 2}
    assert _jsonb(second["args_json"]) == scale_args
    assert scaled.step_id == second["step_id"]


async def test_retry_backoff_sequence_success_on_third_attempt(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    attempts = {"count": 0}

    def flaky(_args: dict[str, Any]) -> dict[str, Any]:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("TOOL_EXECUTION_FAILED: transient")
        return {"ticket_id": "INC-999", "service": service}

    caller = FakeMcpCaller({"create_incident_ticket": flaky})
    sleeps, sleeper = _recording_sleeper()
    coord = _coordinator(caller, sleeper)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args={"service": service, "title": "t", "severity": "P2"},
        executed_tools={"get_service_metrics"},
    )
    assert outcome.status == ToolStatus.SUCCEEDED
    assert outcome.attempts == 3
    assert sleeps == [0.5, 1.5]
    assert len(caller.calls) == 3
    assert outcome.result == {"ticket_id": "INC-999", "service": service}
    assert outcome.observation == canonical_json(outcome.result)
    assert (
        await pg.fetchval("SELECT count(*) FROM saga_steps WHERE tx_id = $1::uuid", tx_id) == 1
    )


async def test_retry_exhausted_rolls_back_write_and_emits_rollback_event(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")

    def always_fail(_args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("TOOL_EXECUTION_FAILED: simulated")

    caller = FakeMcpCaller({"apply_config_patch": always_fail})
    sleeps, sleeper = _recording_sleeper()
    coord = _coordinator(caller, sleeper)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="apply_config_patch",
        args={
            "service": service,
            "patch_id": "PATCH-001",
            "config_key": "timeout_ms",
            "config_value": "bad_timeout",
        },
        executed_tools={"fetch_service_logs"},
    )
    assert outcome.status == ToolStatus.FAILED
    assert outcome.error_code == "TOOL_EXECUTION_FAILED"
    assert outcome.attempts == 3
    # 重试 2 次：0.5、1.5；最后一次失败后不再 sleep
    assert sleeps == [0.5, 1.5]
    assert len(caller.calls) == 3
    assert outcome.observation.startswith(
        "TOOL_EXECUTION_FAILED: apply_config_patch failed after 3 attempts: "
    )
    assert "simulated" in outcome.observation
    assert outcome.rollback_report is not None
    assert isinstance(outcome.rollback_report, RollbackReport)
    assert outcome.rollback_report.status == "ROLLED_BACK"
    assert outcome.rollback_report.steps == []

    tx_row = await pg.fetchrow(
        "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
    )
    assert tx_row["status"] == "ROLLED_BACK"
    assert "TOOL_EXECUTION_FAILED" in tx_row["error_message"]
    assert (
        await pg.fetchval("SELECT count(*) FROM saga_steps WHERE tx_id = $1::uuid", tx_id) == 0
    )
    assert await redis.exists(redis_ops.lock_key("it_ops", service)) == 0

    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["saga_rollback"]
    assert events[0][1] == {
        "tx_id": tx_id,
        "reason": outcome.observation,
        "steps": [],
    }


async def test_read_tool_failure_does_not_rollback_or_write_steps(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")

    def fail(_args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("TOOL_EXECUTION_FAILED: logs unavailable")

    caller = FakeMcpCaller({"fetch_service_logs": fail})
    sleeps, sleeper = _recording_sleeper()
    coord = _coordinator(caller, sleeper)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="fetch_service_logs",
        args={"service": service},
        executed_tools=set(),
    )
    assert outcome.status == ToolStatus.FAILED
    assert outcome.error_code == "TOOL_EXECUTION_FAILED"
    assert outcome.attempts == 3
    assert sleeps == [0.5, 1.5]
    assert outcome.rollback_report is None, "READ 失败不得触发回滚"
    assert len(caller.calls) == 3
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "RUNNING"
    )
    assert (
        await pg.fetchval("SELECT count(*) FROM saga_steps WHERE tx_id = $1::uuid", tx_id) == 0
    )
    assert await read_events(redis, env.thread_id) == []
    assert await redis.exists(redis_ops.lock_key("it_ops", service)) == 0


# ============================================================================ LIFO 回滚


async def test_lifo_rollback_after_apply_config_patch_failure(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    compensate_calls: list[tuple[str, dict[str, Any]]] = []

    def get_metrics(args: dict[str, Any]) -> dict[str, Any]:
        return {"service": args.get("service"), "p95_ms": 120, "error_rate": 0.01}

    def fetch_logs(args: dict[str, Any]) -> dict[str, Any]:
        return {"service": args.get("service"), "lines": 250}

    def create_ticket(args: dict[str, Any]) -> dict[str, Any]:
        return {"ticket_id": "INC-001", "service": args.get("service")}

    def cancel_ticket(args: dict[str, Any]) -> dict[str, Any]:
        compensate_calls.append(("cancel_incident_ticket", dict(args)))
        return {"cancelled": True, "ticket_id": args.get("ticket_id")}

    def scale(args: dict[str, Any]) -> dict[str, Any]:
        if args.get("replicas") == 1:  # 补偿调用：恢复原副本数
            compensate_calls.append(("scale_deployment", dict(args)))
            return {"service": service, "replicas": 5}
        return {"service": service, "previous_replicas": 1}

    def apply_patch(_args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("TOOL_EXECUTION_FAILED: simulated")

    def rollback_patch(args: dict[str, Any]) -> dict[str, Any]:
        compensate_calls.append(("rollback_config_patch", dict(args)))
        return {"restored": True, "patch_id": args.get("patch_id")}

    caller = FakeMcpCaller(
        {
            "get_service_metrics": get_metrics,
            "fetch_service_logs": fetch_logs,
            "create_incident_ticket": create_ticket,
            "cancel_incident_ticket": cancel_ticket,
            "scale_deployment": scale,
            "apply_config_patch": apply_patch,
            "rollback_config_patch": rollback_patch,
        }
    )
    sleeps, sleeper = _recording_sleeper()
    coord = _coordinator(caller, sleeper)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    metrics = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="get_service_metrics",
        args={"service": service},
        executed_tools=set(),
    )
    assert metrics.status == ToolStatus.SUCCEEDED and metrics.step_id is None
    logs = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="fetch_service_logs",
        args={"service": service},
        executed_tools=set(),
    )
    assert logs.status == ToolStatus.SUCCEEDED and logs.step_id is None
    created = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args={"service": service, "title": "支付服务 OOM", "severity": "P2"},
        executed_tools={"get_service_metrics"},
    )
    assert created.status == ToolStatus.SUCCEEDED
    scaled = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="scale_deployment",
        args={"service": service, "replicas": 5},
        executed_tools={"get_service_metrics"},
    )
    assert scaled.status == ToolStatus.SUCCEEDED

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="apply_config_patch",
        args={
            "service": service,
            "patch_id": "PATCH-001",
            "config_key": "timeout_ms",
            "config_value": "bad_timeout",
        },
        executed_tools={"fetch_service_logs"},
    )
    assert outcome.status == ToolStatus.FAILED
    assert outcome.error_code == "TOOL_EXECUTION_FAILED"
    assert outcome.attempts == 3
    assert sleeps == [0.5, 1.5]

    report = outcome.rollback_report
    assert report is not None
    assert report.tx_id == tx_id
    assert report.status == "ROLLED_BACK"
    assert report.reason == outcome.observation
    # 严格 step_order DESC：scale（step 2）→ create（step 1）
    assert [step.tool_name for step in report.steps] == [
        "scale_deployment",
        "create_incident_ticket",
    ]
    assert [step.compensate_tool for step in report.steps] == [
        "scale_deployment",
        "cancel_incident_ticket",
    ]
    assert [step.status for step in report.steps] == ["COMPENSATED", "COMPENSATED"]
    assert all(step.error is None for step in report.steps)
    assert [step.step_order for step in report.steps] == [2, 1]
    assert report.steps[0].compensate_args == {"service": service, "replicas": 1}
    assert report.steps[1].compensate_args == {"ticket_id": "INC-001"}

    # 补偿调用顺序与参数：来自 result.previous_replicas / result.ticket_id / args.service
    assert compensate_calls == [
        ("scale_deployment", {"service": service, "replicas": 1}),
        ("cancel_incident_ticket", {"ticket_id": "INC-001"}),
    ]
    # apply_config_patch 从未成功，不得补偿 rollback_config_patch
    assert all(name != "rollback_config_patch" for name, _ in compensate_calls)

    tx_row = await pg.fetchrow(
        "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
    )
    assert tx_row["status"] == "ROLLED_BACK"
    assert "TOOL_EXECUTION_FAILED" in tx_row["error_message"]
    steps = await pg.fetch(
        "SELECT step_order, tool_name, status, result_json, compensate_args "
        "FROM saga_steps WHERE tx_id = $1::uuid ORDER BY step_order ASC",
        tx_id,
    )
    assert [(s["step_order"], s["tool_name"], s["status"]) for s in steps] == [
        (1, "create_incident_ticket", "COMPENSATED"),
        (2, "scale_deployment", "COMPENSATED"),
    ]
    # 补偿调用的返回不覆盖 result_json
    assert _jsonb(steps[0]["result_json"]) == {"ticket_id": "INC-001", "service": service}
    assert _jsonb(steps[1]["compensate_args"]) == {"service": service, "replicas": 1}

    # 所有写工具锁均已释放
    assert await redis.exists(redis_ops.lock_key("it_ops", service)) == 0

    # 一条 saga_rollback 事件，steps 顺序与补偿顺序一致
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["saga_rollback"]
    payload = events[0][1]
    assert set(payload) == {"tx_id", "reason", "steps"}
    assert payload["tx_id"] == tx_id
    assert payload["reason"] == outcome.observation
    assert payload["steps"] == [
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


async def test_compensate_failure_continues_and_rollback_is_idempotent(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    compensate_calls: list[tuple[str, dict[str, Any]]] = []

    def scale(args: dict[str, Any]) -> dict[str, Any]:
        if args.get("replicas") == 1:
            compensate_calls.append(("scale_deployment", dict(args)))
            return {"service": service, "replicas": 5}
        return {"service": service, "previous_replicas": 1}

    def cancel(args: dict[str, Any]) -> dict[str, Any]:
        compensate_calls.append(("cancel_incident_ticket", dict(args)))
        raise RuntimeError("COMPENSATE_TOOL_FAILED: simulated")

    def apply_patch(_args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("TOOL_EXECUTION_FAILED: simulated")

    caller = FakeMcpCaller(
        {
            "get_service_metrics": lambda a: {"service": a.get("service")},
            "fetch_service_logs": lambda a: {"service": a.get("service")},
            "create_incident_ticket": lambda a: {
                "ticket_id": "INC-001",
                "service": a.get("service"),
            },
            "cancel_incident_ticket": cancel,
            "scale_deployment": scale,
            "apply_config_patch": apply_patch,
        }
    )
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="get_service_metrics",
        args={"service": service},
        executed_tools=set(),
    )
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="fetch_service_logs",
        args={"service": service},
        executed_tools=set(),
    )
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args={"service": service, "title": "t", "severity": "P2"},
        executed_tools={"get_service_metrics"},
    )
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="scale_deployment",
        args={"service": service, "replicas": 5},
        executed_tools={"get_service_metrics"},
    )
    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="apply_config_patch",
        args={"service": service, "patch_id": "PATCH-001"},
        executed_tools={"fetch_service_logs"},
    )

    assert outcome.status == ToolStatus.FAILED
    report = outcome.rollback_report
    assert report is not None
    assert report.status == "FAILED"
    assert [step.tool_name for step in report.steps] == [
        "scale_deployment",
        "create_incident_ticket",
    ]
    assert [step.status for step in report.steps] == ["COMPENSATED", "COMPENSATE_FAILED"]
    assert report.steps[0].error is None
    assert report.steps[1].error is not None and "simulated" in report.steps[1].error
    # 补偿失败不中断：更早的步骤仍被补偿
    assert compensate_calls == [
        ("scale_deployment", {"service": service, "replicas": 1}),
        ("cancel_incident_ticket", {"ticket_id": "INC-001"}),
    ]

    tx_row = await pg.fetchrow(
        "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
    )
    assert tx_row["status"] == "FAILED"
    assert "TOOL_EXECUTION_FAILED" in tx_row["error_message"]
    steps = await pg.fetch(
        "SELECT step_order, tool_name, status FROM saga_steps "
        "WHERE tx_id = $1::uuid ORDER BY step_order ASC",
        tx_id,
    )
    assert [(s["step_order"], s["tool_name"], s["status"]) for s in steps] == [
        (1, "create_incident_ticket", "COMPENSATE_FAILED"),
        (2, "scale_deployment", "COMPENSATED"),
    ]
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["saga_rollback"]
    assert [step["status"] for step in events[0][1]["steps"]] == [
        "COMPENSATED",
        "COMPENSATE_FAILED",
    ]

    # 重复调用 rollback_transaction：幂等，不再调用 MCP / 不再发事件
    calls_before = len(caller.calls)
    report2 = await coord.rollback_transaction(tx_id, reason="manual re-entry")
    assert report2.status == "FAILED"
    assert [step.tool_name for step in report2.steps] == [
        "scale_deployment",
        "create_incident_ticket",
    ]
    assert [step.status for step in report2.steps] == ["COMPENSATED", "COMPENSATE_FAILED"]
    assert report2.steps[1].error is not None
    assert len(caller.calls) == calls_before
    assert await read_events(redis, env.thread_id) == events
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "FAILED"
    )


async def test_all_compensations_failing_still_attempts_every_step(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    compensate_calls: list[tuple[str, dict[str, Any]]] = []

    def scale(args: dict[str, Any]) -> dict[str, Any]:
        if args.get("replicas") == 1:
            compensate_calls.append(("scale_deployment", dict(args)))
            raise RuntimeError("COMPENSATE_TOOL_FAILED: scale down failed")
        return {"service": service, "previous_replicas": 1}

    def cancel(args: dict[str, Any]) -> dict[str, Any]:
        compensate_calls.append(("cancel_incident_ticket", dict(args)))
        raise RuntimeError("COMPENSATE_TOOL_FAILED: cancel failed")

    def apply_patch(_args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("TOOL_EXECUTION_FAILED: simulated")

    caller = FakeMcpCaller(
        {
            "get_service_metrics": lambda a: {"service": a.get("service")},
            "fetch_service_logs": lambda a: {"service": a.get("service")},
            "create_incident_ticket": lambda a: {"ticket_id": "INC-001"},
            "cancel_incident_ticket": cancel,
            "scale_deployment": scale,
            "apply_config_patch": apply_patch,
        }
    )
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="get_service_metrics",
        args={"service": service},
        executed_tools=set(),
    )
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="fetch_service_logs",
        args={"service": service},
        executed_tools=set(),
    )
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args={"service": service, "title": "t", "severity": "P2"},
        executed_tools={"get_service_metrics"},
    )
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="scale_deployment",
        args={"service": service, "replicas": 5},
        executed_tools={"get_service_metrics"},
    )
    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="apply_config_patch",
        args={"service": service, "patch_id": "PATCH-001"},
        executed_tools={"fetch_service_logs"},
    )

    assert outcome.status == ToolStatus.FAILED
    report = outcome.rollback_report
    assert report is not None
    assert report.status == "FAILED"
    assert [step.status for step in report.steps] == ["COMPENSATE_FAILED", "COMPENSATE_FAILED"]
    assert all(step.error for step in report.steps)
    # 全部失败时也尝试了每一步（顺序仍是 LIFO）
    assert [name for name, _ in compensate_calls] == [
        "scale_deployment",
        "cancel_incident_ticket",
    ]
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "FAILED"
    )
    steps = await pg.fetch(
        "SELECT status FROM saga_steps WHERE tx_id = $1::uuid ORDER BY step_order ASC", tx_id
    )
    assert [s["status"] for s in steps] == ["COMPENSATE_FAILED", "COMPENSATE_FAILED"]
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["saga_rollback"]
    assert [step["status"] for step in events[0][1]["steps"]] == [
        "COMPENSATE_FAILED",
        "COMPENSATE_FAILED",
    ]


async def test_compensate_arg_missing_rolls_back_prior_steps(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    compensate_calls: list[tuple[str, dict[str, Any]]] = []

    def scale(args: dict[str, Any]) -> dict[str, Any]:
        if args.get("replicas") == 1:
            compensate_calls.append(("scale_deployment", dict(args)))
            return {"service": service, "replicas": 5}
        return {"service": service, "previous_replicas": 1}

    caller = FakeMcpCaller(
        {
            "get_service_metrics": lambda a: {"service": a.get("service")},
            "create_incident_ticket": lambda a: {"ok": True},  # 缺 ticket_id
            "scale_deployment": scale,
            "cancel_incident_ticket": lambda a: {"cancelled": True},
        }
    )
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="get_service_metrics",
        args={"service": service},
        executed_tools=set(),
    )
    scaled = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="scale_deployment",
        args={"service": service, "replicas": 5},
        executed_tools={"get_service_metrics"},
    )
    assert scaled.status == ToolStatus.SUCCEEDED

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="create_incident_ticket",
        args={"service": service, "title": "t", "severity": "P2"},
        executed_tools={"get_service_metrics"},
    )
    assert outcome.status == ToolStatus.FAILED
    assert outcome.error_code == "COMPENSATE_ARG_MISSING"
    assert outcome.observation.startswith("COMPENSATE_ARG_MISSING: ")
    report = outcome.rollback_report
    assert report is not None
    assert report.status == "ROLLED_BACK"
    assert [step.tool_name for step in report.steps] == ["scale_deployment"]
    assert compensate_calls == [("scale_deployment", {"service": service, "replicas": 1})]

    # 解析失败的步骤不得压栈；此前已压栈的 scale 已被补偿
    steps = await pg.fetch(
        "SELECT tool_name, status FROM saga_steps WHERE tx_id = $1::uuid", tx_id
    )
    assert [(s["tool_name"], s["status"]) for s in steps] == [
        ("scale_deployment", "COMPENSATED")
    ]
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "ROLLED_BACK"
    )


async def test_manual_rollback_without_steps_marks_rolled_back_and_publishes_event(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    caller = FakeMcpCaller({})
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    report = await coord.rollback_transaction(tx_id, reason="manual abort")
    assert report.tx_id == tx_id
    assert report.status == "ROLLED_BACK"
    assert report.reason == "manual abort"
    assert report.steps == []
    tx_row = await pg.fetchrow(
        "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
    )
    assert tx_row["status"] == "ROLLED_BACK"
    assert tx_row["error_message"] == "manual abort"
    assert caller.calls == []
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["saga_rollback"]
    assert events[0][1] == {"tx_id": tx_id, "reason": "manual abort", "steps": []}

    # 幂等重入：不再发事件
    report2 = await coord.rollback_transaction(tx_id, reason="again")
    assert report2.status == "ROLLED_BACK"
    assert report2.steps == []
    assert await read_events(redis, env.thread_id) == events
    # 已终结的事务不允许再执行工具
    with pytest.raises(AegisError) as exc:
        await coord.execute_tool(
            tx_id=tx_id,
            tool_name="get_service_metrics",
            args={"service": "payment-svc"},
            executed_tools=set(),
        )
    assert str(exc.value.code) == "SAGA_TRANSACTION_NOT_ACTIVE"


# ============================================================================ HITL


async def test_hitl_required_payload_and_suspend_interrupts_session(
    pg: Any, redis: Any, scada_env: ThreadEnv
) -> None:
    env = scada_env
    env.track_lock("well-03")
    args = {"node_id": "well-03", "target_state": "CLOSED", "reason": "overpressure"}
    caller = FakeMcpCaller({})
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(
        thread_id=env.thread_id, domain_id="industrial_scada"
    )

    outcome = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
        current_value={"target_state": "OPEN"},
    )
    assert outcome.status == ToolStatus.HITL_REQUIRED
    assert outcome.error_code is None
    assert outcome.observation == ""
    assert outcome.attempts == 0
    assert outcome.result is None
    request = outcome.hitl_request
    assert isinstance(request, HitlRequest)
    assert request.tx_id == tx_id

    payload = request.to_payload()
    assert set(payload) == {"tx_id", "tool", "risk_level", "impact_diff", "editable_args"}
    assert payload["tx_id"] == tx_id
    assert payload["tool"] == "set_well_valve_state"
    assert payload["risk_level"] == "IRREVERSIBLE"
    assert set(payload["impact_diff"]) == {
        "target_entity",
        "current_value",
        "proposed_value",
        "risk_description",
    }
    assert payload["impact_diff"]["target_entity"] == "well-03"
    assert payload["impact_diff"]["current_value"] == {"target_state": "OPEN"}
    assert payload["impact_diff"]["proposed_value"] == args
    assert payload["impact_diff"]["risk_description"] == (
        "IRREVERSIBLE: irreversible tool 'set_well_valve_state' requires human approval"
    )
    assert payload["editable_args"] == args
    # 修改 payload 不得回写原始 args（deepcopy）
    payload["editable_args"]["target_state"] = "TAMPERED"
    assert args["target_state"] == "CLOSED"

    # 不调用 MCP、不取锁、不改 session、不发 SSE、不写步骤
    assert caller.calls == []
    assert await redis.exists(redis_ops.lock_key("industrial_scada", "well-03")) == 0
    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "ACTIVE"
    )
    assert await read_events(redis, env.thread_id) == []
    assert (
        await pg.fetchval("SELECT count(*) FROM saga_steps WHERE tx_id = $1::uuid", tx_id) == 0
    )

    # 调用方挂起：sessions 置 INTERRUPTED 并发布 hitl_interrupt
    await coord.suspend_for_hitl(tx_id=tx_id, hitl_request=request)
    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "INTERRUPTED"
    )
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["hitl_interrupt"]
    assert events[0][1] == request.to_payload()
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "RUNNING"
    )


async def test_hitl_reject_rolls_back_prior_steps_and_reactivates_session(
    pg: Any, redis: Any, scada_env: ThreadEnv
) -> None:
    env = scada_env
    env.track_lock("well-03")
    args = {"node_id": "well-03", "target_state": "CLOSED", "reason": "overpressure"}
    compensate_calls: list[dict[str, Any]] = []

    def delete_event(a: dict[str, Any]) -> dict[str, Any]:
        compensate_calls.append(dict(a))
        return {"deleted": True, "event_id": a.get("event_id")}

    caller = FakeMcpCaller(
        {
            "read_sensor_telemetry": lambda a: {"node_id": a.get("node_id"), "status": "ONLINE"},
            "log_inspection_event": lambda a: {
                "event_id": "EVT-001",
                "node_id": a.get("node_id"),
            },
            "delete_inspection_event": delete_event,
        }
    )
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(
        thread_id=env.thread_id, domain_id="industrial_scada"
    )

    telemetry = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="read_sensor_telemetry",
        args={"node_id": "well-03"},
        executed_tools=set(),
    )
    assert telemetry.status == ToolStatus.SUCCEEDED
    logged = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="log_inspection_event",
        args={"node_id": "well-03", "finding": "井口压力偏高", "severity": "MAJOR"},
        executed_tools={"read_sensor_telemetry"},
    )
    assert logged.status == ToolStatus.SUCCEEDED

    hitl = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert hitl.status == ToolStatus.HITL_REQUIRED
    assert hitl.hitl_request is not None
    await coord.suspend_for_hitl(tx_id=tx_id, hitl_request=hitl.hitl_request)
    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "INTERRUPTED"
    )

    outcome = await coord.resume_hitl(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        decision={"decision": "reject", "reason": "unsafe pressure"},
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert outcome.status == ToolStatus.REJECTED
    assert outcome.error_code == "HITL_REJECTED"
    assert outcome.observation == "HITL_REJECTED: unsafe pressure"
    assert all(name != "set_well_valve_state" for _, name, _ in caller.calls)
    report = outcome.rollback_report
    assert report is not None
    assert report.status == "ROLLED_BACK"
    assert report.reason == "HITL_REJECTED: unsafe pressure"
    assert [step.tool_name for step in report.steps] == ["log_inspection_event"]
    assert [step.compensate_tool for step in report.steps] == ["delete_inspection_event"]
    assert report.steps[0].status == "COMPENSATED"
    assert compensate_calls == [{"event_id": "EVT-001"}]

    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "ACTIVE"
    )
    tx_row = await pg.fetchrow(
        "SELECT status, error_message FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
    )
    assert tx_row["status"] == "ROLLED_BACK"
    assert tx_row["error_message"] == "HITL_REJECTED: unsafe pressure"
    steps = await pg.fetch(
        "SELECT tool_name, status FROM saga_steps WHERE tx_id = $1::uuid", tx_id
    )
    assert [(s["tool_name"], s["status"]) for s in steps] == [
        ("log_inspection_event", "COMPENSATED")
    ]
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["hitl_interrupt", "saga_rollback"]
    assert events[1][1]["steps"] == [
        {
            "tool": "log_inspection_event",
            "compensate_tool": "delete_inspection_event",
            "status": "COMPENSATED",
        }
    ]


async def test_hitl_reject_without_reason_uses_default_observation(
    pg: Any, redis: Any, scada_env: ThreadEnv
) -> None:
    env = scada_env
    env.track_lock("well-03")
    args = {"node_id": "well-03", "target_state": "CLOSED"}
    caller = FakeMcpCaller({})
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(
        thread_id=env.thread_id, domain_id="industrial_scada"
    )
    hitl = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert hitl.status == ToolStatus.HITL_REQUIRED
    assert hitl.hitl_request is not None
    await coord.suspend_for_hitl(tx_id=tx_id, hitl_request=hitl.hitl_request)

    outcome = await coord.resume_hitl(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        decision={"decision": "reject"},
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert outcome.status == ToolStatus.REJECTED
    assert outcome.observation == "HITL_REJECTED: human rejected set_well_valve_state"
    assert outcome.rollback_report is not None
    assert outcome.rollback_report.status == "ROLLED_BACK"
    assert outcome.rollback_report.steps == []
    assert caller.calls == []
    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "ACTIVE"
    )
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["hitl_interrupt", "saga_rollback"]


async def test_hitl_approve_executes_original_args_and_writes_audit_step(
    pg: Any, redis: Any, scada_env: ThreadEnv
) -> None:
    env = scada_env
    env.track_lock("well-03")
    args = {"node_id": "well-03", "target_state": "CLOSED", "reason": "overpressure"}
    valve_calls: list[dict[str, Any]] = []

    def valve(a: dict[str, Any]) -> dict[str, Any]:
        valve_calls.append(dict(a))
        return {
            "node_id": a["node_id"],
            "target_state": a["target_state"],
            "requires_hitl": True,
        }

    caller = FakeMcpCaller(
        {
            "read_sensor_telemetry": lambda a: {"node_id": a.get("node_id")},
            "check_safety_interlock": lambda a: {
                "node_id": a.get("node_id"),
                "all_interlocks_healthy": True,
            },
            "log_inspection_event": lambda a: {"event_id": "EVT-001"},
            "delete_inspection_event": lambda a: {"deleted": True},
            "set_well_valve_state": valve,
        }
    )
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(
        thread_id=env.thread_id, domain_id="industrial_scada"
    )
    await coord.execute_tool(
        tx_id=tx_id,
        tool_name="read_sensor_telemetry",
        args={"node_id": "well-03"},
        executed_tools=set(),
    )
    logged = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="log_inspection_event",
        args={"node_id": "well-03", "finding": "压力偏高", "severity": "MAJOR"},
        executed_tools={"read_sensor_telemetry"},
    )
    assert logged.status == ToolStatus.SUCCEEDED

    hitl = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert hitl.status == ToolStatus.HITL_REQUIRED
    assert hitl.hitl_request is not None
    await coord.suspend_for_hitl(tx_id=tx_id, hitl_request=hitl.hitl_request)

    outcome = await coord.resume_hitl(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        decision={"decision": "approve"},
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert outcome.status == ToolStatus.SUCCEEDED
    assert valve_calls == [args], "approve 必须按原参数执行"
    assert outcome.result == {
        "node_id": "well-03",
        "target_state": "CLOSED",
        "requires_hitl": True,
    }
    assert outcome.observation == canonical_json(outcome.result)
    assert outcome.attempts == 1
    assert outcome.hitl_request is None
    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "ACTIVE"
    )
    # 锁在 finally 中释放
    assert await redis.exists(redis_ops.lock_key("industrial_scada", "well-03")) == 0
    # IRREVERSIBLE 成功也写审计步骤（compensate_tool / compensate_args 为 NULL）
    steps = await pg.fetch(
        "SELECT step_order, tool_name, status, compensate_tool, compensate_args "
        "FROM saga_steps WHERE tx_id = $1::uuid ORDER BY step_order ASC",
        tx_id,
    )
    assert [(s["step_order"], s["tool_name"], s["status"]) for s in steps] == [
        (1, "log_inspection_event", "EXECUTED"),
        (2, "set_well_valve_state", "EXECUTED"),
    ]
    assert steps[1]["compensate_tool"] is None
    assert steps[1]["compensate_args"] is None
    # 未回滚：只有 hitl_interrupt 事件
    events = await read_events(redis, env.thread_id)
    assert [event for event, _ in events] == ["hitl_interrupt"]
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "RUNNING"
    )


async def test_hitl_edit_merges_edited_args(
    pg: Any, redis: Any, scada_env: ThreadEnv
) -> None:
    env = scada_env
    env.track_lock("well-03")
    args = {"node_id": "well-03", "target_state": "CLOSED", "reason": "overpressure"}
    valve_calls: list[dict[str, Any]] = []

    def valve(a: dict[str, Any]) -> dict[str, Any]:
        valve_calls.append(dict(a))
        return {"node_id": a["node_id"], "target_state": a["target_state"]}

    caller = FakeMcpCaller({"set_well_valve_state": valve})
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(
        thread_id=env.thread_id, domain_id="industrial_scada"
    )
    hitl = await coord.execute_tool(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert hitl.status == ToolStatus.HITL_REQUIRED
    assert hitl.hitl_request is not None
    await coord.suspend_for_hitl(tx_id=tx_id, hitl_request=hitl.hitl_request)

    outcome = await coord.resume_hitl(
        tx_id=tx_id,
        tool_name="set_well_valve_state",
        args=args,
        decision={"decision": "edit", "edited_args": {"target_state": "OPEN"}},
        executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
    )
    assert outcome.status == ToolStatus.SUCCEEDED
    # edit 按 key 覆盖原参数，不清空未改参数
    assert valve_calls == [
        {"node_id": "well-03", "target_state": "OPEN", "reason": "overpressure"}
    ]
    assert outcome.result == {"node_id": "well-03", "target_state": "OPEN"}
    rows = await pg.fetch(
        "SELECT args_json FROM saga_steps WHERE tx_id = $1::uuid", tx_id
    )
    assert len(rows) == 1
    assert _jsonb(rows[0]["args_json"]) == {
        "node_id": "well-03",
        "target_state": "OPEN",
        "reason": "overpressure",
    }
    assert await redis.exists(redis_ops.lock_key("industrial_scada", "well-03")) == 0
    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "ACTIVE"
    )


async def test_resume_hitl_invalid_decision_and_non_irreversible_tool(
    pg: Any, redis: Any, scada_env: ThreadEnv
) -> None:
    env = scada_env
    args = {"node_id": "well-03", "target_state": "CLOSED"}
    caller = FakeMcpCaller({})
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(
        thread_id=env.thread_id, domain_id="industrial_scada"
    )

    with pytest.raises(InvalidHitlDecision) as exc:
        await coord.resume_hitl(
            tx_id=tx_id,
            tool_name="set_well_valve_state",
            args=args,
            decision={"decision": "maybe"},
            executed_tools={"read_sensor_telemetry", "check_safety_interlock"},
        )
    assert str(exc.value.code) == "INVALID_HITL_DECISION"

    # 非 IRREVERSIBLE 工具不得走 HITL 恢复
    with pytest.raises(InvalidHitlDecision):
        await coord.resume_hitl(
            tx_id=tx_id,
            tool_name="log_inspection_event",
            args={"node_id": "well-03"},
            decision={"decision": "approve"},
            executed_tools={"read_sensor_telemetry"},
        )
    assert caller.calls == []
    assert (
        await pg.fetchval(
            "SELECT status FROM sessions WHERE thread_id = $1", env.thread_id
        )
        == "ACTIVE"
    )


# ============================================================================ 事务状态守卫


async def test_commit_marks_committed_and_blocks_further_execution(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    service = env.track_lock(f"svc-{uuid.uuid4().hex[:8]}")
    caller = FakeMcpCaller(_it_ops_handlers(service))
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")

    await coord.commit_transaction(tx_id)
    assert (
        await pg.fetchval(
            "SELECT status FROM saga_transactions WHERE tx_id = $1::uuid", tx_id
        )
        == "COMMITTED"
    )
    with pytest.raises(AegisError) as exc:
        await coord.execute_tool(
            tx_id=tx_id,
            tool_name="get_service_metrics",
            args={"service": service},
            executed_tools=set(),
        )
    assert str(exc.value.code) == "SAGA_TRANSACTION_NOT_ACTIVE"
    with pytest.raises(AegisError) as exc_rollback:
        await coord.rollback_transaction(tx_id, reason="too late")
    assert str(exc_rollback.value.code) == "SAGA_TRANSACTION_NOT_ACTIVE"
    assert caller.calls == []
    assert await read_events(redis, env.thread_id) == []


async def test_unknown_transaction_raises_not_found(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    caller = FakeMcpCaller({})
    coord = _coordinator(caller)
    missing_tx = str(uuid.uuid4())
    with pytest.raises(SagaTransactionNotFound) as exc:
        await coord.execute_tool(
            tx_id=missing_tx,
            tool_name="get_service_metrics",
            args={},
            executed_tools=set(),
        )
    assert str(exc.value.code) == "SAGA_TRANSACTION_NOT_FOUND"
    with pytest.raises(SagaTransactionNotFound):
        await coord.rollback_transaction(missing_tx, reason="missing")
    assert caller.calls == []


async def test_execute_tool_unknown_tool_raises_policy_not_found(
    pg: Any, redis: Any, it_ops_env: ThreadEnv
) -> None:
    env = it_ops_env
    caller = FakeMcpCaller({})
    coord = _coordinator(caller)
    tx_id = await coord.begin_transaction(thread_id=env.thread_id, domain_id="it_ops")
    with pytest.raises(PolicyNotFound) as exc:
        await coord.execute_tool(
            tx_id=tx_id,
            tool_name="not_a_tool",
            args={},
            executed_tools=set(),
        )
    assert str(exc.value.code) == "POLICY_NOT_FOUND"
    assert caller.calls == []
