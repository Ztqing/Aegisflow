"""确定性护栏：工具风险策略注册表、前置校验与补偿参数解析（SPEC §1.6.2、SPEC §1.9.1、SPEC §1.9.2）。

本模块是后端唯一策略真源，**不 import ``mcp_servers/``**（后端容器不挂载该目录）。
表内容与 SPEC §1.9.1、SPEC §1.9.2 的 12 个工具逐条对齐（it_ops 7 个含 ``rollback_config_patch``，
industrial_scada 5 个）。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.errors import CompensateArgMissing, PolicyNotFound, PreconditionViolation


class RiskLevel(StrEnum):
    """工具风险等级：READ 不加锁不压栈；WRITE_REVERSIBLE 压栈可补偿；IRREVERSIBLE 强制 HITL。"""

    READ = "READ"
    WRITE_REVERSIBLE = "WRITE_REVERSIBLE"
    IRREVERSIBLE = "IRREVERSIBLE"


class ToolPolicy(BaseModel):
    """单个工具的风险契约（冻结模型，运行期不可篡改）。"""

    model_config = ConfigDict(frozen=True)

    tool_name: str
    domain_id: str
    risk_level: RiskLevel
    preconditions: list[str] = Field(default_factory=list)
    compensate_tool: str | None = None
    compensate_arg_map: dict[str, str] = Field(default_factory=dict)
    timeout_sec: int = 10
    max_retries: int = 2

    @model_validator(mode="after")
    def _check_invariants(self) -> ToolPolicy:
        if self.risk_level is RiskLevel.WRITE_REVERSIBLE and not self.compensate_tool:
            raise ValueError("WRITE_REVERSIBLE policy must declare compensate_tool")
        if self.timeout_sec < 1:
            raise ValueError("timeout_sec must be >= 1")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        return self


# ---------------------------------------------------------------------------- 策略注册表
# 全部采用默认 timeout_sec=10、max_retries=2（SPEC §1.9.1、SPEC §1.9.2）

IT_OPS_TOOL_POLICIES: tuple[ToolPolicy, ...] = (
    ToolPolicy(
        tool_name="get_service_metrics",
        domain_id="it_ops",
        risk_level=RiskLevel.READ,
    ),
    ToolPolicy(
        tool_name="fetch_service_logs",
        domain_id="it_ops",
        risk_level=RiskLevel.READ,
    ),
    ToolPolicy(
        tool_name="create_incident_ticket",
        domain_id="it_ops",
        risk_level=RiskLevel.WRITE_REVERSIBLE,
        preconditions=["get_service_metrics"],
        compensate_tool="cancel_incident_ticket",
        compensate_arg_map={"ticket_id": "result.ticket_id"},
    ),
    ToolPolicy(
        tool_name="cancel_incident_ticket",
        domain_id="it_ops",
        risk_level=RiskLevel.READ,
    ),
    ToolPolicy(
        tool_name="scale_deployment",
        domain_id="it_ops",
        risk_level=RiskLevel.WRITE_REVERSIBLE,
        preconditions=["get_service_metrics"],
        compensate_tool="scale_deployment",
        compensate_arg_map={"service": "args.service", "replicas": "result.previous_replicas"},
    ),
    ToolPolicy(
        tool_name="apply_config_patch",
        domain_id="it_ops",
        risk_level=RiskLevel.WRITE_REVERSIBLE,
        preconditions=["fetch_service_logs"],
        compensate_tool="rollback_config_patch",
        compensate_arg_map={"patch_id": "result.patch_id"},
    ),
    ToolPolicy(
        tool_name="rollback_config_patch",
        domain_id="it_ops",
        risk_level=RiskLevel.READ,
    ),
)

INDUSTRIAL_SCADA_TOOL_POLICIES: tuple[ToolPolicy, ...] = (
    ToolPolicy(
        tool_name="read_sensor_telemetry",
        domain_id="industrial_scada",
        risk_level=RiskLevel.READ,
    ),
    ToolPolicy(
        tool_name="check_safety_interlock",
        domain_id="industrial_scada",
        risk_level=RiskLevel.READ,
    ),
    ToolPolicy(
        tool_name="log_inspection_event",
        domain_id="industrial_scada",
        risk_level=RiskLevel.WRITE_REVERSIBLE,
        preconditions=["read_sensor_telemetry"],
        compensate_tool="delete_inspection_event",
        compensate_arg_map={"event_id": "result.event_id"},
    ),
    ToolPolicy(
        tool_name="delete_inspection_event",
        domain_id="industrial_scada",
        risk_level=RiskLevel.READ,
    ),
    ToolPolicy(
        tool_name="set_well_valve_state",
        domain_id="industrial_scada",
        risk_level=RiskLevel.IRREVERSIBLE,
        preconditions=["read_sensor_telemetry", "check_safety_interlock"],
    ),
)

TOOL_POLICIES: dict[str, dict[str, ToolPolicy]] = {
    "it_ops": {policy.tool_name: policy for policy in IT_OPS_TOOL_POLICIES},
    "industrial_scada": {
        policy.tool_name: policy for policy in INDUSTRIAL_SCADA_TOOL_POLICIES
    },
}


def get_tool_policy(domain_id: str, tool_name: str) -> ToolPolicy:
    """按 ``domain_id`` + ``tool_name`` 取策略；未知即 ``POLICY_NOT_FOUND``。"""
    policies = TOOL_POLICIES.get(domain_id)
    if policies is None:
        raise PolicyNotFound(f"no tool policies registered for domain: {domain_id}")
    policy = policies.get(tool_name)
    if policy is None:
        raise PolicyNotFound(f"no policy for tool {tool_name} in domain {domain_id}")
    return policy


def list_domain_policies(domain_id: str) -> list[ToolPolicy]:
    """列出某 domain 的全部策略，按 ``tool_name`` 升序。"""
    policies = TOOL_POLICIES.get(domain_id)
    if policies is None:
        raise PolicyNotFound(f"no tool policies registered for domain: {domain_id}")
    return [policies[name] for name in sorted(policies)]


def missing_preconditions(policy: ToolPolicy, executed_tools: Collection[str]) -> list[str]:
    """按 ``policy.preconditions`` 原顺序返回缺失项（去重、保序）。"""
    executed = set(executed_tools)
    missing: list[str] = []
    for required in policy.preconditions:
        if required not in executed and required not in missing:
            missing.append(required)
    return missing


def validate_preconditions(policy: ToolPolicy, executed_tools: Collection[str]) -> None:
    """确定性前置硬校验：缺失时抛 ``PreconditionViolation``（含精确提示文案）。"""
    missing = missing_preconditions(policy, executed_tools)
    if not missing:
        return
    raise PreconditionViolation(
        f"Must execute {', '.join(missing)} before calling {policy.tool_name}",
        missing=missing,
        tool_name=policy.tool_name,
    )


# 取锁目标实体的字段优先级（第一个非空字符串胜出）
_TARGET_ENTITY_KEYS: tuple[str, ...] = ("entity_key", "node_id", "service", "target_entity")


def resolve_target_entity(policy: ToolPolicy, args: Mapping[str, Any]) -> str:
    """解析锁目标实体；都没有则回落到 ``policy.tool_name``（保守串行锁）。原样返回，不改写。"""
    for key in _TARGET_ENTITY_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return policy.tool_name


def _lookup_path(source: Mapping[str, Any], path: list[str]) -> tuple[bool, Any]:
    """按 ``.`` 分段逐层取键；任一层缺失或中间值不是 Mapping 时返回 ``(False, None)``。"""
    current: Any = source
    for segment in path:
        if not isinstance(current, Mapping) or segment not in current:
            return False, None
        current = current[segment]
    return True, current


def resolve_compensate_args(
    policy: ToolPolicy,
    original_args: Mapping[str, Any],
    result: Mapping[str, Any],
) -> dict[str, Any]:
    """按 ``compensate_arg_map`` 解析补偿参数。

    ``source`` 以 ``result.`` 开头 → 从工具返回值按 ``.`` 路径取值；
    以 ``args.`` 开头 → 从原参数按 ``.`` 路径取值；
    其它 → 等价于在原参数中取同名键。保留原值类型，不做字符串化。
    """
    resolved: dict[str, Any] = {}
    for target_param, source in policy.compensate_arg_map.items():
        if source.startswith("result."):
            found, value = _lookup_path(result, source[len("result.") :].split("."))
        elif source.startswith("args."):
            found, value = _lookup_path(original_args, source[len("args.") :].split("."))
        else:
            found, value = _lookup_path(original_args, [source])
        if not found:
            raise CompensateArgMissing(
                f"cannot resolve compensate arg {target_param!r} from {source!r} "
                f"for tool {policy.tool_name}",
                {"target_param": target_param, "source": source},
            )
        resolved[target_param] = value
    return resolved
