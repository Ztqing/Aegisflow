"""AegisFlow · IT 运维 MCP Server（端口 8101）。

本 Server 是 AegisFlow 的行业插件之一（SPEC §1.9.1），用**内存字典**模拟一套生产级 IT 运维系统，
通过 Streamable HTTP（路径 ``/mcp``）暴露 **恰好 7 个** MCP 工具。

边界说明：内存字典只模拟"被运维的外部业务系统"（服务副本数、工单、配置项、日志），
AegisFlow 自身的业务状态（``saga_steps`` / ``artifact_blobs`` / ``memories``）一律落
PostgreSQL，不存在"用内存字典替代持久化状态"的问题（AGENTS.md 红线 5）。

设计要点：

1. 工具名 / 风险等级 / ``preconditions`` / 补偿工具与 SPEC §1.9.1 表格逐条一致，并额外导出
   模块级常量 ``TOOL_POLICIES``，供 Stage 2 的 ``SagaCoordinator`` 直接复用——避免"策略在
   MCP 服务端一份、在运行时又写一份"的双写漂移。
2. ``fetch_service_logs`` 固定埋入 ``ERR_OOM_HEAP_512MB`` 与 ``ERR_TIMEOUT_UPSTREAM_504``，
   供 Stage 2 的可逆指针压缩与 ``read_artifact_blob`` 回读断言使用（SPEC §1.12 用例 4）。
3. ``apply_config_patch`` 支持故障注入（``simulate_failure=true`` 或 ``patch`` 含
   ``bad_timeout``），抛 ``RuntimeError`` 以触发 Saga 的 LIFO 逆序自动回滚（SPEC §1.12 用例 1）。
4. 所有时序数据由固定基准时间 + 三角函数生成，**不含随机数**，保证离线评测可复现。
"""

from __future__ import annotations

import itertools
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

# ---------------------------------------------------------------------------- 常量

SERVER_NAME = "aegisflow-it-ops"
SERVER_PORT = 8101

# 时序基准时间：固定值而非 NOW()，保证同一请求多次调用返回一致序列，评测可复现
_METRIC_BASE_TS = datetime(2025, 3, 18, 2, 0, 0, tzinfo=UTC)

# 日志体量下限：SPEC §1.9.1 要求 "250+ 行"，低于此值不足以触发可逆指针压缩
_LOG_MIN_LINES = 250
_LOG_MAX_LINES = 2000
# 两段堆栈的插入位置（相对请求行数取模），保证 250 行以上的任何请求都能命中错误码
_OOM_BLOCK_AT = 60
_TIMEOUT_BLOCK_AT = 150

# ---------------------------------------------------------------------------- 模拟状态（内存字典）

_SERVICE_STATE: dict[str, dict[str, Any]] = {
    "payment-svc": {
        "display_name": "支付服务",
        "status": "DEGRADED",
        "replicas": 4,
        "latency_p95_ms": 186.0,
        "qps": 320.0,
        "error_rate_pct": 1.8,
        "config": {"timeout_ms": 800, "retry_times": 3, "circuit_breaker": "on"},
    },
    "order-svc": {
        "display_name": "订单服务",
        "status": "HEALTHY",
        "replicas": 6,
        "latency_p95_ms": 74.0,
        "qps": 540.0,
        "error_rate_pct": 0.2,
        "config": {"timeout_ms": 500, "retry_times": 2, "circuit_breaker": "on"},
    },
    "inventory-svc": {
        "display_name": "库存服务",
        "status": "HEALTHY",
        "replicas": 3,
        "latency_p95_ms": 96.0,
        "qps": 410.0,
        "error_rate_pct": 0.4,
        "config": {"timeout_ms": 600, "retry_times": 2, "circuit_breaker": "off"},
    },
}

# 故障工单表：ticket_id -> 工单
_INCIDENT_TICKETS: dict[str, dict[str, Any]] = {}
_TICKET_SEQ = itertools.count(1)

# 配置补丁历史：patch_id -> {service, previous_config, applied_config}
_CONFIG_PATCHES: dict[str, dict[str, Any]] = {}
_PATCH_SEQ = itertools.count(1)


# ---------------------------------------------------------------------------- 内部工具函数


