"""MCP Server 连接池、工具发现、重试与熔断封装（mcp 1.30 Streamable HTTP）。

实现 ``app.core.ports.McpCaller`` 协议的 ``async call_tool(domain_id, tool_name, args)``：

* **连接生命周期**：每个 domain 一个后台任务独占 ``streamable_http_client`` +
  ``ClientSession``（anyio cancel scope 必须在创建它的同一个任务里退出），lifespan 调
  :meth:`McpRegistry.start` 建立连接并发现工具，:meth:`McpRegistry.stop` 关闭；连接
  断开后后台任务按指数退避自动重连并刷新工具目录；
* **工具发现**：连接建立后调用 ``list_tools``，``Tool.model_dump()`` 供
  ``ContextManager.set_domain_tools`` 消费；
* **per-tool 超时**：超时预算取 ``ToolPolicy.timeout_sec``（比协调器外层的
  ``asyncio.wait_for`` 略短，保证超时由本层以明确错误返回）；
* **指数退避重试**：传输类失败（连接错误 / 超时 / 协议错误）在剩余时间预算内重试，
  退避 ``base * 2**i``；MCP 工具业务错误（``isError=True``）是确定性失败，不重试；
* **熔断**：按 domain 维护 CLOSED → OPEN → HALF_OPEN 状态机，连续失败达到阈值后
  快速失败，冷却期后放行单个探测请求。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.config import settings
from app.core.errors import AegisError, ErrorCode
from app.core.logging import log_event
from app.core.saga.policy import get_tool_policy

logger = logging.getLogger(__name__)


class McpConnectionError(RuntimeError):
    """MCP 传输层失败（连接断开、超时、协议错误）。"""


class McpToolError(RuntimeError):
    """MCP 工具已执行但返回业务错误（``CallToolResult.isError=True``）。"""


class McpCircuitOpenError(RuntimeError):
    """熔断器处于 OPEN 状态，调用被快速拒绝。"""


class CircuitState(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """按 domain 维度的失败计数器 + 半开探测状态机。"""

    def __init__(
        self,
        *,
        name: str,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self._failure_threshold = max(1, int(failure_threshold))
        self._recovery_timeout = max(0.0, float(recovery_timeout))
        self._half_open_max_calls = max(1, int(half_open_max_calls))
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._half_open_in_flight = 0

    @property
    def state(self) -> CircuitState:
        if self._state is CircuitState.OPEN:
            if self._clock() - self._opened_at >= self._recovery_timeout:
                return CircuitState.HALF_OPEN
        return self._state

    def allow(self) -> bool:
        """本次调用是否放行（OPEN 冷却到期后转入 HALF_OPEN 并放行有限探测）。"""
        now = self._clock()
        if self._state is CircuitState.CLOSED:
            return True
        if self._state is CircuitState.OPEN:
            if now - self._opened_at >= self._recovery_timeout:
                self._state = CircuitState.HALF_OPEN
                self._half_open_in_flight = 1
                return True
            return False
        # HALF_OPEN：只允许有限个探测请求
        if self._half_open_in_flight < self._half_open_max_calls:
            self._half_open_in_flight += 1
            return True
        return False

    def record_success(self) -> None:
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._half_open_in_flight = 0

    def record_failure(self) -> None:
        if self._state is CircuitState.HALF_OPEN:
            self._open()
            return
        self._failures += 1
        if self._failures >= self._failure_threshold:
            self._open()

    def _open(self) -> None:
        self._state = CircuitState.OPEN
        self._opened_at = self._clock()
        self._half_open_in_flight = 0


@dataclass
class _CallRequest:
    tool_name: str
    args: dict[str, Any]
    future: asyncio.Future[Any] = field(repr=False)


def _extract_text(result: Any) -> str:
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text:
            parts.append(text)
    return "\n".join(parts).strip()


def _parse_call_result(result: Any) -> dict[str, Any]:
    """把 ``CallToolResult`` 规整为 JSON object；``isError=True`` 抛 ``McpToolError``。"""
    if bool(getattr(result, "isError", False)):
        message = _extract_text(result) or "MCP tool returned an error"
        raise McpToolError(message)
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, Mapping):
        return dict(structured)
    text = _extract_text(result)
    if text:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"content": text}
        if isinstance(parsed, dict):
            return parsed
        return {"result": parsed}
    return {}


class _DomainConnection:
    """单个 domain 的 MCP Streamable HTTP 长连接（由独立后台任务持有）。"""

    def __init__(
        self,
        domain_id: str,
        url: str,
        *,
        connect_timeout: float = 8.0,
        reconnect_base_delay: float = 0.5,
        reconnect_max_delay: float = 8.0,
    ) -> None:
        self.domain_id = domain_id
        self.url = url
        self._connect_timeout = max(0.5, float(connect_timeout))
        self._reconnect_base_delay = max(0.05, float(reconnect_base_delay))
        self._reconnect_max_delay = max(self._reconnect_base_delay, float(reconnect_max_delay))
        self._queue: asyncio.Queue[_CallRequest | None] = asyncio.Queue()
        self._pending: set[asyncio.Future[Any]] = set()
        self._tools: list[dict[str, Any]] = []
        self._connected = asyncio.Event()
        # _invalidated：某次 session.call_tool 抛传输/协议异常后置位，_run 据此退出当前
        # session 上下文并重建连接（新 ClientSession + 重新 list_tools）
        self._invalidated = asyncio.Event()
        # _serving：当前 ``_serve`` 循环是否仍在消费请求队列（_run 断开/重连期间为 False）
        self._serving = False
        self._stopping = False
        self._task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ 状态

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    @property
    def tools(self) -> list[dict[str, Any]]:
        return [dict(tool) for tool in self._tools]

    # ------------------------------------------------------------------ 生命周期

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name=f"mcp-connection-{self.domain_id}")
        # 等待首次连接完成（成功或超时）；失败不阻塞应用启动，后台任务持续重连
        with suppress(TimeoutError):
            await asyncio.wait_for(self._connected.wait(), timeout=self._connect_timeout + 1.0)

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        if task is None:
            return
        with suppress(Exception):
            self._queue.put_nowait(None)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
        except (TimeoutError, asyncio.CancelledError, Exception):
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        self._task = None
        self._connected.clear()
        self._fail_pending(McpConnectionError(f"mcp connection for {self.domain_id} closed"))

    async def _run(self) -> None:
        attempt = 0
        while not self._stopping:
            self._invalidated.clear()
            try:
                timeout = httpx.Timeout(
                    self._connect_timeout + 30.0,
                    connect=min(5.0, self._connect_timeout),
                    read=max(self._connect_timeout + 30.0, 60.0),
                )
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with streamable_http_client(self.url, http_client=client) as (
                        read_stream,
                        write_stream,
                        _get_session_id,
                    ):
                        async with ClientSession(read_stream, write_stream) as session:
                            await asyncio.wait_for(
                                session.initialize(), timeout=self._connect_timeout
                            )
                            listed = await asyncio.wait_for(
                                session.list_tools(), timeout=self._connect_timeout
                            )
                            self._tools = [
                                tool.model_dump(by_alias=True, exclude_none=True)
                                for tool in listed.tools
                            ]
                            self._connected.set()
                            attempt = 0
                            log_event(
                                logger,
                                "mcp_connected",
                                domain_id=self.domain_id,
                                tool_count=len(self._tools),
                            )
                            await self._serve_until_invalidated(session)
                            # 正常返回只可能是 session 被判定失效：退出 with 块关闭旧
                            # session / 传输后，由下一轮循环用新 ClientSession 重建
                            log_event(
                                logger,
                                "mcp_reconnecting",
                                level=logging.WARNING,
                                domain_id=self.domain_id,
                            )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 连接/协议错误：断开重连
                log_event(
                    logger,
                    "mcp_connection_lost",
                    level=logging.WARNING,
                    domain_id=self.domain_id,
                    error=type(exc).__name__,
                    error_detail=str(exc)[:300],
                )
            finally:
                self._connected.clear()
                self._fail_pending(
                    McpConnectionError(f"mcp connection for {self.domain_id} lost")
                )
            if self._stopping:
                break
            attempt += 1
            delay = min(
                self._reconnect_base_delay * (2 ** (attempt - 1)), self._reconnect_max_delay
            )
            await asyncio.sleep(delay)

    async def _serve_until_invalidated(self, session: ClientSession) -> None:
        """在当前 session 上消费请求，直到 session 失效（``_invalidated``）或停止。

        失效时只取消 ``_serve`` 子任务并返回，由 :meth:`_run` 退出 ``ClientSession`` /
        ``streamable_http_client`` 上下文（anyio cancel scope 必须在其所属任务里退出）
        再建立全新 session；不在 ``_dispatch`` 里取消连接循环自身。
        """
        serve_task = asyncio.create_task(self._serve(session))
        invalid_task = asyncio.create_task(self._invalidated.wait())
        try:
            done, _ = await asyncio.wait(
                {serve_task, invalid_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if serve_task in done:
                exc = serve_task.exception()
                if exc is not None:
                    raise exc
        finally:
            for task in (serve_task, invalid_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(serve_task, invalid_task, return_exceptions=True)

    async def _serve(self, session: ClientSession) -> None:
        handlers: set[asyncio.Task[None]] = set()
        self._serving = True
        try:
            while not self._stopping:
                request = await self._queue.get()
                if request is None:
                    break
                if request.future.done():
                    continue
                handler = asyncio.create_task(self._dispatch(session, request))
                handlers.add(handler)
                handler.add_done_callback(handlers.discard)
        finally:
            self._serving = False
            for handler in list(handlers):
                handler.cancel()
            if handlers:
                await asyncio.gather(*handlers, return_exceptions=True)
            self._connected.clear()
            self._fail_pending(
                McpConnectionError(f"mcp connection for {self.domain_id} lost")
            )

    async def _dispatch(self, session: ClientSession, request: _CallRequest) -> None:
        if request.future.done():
            return
        try:
            result = await session.call_tool(request.tool_name, arguments=request.args)
        except asyncio.CancelledError:
            if not request.future.done():
                request.future.set_exception(
                    McpConnectionError(f"mcp call {request.tool_name} cancelled")
                )
            raise
        except Exception as exc:
            # 传输/协议异常（如容器重启后的 "Session terminated"）：当前 session 已不可信。
            # 先把原始异常交给本次调用方，再让整条连接失效：清 connected、失败其余在途
            # future、置位 _invalidated 唤醒 _run 退出旧 session 并重建新 session。
            if not request.future.done():
                request.future.set_exception(exc)
            self._invalidate(exc)
        else:
            if not request.future.done():
                request.future.set_result(result)

    def _invalidate(self, exc: BaseException) -> None:
        """把当前 session 标记为失效（幂等；任何在途调用都会失败而不是挂起）。"""
        already_invalidated = self._invalidated.is_set()
        self._connected.clear()
        self._invalidated.set()
        if not already_invalidated:
            log_event(
                logger,
                "mcp_session_invalidated",
                level=logging.WARNING,
                domain_id=self.domain_id,
                error=type(exc).__name__,
                error_detail=str(exc)[:300],
            )
        self._fail_pending(
            McpConnectionError(
                f"mcp connection for {self.domain_id} lost: {type(exc).__name__}: {str(exc)[:200]}"
            )
        )

    def _fail_pending(self, exc: Exception) -> None:
        for future in list(self._pending):
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()

    async def restart(self) -> None:
        """强制废弃当前 session 并在后台重建连接。

        用于熔断 HALF_OPEN 探测前：若当前没有健康 session（``_connected`` 且正在 serve），
        取消旧连接任务（退出其 session 上下文）并启动新的 ``_run``，探测不会发往已失效的
        旧 session；若已有重建好的健康 session 则直接复用。
        """
        if self._connected.is_set() and self._serving:
            return
        self._invalidated.set()
        old_task = self._task
        if old_task is not None and not old_task.done():
            old_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await old_task
        self._connected.clear()
        self._serving = False
        self._fail_pending(McpConnectionError(f"mcp connection for {self.domain_id} restarted"))
        if self._stopping:
            self._task = None
            return
        self._invalidated.clear()
        self._task = asyncio.create_task(self._run(), name=f"mcp-connection-{self.domain_id}")

    # ------------------------------------------------------------------ 调用

    async def call(self, tool_name: str, args: dict[str, Any], *, timeout: float) -> Any:
        if self._task is None or self._task.done():
            raise McpConnectionError(f"mcp connection for {self.domain_id} is not running")
        if not self._connected.is_set():
            if self._serving:
                # 旧 session 刚被判定失效、_run 尚未拆完它的极短窗口（以及单元测试直接
                # 运行 _serve 的场景）：仍把请求交给当前 session，让它在失效 session 上
                # 立刻失败并驱动上层熔断/重连，而不是无限等待 connected。
                pass
            else:
                # 正在重连 / 尚未连接：短暂等待重连完成（最多 1s 或剩余预算）
                grace = min(max(0.0, float(timeout)), 1.0)
                try:
                    if grace <= 0:
                        raise TimeoutError
                    await asyncio.wait_for(self._connected.wait(), timeout=grace)
                except TimeoutError as exc:
                    raise McpConnectionError(
                        f"mcp server for {self.domain_id} is not connected"
                    ) from exc
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending.add(future)
        future.add_done_callback(self._pending.discard)
        self._queue.put_nowait(_CallRequest(tool_name=tool_name, args=dict(args), future=future))
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except TimeoutError as exc:
            raise McpConnectionError(
                f"mcp tool {tool_name} timed out after {timeout:.1f}s"
            ) from exc


def default_endpoints() -> dict[str, str]:
    """两套内置 MCP Server 的端点（全部来自 settings）。"""
    return {
        "it_ops": settings.MCP_IT_OPS_URL,
        "industrial_scada": settings.MCP_INDUSTRIAL_URL,
    }


class McpRegistry:
    """MCP 注册表：实现 ``McpCaller``，并负责连接生命周期、工具发现、重试与熔断。"""

    def __init__(
        self,
        *,
        endpoints: Mapping[str, str] | None = None,
        retry_attempts: int = 2,
        retry_base_delay: float = 0.25,
        breaker_failure_threshold: int = 5,
        breaker_recovery_timeout: float = 30.0,
        connect_timeout: float = 8.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        resolved = dict(endpoints) if endpoints is not None else default_endpoints()
        self._connections: dict[str, _DomainConnection] = {
            domain_id: _DomainConnection(domain_id, url, connect_timeout=connect_timeout)
            for domain_id, url in resolved.items()
        }
        self._breakers: dict[str, CircuitBreaker] = {
            domain_id: CircuitBreaker(
                name=domain_id,
                failure_threshold=breaker_failure_threshold,
                recovery_timeout=breaker_recovery_timeout,
                clock=clock,
            )
            for domain_id in resolved
        }
        self._retry_attempts = max(0, int(retry_attempts))
        self._retry_base_delay = max(0.0, float(retry_base_delay))
        self._sleep = sleep
        self._clock = clock

    # ------------------------------------------------------------------ 生命周期

    async def start(self) -> None:
        """并发建立全部 domain 的连接并发现工具（单 domain 失败不阻塞其它 domain）。"""
        await asyncio.gather(
            *(connection.start() for connection in self._connections.values()),
            return_exceptions=True,
        )

    async def stop(self) -> None:
        """关闭所有 MCP 连接。"""
        await asyncio.gather(
            *(connection.stop() for connection in self._connections.values()),
            return_exceptions=True,
        )

    # ------------------------------------------------------------------ 工具发现

    def domains(self) -> list[str]:
        return list(self._connections)

    def is_connected(self, domain_id: str) -> bool:
        connection = self._connections.get(domain_id)
        return bool(connection and connection.connected)

    def tools_for(self, domain_id: str) -> list[dict[str, Any]]:
        """某 domain 已发现的工具 schema 列表（MCP ``Tool.model_dump()`` 形态）。"""
        connection = self._connections.get(domain_id)
        return connection.tools if connection is not None else []

    def tool_catalog(self) -> dict[str, list[dict[str, Any]]]:
        return {domain_id: connection.tools for domain_id, connection in self._connections.items()}

    def circuit_state(self, domain_id: str) -> str:
        breaker = self._breakers.get(domain_id)
        return breaker.state.value if breaker is not None else CircuitState.CLOSED.value

    # ------------------------------------------------------------------ McpCaller

    async def call_tool(
        self, domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        """调用 MCP 工具：熔断检查 → 超时预算内指数退避重试 → 解析为 JSON object。"""
        connection = self._connections.get(domain_id)
        if connection is None:
            raise AegisError(
                ErrorCode.DOMAIN_NOT_FOUND, f"no MCP endpoint registered for domain: {domain_id}"
            )
        policy = get_tool_policy(domain_id, tool_name)
        breaker = self._breakers[domain_id]
        if not breaker.allow():
            raise McpCircuitOpenError(
                f"circuit breaker is OPEN for domain {domain_id}; rejected tool {tool_name}"
            )
        if breaker.state is CircuitState.HALF_OPEN:
            # 冷却到期后的探测：确保走重建后的新 session（若旧 session 已失效则强制重建）
            restart_connection = getattr(connection, "restart", None)
            if callable(restart_connection):
                await restart_connection()

        # 留出少量余量：协调器外层还有一层 asyncio.wait_for(timeout=policy.timeout_sec)
        budget = max(0.05, float(policy.timeout_sec) - 0.25)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget
        max_attempts = 1 + self._retry_attempts
        last_error: Exception | None = None
        attempts_made = 0

        for attempt_index in range(max_attempts):
            remaining = deadline - loop.time()
            if remaining <= 0.02:
                break
            attempts_made += 1
            try:
                raw = await connection.call(tool_name, dict(args), timeout=remaining)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = exc
                if attempt_index < max_attempts - 1:
                    delay = min(
                        self._retry_base_delay * (2**attempt_index),
                        max(0.0, deadline - loop.time() - 0.05),
                    )
                    if delay > 0:
                        await self._sleep(delay)
                continue
            try:
                parsed = _parse_call_result(raw)
            except McpToolError:
                # 工具业务错误：服务端连接正常，不计入熔断失败也不重试
                breaker.record_success()
                raise
            breaker.record_success()
            return parsed

        breaker.record_failure()
        message = str(last_error) if last_error is not None else "timeout budget exhausted"
        raise McpConnectionError(
            f"tool {tool_name} failed after {max(attempts_made, 1)} attempt(s): {message}"
        )


# 兼容直接读取时间基准的调用方（测试可注入自己的 clock）
__all__ = [
    "CircuitBreaker",
    "CircuitState",
    "McpCircuitOpenError",
    "McpConnectionError",
    "McpRegistry",
    "McpToolError",
    "default_endpoints",
]
