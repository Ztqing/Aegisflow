"""统一错误码响应与全局异常处理器（CODING_STANDARDS §1.3）。

所有非流式错误响应体统一为::

    {"code": "ERROR_CODE", "message": "human readable", "detail": {...}}

HTTP 状态码由错误码映射；限流错误额外带 ``Retry-After`` 头。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import AegisError, ErrorCode
from app.core.redaction import redact_text

logger = logging.getLogger(__name__)

_STATUS_BY_CODE: dict[str, int] = {
    ErrorCode.PRECONDITION_VIOLATION.value: 409,
    ErrorCode.LOCK_CONFLICT.value: 409,
    ErrorCode.RATE_LIMIT_EXCEEDED.value: 429,
    ErrorCode.TOOL_EXECUTION_FAILED.value: 502,
    ErrorCode.HITL_REJECTED.value: 409,
    ErrorCode.MAX_STEPS_EXCEEDED.value: 409,
    ErrorCode.POLICY_NOT_FOUND.value: 404,
    ErrorCode.SAGA_TRANSACTION_NOT_FOUND.value: 404,
    ErrorCode.SAGA_TRANSACTION_NOT_ACTIVE.value: 409,
    ErrorCode.ARTIFACT_NOT_FOUND.value: 404,
    ErrorCode.COMPENSATE_ARG_MISSING.value: 500,
    ErrorCode.INVALID_HITL_DECISION.value: 400,
    ErrorCode.INVALID_ARGUMENTS.value: 400,
    ErrorCode.INVALID_HISTORY.value: 400,
    ErrorCode.DOMAIN_NOT_FOUND.value: 404,
    ErrorCode.EMBEDDING_ERROR.value: 502,
    # Stage 3 API 扩展码
    "THREAD_NOT_FOUND": 404,
    "CHECKPOINT_NOT_FOUND": 404,
    "THREAD_INTERRUPTED": 409,
    "THREAD_NOT_INTERRUPTED": 409,
    "EVAL_RUNNER_UNAVAILABLE": 503,
    "EVAL_RUNNER_BUSY": 409,
    "EVAL_RUNNER_FAILED": 502,
    "NOT_FOUND": 404,
    "METHOD_NOT_ALLOWED": 405,
    "INTERNAL_ERROR": 500,
}


def status_for_code(code: str) -> int:
    return _STATUS_BY_CODE.get(code, 400)


def error_response(
    code: str,
    message: str,
    detail: dict[str, Any] | None = None,
    *,
    status_code: int | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = {"code": code, "message": message, "detail": dict(detail or {})}
    return JSONResponse(
        status_code=status_code if status_code is not None else status_for_code(code),
        content=body,
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """注册 AegisError / 请求校验 / HTTPException / 未捕获异常的统一处理器。"""

    @app.exception_handler(AegisError)
    async def _handle_aegis_error(request: Request, exc: AegisError) -> JSONResponse:
        return error_response(exc.code, exc.message, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
            for error in exc.errors()
        ]
        return error_response(
            ErrorCode.INVALID_ARGUMENTS.value,
            "request validation failed",
            {"errors": errors},
            status_code=422,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(
            exc.status_code, f"HTTP_{exc.status_code}"
        )
        message = exc.detail if isinstance(exc.detail, str) else "HTTP error"
        return error_response(
            code,
            message,
            status_code=exc.status_code,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled_exception",
            extra={
                "thread_id": None,
                "tx_id": None,
                "node": None,
                "path": request.url.path,
                "error": type(exc).__name__,
                "error_detail": redact_text(str(exc))[:300],
            },
            exc_info=exc,
        )
        return error_response("INTERNAL_ERROR", "internal server error", status_code=500)