def _ensure_service(service: str) -> dict[str, Any]:
    """取服务画像；未登记的服务自动登记一份基线画像。

    自动登记而非抛错：模型偶发拼错服务名（``payment-service``）时，返回一份中性的基线
    指标远比让整个 Saga 事务失败更有用，且行为可预期（``status="UNKNOWN"`` 明示这是兜底）。
    """
    if service not in _SERVICE_STATE:
        _SERVICE_STATE[service] = {
            "display_name": service,
            "status": "UNKNOWN",
            "replicas": 2,
            "latency_p95_ms": 150.0,
            "qps": 120.0,
            "error_rate_pct": 0.5,
            "config": {"timeout_ms": 800, "retry_times": 3, "circuit_breaker": "on"},
        }
    return _SERVICE_STATE[service]


def _log_line(idx: int, service: str, level: str, logger_name: str, message: str) -> str:
    """拼一行结构化日志：``<ISO8601> <LEVEL> [service] logger - message``。"""
    ts = _METRIC_BASE_TS + timedelta(seconds=idx)
    return (
        f"{ts.strftime('%Y-%m-%dT%H:%M:%S')}.{idx % 1000:03d}Z "
        f"{level:<5} [{service}] {logger_name} - {message}"
    )


# 常规日志模板：(level, logger, message)。循环取用，保证行数任意时内容都稳定可复现。
_ROUTINE_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    (
        "INFO",
        "c.a.payment.RequestTraceFilter",
        "trace_id=tr-{n:08d} method=POST path=/v1/pay status=200 latency_ms={lat}",
    ),
    (
        "INFO",
        "c.a.payment.PaymentService",
        "order_id=ORD{order} charge ok amount_cents={amt} channel={channel}",
    ),
    ("DEBUG", "c.a.payment.DbPool", "pool active={act} idle={idle} pending=0 max=64"),
    (
        "INFO",
        "c.a.payment.UpstreamClient",
        "call inventory-svc getStock cost_ms={lat} retry=0",
    ),
    (
        "WARN",
        "c.a.payment.UpstreamClient",
        "call order-svc timeout_ms=800 attempt=1/3, retrying backoff_ms=500",
    ),
    ("INFO", "c.a.gateway.RateLimiter", "client_id=web-{n} window=60s used={used}/60"),
    (
        "INFO",
        "c.a.payment.PaymentService",
        "settlement batch flush rows={rows} cost_ms={lat}",
    ),
    ("DEBUG", "c.a.payment.CacheWarmer", "warm keys={rows} hit_ratio=0.9{suffix}"),
    ("WARN", "c.a.payment.DbPool", "connection wait {lat}ms exceeds soft limit 200ms"),
    ("INFO", "c.a.payment.HealthProbe", "probe /healthz ok uptime_s={n}"),
)

_CHANNELS: tuple[str, ...] = ("alipay", "wechat", "unionpay")


def _oom_block(start_idx: int, service: str) -> list[str]:
    """OOM 故障段：含真实形态的 Java 堆栈，并埋入可回读错误码 ``ERR_OOM_HEAP_512MB``。"""
    head = [
        _log_line(
            start_idx,
            service,
            "ERROR",
            "c.a.payment.ExecutorPool",
            "worker-3/8 unhandled exception, error_code=ERR_OOM_HEAP_512MB "
            "container_mem_limit=512Mi used=511.4Mi gc_pause_ms=2418",
        ),
        _log_line(
            start_idx,
            service,
            "ERROR",
            "c.a.payment.ExecutorPool",
            "java.lang.OutOfMemoryError: Java heap space",
        ),
    ]
    stack = [
        "\tat java.base/java.util.Arrays.copyOf(Arrays.java:3537)",
        "\tat java.base/java.lang.StringConcatHelper.newArray(StringConcatHelper.java:477)",
        "\tat com.aegis.payment.report.SettlementAggregator.merge(SettlementAggregator.java:184)",
        "\tat com.aegis.payment.report.SettlementAggregator.flush(SettlementAggregator.java:141)",
        "\tat com.aegis.payment.job.SettlementJob.execute(SettlementJob.java:88)",
        (
            "\tat org.springframework.scheduling.support.DelegatingErrorHandlingRunnable.run("
            "DelegatingErrorHandlingRunnable.java:54)"
        ),
        "\tat java.base/java.lang.Thread.run(Thread.java:1583)",
        "Caused by: java.lang.OutOfMemoryError: Java heap space",
        "\t... 24 more",
        "ERR_OOM_HEAP_512MB suppressed_during_oom=7, first_suppressed_at=worker-3",
    ]
    tail = [
        _log_line(
            start_idx,
            service,
            "WARN",
            "c.a.payment.K8sProbe",
            "liveness probe failed 2 times, container will be restarted by kubelet",
        ),
        _log_line(
            start_idx,
            service,
            "ERROR",
            "c.a.payment.ExecutorPool",
            "heap dump skipped: disk quota 0Mi left on /var/log/aegis",
        ),
    ]
    return head + stack + tail


