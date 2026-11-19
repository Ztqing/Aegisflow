"""确定性护栏 + Saga 补偿事务引擎（SPEC §1.6.2 / 契约 §5.2）。

状态机顺序不可调换（``execute_tool``）：

1. 读事务行并校验 ``status == 'RUNNING'``；
2. 取策略（找不到直接 ``POLICY_NOT_FOUND``）；
3. **确定性前置硬校验** —— 缺失即返回 ``PRECONDITION_VIOLATION``，绝不取锁、绝不调 MCP；
4. ``IRREVERSIBLE`` 返回 ``HITL_REQUIRED`` + 影响面（不取锁、不调 MCP、不改 session）；
5. 非 ``READ`` 工具取 Redis 锁（``SET NX EX``，``try/finally`` 按 token 校验释放）；
6. 重试 ``1 + max_retries`` 次，失败退避 ``0.5 * 3**i``（0.5s、1.5s），末次失败不等待；
7. 尝试耗尽：写操作自动 ``rollback_transaction``（``step_order DESC`` LIFO 补偿）；
8. 成功：``WRITE_REVERSIBLE`` 解析补偿参数并压栈；``IRREVERSIBLE`` 写审计步骤（无补偿工具）。

表结构里 ``saga_steps`` 没有 error 列（DDL 已锁定），补偿失败的错误文本只作为本进程内的
只读增强缓存用于幂等重入时重建报告；步骤状态与事务状态始终以 PostgreSQL 为唯一真源。
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from collections.abc import Collection, Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text

from app.config import settings
from app.core.errors import (
    CompensateArgMissing,
    ErrorCode,
    InvalidHitlDecision,
    PreconditionViolation,
    SagaTransactionNotActive,
    SagaTransactionNotFound,
)
from app.core.ports import (
    Clock,
    EventPublisher,
    LockManager,
    McpCaller,
    RedisEventPublisher,
    RedisLockManager,
    SessionFactory,
    Sleeper,
    canonical_json,
    ensure_utc,
    utcnow,
)
from app.core.saga.policy import (
    RiskLevel,
    ToolPolicy,
    get_tool_policy,
    resolve_compensate_args,
    resolve_target_entity,
    validate_preconditions,
)
from app.db.postgres import async_session_factory

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------- SQL（全部参数化）

_LOAD_TRANSACTION_SQL = """
SELECT tx_id::text AS tx_id, thread_id, domain_id, status, error_message
FROM saga_transactions
WHERE tx_id = CAST(:tx_id AS uuid)
"""

_BEGIN_TRANSACTION_SQL = """
INSERT INTO saga_transactions (thread_id, domain_id, status, created_at, updated_at)
VALUES (:thread_id, :domain_id, 'RUNNING', :now, :now)
RETURNING tx_id::text AS tx_id
"""

_COMMIT_TRANSACTION_SQL = """
UPDATE saga_transactions
SET status = 'COMMITTED', updated_at = :now
WHERE tx_id = CAST(:tx_id AS uuid) AND status = 'RUNNING'
RETURNING tx_id::text AS tx_id
"""

_NEXT_STEP_ORDER_SQL = """
SELECT COALESCE(MAX(step_order), 0) + 1 AS next_order
FROM saga_steps WHERE tx_id = CAST(:tx_id AS uuid)
"""

# args / result / compensate_args 统一 canonical_json 后 CAST 成 jsonb
_INSERT_STEP_SQL = """
INSERT INTO saga_steps
  (tx_id, step_order, tool_name, args_json, result_json,
   compensate_tool, compensate_args, status, executed_at)
VALUES
  (CAST(:tx_id AS uuid), :step_order, :tool_name, CAST(:args_json AS jsonb),
   CAST(:result_json AS jsonb), :compensate_tool, CAST(:compensate_args_json AS jsonb),
   'EXECUTED', :now)
RETURNING step_id
"""

_PENDING_COMPENSATION_SQL = """
SELECT step_id, step_order, tool_name, compensate_tool, compensate_args
FROM saga_steps
WHERE tx_id = CAST(:tx_id AS uuid)
  AND status = 'EXECUTED'
  AND compensate_tool IS NOT NULL
