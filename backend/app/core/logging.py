"""结构化 JSON 日志（CODING_STANDARDS §1.3）。

所有日志统一输出单行 JSON，固定字段：

``timestamp`` / ``level`` / ``logger`` / ``event`` / ``thread_id`` / ``tx_id`` / ``node``

调用方通过 ``extra={"thread_id": ..., "tx_id": ..., "node": ...}`` 绑定上下文，其它
extra 字段会原样并入 JSON；所有字符串经 :func:`app.core.redaction.sanitize` 脱敏，
绝不输出 API Key、数据库密码或认证 Header。
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.core.redaction import sanitize

# logging.LogRecord 的内置属性：不当作业务 extra 输出
_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
    }
)
_RESERVED_PAYLOAD_KEYS = frozenset({"timestamp", "level", "logger", "event"})


class JsonLogFormatter(logging.Formatter):
    """把 ``LogRecord`` 渲染为单行 JSON（含固定上下文字段与脱敏后的 extra）。"""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = (
            datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
            "thread_id": getattr(record, "thread_id", None),
            "tx_id": getattr(record, "tx_id", None),
            "node": getattr(record, "node", None),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key in payload or key in _RESERVED_PAYLOAD_KEYS:
                continue
            if key.startswith("_"):
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(sanitize(payload), ensure_ascii=False, default=str)


def configure_logging(level: int = logging.INFO) -> None:
    """配置根日志器与 uvicorn 日志器输出 JSON（幂等，可重复调用）。"""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    root.setLevel(level)
    # 幂等：已配置过本格式器时不重复挂 handler
    if not any(isinstance(existing.formatter, JsonLogFormatter) for existing in root.handlers):
        root.handlers = [handler]
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = [handler]
        uvicorn_logger.propagate = False
    # 第三方 HTTP / MCP 客户端的 INFO 级逐请求日志过于嘈杂，只保留 WARNING 以上
    for name in ("httpx", "httpx2", "httpcore", "mcp", "mcp.client.streamable_http"):
        logging.getLogger(name).setLevel(logging.WARNING)


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    level: int = logging.INFO,
    thread_id: str | None = None,
    tx_id: str | None = None,
    node: str | None = None,
    **fields: Any,
) -> None:
    """输出一条带上下文字段的结构化日志。"""
    extra: dict[str, Any] = {"thread_id": thread_id, "tx_id": tx_id, "node": node}
    extra.update(fields)
    logger.log(level, event, extra=extra)
