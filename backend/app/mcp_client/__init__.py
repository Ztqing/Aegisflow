"""MCP 客户端注册表（SPEC §1.9.1、SPEC §1.9.2 / STAGE2_INTERFACES §3）。"""

from app.mcp_client.registry import (
    CircuitBreaker,
    McpCircuitOpenError,
    McpConnectionError,
    McpRegistry,
    McpToolError,
    default_endpoints,
)

__all__ = [
    "CircuitBreaker",
    "McpCircuitOpenError",
    "McpConnectionError",
    "McpRegistry",
    "McpToolError",
    "default_endpoints",
]
