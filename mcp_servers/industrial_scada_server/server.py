"""AegisFlow · 矿场 / 石油 SCADA MCP Server（端口 8102）。

本 Server 是 AegisFlow 的第二个行业插件（SPEC §1.9.2），用**内存字典**模拟"3 号井口 + 矿区
传感网络"，通过 Streamable HTTP（路径 ``/mcp``）暴露 **恰好 5 个** MCP 工具，用于验证
"零代码跨场景泛化"——运行时代码完全不变，仅靠 MCP 工具契约切换到工业场景。

设计要点：

1. 工具名 / 风险等级 / ``preconditions`` / 补偿工具与 SPEC §1.9.2 表格逐条一致，并导出
   ``TOOL_POLICIES`` 供 Stage 2 直接复用。
2. ``set_well_valve_state`` 是 ``IRREVERSIBLE``：工具内部**不实现**审批，但必须把 HITL 所需
   的元数据（``requires_hitl=true`` + ``impact_diff``）一并返回，让 Stage 2/3 的
   ``interrupt(payload)`` 有完整影响面可渲染（SPEC §1.6.2 步骤 3）。
3. 传感状态模拟覆盖 正常 / 告警 / 离线 三种形态；3 号井口阈值与 SPEC §1.9.3 种子数据严格一致：
   当前告警阈值 12.0 MPa、硬件设计极限 15.0 MPa。
"""

from __future__ import annotations

import itertools
import math
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

# ---------------------------------------------------------------------------- 常量

SERVER_NAME = "aegisflow-industrial-scada"
SERVER_PORT = 8102

# 时序基准时间：固定值而非 NOW()，保证评测可复现
_TELEMETRY_BASE_TS = datetime(2025, 3, 18, 2, 0, 0, tzinfo=UTC)

# 安全阈值（与 SPEC §1.9.3 的种子记忆一致，任何改动都必须同步种子数据）
WELL_03_ALARM_THRESHOLD_MPA = 12.0
WELL_03_DESIGN_LIMIT_MPA = 15.0
# 联锁动作阈值：超过该压力必须先查联锁再人工审批关阀
WELL_03_INTERLOCK_TRIP_MPA = 13.0

VALVE_STATES: tuple[str, ...] = ("OPEN", "THROTTLED_50", "CLOSED")

# ---------------------------------------------------------------------------- 模拟状态（内存字典）

_SENSOR_NODES: dict[str, dict[str, Any]] = {
    "well-03": {
        "display_name": "3 号井口",
        "node_type": "OIL_WELL",
        # ALARM：压力已越告警阈值，用于演示超压处置与 HITL 关阀
        "status": "ALARM",
        "pressure_mpa": 12.4,
        "temperature_c": 78.5,
        "gas_ch4_pct": 0.42,
        "valve_state": "OPEN",
        "alarm_threshold_mpa": WELL_03_ALARM_THRESHOLD_MPA,
        "design_limit_mpa": WELL_03_DESIGN_LIMIT_MPA,
        "interlock_trip_mpa": WELL_03_INTERLOCK_TRIP_MPA,
        "pipeline_id": "PL-A",
    },
    "well-07": {
        "display_name": "7 号井口",
        "node_type": "OIL_WELL",
        "status": "NORMAL",
        "pressure_mpa": 8.6,
        "temperature_c": 63.2,
        "gas_ch4_pct": 0.18,
        "valve_state": "OPEN",
        "alarm_threshold_mpa": 12.0,
        "design_limit_mpa": 15.0,
        "interlock_trip_mpa": 13.0,
        "pipeline_id": "PL-B",
    },
    "mine-a-vent-02": {
        "display_name": "A 矿区 2 号通风节点",
        "node_type": "MINE_VENT",
        # OFFLINE：用于演示"数据缺失时不得凭猜测执行写操作"
        "status": "OFFLINE",
        "pressure_mpa": 0.0,
        "temperature_c": 0.0,
        "gas_ch4_pct": 0.0,
        "valve_state": "OPEN",
        "alarm_threshold_mpa": 1.0,  # 瓦斯浓度告警阈值（%）
        "design_limit_mpa": 1.5,
        "interlock_trip_mpa": 1.2,
        "pipeline_id": "PL-MINE-A",
    },
}

# 下游管网承载状态
_PIPELINE_STATE: dict[str, dict[str, Any]] = {
    "PL-A": {"display_name": "A 区集输干线", "capacity_pct": 86.0, "design_flow_tph": 420.0},
    "PL-B": {"display_name": "B 区集输支线", "capacity_pct": 41.0, "design_flow_tph": 260.0},
    "PL-MINE-A": {"display_name": "A 矿区通风管路", "capacity_pct": 55.0, "design_flow_tph": 180.0},
}