def _timeout_block(start_idx: int, service: str) -> list[str]:
    """上游超时段：含超时堆栈，并埋入可回读错误码 ``ERR_TIMEOUT_UPSTREAM_504``。"""
    head = [
        _log_line(
            start_idx,
            service,
            "ERROR",
            "c.a.payment.UpstreamClient",
            "call order-svc POST /v1/orders/reserve failed, error_code=ERR_TIMEOUT_UPSTREAM_504 "
            "attempt=3/3 elapsed_ms=2412 timeout_ms=800",
        ),
        _log_line(
            start_idx,
            service,
            "ERROR",
            "c.a.payment.UpstreamClient",
            "java.util.concurrent.TimeoutException: Did not observe any item within 800ms",
        ),
    ]
    stack = [
        (
            "\tat java.base/java.util.concurrent.CompletableFuture.timedGet("
            "CompletableFuture.java:1960)"
        ),
        (
            "\tat reactor.core.publisher.BlockingSingleSubscriber.blockingGet("
            "BlockingSingleSubscriber.java:85)"
        ),
        "\tat com.aegis.payment.upstream.UpstreamGateway.invoke(UpstreamGateway.java:212)",
        "\tat com.aegis.payment.upstream.UpstreamGateway.reserve(UpstreamGateway.java:158)",
        (
            "\tat com.aegis.payment.order.OrderReservationService.reserve("
            "OrderReservationService.java:97)"
        ),
        "\tat com.aegis.payment.api.PayController.pay(PayController.java:64)",
        "Caused by: io.netty.handler.timeout.ReadTimeoutException: read timeout after 800ms",
        "\t... 17 more",
        "ERR_TIMEOUT_UPSTREAM_504 upstream=order-svc, retry_after_ms=500, circuit=half_open",
    ]
    tail = [
        _log_line(
            start_idx,
            service,
            "WARN",
            "c.a.payment.CircuitBreaker",
            "order-svc failure_rate=0.42 exceeds 0.30, breaker OPEN for 30s",
        ),
    ]
    return head + stack + tail


def _build_log_lines(service: str, limit: int) -> list[str]:
    """生成 ``limit`` 行常规日志，并在固定位置插入 OOM 段与上游超时段。"""
    lines: list[str] = []
    for idx in range(limit):
        if idx == _OOM_BLOCK_AT:
            lines.extend(_oom_block(idx, service))
            continue
        if idx == _TIMEOUT_BLOCK_AT:
            lines.extend(_timeout_block(idx, service))
            continue
        level, logger_name, template = _ROUTINE_TEMPLATES[idx % len(_ROUTINE_TEMPLATES)]
        lines.append(
            _log_line(
                idx,
                service,
                level,
                logger_name,
                template.format(
                    n=idx,
                    lat=120 + (idx * 37) % 480,
                    order=100000 + idx,
                    amt=1990 + (idx * 13) % 90000,
                    channel=_CHANNELS[idx % len(_CHANNELS)],
                    act=12 + idx % 20,
                    idle=44 - idx % 20,
                    used=idx % 60,
                    rows=200 + (idx * 7) % 800,
                    suffix=idx % 10,
                ),
            )
        )
    return lines


# ---------------------------------------------------------------------------- MCP Server 实例