ORDER BY step_order DESC
"""

_COMPENSATED_STEPS_SQL = """
SELECT step_id, step_order, tool_name, compensate_tool, compensate_args, status
FROM saga_steps
WHERE tx_id = CAST(:tx_id AS uuid)
  AND status IN ('COMPENSATED', 'COMPENSATE_FAILED')
ORDER BY step_order DESC
"""

_UPDATE_STEP_STATUS_SQL = """
UPDATE saga_steps SET status = :status WHERE step_id = :step_id
"""

_SET_TRANSACTION_STATUS_SQL = """
UPDATE saga_transactions SET status = :status, updated_at = :now
WHERE tx_id = CAST(:tx_id AS uuid)
"""

_FINALIZE_TRANSACTION_SQL = """
UPDATE saga_transactions
SET status = :status, error_message = :reason, updated_at = :now
WHERE tx_id = CAST(:tx_id AS uuid)
"""

_SET_SESSION_STATUS_SQL = """
UPDATE sessions SET status = :status, updated_at = :now WHERE thread_id = :thread_id
"""


def _decode_json_object(value: Any) -> dict[str, Any]:
    """把 jsonb 列还原为 dict（SQLAlchemy 正常返回 dict，这里兼容可能的文本形态）。"""
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


# ---------------------------------------------------------------------------- 数据模型


class HitlDecision(BaseModel):
    """人工审批决策（``extra="forbid"`` 防止多传字段绕过语义）。"""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "edit", "reject"]
    edited_args: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None

    def effective_args(self, original: Mapping[str, Any]) -> dict[str, Any]:
        """唯一的生效参数解析：approve/reject 等于原参数；edit 在原参数上浅合并 edited_args。"""
        merged = dict(original)
        if self.decision == "edit":
            merged.update(self.edited_args)
        return merged


class HitlResolution(BaseModel):
    """人工审批决定在运行时生效的 provenance；仅 ``resume_hitl`` 的 approve/edit 路径写入。"""

    decision: Literal["approve", "edit"]
    edited_args: dict[str, Any] = Field(default_factory=dict)  # approve 时为空 dict


class HitlRequest(BaseModel):
    """待人工审批的高危调用；``to_payload`` 与 API_SSE §3 ``hitl_interrupt`` 的 data 逐字段一致。"""

    tx_id: str
    tool_name: str
    risk_level: RiskLevel = RiskLevel.IRREVERSIBLE
    args: dict[str, Any] = Field(default_factory=dict)
    impact_diff: dict[str, Any] = Field(default_factory=dict)
    editable_args: dict[str, Any] = Field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {
            "tx_id": self.tx_id,
            "tool": self.tool_name,
            "risk_level": self.risk_level.value,
            "impact_diff": self.impact_diff,
            "editable_args": self.editable_args,
        }


def build_impact_diff(
    domain_id: str,
    policy: ToolPolicy,
    args: Mapping[str, Any],
    current_value: Any = None,
) -> dict[str, Any]:
    """构造 4 键影响面预演：目标实体 / 当前值 / 变更后值 / 风险说明。"""
    return {
        "target_entity": resolve_target_entity(policy, args),
        "current_value": current_value,
        "proposed_value": dict(args),
        "risk_description": (
            f"{policy.risk_level.value}: irreversible tool '{policy.tool_name}' "
            "requires human approval"
        ),
    }


class ToolStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    PRECONDITION_VIOLATION = "PRECONDITION_VIOLATION"
    LOCK_CONFLICT = "LOCK_CONFLICT"
    HITL_REQUIRED = "HITL_REQUIRED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


class RollbackStepReport(BaseModel):
    """单步补偿结果（``steps`` 列表按补偿执行顺序 = ``step_order DESC``）。"""

    step_id: int
    step_order: int
    tool_name: str
    compensate_tool: str
    compensate_args: dict[str, Any] = Field(default_factory=dict)
    status: Literal["COMPENSATED", "COMPENSATE_FAILED"]
    error: str | None = None


class RollbackReport(BaseModel):
    tx_id: str
    status: Literal["ROLLED_BACK", "FAILED"]
    reason: str
    steps: list[RollbackStepReport] = Field(default_factory=list)


class ToolOutcome(BaseModel):
    """一次工具执行的确定性结果，``observation`` 直接注入模型上下文。"""

    tx_id: str
    tool_name: str
    status: ToolStatus
    result: dict[str, Any] | None = None
    error_code: str | None = None
    observation: str = ""
    hitl_request: HitlRequest | None = None
    rollback_report: RollbackReport | None = None
    attempts: int = 0
    step_id: int | None = None
    # 实际用于执行/报告的生效参数（所有已进入执行的结果）
    effective_args: dict[str, Any] | None = None
    # 仅 approve/edit 恢复路径非空；reject/普通调用为 None
    hitl_resolution: HitlResolution | None = None


class SagaCoordinator:
    """Saga 补偿事务协调器（全链路异步，状态全部落 PostgreSQL / Redis）。"""

    RETRY_BACKOFF_BASE_SEC: float = 0.5

    def __init__(
        self,
        *,
        mcp_caller: McpCaller,
        session_factory: SessionFactory = async_session_factory,
        lock_manager: LockManager | None = None,
        event_publisher: EventPublisher | None = None,
        clock: Clock = utcnow,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self._mcp_caller = mcp_caller
        self._session_factory = session_factory
        self._lock_manager = lock_manager if lock_manager is not None else RedisLockManager()
        self._event_publisher = (
            event_publisher if event_publisher is not None else RedisEventPublisher()
        )
        self._clock = clock
        self._sleep = sleep
        # 仅用于幂等重入时还原 COMPENSATE_FAILED 步骤的错误文本（saga_steps 无 error 列）
        self._compensate_errors: dict[int, str] = {}

    # ------------------------------------------------------------------ 时钟

    def _now(self) -> datetime:
        return ensure_utc(self._clock())

    # ------------------------------------------------------------------ 事务生命周期

    async def begin_transaction(self, *, thread_id: str, domain_id: str) -> str:
        """创建 RUNNING 事务；``sessions`` 行必须已存在（FK 不满足时数据库异常向上抛）。"""
        now = self._now()
        async with self._session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    text(_BEGIN_TRANSACTION_SQL),
                    {"thread_id": thread_id, "domain_id": domain_id, "now": now},
                )
                return str(result.scalar_one())

    async def commit_transaction(self, tx_id: str) -> None:
        """仅允许 RUNNING → COMMITTED；未命中时区分「不存在」与「非活跃」。"""
        now = self._now()
        async with self._session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    text(_COMMIT_TRANSACTION_SQL),
                    {"tx_id": tx_id, "now": now},
                )
                updated = result.first()
        if updated is None:
            tx = await self._load_transaction(tx_id)  # 不存在 → SagaTransactionNotFound
            raise SagaTransactionNotActive(
                f"transaction {tx_id} is not RUNNING (status={tx['status']})"
            )

    async def _load_transaction(self, tx_id: str) -> dict[str, Any]:
        async with self._session_factory() as session:
            result = await session.execute(text(_LOAD_TRANSACTION_SQL), {"tx_id": tx_id})
            row = result.mappings().first()
        if row is None:
            raise SagaTransactionNotFound(f"transaction not found: {tx_id}")
        return dict(row)

    @staticmethod
    def _ensure_running(tx: Mapping[str, Any]) -> None:
        if tx["status"] != "RUNNING":
            raise SagaTransactionNotActive(
                f"transaction {tx['tx_id']} is not RUNNING (status={tx['status']})"
            )

    # ------------------------------------------------------------------ 工具执行

    async def execute_tool(
        self,
        *,
        tx_id: str,
        tool_name: str,
        args: Mapping[str, Any] | None = None,
        executed_tools: Collection[str] = (),
        current_value: Any = None,
    ) -> ToolOutcome:
        """按固定状态机执行一次工具调用（前置校验 → HITL 拦截 → 加锁 → 重试 → 压栈）。"""
        args_dict = dict(args or {})
        tx = await self._load_transaction(tx_id)
        self._ensure_running(tx)
        domain_id = str(tx["domain_id"])
        policy = get_tool_policy(domain_id, tool_name)

        try:
            validate_preconditions(policy, executed_tools)
        except PreconditionViolation as exc:
            # 护栏分支：不取锁、不调 MCP、不写 saga_steps、不发事件
            return ToolOutcome(
                tx_id=tx_id,
                tool_name=tool_name,
                status=ToolStatus.PRECONDITION_VIOLATION,
                error_code=ErrorCode.PRECONDITION_VIOLATION.value,
                observation=str(exc),
                attempts=0,
            )

        if policy.risk_level is RiskLevel.IRREVERSIBLE:
            # 高危拦截：仅生成影响面与待审批载荷，挂起动作由调用方 suspend_for_hitl 完成
            request = HitlRequest(
                tx_id=tx_id,
                tool_name=tool_name,
                risk_level=RiskLevel.IRREVERSIBLE,
                args=dict(args_dict),
                impact_diff=build_impact_diff(domain_id, policy, args_dict, current_value),
                editable_args=copy.deepcopy(args_dict),
            )
            return ToolOutcome(
                tx_id=tx_id,
                tool_name=tool_name,
                status=ToolStatus.HITL_REQUIRED,
                hitl_request=request,
                attempts=0,
            )

        return await self._execute_with_guards(
            tx_id=tx_id,
            domain_id=domain_id,
            policy=policy,
            tool_name=tool_name,
            args=args_dict,
        )

    async def _execute_with_guards(
        self,
        *,
        tx_id: str,
        domain_id: str,
        policy: ToolPolicy,
        tool_name: str,
        args: dict[str, Any],
    ) -> ToolOutcome:
        """加锁（非 READ）→ 执行 / 重试 → ``try/finally`` 释放锁。"""
        token: str | None = None
        target_entity: str | None = None
        if policy.risk_level is not RiskLevel.READ:
            target_entity = resolve_target_entity(policy, args)
            token = await self._lock_manager.acquire(
                domain_id, target_entity, ttl=settings.LOCK_TTL_SEC
            )
            if token is None:
                outcome = ToolOutcome(
                    tx_id=tx_id,
                    tool_name=tool_name,
                    status=ToolStatus.LOCK_CONFLICT,
                    error_code=ErrorCode.LOCK_CONFLICT.value,
                    observation=f"LOCK_CONFLICT: lock held for {domain_id}:{target_entity}",
                    attempts=0,
                    effective_args=dict(args),
                )
                return outcome
        try:
            outcome = await self._attempt_execution(
                tx_id=tx_id,
                domain_id=domain_id,
                policy=policy,
                tool_name=tool_name,
                args=args,
            )
        finally:
            if token is not None and target_entity is not None:
                try:
                    await self._lock_manager.release(domain_id, target_entity, token)
                except Exception:  # 释放失败不得掩盖主结果
                    logger.warning(
                        "failed to release saga lock: domain=%s entity=%s",
                        domain_id,
                        target_entity,
                    )
        outcome.effective_args = dict(args)
        return outcome

    async def _attempt_execution(
        self,
        *,
        tx_id: str,
        domain_id: str,
        policy: ToolPolicy,
        tool_name: str,
        args: dict[str, Any],
    ) -> ToolOutcome:
        """MCP 调用 + 指数退避重试 + 成功压栈 / 耗尽自动回滚。"""
        max_attempts = 1 + policy.max_retries
        attempts = 0
        last_error = ""
        result: dict[str, Any] | None = None

        for attempt_index in range(max_attempts):
            attempts += 1
            try:
                raw = await asyncio.wait_for(
                    self._mcp_caller.call_tool(domain_id, tool_name, dict(args)),
                    timeout=policy.timeout_sec,
                )
                if not isinstance(raw, Mapping):
                    raise TypeError(
                        f"tool {tool_name} returned non-mapping result: {type(raw).__name__}"
                    )
                result = dict(raw)
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = str(exc) or type(exc).__name__
                if attempt_index < max_attempts - 1:
                    # 0.5 * 3**i：第 1 次失败后等 0.5s，第 2 次后等 1.5s，末次不等待
                    await self._sleep(self.RETRY_BACKOFF_BASE_SEC * (3**attempt_index))

        if result is None:
            message = f"{tool_name} failed after {attempts} attempts: {last_error}"
            observation = f"{ErrorCode.TOOL_EXECUTION_FAILED.value}: {message}"
            rollback_report: RollbackReport | None = None
            if policy.risk_level in (RiskLevel.WRITE_REVERSIBLE, RiskLevel.IRREVERSIBLE):
                rollback_report = await self.rollback_transaction(tx_id, reason=observation)
            return ToolOutcome(
                tx_id=tx_id,
                tool_name=tool_name,
                status=ToolStatus.FAILED,
                error_code=ErrorCode.TOOL_EXECUTION_FAILED.value,
                observation=observation,
                rollback_report=rollback_report,
                attempts=attempts,
            )

        observation = canonical_json(result)
        if policy.risk_level is RiskLevel.READ:
            # READ 不压栈、不写步骤
            return ToolOutcome(
                tx_id=tx_id,
                tool_name=tool_name,
                status=ToolStatus.SUCCEEDED,
                result=result,
                observation=observation,
                attempts=attempts,
            )

        if policy.risk_level is RiskLevel.WRITE_REVERSIBLE:
            try:
                compensate_args: dict[str, Any] | None = resolve_compensate_args(
                    policy, args, result
                )
            except CompensateArgMissing as exc:
                # 解析失败：该步骤不得压栈，回滚此前已压栈的步骤
                report = await self.rollback_transaction(tx_id, reason=str(exc))
                return ToolOutcome(
                    tx_id=tx_id,
                    tool_name=tool_name,
                    status=ToolStatus.FAILED,
                    error_code=ErrorCode.COMPENSATE_ARG_MISSING.value,
                    observation=str(exc),
                    rollback_report=report,
                    attempts=attempts,
                )
            step_id = await self._append_step(
                tx_id=tx_id,
                tool_name=tool_name,
                args=args,
                result=result,
                compensate_tool=policy.compensate_tool,
                compensate_args=compensate_args,
            )
        else:
            # IRREVERSIBLE 成功也写审计步骤（compensate_tool / compensate_args 为 NULL）
            step_id = await self._append_step(
                tx_id=tx_id,
                tool_name=tool_name,
                args=args,
                result=result,
                compensate_tool=None,
                compensate_args=None,
            )

        return ToolOutcome(
            tx_id=tx_id,
            tool_name=tool_name,
            status=ToolStatus.SUCCEEDED,
            result=result,
            observation=observation,
            attempts=attempts,
            step_id=step_id,
        )

    async def _append_step(
        self,
        *,
        tx_id: str,
        tool_name: str,
        args: Mapping[str, Any],
        result: Mapping[str, Any],
        compensate_tool: str | None,
        compensate_args: Mapping[str, Any] | None,
    ) -> int:
        """同一事务内取下一个 ``step_order`` 并压栈；``result_json`` 保存原始工具结果。"""
        now = self._now()
        async with self._session_factory() as session:
            async with session.begin():
                next_order = (
                    await session.execute(text(_NEXT_STEP_ORDER_SQL), {"tx_id": tx_id})
                ).scalar_one()
                step_id = (
                    await session.execute(
                        text(_INSERT_STEP_SQL),
                        {
                            "tx_id": tx_id,
                            "step_order": int(next_order),
                            "tool_name": tool_name,
                            "args_json": canonical_json(dict(args)),
                            "result_json": canonical_json(dict(result)),
                            "compensate_tool": compensate_tool,
                            "compensate_args_json": (
                                canonical_json(dict(compensate_args))
                                if compensate_args is not None
                                else None
                            ),
                            "now": now,
                        },
                    )
                ).scalar_one()
        return int(step_id)

    # ------------------------------------------------------------------ HITL

    async def suspend_for_hitl(self, *, tx_id: str, hitl_request: HitlRequest) -> None:
        """将会话置 ``INTERRUPTED`` 并发布 ``hitl_interrupt``（供 Stage 3 interrupt 调用）。"""
        tx = await self._load_transaction(tx_id)
        thread_id = str(tx["thread_id"])
        await self._set_session_status(thread_id, "INTERRUPTED")
        await self._event_publisher.publish(thread_id, "hitl_interrupt", hitl_request.to_payload())

    async def resume_hitl(
        self,
        *,
        tx_id: str,
        tool_name: str,
        args: Mapping[str, Any],
        decision: HitlDecision | Mapping[str, Any],
        executed_tools: Collection[str] = (),
        current_value: Any = None,
    ) -> ToolOutcome:
        """恢复被 HITL 挂起的高危调用：approve / edit 继续执行，reject 触发 LIFO 回滚。"""
        args_dict = dict(args)
        tx = await self._load_transaction(tx_id)
        self._ensure_running(tx)
        domain_id = str(tx["domain_id"])
        policy = get_tool_policy(domain_id, tool_name)
        if policy.risk_level is not RiskLevel.IRREVERSIBLE:
            raise InvalidHitlDecision(
                f"HITL resume only applies to IRREVERSIBLE tools, got {tool_name} "
                f"({policy.risk_level.value})"
            )
        try:
            parsed = HitlDecision.model_validate(decision)
        except ValidationError as exc:
            raise InvalidHitlDecision(
                "invalid HITL decision payload: expected approve, edit or reject"
            ) from exc

        thread_id = str(tx["thread_id"])
        if parsed.decision == "reject":
            reason_text = (
                f"HITL_REJECTED: {parsed.reason}"
                if parsed.reason
                else f"HITL_REJECTED: human rejected {tool_name}"
            )
            await self._set_session_status(thread_id, "ACTIVE")
            report = await self.rollback_transaction(tx_id, reason=reason_text)
            return ToolOutcome(
                tx_id=tx_id,
                tool_name=tool_name,
                status=ToolStatus.REJECTED,
                error_code=ErrorCode.HITL_REJECTED.value,
                observation=reason_text,
                rollback_report=report,
            )

        # approve / edit：恢复会话后以统一解析的生效参数执行（edit 浅合并 edited_args）
        await self._set_session_status(thread_id, "ACTIVE")
        effective_args = parsed.effective_args(args_dict)
        resolution = HitlResolution(
            decision=parsed.decision,
            edited_args=dict(parsed.edited_args) if parsed.decision == "edit" else {},
        )
        try:
            validate_preconditions(policy, executed_tools)
        except PreconditionViolation as exc:
            return ToolOutcome(
                tx_id=tx_id,
                tool_name=tool_name,
                status=ToolStatus.PRECONDITION_VIOLATION,
                error_code=ErrorCode.PRECONDITION_VIOLATION.value,
                observation=str(exc),
                attempts=0,
                effective_args=dict(effective_args),
                hitl_resolution=resolution,
            )
        outcome = await self._execute_with_guards(
            tx_id=tx_id,
            domain_id=domain_id,
            policy=policy,
            tool_name=tool_name,
            args=effective_args,
        )
        outcome.hitl_resolution = resolution
        return outcome

    async def _set_session_status(self, thread_id: str, status: str) -> None:
        now = self._now()
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(_SET_SESSION_STATUS_SQL),
                    {"status": status, "now": now, "thread_id": thread_id},
                )

    # ------------------------------------------------------------------ LIFO 回滚

    async def rollback_transaction(self, tx_id: str, *, reason: str) -> RollbackReport:
        """按 ``step_order DESC`` 逐条调用补偿工具；幂等重入不重复调 MCP、不重复发事件。

        - ``COMMITTED`` 事务不允许回滚（``SAGA_TRANSACTION_NOT_ACTIVE``）；
        - ``ROLLED_BACK`` / ``FAILED`` 事务直接从 ``saga_steps`` 重建报告并返回；
        - ``COMPENSATING`` 状态可安全续跑：只处理仍为 ``EXECUTED`` 的步骤。
        """
        tx = await self._load_transaction(tx_id)
        status = str(tx["status"])
        if status == "COMMITTED":
            raise SagaTransactionNotActive(f"transaction {tx_id} is already COMMITTED")
        if status in ("ROLLED_BACK", "FAILED"):
            steps = await self._rebuild_step_reports(tx_id)
            # 幂等重入返回"现有报告"：原因优先取库里已落盘的 error_message
            stored_reason = tx.get("error_message") or reason
            return RollbackReport(
                tx_id=tx_id,
                status="FAILED" if status == "FAILED" else "ROLLED_BACK",
                reason=str(stored_reason),
                steps=steps,
            )

        # 主表置中间态（独立提交），便于故障时从数据库观察补偿进度
        await self._update_transaction_status(tx_id, "COMPENSATING")

        pending = await self._load_pending_steps(tx_id)
        step_reports: list[RollbackStepReport] = []
        for row in pending:
            step_id = int(row["step_id"])
            compensate_tool = str(row["compensate_tool"])
            compensate_args = _decode_json_object(row["compensate_args"])
            error_text: str | None = None
            try:
                # 补偿只尝试 1 次、不重试、不取 forward 锁（补偿工具自身幂等）
                await self._mcp_caller.call_tool(
                    str(tx["domain_id"]), compensate_tool, dict(compensate_args)
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 单步补偿失败不中断循环
                error_text = str(exc) or type(exc).__name__
                self._compensate_errors[step_id] = error_text
            step_status: Literal["COMPENSATED", "COMPENSATE_FAILED"] = (
                "COMPENSATE_FAILED" if error_text is not None else "COMPENSATED"
            )
            await self._set_step_status(step_id, step_status)
            step_reports.append(
                RollbackStepReport(
                    step_id=step_id,
                    step_order=int(row["step_order"]),
                    tool_name=str(row["tool_name"]),
                    compensate_tool=compensate_tool,
                    compensate_args=compensate_args,
                    status=step_status,
                    error=error_text,
                )
            )

        final_status: Literal["ROLLED_BACK", "FAILED"] = (
            "FAILED"
            if any(step.status == "COMPENSATE_FAILED" for step in step_reports)
            else "ROLLED_BACK"
        )
        await self._finalize_transaction(tx_id, status=final_status, reason=reason)
        await self._event_publisher.publish(
            str(tx["thread_id"]),
            "saga_rollback",
            {
                "tx_id": tx_id,
                "reason": reason,
                "steps": [
                    {
                        "tool": step.tool_name,
                        "compensate_tool": step.compensate_tool,
                        "status": step.status,
                    }
                    for step in step_reports
                ],
            },
        )
        return RollbackReport(tx_id=tx_id, status=final_status, reason=reason, steps=step_reports)

    async def _load_pending_steps(self, tx_id: str) -> list[dict[str, Any]]:
        async with self._session_factory() as session:
            result = await session.execute(text(_PENDING_COMPENSATION_SQL), {"tx_id": tx_id})
            rows = result.mappings().all()
        return [dict(row) for row in rows]

    async def _rebuild_step_reports(self, tx_id: str) -> list[RollbackStepReport]:
        async with self._session_factory() as session:
            result = await session.execute(text(_COMPENSATED_STEPS_SQL), {"tx_id": tx_id})
            rows = result.mappings().all()
        reports: list[RollbackStepReport] = []
        for row in rows:
            step_id = int(row["step_id"])
            row_status = str(row["status"])
            error_text: str | None = None
            if row_status == "COMPENSATE_FAILED":
                # 无 error 列：优先用本进程缓存的真实错误文本，缺失时给出确定性非空标记
                error_text = self._compensate_errors.get(step_id) or (
                    f"compensation failed for {row['compensate_tool']}"
                )
            reports.append(
                RollbackStepReport(
                    step_id=step_id,
                    step_order=int(row["step_order"]),
                    tool_name=str(row["tool_name"]),
                    compensate_tool=str(row["compensate_tool"] or ""),
                    compensate_args=_decode_json_object(row["compensate_args"]),
                    status=(
                        "COMPENSATE_FAILED" if row_status == "COMPENSATE_FAILED" else "COMPENSATED"
                    ),
                    error=error_text,
                )
            )
        return reports

    async def _set_step_status(self, step_id: int, status: str) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(_UPDATE_STEP_STATUS_SQL), {"status": status, "step_id": int(step_id)}
                )

    async def _update_transaction_status(self, tx_id: str, status: str) -> None:
        now = self._now()
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(_SET_TRANSACTION_STATUS_SQL),
                    {"status": status, "now": now, "tx_id": tx_id},
                )

    async def _finalize_transaction(self, tx_id: str, *, status: str, reason: str) -> None:
        now = self._now()
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(_FINALIZE_TRANSACTION_SQL),
                    {"status": status, "reason": reason, "now": now, "tx_id": tx_id},
                )