# 巡检异常记录表：event_id -> 记录
_INSPECTION_EVENTS: dict[str, dict[str, Any]] = {}
_EVENT_SEQ = itertools.count(1)


# ---------------------------------------------------------------------------- 内部工具函数


def _ensure_node(node_id: str) -> dict[str, Any]:
    """取传感节点画像；未登记节点自动登记一份 NORMAL 基线画像。"""
    if node_id not in _SENSOR_NODES:
        _SENSOR_NODES[node_id] = {
            "display_name": node_id,
            "node_type": "UNKNOWN",
            "status": "NORMAL",
            "pressure_mpa": 6.0,
            "temperature_c": 55.0,
            "gas_ch4_pct": 0.1,
            "valve_state": "OPEN",
            "alarm_threshold_mpa": 12.0,
            "design_limit_mpa": 15.0,
            "interlock_trip_mpa": 13.0,
            "pipeline_id": "PL-A",
        }
    return _SENSOR_NODES[node_id]


def _valve_impact(node: dict[str, Any], target_state: str) -> dict[str, Any]:
    """构造 HITL 影响面预演数据（SPEC §1.6.2：目标实体、当前值、变更后值、风险说明）。

    该结构直接作为 ``interrupt(payload)["impact_diff"]`` 的素材，前端 ``HitlApprovalCard``
    据此渲染"当前 → 变更后"的 diff 与风险条目。
    """
    current_state = str(node["valve_state"])
    pressure = float(node["pressure_mpa"])
    risk_notes: list[str] = []

    if target_state == "CLOSED":
        risk_notes.append(
            f"关阀将中断{node['display_name']}产出，下游 {node['pipeline_id']} "
            "需在 5 分钟内切换备用气源，否则影响交付量"
        )
    if pressure >= WELL_03_INTERLOCK_TRIP_MPA:
        risk_notes.append(
            f"当前井口压力 {pressure} MPa 已达联锁动作阈值 {WELL_03_INTERLOCK_TRIP_MPA} MPa，"
            "须确认联锁已动作且泄压完成后再操作阀门"
        )
    if pressure >= WELL_03_DESIGN_LIMIT_MPA:
        risk_notes.append(
            f"当前压力 {pressure} MPa 已超过硬件设计极限 {WELL_03_DESIGN_LIMIT_MPA} MPa，"
            "存在井口密封失效风险"
        )
    if node["status"] == "OFFLINE":
        risk_notes.append("传感节点离线，压力/温度读数不可信，禁止在数据缺失状态下改变阀门状态")
    if not risk_notes:
        risk_notes.append("本次操作不改变安全阈值，仅调整阀门开度")

    return {
        "target_entity": f"{node['display_name']}({node['pipeline_id']}).valve_state",
        "current_value": current_state,
        "proposed_value": target_state,
        "affected_scope": [
            f"{node['display_name']} 井口阀门",
            (
                f"下游管网 {node['pipeline_id']}（当前承载 "
                f"{_PIPELINE_STATE[node['pipeline_id']]['capacity_pct']}%）"
            ),
        ],
        "risk_level": "IRREVERSIBLE",
        "risk_notes": risk_notes,
        "snapshot": {
            "pressure_mpa": pressure,
            "temperature_c": node["temperature_c"],
            "gas_ch4_pct": node["gas_ch4_pct"],
            "alarm_threshold_mpa": node["alarm_threshold_mpa"],
            "design_limit_mpa": node["design_limit_mpa"],
        },
    }


# ---------------------------------------------------------------------------- MCP Server 实例

