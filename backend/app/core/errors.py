"""统一结构化错误模型（docs/conventions/CODING.md §1.3 / Stage 2 契约 §2）。

约定：

* ``AegisError`` 是全部业务异常的基类，``str(exc)`` 固定为 ``"{CODE}: {message}"``，
  可直接作为确定性提示注入模型上下文；
* ``code`` 始终是普通 ``str``（包含错误码全大写文本，如 ``"PRECONDITION_VIOLATION"``），
  不是 Enum 成员 —— 这样日志、JSON 与 ``str(code)`` 都得到同一份可比较文本；
* 业务层不捕获后吞掉 ``AegisError``；只有 ``SagaCoordinator`` 把护栏判定转成 ``ToolOutcome``。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, ClassVar


class ErrorCode(StrEnum):
    """全部错误码（6 个规范锁定码 + Stage 2 扩展码）。"""

    # ---- SPEC / CODING_STANDARDS 锁定的 6 个核心码
    PRECONDITION_VIOLATION = "PRECONDITION_VIOLATION"
    LOCK_CONFLICT = "LOCK_CONFLICT"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    TOOL_EXECUTION_FAILED = "TOOL_EXECUTION_FAILED"
    HITL_REJECTED = "HITL_REJECTED"
    MAX_STEPS_EXCEEDED = "MAX_STEPS_EXCEEDED"
    # ---- Stage 2 扩展码（全部大写 + 下划线）
    POLICY_NOT_FOUND = "POLICY_NOT_FOUND"
    SAGA_TRANSACTION_NOT_FOUND = "SAGA_TRANSACTION_NOT_FOUND"
    SAGA_TRANSACTION_NOT_ACTIVE = "SAGA_TRANSACTION_NOT_ACTIVE"
    ARTIFACT_NOT_FOUND = "ARTIFACT_NOT_FOUND"
    COMPENSATE_ARG_MISSING = "COMPENSATE_ARG_MISSING"
    INVALID_HITL_DECISION = "INVALID_HITL_DECISION"
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
    INVALID_HISTORY = "INVALID_HISTORY"
    DOMAIN_NOT_FOUND = "DOMAIN_NOT_FOUND"
    EMBEDDING_ERROR = "EMBEDDING_ERROR"


class AegisError(Exception):
    """所有业务异常的基类：``str(exc) == f"{code}: {message}"``。"""

    code: str
    message: str

    def __init__(
        self,
        code: str | ErrorCode,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.code = code.value if isinstance(code, ErrorCode) else str(code)
        self.message = str(message)
        self.detail: dict[str, Any] = dict(detail) if detail else {}
        super().__init__(f"{self.code}: {self.message}")

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"

    def to_dict(self) -> dict[str, Any]:
        """结构化形态，供 API / 日志 / run_traces 直接 JSON 序列化。"""
        return {"code": self.code, "message": self.message, "detail": dict(self.detail)}

    def to_observation(self) -> str:
        """注入模型上下文的观测文本（与 ``str(exc)`` 完全一致）。"""
        return str(self)


class PreconditionViolation(AegisError):
    """确定性前置校验失败：``missing`` 必须按 policy 原顺序给出。"""

    def __init__(self, message: str, *, missing: list[str], tool_name: str) -> None:
        super().__init__(
            ErrorCode.PRECONDITION_VIOLATION,
            message,
            {"missing": list(missing), "tool_name": tool_name},
        )

    @property
    def missing(self) -> list[str]:
        return list(self.detail["missing"])

    @property
    def tool_name(self) -> str:
        return str(self.detail["tool_name"])


class _CodedError(AegisError):
    """固定错误码的子类基类：子类只声明 ``_DEFAULT_CODE``。"""

    _DEFAULT_CODE: ClassVar[ErrorCode]

    def __init__(self, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(self._DEFAULT_CODE, message, detail)


class LockConflict(_CodedError):
    _DEFAULT_CODE = ErrorCode.LOCK_CONFLICT


class RateLimitExceeded(_CodedError):
    _DEFAULT_CODE = ErrorCode.RATE_LIMIT_EXCEEDED


class ToolExecutionFailed(_CodedError):
    _DEFAULT_CODE = ErrorCode.TOOL_EXECUTION_FAILED


class HitlRejected(_CodedError):
    _DEFAULT_CODE = ErrorCode.HITL_REJECTED


class MaxStepsExceeded(_CodedError):
    _DEFAULT_CODE = ErrorCode.MAX_STEPS_EXCEEDED


class PolicyNotFound(_CodedError):
    _DEFAULT_CODE = ErrorCode.POLICY_NOT_FOUND


class SagaTransactionNotFound(_CodedError):
    _DEFAULT_CODE = ErrorCode.SAGA_TRANSACTION_NOT_FOUND


class SagaTransactionNotActive(_CodedError):
    _DEFAULT_CODE = ErrorCode.SAGA_TRANSACTION_NOT_ACTIVE


class ArtifactNotFound(_CodedError):
    _DEFAULT_CODE = ErrorCode.ARTIFACT_NOT_FOUND


class CompensateArgMissing(_CodedError):
    _DEFAULT_CODE = ErrorCode.COMPENSATE_ARG_MISSING


class InvalidHitlDecision(_CodedError):
    _DEFAULT_CODE = ErrorCode.INVALID_HITL_DECISION


class InvalidArguments(_CodedError):
    _DEFAULT_CODE = ErrorCode.INVALID_ARGUMENTS


class InvalidHistory(_CodedError):
    _DEFAULT_CODE = ErrorCode.INVALID_HISTORY


class DomainNotFound(_CodedError):
    _DEFAULT_CODE = ErrorCode.DOMAIN_NOT_FOUND


class EmbeddingError(_CodedError):
    _DEFAULT_CODE = ErrorCode.EMBEDDING_ERROR