mcp = FastMCP(
    name=SERVER_NAME,
    instructions=(
        "AegisFlow IT 运维工具集。查询类工具（get_service_metrics / fetch_service_logs）"
        "必须先执行，才能执行任何写操作（create_incident_ticket / scale_deployment / "
        "apply_config_patch）。写操作均为 WRITE_REVERSIBLE，失败时由运行时按 LIFO 逆序补偿。"
    ),
    # 传输层安全（DNS-rebinding 保护）：mcp 1.30 的 FastMCP 默认
    # enable_dns_rebinding_protection=True，allowed_hosts 仅含
    # ['127.0.0.1:*', 'localhost:*', '[::1]:*']。但容器内跨服务访问用的是 compose 服务名
    # ——backend 按 SPEC §1.4.1 的 MCP_IT_OPS_URL=http://mcp-it-ops:8101/mcp 发起 initialize，
    # Host 头是 mcp-it-ops:8101，会被直接判 421 Invalid Host header，Stage 3 的 MCP 客户端
    # 因此全部工具调用失败；而 compose healthcheck 走 TCP 探活、宿主机手测又用 127.0.0.1，
    # 两处都表现为"健康"，测不出该缺陷。
    # 关闭该保护的前提与代价：本端点只在可信内网（compose 网络）内暴露，且不得被不受控的
    # 浏览器上下文直接访问。一旦要暴露到公网，必须改为显式白名单，否则等于放弃 Host 校验：
    #   TransportSecuritySettings(
    #       enable_dns_rebinding_protection=True,
    #       allowed_hosts=["mcp-it-ops:8101", "<公网域名>"],
    #       allowed_origins=["https://<公网域名>"],
    #   )
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------------------- 工具 1：READ


@mcp.tool()
def get_service_metrics(service: str = "payment-svc", window_minutes: int = 15) -> dict[str, Any]:
    """读取服务延迟 / QPS / 错误率时序（READ，无前置条件）。

    Args:
        service: 服务名，如 ``payment-svc``、``order-svc``。
        window_minutes: 采样窗口（分钟），取值 12–60，每点间隔 1 分钟。

    Returns:
        含 ``data.series``（≥12 个点）与 ``ui_block``（``metric_chart``，供前端渲染
        Recharts）的结构化结果。
    """
    profile = _ensure_service(service)
    points = max(12, min(60, window_minutes))

    series: list[dict[str, Any]] = []
    for i in range(points):
        ts = _METRIC_BASE_TS + timedelta(minutes=i)
        latency = profile["latency_p95_ms"] + 42.0 * math.sin(i / 2.5) + 11.0 * math.cos(i / 1.7)
        qps = profile["qps"] + 58.0 * math.cos(i / 3.1)
        error_rate = profile["error_rate_pct"] + 1.7 * math.sin(i / 2.2)
        series.append(
            {
                "ts": ts.isoformat(),
                "latency_p95_ms": round(max(1.0, latency), 1),
                "qps": round(max(0.0, qps), 1),
                "error_rate_pct": round(max(0.0, error_rate), 2),
            }
        )

    latencies = [point["latency_p95_ms"] for point in series]
    error_rates = [point["error_rate_pct"] for point in series]
    summary = {
        "latency_p95_avg_ms": round(sum(latencies) / len(latencies), 1),
        "latency_p95_max_ms": max(latencies),
        "error_rate_avg_pct": round(sum(error_rates) / len(error_rates), 2),
        "error_rate_max_pct": max(error_rates),
        "sample_count": len(series),
    }

    return {
        "service": service,
        "display_name": profile["display_name"],
        "status": profile["status"],
        "replicas": profile["replicas"],
        "window_minutes": points,
        "data": {"series": series, "summary": summary},
        "ui_block": {
            "block_type": "metric_chart",
            "title": f"{profile['display_name']}（{service}）延迟 / QPS / 错误率",
            "payload": {
                "x_key": "ts",
                "series": series,
                "y_keys": ["latency_p95_ms", "qps", "error_rate_pct"],
                "units": {
                    "latency_p95_ms": "ms",
                    "qps": "req/s",
                    "error_rate_pct": "%",
                },
                "highlight": {
                    "latency_p95_ms": max(latencies),
                    "error_rate_pct": max(error_rates),
                },
            },
        },
    }


# ---------------------------------------------------------------------------- 工具 2：READ


@mcp.tool()
def fetch_service_logs(service: str = "payment-svc", limit: int = 300) -> dict[str, Any]:
    """拉取服务生产日志（READ，无前置条件），固定返回 250+ 行。

    日志内固定包含 OOM 堆栈（``ERR_OOM_HEAP_512MB``）与上游超时堆栈
    （``ERR_TIMEOUT_UPSTREAM_504``），用于验证可逆指针压缩后仍能按关键字回读具体错误码。

    Args:
        service: 服务名。
        limit: 请求行数，取值 250–2000（低于 250 自动抬到 250）。

    Returns:
        ``lines``（逐行）、``raw_text``（拼接原文，可直接落 ``artifact_blobs.raw_content``）、
        ``line_count`` 与 ``error_code_stats``（错误码计数）。
    """
    profile = _ensure_service(service)
    requested = max(_LOG_MIN_LINES, min(_LOG_MAX_LINES, limit))
    lines = _build_log_lines(service, requested)
    raw_text = "\n".join(lines)

    # 统计 ERR_* 错误码出现次数：Stage 2 的压缩摘要需要"错误码统计"这一项，
    # 同时它也是"压缩后仍可回读关键信息"的对照基准
    error_code_stats: dict[str, int] = {}
    for code in re.findall(r"\bERR_[A-Z0-9_]+\b", raw_text):
        error_code_stats[code] = error_code_stats.get(code, 0) + 1

    return {
        "service": service,
        "display_name": profile["display_name"],
        "requested_lines": limit,
        "line_count": len(lines),
        "error_code_stats": error_code_stats,
        "first_line": lines[0] if lines else "",
        "last_line": lines[-1] if lines else "",
        "lines": lines,
        "raw_text": raw_text,
    }


# --------------------------------------------------------------------- 工具 3：WRITE_REVERSIBLE


@mcp.tool()
def create_incident_ticket(
    service: str = "payment-svc",
    title: str = "支付服务 P95 延迟劣化",
    severity: str = "P2",
    summary: str = "",
) -> dict[str, Any]:
    """创建故障工单（WRITE_REVERSIBLE，前置条件：``get_service_metrics``）。

    补偿工具为 ``cancel_incident_ticket``，补偿参数取本工具返回的 ``ticket_id``。

    Args:
        service: 受影响服务名。
        title: 工单标题。
        severity: 严重级别，``P1``–``P4``。
        summary: 现象描述（可空）。

    Returns:
        含 ``ticket_id`` 的工单详情。
    """
    _ensure_service(service)
    if severity not in {"P1", "P2", "P3", "P4"}:
        raise ValueError(f"invalid severity: {severity}, expected one of P1/P2/P3/P4")

    now = datetime.now(UTC)
    ticket_id = f"INC-{now.strftime('%Y%m%d')}-{next(_TICKET_SEQ):04d}"
    ticket = {
        "ticket_id": ticket_id,
        "service": service,
        "title": title,
        "severity": severity,
        "summary": summary,
        "status": "OPEN",
        "created_at": now.isoformat(),
    }
    _INCIDENT_TICKETS[ticket_id] = ticket
    return {
        **ticket,
        "compensate_tool": "cancel_incident_ticket",
        "compensate_args": {"ticket_id": ticket_id},
    }


# --------------------------------------------------------------------- 工具 4：READ（补偿专用）


@mcp.tool()
def cancel_incident_ticket(ticket_id: str) -> dict[str, Any]:
    """撤销故障工单（READ 风险，仅作 ``create_incident_ticket`` 的补偿工具使用）。

    幂等：工单不存在或已撤销时返回 ``cancelled=False`` 而**不抛错**——补偿路径必须
    幂等，否则"补偿重试"会因第一次已成功而二次失败，把可恢复的回滚变成 ``COMPENSATE_FAILED``。

    Args:
        ticket_id: 工单号。

    Returns:
        ``cancelled`` 表示本次调用是否真正改变了状态。
    """
    ticket = _INCIDENT_TICKETS.get(ticket_id)
    if ticket is None:
        return {
            "ticket_id": ticket_id,
            "cancelled": False,
            "status": "NOT_FOUND",
            "idempotent": True,
        }
    if ticket["status"] == "CANCELLED":
        return {
            "ticket_id": ticket_id,
            "cancelled": False,
            "status": "ALREADY_CANCELLED",
            "idempotent": True,
        }
    ticket["status"] = "CANCELLED"
    ticket["cancelled_at"] = datetime.now(UTC).isoformat()
    return {
        "ticket_id": ticket_id,
        "cancelled": True,
        "status": "CANCELLED",
        "idempotent": True,
    }


# --------------------------------------------------------------------- 工具 5：WRITE_REVERSIBLE


@mcp.tool()
def scale_deployment(service: str = "payment-svc", replicas: int = 6) -> dict[str, Any]:
    """调整服务副本数（WRITE_REVERSIBLE，前置条件：``get_service_metrics``）。

    补偿工具是**自身**：以返回的 ``previous_replicas`` 再次调用本工具即可恢复原状
    （``TOOL_POLICIES`` 中的 ``compensate_arg_map`` 已声明该映射）。

    Args:
        service: 服务名。
        replicas: 目标副本数，取值 1–50。

    Returns:
        含 ``previous_replicas`` 与 ``current_replicas`` 的扩缩容结果。
    """
    profile = _ensure_service(service)
    if not 1 <= replicas <= 50:
        raise ValueError(f"replicas out of range: {replicas}, expected 1..50")

    previous = int(profile["replicas"])
    profile["replicas"] = replicas
    profile["status"] = "HEALTHY" if replicas > previous else "DEGRADED"
    return {
        "service": service,
        "previous_replicas": previous,
        "current_replicas": replicas,
        "delta": replicas - previous,
        "status": "SCALED",
        "compensate_tool": "scale_deployment",
        "compensate_args": {"service": service, "replicas": previous},
    }


# --------------------------------------------------------------------- 工具 6：WRITE_REVERSIBLE


@mcp.tool()
def apply_config_patch(
    service: str = "payment-svc",
    patch: dict[str, Any] | None = None,
    simulate_failure: bool = False,
) -> dict[str, Any]:
    """下发配置补丁（WRITE_REVERSIBLE，前置条件：``fetch_service_logs``）。

    故障注入（用于验证 Saga 自动回滚）：
      * ``simulate_failure=True`` → 强制失败；
      * ``patch`` 中出现 ``bad_timeout`` 键 → 强制失败。
    两种情况下都会抛 ``RuntimeError`` 并携带 ``TOOL_EXECUTION_FAILED`` 语义，
    由运行时的 ``SagaCoordinator`` 捕获后触发 LIFO 逆序补偿。

    Args:
        service: 服务名。
        patch: 待下发的配置项字典，如 ``{"timeout_ms": 1200, "retry_times": 4}``。
        simulate_failure: 故障注入开关。

    Returns:
        含 ``patch_id``、``previous_config``（补偿回滚所需快照）与 ``current_config`` 的结果。
    """
    profile = _ensure_service(service)
    effective_patch: dict[str, Any] = dict(patch or {})

    # 故障注入分支必须发生在**任何状态变更之前**：否则补丁已生效却报错，
    # 而 Saga 只会把"失败的步骤"当作未执行，回滚链里就缺了这一步，状态永久不一致
    if simulate_failure:
        raise RuntimeError(
            "TOOL_EXECUTION_FAILED: apply_config_patch 注入故障（simulate_failure=true），"
            f"service={service} 配置未变更，触发 Saga 自动回滚"
        )
    if "bad_timeout" in effective_patch:
        raise RuntimeError(
            "TOOL_EXECUTION_FAILED: apply_config_patch 收到非法配置项 bad_timeout="
            f"{effective_patch['bad_timeout']!r}，配置校验拒绝（期望 timeout_ms 为正整数），"
            "触发 Saga 自动回滚"
        )

    patch_id = f"CFG-{next(_PATCH_SEQ):04d}"
    previous_config = dict(profile["config"])
    profile["config"].update(effective_patch)
    _CONFIG_PATCHES[patch_id] = {
        "patch_id": patch_id,
        "service": service,
        "previous_config": previous_config,
        "applied_patch": effective_patch,
        "status": "APPLIED",
    }

    return {
        "patch_id": patch_id,
        "service": service,
        "applied_keys": sorted(effective_patch.keys()),
        "previous_config": previous_config,
        "current_config": dict(profile["config"]),
        "status": "APPLIED",
        "compensate_tool": "rollback_config_patch",
        "compensate_args": {"patch_id": patch_id},
    }


# ------------------------------------------------------------------------ 工具 7：READ（补偿专用）


@mcp.tool()
def rollback_config_patch(patch_id: str) -> dict[str, Any]:
    """``apply_config_patch`` 的补偿实现：按 ``patch_id`` 恢复补丁前的配置快照。

    风险等级 READ（补偿专用，前置条件与补偿工具均为空）。幂等：已回滚的补丁重复调用返回
    ``ALREADY_ROLLED_BACK``，未知 ``patch_id`` 返回 ``NOT_FOUND``。

    Args:
        patch_id: ``apply_config_patch`` 返回的补丁标识（如 ``CFG-0001``）。

    Returns:
        含 ``rolled_back``、``status`` 与 ``restored_config``（成功回滚时）的结果。
    """
    record = _CONFIG_PATCHES.get(patch_id)
    if record is None:
        return {
            "patch_id": patch_id,
            "rolled_back": False,
            "status": "NOT_FOUND",
            "idempotent": True,
        }
    if record["status"] == "ROLLED_BACK":
        return {
            "patch_id": patch_id,
            "rolled_back": False,
            "status": "ALREADY_ROLLED_BACK",
            "idempotent": True,
        }

    profile = _ensure_service(record["service"])
    restored = dict(record["previous_config"])
    for key in record["applied_patch"]:
        # 补丁新增的键在回滚时应被移除，而非置空，否则配置里会残留非法项
        if key not in restored:
            profile["config"].pop(key, None)
    profile["config"].update(restored)
    record["status"] = "ROLLED_BACK"
    return {
        "patch_id": patch_id,
        "service": record["service"],
        "rolled_back": True,
        "status": "ROLLED_BACK",
        "restored_config": restored,
        "idempotent": True,
    }


# ---------------------------------------------------------------- 策略常量（供 Stage 2/3 复用）

# 与 SPEC §1.9.1 表格逐条一致。Stage 2 的 policy.py 直接读取本常量构建 ToolPolicy，
# 不再手写第二份策略，杜绝"服务端说 READ、运行时当 WRITE"这类漂移。
TOOL_POLICIES: list[dict[str, Any]] = [
    {
        "tool_name": "get_service_metrics",
        "domain_id": "it_ops",
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "fetch_service_logs",
        "domain_id": "it_ops",
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "create_incident_ticket",
        "domain_id": "it_ops",
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["get_service_metrics"],
        "compensate_tool": "cancel_incident_ticket",
        "compensate_arg_map": {"ticket_id": "result.ticket_id"},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "cancel_incident_ticket",
        "domain_id": "it_ops",
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "scale_deployment",
        "domain_id": "it_ops",
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["get_service_metrics"],
        # 补偿工具为自身：以原副本数再调一次即恢复
        "compensate_tool": "scale_deployment",
        "compensate_arg_map": {
            "service": "args.service",
            "replicas": "result.previous_replicas",
        },
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "apply_config_patch",
        "domain_id": "it_ops",
        "risk_level": "WRITE_REVERSIBLE",
        "preconditions": ["fetch_service_logs"],
        "compensate_tool": "rollback_config_patch",
        "compensate_arg_map": {"patch_id": "result.patch_id"},
        "timeout_sec": 10,
        "max_retries": 2,
    },
    {
        "tool_name": "rollback_config_patch",
        "domain_id": "it_ops",
        "risk_level": "READ",
        "preconditions": [],
        "compensate_tool": None,
        "compensate_arg_map": {},
        "timeout_sec": 10,
        "max_retries": 2,
    },
]


# ---------------------------------------------------------------------------- ASGI 入口
# streamable_http_app() 默认把 MCP 端点挂在 /mcp，
# 与 .env.example 的 MCP_IT_OPS_URL=http://mcp-it-ops:8101/mcp 对应。
app = mcp.streamable_http_app()


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=SERVER_PORT, log_level="info")
