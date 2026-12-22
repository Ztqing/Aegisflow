"""Stage 3 MCP registry 测试：真实工具发现/调用 + 注入 fake transport/时钟的
重试、指数退避、超时、熔断与坏 session 重连单元测试。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from contextlib import suppress
from types import SimpleNamespace
from typing import Any

import pytest

import app.mcp_client.registry as registry_mod
from app.core.errors import AegisError
from app.mcp_client.registry import (
    CircuitBreaker,
    CircuitState,
    McpCircuitOpenError,
    McpConnectionError,
    McpRegistry,
    McpToolError,
    _DomainConnection,
)

IT_OPS_TOOL_NAMES = sorted(
    [
        "get_service_metrics",
        "fetch_service_logs",
        "create_incident_ticket",
        "cancel_incident_ticket",
        "scale_deployment",
        "apply_config_patch",
        "rollback_config_patch",
    ]
)
INDUSTRIAL_TOOL_NAMES = sorted(
    [
        "read_sensor_telemetry",
        "check_safety_interlock",
        "log_inspection_event",
        "delete_inspection_event",
        "set_well_valve_state",
    ]
)


def _ok_result(payload: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(
        isError=False, structuredContent=dict(payload or {"status": "ok"}), content=[]
    )


def _error_result(text: str = "boom tool") -> Any:
    return SimpleNamespace(
        isError=True, structuredContent=None, content=[SimpleNamespace(text=text)]
    )


class FakeTransport:
    """实现 ``_DomainConnection.call`` 形态的注入式 fake transport。"""

    def __init__(self, actions: list[Any] | None = None) -> None:
        self.actions: deque[Any] = deque(actions or [])
        self.calls: list[tuple[str, dict[str, Any], float]] = []
        self.connected = True
        self.tools: list[dict[str, Any]] = []

    async def call(self, tool_name: str, args: dict[str, Any], *, timeout: float) -> Any:
        self.calls.append((tool_name, dict(args), timeout))
        action = self.actions.popleft()
        if isinstance(action, BaseException):
            raise action
        return action


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _make_registry(
    transport: Any,
    *,
    domain_id: str = "it_ops",
    retry_attempts: int = 2,
    retry_base_delay: float = 0.1,
    breaker_failure_threshold: int = 5,
    breaker_recovery_timeout: float = 30.0,
    sleep: Any = None,
    clock: Any = None,
) -> McpRegistry:
    async def _no_sleep(_seconds: float) -> None:
        return None

    registry = McpRegistry(
        endpoints={
            "it_ops": "http://fake/mcp",
            "industrial_scada": "http://fake/mcp",
        },
        retry_attempts=retry_attempts,
        retry_base_delay=retry_base_delay,
        breaker_failure_threshold=breaker_failure_threshold,
        breaker_recovery_timeout=breaker_recovery_timeout,
        sleep=sleep or _no_sleep,
        clock=clock or time.monotonic,
    )
    registry._connections[domain_id] = transport  # 注入 fake transport
    return registry


class TestRealMcpRegistry:
    async def test_real_servers_discovery_and_call_tool(self) -> None:
        registry = McpRegistry()
        await registry.start()
        try:
            assert sorted(registry.domains()) == ["industrial_scada", "it_ops"]
            assert registry.is_connected("it_ops") is True
            assert registry.is_connected("industrial_scada") is True

            it_tools = registry.tools_for("it_ops")
            assert sorted(tool["name"] for tool in it_tools) == IT_OPS_TOOL_NAMES
            ind_tools = registry.tools_for("industrial_scada")
            assert sorted(tool["name"] for tool in ind_tools) == INDUSTRIAL_TOOL_NAMES
            for tool in [*it_tools, *ind_tools]:
                schema = tool.get("inputSchema") or {}
                assert schema.get("type") == "object", f"{tool['name']} inputSchema 非 object"
                assert tool.get("description")

            metrics = await registry.call_tool(
                "it_ops", "get_service_metrics", {"service": "payment-svc", "window_minutes": 5}
            )
            assert metrics["service"] == "payment-svc"
            assert metrics["ui_block"]["block_type"] == "metric_chart"
            assert isinstance(metrics["data"]["series"], list) and metrics["data"]["series"]

            telemetry = await registry.call_tool(
                "industrial_scada",
                "read_sensor_telemetry",
                {"node_id": "well-03", "window_minutes": 5},
            )
            assert telemetry["node_id"] == "well-03"
            assert telemetry["ui_block"]["block_type"] == "metric_chart"
            assert isinstance(telemetry["valve_state"], str)

            with pytest.raises(AegisError) as excinfo:
                await registry.call_tool("unknown_domain", "get_service_metrics", {})
            assert excinfo.value.code == "DOMAIN_NOT_FOUND"
        finally:
            await registry.stop()


class TestRetryAndBackoff:
    async def test_exponential_backoff_after_transport_failures(self) -> None:
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        transport = FakeTransport([McpConnectionError("transport down")] * 3)
        registry = _make_registry(
            transport, retry_attempts=2, retry_base_delay=0.1, sleep=fake_sleep
        )
        with pytest.raises(McpConnectionError, match="failed after 3 attempt"):
            await registry.call_tool("it_ops", "get_service_metrics", {"service": "payment-svc"})
        assert [call[0] for call in transport.calls] == ["get_service_metrics"] * 3
        assert sleeps == [0.1, 0.2]
        assert registry.circuit_state("it_ops") == "CLOSED"

    async def test_retry_then_success_returns_parsed_result(self) -> None:
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        transport = FakeTransport([McpConnectionError("flaky"), _ok_result({"value": 7})])
        registry = _make_registry(
            transport, retry_attempts=1, retry_base_delay=0.05, sleep=fake_sleep
        )
        result = await registry.call_tool("it_ops", "get_service_metrics", {"service": "x"})
        assert result == {"value": 7}
        assert len(transport.calls) == 2
        assert sleeps == [0.05]
        assert registry.circuit_state("it_ops") == "CLOSED"

    async def test_tool_business_error_is_not_retried_and_does_not_open_breaker(self) -> None:
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        transport = FakeTransport([_error_result("invalid args"), _error_result("still bad")])
        registry = _make_registry(
            transport,
            retry_attempts=2,
            breaker_failure_threshold=1,
            sleep=fake_sleep,
        )
        with pytest.raises(McpToolError, match="invalid args"):
            await registry.call_tool("it_ops", "get_service_metrics", {})
        assert len(transport.calls) == 1
        assert sleeps == []
        assert registry.circuit_state("it_ops") == "CLOSED"
        # 连续工具业务错误也不计入熔断失败
        with pytest.raises(McpToolError, match="still bad"):
            await registry.call_tool("it_ops", "get_service_metrics", {})
        assert len(transport.calls) == 2
        assert registry.circuit_state("it_ops") == "CLOSED"


class TestTimeout:
    async def test_domain_connection_call_times_out(self) -> None:
        conn = _DomainConnection("it_ops", "http://fake/mcp")
        conn._connected.set()
        blocker = asyncio.create_task(asyncio.sleep(5))
        conn._task = blocker
        try:
            started = time.monotonic()
            with pytest.raises(McpConnectionError, match="timed out"):
                await conn.call("get_service_metrics", {}, timeout=0.05)
            assert time.monotonic() - started < 1.0
        finally:
            blocker.cancel()
            with suppress(asyncio.CancelledError):
                await blocker

    async def test_domain_connection_call_fails_when_not_connected(self) -> None:
        conn = _DomainConnection("it_ops", "http://fake/mcp")
        blocker = asyncio.create_task(asyncio.sleep(5))
        conn._task = blocker
        try:
            with pytest.raises(McpConnectionError, match="not connected"):
                await conn.call("get_service_metrics", {}, timeout=0.05)
        finally:
            blocker.cancel()
            with suppress(asyncio.CancelledError):
                await blocker


class TestCircuitBreaker:
    async def test_open_circuit_rejects_then_half_open_probe_recovers(self) -> None:
        clock = FakeClock()
        transport = FakeTransport(
            [
                McpConnectionError("fail-1"),
                McpConnectionError("fail-2"),
                McpConnectionError("probe-fail"),
                _ok_result({"recovered": True}),
            ]
        )
        registry = _make_registry(
            transport,
            retry_attempts=0,
            breaker_failure_threshold=2,
            breaker_recovery_timeout=30.0,
            clock=clock,
        )
        for _ in range(2):
            with pytest.raises(McpConnectionError):
                await registry.call_tool("it_ops", "get_service_metrics", {})
        assert registry.circuit_state("it_ops") == "OPEN"
        assert len(transport.calls) == 2

        # OPEN 快速失败：不触达 transport
        with pytest.raises(McpCircuitOpenError):
            await registry.call_tool("it_ops", "get_service_metrics", {})
        assert len(transport.calls) == 2

        # 冷却到期 → HALF_OPEN 放行单探测；探测失败重新 OPEN
        clock.now += 30.0
        assert registry.circuit_state("it_ops") == "HALF_OPEN"
        with pytest.raises(McpConnectionError):
            await registry.call_tool("it_ops", "get_service_metrics", {})
        assert len(transport.calls) == 3
        assert registry.circuit_state("it_ops") == "OPEN"

        # 再次冷却后探测成功 → CLOSED
        clock.now += 30.0
        result = await registry.call_tool("it_ops", "get_service_metrics", {})
        assert result == {"recovered": True}
        assert len(transport.calls) == 4
        assert registry.circuit_state("it_ops") == "CLOSED"

    def test_half_open_allows_only_limited_probe_calls(self) -> None:
        clock = FakeClock()
        breaker = CircuitBreaker(
            name="it_ops",
            failure_threshold=1,
            recovery_timeout=10.0,
            half_open_max_calls=1,
            clock=clock,
        )
        assert breaker.allow() is True
        breaker.record_failure()
        assert breaker.state is CircuitState.OPEN
        assert breaker.allow() is False
        clock.now += 10.0
        assert breaker.state is CircuitState.HALF_OPEN
        assert breaker.allow() is True
        assert breaker.allow() is False, "HALF_OPEN 只应放行 1 个探测请求"
        breaker.record_success()
        assert breaker.state is CircuitState.CLOSED
        assert breaker.allow() is True


class _TerminatedSession:
    """模拟 MCP 容器重启后 ClientSession 抛 'Session terminated' 的坏 session。"""

    def __init__(self) -> None:
        self.call_count = 0

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        self.call_count += 1
        raise RuntimeError("Session terminated")


async def _start_serve_connection(domain: str = "industrial_scada") -> tuple[Any, Any]:
    conn = _DomainConnection(domain, "http://fake/mcp")
    session = _TerminatedSession()
    conn._connected.set()
    conn._task = asyncio.create_task(conn._serve(session))
    await asyncio.sleep(0)
    return conn, session


async def _stop_serve_connection(conn: Any) -> None:
    task = conn._task
    if task is not None and not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class TestTerminatedSessionReconnect:
    """主理人在真实服务烟测中发现的坏 session / 熔断问题（应触发 Engineer 修复）。"""

    async def test_domain_connection_clears_connected_when_session_terminates(self) -> None:
        conn, session = await _start_serve_connection()
        try:
            with pytest.raises(RuntimeError, match="Session terminated"):
                await conn.call("read_sensor_telemetry", {}, timeout=1.0)
            assert session.call_count == 1
            assert conn.connected is False, (
                "session 抛 'Session terminated' 后 _connected 仍为 True：_dispatch 吞掉异常且"
                " _serve 不退出，_run 不会重连，/health 误报 mcp=true"
            )
        finally:
            await _stop_serve_connection(conn)

    async def test_registry_reports_disconnected_after_session_terminated(self) -> None:
        clock = FakeClock()
        registry = _make_registry(
            FakeTransport(),
            domain_id="industrial_scada",
            retry_attempts=0,
            breaker_failure_threshold=2,
            breaker_recovery_timeout=30.0,
            clock=clock,
        )
        conn, session = await _start_serve_connection()
        registry._connections["industrial_scada"] = conn
        try:
            for _ in range(2):
                with pytest.raises(McpConnectionError):
                    await registry.call_tool("industrial_scada", "read_sensor_telemetry", {})
            assert registry.circuit_state("industrial_scada") == "OPEN"
            assert session.call_count == 2
            assert registry.is_connected("industrial_scada") is False, (
                "session 已终止且熔断 OPEN，但 is_connected 仍返回 True（/health mcp=true 失真）"
            )
        finally:
            await _stop_serve_connection(conn)

    async def test_registry_half_open_probe_reuses_terminated_session(self) -> None:
        clock = FakeClock()
        registry = _make_registry(
            FakeTransport(),
            domain_id="industrial_scada",
            retry_attempts=0,
            breaker_failure_threshold=2,
            breaker_recovery_timeout=30.0,
            clock=clock,
        )
        conn, session = await _start_serve_connection()
        registry._connections["industrial_scada"] = conn
        try:
            for _ in range(2):
                with pytest.raises(McpConnectionError):
                    await registry.call_tool("industrial_scada", "read_sensor_telemetry", {})
            assert registry.circuit_state("industrial_scada") == "OPEN"
            clock.now += 30.0
            assert registry.circuit_state("industrial_scada") == "HALF_OPEN"
            before = session.call_count
            with pytest.raises(McpConnectionError):
                await registry.call_tool("industrial_scada", "read_sensor_telemetry", {})
            assert session.call_count == before, (
                "HALF_OPEN 冷却到期后的探测仍发送到已终止的旧 session"
                f"（session.call_tool 次数 {before}->{session.call_count}），未重建连接"
            )
        finally:
            await _stop_serve_connection(conn)


class _FakeTool:
    def __init__(self, name: str) -> None:
        self.name = name

    def model_dump(self, by_alias: bool = True, exclude_none: bool = True) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": "fake tool",
            "inputSchema": {"type": "object"},
        }


class _FakeReconnectSession:
    def __init__(self, index: int) -> None:
        self.index = index
        self.call_count = 0

    async def initialize(self) -> None:
        return None

    async def list_tools(self) -> Any:
        return SimpleNamespace(tools=[_FakeTool(f"tool_{self.index}")])

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        self.call_count += 1
        if self.index == 0:
            raise RuntimeError("Session terminated")
        return SimpleNamespace(
            isError=False,
            structuredContent={"ok": True, "session": self.index},
            content=[],
        )


class TestReconnectAfterInvalidation:
    async def test_domain_connection_reconnects_new_session_and_refreshes_tools(
        self, monkeypatch: Any
    ) -> None:
        sessions: list[_FakeReconnectSession] = []
        closed: list[int] = []

        class FakeClientSession:
            def __init__(self, read_stream: Any, write_stream: Any) -> None:
                self.index = len(sessions)
                self.session = _FakeReconnectSession(self.index)
                sessions.append(self.session)

            async def __aenter__(self) -> _FakeReconnectSession:
                return self.session

            async def __aexit__(self, *args: Any) -> bool:
                closed.append(self.index)
                return False

        class FakeStreamContext:
            async def __aenter__(self) -> tuple[Any, Any, Any]:
                return (object(), object(), lambda: None)

            async def __aexit__(self, *args: Any) -> bool:
                return False

        monkeypatch.setattr(registry_mod, "ClientSession", FakeClientSession)
        monkeypatch.setattr(
            registry_mod,
            "streamable_http_client",
            lambda url, http_client=None: FakeStreamContext(),
        )
        conn = _DomainConnection(
            "it_ops",
            "http://fake/mcp",
            connect_timeout=2.0,
            reconnect_base_delay=0.05,
            reconnect_max_delay=0.05,
        )
        await conn.start()
        try:
            assert conn.connected is True
            assert len(sessions) == 1
            assert [tool["name"] for tool in conn.tools] == ["tool_0"]

            with pytest.raises(RuntimeError, match="Session terminated"):
                await conn.call("get_service_metrics", {}, timeout=1.0)
            assert conn.connected is False

            loop = asyncio.get_running_loop()
            deadline = loop.time() + 3.0
            while (not conn.connected or len(sessions) < 2) and loop.time() < deadline:
                await asyncio.sleep(0.02)

            assert len(sessions) >= 2, "session 失效后 _run 未重建新 session"
            assert conn.connected is True
            assert 0 in closed, "旧 session 上下文未退出（anyio scope 需在 _run 任务内释放）"
            assert [tool["name"] for tool in conn.tools] == ["tool_1"], "重连后工具目录未刷新"
            raw = await conn.call("get_service_metrics", {}, timeout=1.0)
            assert raw.structuredContent == {"ok": True, "session": 1}
            assert sessions[1].call_count == 1
        finally:
            await conn.stop()

    async def test_concurrent_in_flight_calls_fail_fast_when_session_invalidated(self) -> None:
        class RacingSession:
            def __init__(self) -> None:
                self.entered = 0
                self.first_started = asyncio.Event()
                self.second_entered = asyncio.Event()

            async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
                self.entered += 1
                if self.entered == 1:
                    self.first_started.set()
                    await self.second_entered.wait()
                    raise RuntimeError("Session terminated")
                self.second_entered.set()
                await asyncio.sleep(5)
                return SimpleNamespace(isError=False, structuredContent={}, content=[])

        conn = _DomainConnection("it_ops", "http://fake/mcp")
        session = RacingSession()
        conn._connected.set()
        conn._task = asyncio.create_task(conn._serve(session))
        await asyncio.sleep(0)
        try:
            first = asyncio.create_task(conn.call("get_service_metrics", {}, timeout=2.0))
            await asyncio.wait_for(session.first_started.wait(), timeout=1.0)
            second = asyncio.create_task(conn.call("fetch_service_logs", {}, timeout=2.0))
            results = await asyncio.wait_for(
                asyncio.gather(first, second, return_exceptions=True), timeout=2.0
            )
            errors = [item for item in results if isinstance(item, BaseException)]
            assert len(errors) == 2, f"两个在途调用都应失败：{results}"
            assert any(
                isinstance(err, RuntimeError) and "Session terminated" in str(err) for err in errors
            )
            assert any(isinstance(err, McpConnectionError) for err in errors), (
                f"在途并发调用应收到连接失效错误而不是挂起：{errors}"
            )
            assert conn.connected is False
            assert conn._invalidated.is_set() is True
        finally:
            await _stop_serve_connection(conn)

    async def test_tool_business_error_keeps_session_connected_without_reconnect(self) -> None:
        class BusinessErrorSession:
            def __init__(self) -> None:
                self.call_count = 0

            async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
                self.call_count += 1
                return SimpleNamespace(
                    isError=True,
                    structuredContent=None,
                    content=[SimpleNamespace(text="invalid arguments for tool")],
                )

        session = BusinessErrorSession()
        conn = _DomainConnection("it_ops", "http://fake/mcp")
        conn._connected.set()
        conn._task = asyncio.create_task(conn._serve(session))
        await asyncio.sleep(0)
        registry = _make_registry(conn, domain_id="it_ops", retry_attempts=2)
        try:
            with pytest.raises(McpToolError, match="invalid arguments for tool"):
                await registry.call_tool("it_ops", "get_service_metrics", {})
            assert session.call_count == 1, "业务错误不应重试"
            assert conn.connected is True, "业务错误不应清 connected 触发重连"
            assert conn._invalidated.is_set() is False
            assert not conn._task.done(), "业务错误不应退出 serve 循环/重建 session"
            assert registry.circuit_state("it_ops") == "CLOSED"
        finally:
            await _stop_serve_connection(conn)