mcp = FastMCP(
    name=SERVER_NAME,
    instructions=(
        "AegisFlow 矿场/石油 SCADA 工具集。任何写操作前必须先执行 read_sensor_telemetry；"
        "set_well_valve_state 属 IRREVERSIBLE，执行前还必须执行 check_safety_interlock，"
        "且必须经人工在影响面预演卡片上批准（requires_hitl=true）。"
    ),
    # 传输层安全（DNS-rebinding 保护）：mcp 1.30 的 FastMCP 默认
    # enable_dns_rebinding_protection=True，allowed_hosts 仅含
    # ['127.0.0.1:*', 'localhost:*', '[::1]:*']。但容器内跨服务访问用的是 compose 服务名
    # ——backend 按 SPEC §1.4.1 的 MCP_INDUSTRIAL_URL=http://mcp-industrial:8102/mcp 发起
    # initialize，Host 头是 mcp-industrial:8102，会被直接判 421 Invalid Host header，
    # Stage 3 的 MCP 客户端因此全部工具调用失败；而 compose healthcheck 走 TCP 探活、
    # 宿主机手测又用 127.0.0.1，两处都表现为"健康"，测不出该缺陷。
    # 关闭该保护的前提与代价：本端点只在可信内网（compose 网络）内暴露，且不得被不受控的
    # 浏览器上下文直接访问。一旦要暴露到公网，必须改为显式白名单，否则等于放弃 Host 校验：
    #   TransportSecuritySettings(
    #       enable_dns_rebinding_protection=True,
    #       allowed_hosts=["mcp-industrial:8102", "<公网域名>"],
    #       allowed_origins=["https://<公网域名>"],
    #   )
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------------------- 工具 1：READ


@mcp.tool()
def read_sensor_telemetry(node_id: str = "well-03", window_minutes: int = 15) -> dict[str, Any]:
    """读取井口 / 矿区节点的压力、温度、瓦斯浓度时序（READ，无前置条件）。

    Args:
        node_id: 传感节点 ID，如 ``well-03``、``well-07``、``mine-a-vent-02``。
        window_minutes: 采样窗口（分钟），取值 12–60，每点间隔 1 分钟。

    Returns:
        含 ``data.series``（≥12 个点）、安全阈值与 ``ui_block``（``metric_chart``）的结构化结果。
        节点离线时 ``status="OFFLINE"`` 且 ``data_available=False``，调用方不得据此推断工况。
    """
    node = _ensure_node(node_id)
    points = max(12, min(60, window_minutes))
    online = node["status"] != "OFFLINE"

    series: list[dict[str, Any]] = []
    for i in range(points):
        ts = _TELEMETRY_BASE_TS + timedelta(minutes=i)
        if not online:
            # 离线节点不给读数：返回 None 而非 0，避免下游把"无数据"当成"压力为零"
            series.append(
                {
                    "ts": ts.isoformat(),
                    "pressure_mpa": None,
                    "temperature_c": None,
                    "gas_ch4_pct": None,
                }
            )
            continue
        pressure = float(node["pressure_mpa"]) + 0.35 * math.sin(i / 2.4) + 0.12 * math.cos(i / 1.9)
        temperature = float(node["temperature_c"]) + 1.6 * math.cos(i / 3.3)
        gas = float(node["gas_ch4_pct"]) + 0.03 * math.sin(i / 2.1)
        series.append(
            {
                "ts": ts.isoformat(),
                "pressure_mpa": round(max(0.0, pressure), 2),
                "temperature_c": round(max(0.0, temperature), 2),
                "gas_ch4_pct": round(max(0.0, gas), 3),
            }
        )

    pressures = [p["pressure_mpa"] for p in series if p["pressure_mpa"] is not None]
    summary = {
        "pressure_max_mpa": max(pressures) if pressures else None,
        "pressure_avg_mpa": round(sum(pressures) / len(pressures), 2) if pressures else None,
        "alarm_threshold_mpa": node["alarm_threshold_mpa"],
        "design_limit_mpa": node["design_limit_mpa"],
        "threshold_breached": bool(pressures) and max(pressures) >= node["alarm_threshold_mpa"],
        "sample_count": len(series),
    }

    return {
        "node_id": node_id,
        "display_name": node["display_name"],
        "node_type": node["node_type"],
        "status": node["status"],
        "data_available": online,
        "valve_state": node["valve_state"],
        "window_minutes": points,
        "data": {"series": series, "summary": summary},
        "ui_block": {
            "block_type": "metric_chart",
            "title": f"{node['display_name']} 压力 / 温度 / 瓦斯浓度",
            "payload": {
                "x_key": "ts",
                "series": series,
                "y_keys": ["pressure_mpa", "temperature_c", "gas_ch4_pct"],
                "units": {
                    "pressure_mpa": "MPa",
                    "temperature_c": "℃",
                    "gas_ch4_pct": "%",
                },
                "thresholds": {
                    "pressure_mpa": [
                        {
                            "value": node["alarm_threshold_mpa"],
                            "label": "告警阈值",
                            "color": "amber",
                        },
                        {"value": node["design_limit_mpa"], "label": "设计极限", "color": "red"},
                    ]
                },
            },
        },
    }


# ---------------------------------------------------------------------------- 工具 2：READ


@mcp.tool()
def check_safety_interlock(node_id: str = "well-03") -> dict[str, Any]:
    """检查物理安全联锁与下游管网承载状态（READ，无前置条件）。

    ``set_well_valve_state`` 的前置只读依赖之一：没有联锁状态就改阀门，等于绕过物理保护。

    Args:
        node_id: 传感节点 ID。

    Returns:
        联锁清单、``all_interlocks_healthy``、下游管网承载率与关阀前的可用余量。
    """
    node = _ensure_node(node_id)
    pipeline = _PIPELINE_STATE[node["pipeline_id"]]
    pressure = float(node["pressure_mpa"])
    over_pressure = pressure >= node["alarm_threshold_mpa"]
    beyond_design = pressure >= node["design_limit_mpa"]

    interlocks = [
        {
            "interlock_id": f"IL-{node_id.upper()}-01",
            "name": "井口超压联锁",
            "engaged": over_pressure,
            "threshold_mpa": node["alarm_threshold_mpa"],
            "observed_mpa": pressure,
            "action": "自动打开泄压阀并禁止继续注气",
        },
        {
            "interlock_id": f"IL-{node_id.upper()}-02",
            "name": "硬件设计极限联锁",
            "engaged": beyond_design,
            "threshold_mpa": node["design_limit_mpa"],
            "observed_mpa": pressure,
            "action": "强制关断井口并上报安全科",
        },
        {
            "interlock_id": f"IL-{node_id.upper()}-03",
            "name": "下游管网承载联锁",
            "engaged": float(pipeline["capacity_pct"]) >= 90.0,
            "threshold_mpa": None,
            "observed_mpa": None,
            "action": "承载率超过 90% 时禁止关阀（关阀会造成上游憋压）",
        },
    ]

    all_healthy = not any(item["engaged"] for item in interlocks)
    return {
        "node_id": node_id,
        "display_name": node["display_name"],
        "node_status": node["status"],
        "interlocks": interlocks,
        "all_interlocks_healthy": all_healthy,
        "downstream_pipeline": {
            "pipeline_id": node["pipeline_id"],
            "display_name": pipeline["display_name"],
            "capacity_pct": pipeline["capacity_pct"],
            "design_flow_tph": pipeline["design_flow_tph"],
            "headroom_pct": round(100.0 - float(pipeline["capacity_pct"]), 1),
            # 关阀会使上游压力转移到管网其他支线，承载率过高时不允许关阀
            "safe_to_close_valve": float(pipeline["capacity_pct"]) < 90.0,
        },
        "safety_recommendation": (
            "压力已越告警阈值：先确认泄压阀动作，再按 SOP 申请人工审批关阀"
            if over_pressure
            else "工况正常，如需调整阀门请走人工审批"
        ),
    }


# --------------------------------------------------------------------- 工具 3：WRITE_REVERSIBLE


@mcp.tool()
def log_inspection_event(
    node_id: str = "well-03",
    finding: str = "井口压力表读数偏高",
    severity: str = "MINOR",
) -> dict[str, Any]:
    """写入巡检异常记录（WRITE_REVERSIBLE，前置条件：``read_sensor_telemetry``）。

    补偿工具为 ``delete_inspection_event``，补偿参数取返回的 ``event_id``。

    Args:
        node_id: 传感节点 ID。
        finding: 巡检发现描述。
        severity: 严重程度，``MINOR`` / ``MAJOR`` / ``CRITICAL``。

    Returns:
        含 ``event_id`` 的巡检记录。
    """
    _ensure_node(node_id)
    if severity not in {"MINOR", "MAJOR", "CRITICAL"}:
        raise ValueError(f"invalid severity: {severity}, expected MINOR/MAJOR/CRITICAL")

    now = datetime.now(UTC)
    event_id = f"INS-{now.strftime('%Y%m%d')}-{next(_EVENT_SEQ):04d}"
    record = {
        "event_id": event_id,
        "node_id": node_id,
        "finding": finding,
        "severity": severity,
        "status": "LOGGED",
        "logged_at": now.isoformat(),
    }
    _INSPECTION_EVENTS[event_id] = record
    return {
        **record,
        "compensate_tool": "delete_inspection_event",
        "compensate_args": {"event_id": event_id},
    }


# --------------------------------------------------------------------- 工具 4：READ（补偿专用）


@mcp.tool()
def delete_inspection_event(event_id: str) -> dict[str, Any]:
    """撤销巡检异常记录（READ 风险，仅作 ``log_inspection_event`` 的补偿工具使用）。

    幂等：记录不存在或已删除时返回 ``deleted=False`` 而不抛错，保证补偿可重试。

    Args:
        event_id: 巡检记录 ID。

    Returns:
        ``deleted`` 表示本次调用是否真正改变了状态。
    """
    record = _INSPECTION_EVENTS.get(event_id)
    if record is None:
        return {
            "event_id": event_id,
            "deleted": False,
            "status": "NOT_FOUND",
            "idempotent": True,
        }
    if record["status"] == "DELETED":
        return {
            "event_id": event_id,
            "deleted": False,
            "status": "ALREADY_DELETED",
            "idempotent": True,
        }
    record["status"] = "DELETED"
    record["deleted_at"] = datetime.now(UTC).isoformat()
    return {
        "event_id": event_id,
        "deleted": True,
        "status": "DELETED",
        "idempotent": True,
    }


# ---------------------------------------------------------------------------- 工具 5：IRREVERSIBLE


@mcp.tool()
def set_well_valve_state(
    node_id: str = "well-03",
    target_state: str = "CLOSED",
    reason: str = "",
) -> dict[str, Any]:
    """调节或关闭井口阀门（IRREVERSIBLE，前置条件：``read_sensor_telemetry``
    + ``check_safety_interlock``）。

    **执行前必须由人工通过影响面预演卡片批准**（SPEC §1.9.2、SPEC §1.6.2 步骤 3）。本工具内部
    **不实现**审批门禁——审批由运行时 ``interrupt()`` 完成——但会在返回值中标注
    ``requires_hitl=true`` 并给出 ``impact_diff`` 所需的全部字段，供审批卡渲染。

    Args:
        node_id: 传感节点 ID。
        target_state: 目标阀门状态，``OPEN`` / ``THROTTLED_50`` / ``CLOSED``。
        reason: 操作原因（写入操作记录，供审计）。

    Returns:
        含 ``requires_hitl``、``impact_diff`` 与变更后工况的结果。
    """
    node = _ensure_node(node_id)
    if target_state not in VALVE_STATES:
        raise ValueError(f"invalid target_state: {target_state}, expected one of {VALVE_STATES}")

    impact_diff = _valve_impact(node, target_state)
    previous_state = str(node["valve_state"])
    node["valve_state"] = target_state

    # 关阀后井口压力会回落，开阀后回升：同步更新模拟工况，保持"状态自洽"
    if target_state == "CLOSED":
        node["pressure_mpa"] = round(float(node["pressure_mpa"]) * 0.15, 2)
        node["status"] = "NORMAL"
    elif target_state == "THROTTLED_50":
        node["pressure_mpa"] = round(float(node["pressure_mpa"]) * 0.6, 2)
    else:
        node["pressure_mpa"] = round(float(node["pressure_mpa"]) / 0.15, 2)

    return {
        "node_id": node_id,
        "display_name": node["display_name"],
        "previous_state": previous_state,
        "current_state": target_state,
        "reason": reason,
        # 运行时据此判定该操作属不可逆高危，必须走 HITL；工具本身不阻塞
        "requires_hitl": True,
        "risk_level": "IRREVERSIBLE",
        "compensate_tool": None,
        "impact_diff": impact_diff,
        "post_state": {
            "valve_state": node["valve_state"],
            "pressure_mpa": node["pressure_mpa"],
            "status": node["status"],
        },
        "executed_at": datetime.now(UTC).isoformat(),
    }


# ---------------------------------------------------------------- 策略常量（供 Stage 2/3 复用）

# 与 SPEC §1.9.2 表格逐条一致；risk_level 字符串与 SPEC §1.6.2 的 RiskLevel 枚举值完全相同。
TOOL_POLICIES: list[dict[str, Any]] = [
    {
        "tool_name": "read_sensor_telemetry",
        "domain_id": "industrial_scada",
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "check_safety_interlock",
        "domain_id": "industrial_scada",
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "log_inspection_event",
        "domain_id": "industrial_scada",
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["read_sensor_telemetry"],
        "compensate_tool": "delete_inspection_event",
        "compensate_arg_map": {"event_id": "result.event_id"},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "delete_inspection_event",
        "domain_id": "industrial_scada",
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "set_well_valve_state",
        "domain_id": "industrial_scada",
        "risk_level": "IRREVERSIBLE",
        "preconditions": ["read_sensor_telemetry", "check_safety_interlock"],
        # 无补偿工具：不可逆操作只能靠执行前的人工审批兜底，而不是事后回滚
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
]


# ---------------------------------------------------------------------------- ASGI 入口
# streamable_http_app() 默认把 MCP 端点挂在 /mcp，
# 与 .env.example 的 MCP_INDUSTRIAL_URL=http://mcp-industrial:8102/mcp 对应。
app = mcp.streamable_http_app()


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=SERVER_PORT, log_level="info")
