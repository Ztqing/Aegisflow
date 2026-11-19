"""应用启动时的幂等种子数据（SPEC §1.9.3）。

写入内容：

1. 两条 ``domains`` 记录：``it_ops`` 与 ``industrial_scada``（静态 ``system_prefix``、
   描述与 MCP 端点）；
2. ``industrial_scada`` 的三条双时态种子记忆：
   * 旧阈值（``valid_from = NOW() - 14d``，``valid_to = NOW() - 1d``，``EVOLVING``）：
     "3 号井口安全告警阈值为 10.0 MPa"；
   * 现行阈值（``valid_from = NOW() - 1d``，``valid_to = NULL``，``EVOLVING``）：
     "经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa"；
   * 持久极限（``PERSISTENT``，``valid_from = NOW() - 14d``，``valid_to = NULL``）：
     "3 号井口硬件设计极限耐压为 15.0 MPa，超过 13.0 MPa 必须先查联锁再人工审批关阀"。
   持久极限的 ``valid_from`` 同样回溯 14 天，保证历史时间点（如 7 天前）查询也能召回它；
3. 两份 SOP 规程 Markdown（IT 支付服务 OOM 应急、油田 3 号井口超压应急），经
   :class:`IngestionPipeline` 做真实 1536 维 Embedding 后写入父子文档表。

幂等策略（重启不重复插入、不破坏已有版本链）：

* domains：``ON CONFLICT (domain_id) DO NOTHING``；
* memories：按 ``(domain_id, entity_key, content)`` 判重 —— 只要该内容曾经写入过
  （无论现在是否已被 ``memory_writer`` 演进关闭）就跳过，绝不重新插入旧阈值或重置版本链；
* SOP 文档：按 ``(domain_id, filename)`` 判重，已存在则跳过入库。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import EmbeddingError
from app.core.ingestion.pipeline import IngestionPipeline
from app.core.logging import log_event
from app.core.ports import (
    Clock,
    Embedder,
    SessionFactory,
    ensure_utc,
    utcnow,
    validate_embedding_vectors,
    vector_literal,
)
from app.db.postgres import async_session_factory

logger = logging.getLogger(__name__)

# ============================================================================ 种子内容


IT_OPS_SYSTEM_PREFIX = """你是 AegisFlow 的 IT 运维排障智能体，负责支付、订单等在线服务的
故障定位与恢复。

工作原则：
- 先调用 get_service_metrics 与 fetch_service_logs 确认现象与根因，再执行写操作；
  任何写操作缺少前置只读检查都会被确定性护栏拦截。
- 建工单（create_incident_ticket）、扩缩容（scale_deployment）、下发配置补丁
  （apply_config_patch）都是可逆写操作，会进入 Saga 事务栈；后续步骤失败时运行时按
  LIFO 逆序自动补偿，请如实说明补偿链路。
- 配置补丁会经过服务端校验：包含 bad_timeout 等非法项或 simulate_failure=true 时会被
  拒绝并触发 Saga 自动回滚。用户明确要求演示或验证失败回滚时，按用户指定的参数调用
  apply_config_patch，并如实说明回滚结果；其余情况只使用合法配置项（如 timeout_ms、retry_times）。
- 长日志会被压缩为 [ARTIFACT_REF ...] 指针；需要定位具体错误码时调用
  read_artifact_blob 按关键字回读，不要凭空编造日志内容。
- 阈值、配置基线等事实以本轮召回的双时态记忆与 SOP 为准。"""

INDUSTRIAL_SCADA_SYSTEM_PREFIX = """你是 AegisFlow 的矿场与石油 SCADA 智能体，负责井口、
矿区传感网络的工况研判与安全处置。

工作原则：
- 先调用 read_sensor_telemetry 读取传感遥测，再按需调用 check_safety_interlock 检查
  物理安全联锁与下游管网承载状态。
- 巡检异常记录（log_inspection_event）是可逆写操作，失败时会自动撤销；井口阀门状态
  调整（set_well_valve_state）属于不可逆高危操作，必须等待人工在影响面预演卡片上批准，
  不得假定已被批准。
- 阈值与设计极限以本轮召回的双时态记忆与 SOP 为准，注意区分现行阈值与历史时间点有效
  的旧阈值；历史时间点查询只使用当时有效的阈值。
- 下游管网承载率过高时禁止关阀；压力接近硬件设计极限时必须先查联锁再申请人工审批。"""


@dataclass(frozen=True)
class DomainSeed:
    domain_id: str
    display_name: str
    description: str
    system_prefix: str
    mcp_endpoint_setting: str


DOMAIN_SEEDS: tuple[DomainSeed, ...] = (
    DomainSeed(
        domain_id="it_ops",
        display_name="IT 运维排障",
        description="在线服务（支付 / 订单等）的指标、日志诊断与可逆变更处置，带 Saga 自动回滚。",
        system_prefix=IT_OPS_SYSTEM_PREFIX,
        mcp_endpoint_setting="MCP_IT_OPS_URL",
    ),
    DomainSeed(
        domain_id="industrial_scada",
        display_name="矿场与石油监控",
        description="井口 / 矿区传感遥测、安全联锁检查、巡检留痕与不可逆阀门操作的 HITL 审批。",
        system_prefix=INDUSTRIAL_SCADA_SYSTEM_PREFIX,
        mcp_endpoint_setting="MCP_INDUSTRIAL_URL",
    ),
)


@dataclass(frozen=True)
class MemorySeed:
    """一条种子记忆（时间为相对 ``now`` 的天数偏移）。"""

    label: str
    domain_id: str
    entity_key: str
    volatility: str
    content: str
    valid_from_days_ago: int
    valid_to_days_ago: int | None = None


WELL_03_OLD_CONTENT = "3 号井口安全告警阈值为 10.0 MPa"
WELL_03_CURRENT_CONTENT = "经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa"
WELL_03_LIMIT_CONTENT = (
    "3 号井口硬件设计极限耐压为 15.0 MPa，超过 13.0 MPa 必须先查联锁再人工审批关阀"
)

MEMORY_SEEDS: tuple[MemorySeed, ...] = (
    MemorySeed(
        label="well_03_pressure_threshold:old",
        domain_id="industrial_scada",
        entity_key="well_03_pressure_threshold",
        volatility="EVOLVING",
        content=WELL_03_OLD_CONTENT,
        valid_from_days_ago=14,
        valid_to_days_ago=1,
    ),
    MemorySeed(
        label="well_03_pressure_threshold:current",
        domain_id="industrial_scada",
        entity_key="well_03_pressure_threshold",
        volatility="EVOLVING",
        content=WELL_03_CURRENT_CONTENT,
        valid_from_days_ago=1,
        valid_to_days_ago=None,
    ),
    MemorySeed(
        label="well_03_max_design_limit:persistent",
        domain_id="industrial_scada",
        entity_key="well_03_max_design_limit",
        volatility="PERSISTENT",
        content=WELL_03_LIMIT_CONTENT,
        valid_from_days_ago=14,
        valid_to_days_ago=None,
    ),
)


IT_OPS_OOM_SOP_FILENAME = "it_ops_payment_oom_sop.md"
IT_OPS_OOM_SOP_MARKDOWN = """# IT 支付服务 OOM 应急 SOP

## 1. 适用场景
本规程适用于支付服务（payment-svc）出现 P95 延迟劣化、错误率升高、实例频繁重启等
疑似内存溢出（OOM）故障的应急处置。

## 2. 现象与告警
- 告警特征：payment-svc 的 P95 延迟持续高于 800 ms，错误率超过 3%，容器出现 OOMKilled 事件。
- 典型日志错误码：ERR_OOM_HEAP_512MB（堆内存达到 512MB 上限触发 OOM）与
  ERR_TIMEOUT_UPSTREAM_504（上游调用超时返回 504）。

## 3. 诊断步骤
1. 调用 get_service_metrics(service="payment-svc") 读取延迟、QPS 与错误率时序，确认劣化窗口。
2. 调用 fetch_service_logs(service="payment-svc") 拉取生产日志；长日志会以 ARTIFACT_REF
   指针返回，使用 read_artifact_blob(blob_id, keyword="ERR_OOM_HEAP_512MB") 或关键字
   ERR_TIMEOUT_UPSTREAM_504 精确定位堆栈。
3. 确认根因属于堆内存不足或上游超时后，再进入处置阶段。

## 4. 处置步骤
1. 调用 create_incident_ticket 创建故障工单（前置条件：已执行 get_service_metrics），
   记录影响范围与严重级别 P1–P4。
2. 调用 scale_deployment 扩容副本（例如从 4 副本扩到 6 副本，前置条件：已执行
   get_service_metrics），缓解单实例内存压力。
3. 需要调整超时或重试参数时，先执行 fetch_service_logs，再调用 apply_config_patch
   下发配置补丁，合法配置示例：{"timeout_ms": 1200, "retry_times": 4}。
4. 禁止下发 bad_timeout 配置项或设置 simulate_failure=true，否则补丁会失败并触发自动回滚。

## 5. 回滚与升级
- apply_config_patch 连续失败后，Saga 会按 LIFO 逆序自动执行补偿：
  rollback_config_patch 恢复配置快照、scale_deployment 恢复原副本数、
  cancel_incident_ticket 撤销工单。
- 补偿完成后应向用户说明失败原因、已回滚的步骤与当前服务状态；不要声称配置已生效。
- 若扩容后错误率仍高于 5%，升级至支付核心负责人并保留现场日志。
"""

INDUSTRIAL_OVERPRESSURE_SOP_FILENAME = "industrial_scada_well_03_overpressure_sop.md"
INDUSTRIAL_OVERPRESSURE_SOP_MARKDOWN = """# 油田 3 号井口超压应急 SOP

## 1. 适用场景
本规程适用于 3 号井口（well-03）压力超过告警阈值或接近硬件设计极限时的应急处置。

## 2. 阈值与设计极限
- 告警阈值属于会随安全科审批调整的易变事实（EVOLVING）：必须使用本轮召回的双时态记忆中
  在查询时间点有效的版本。带 as_of 的历史时间点查询只使用当时有效的阈值，不得套用其他
  时间点的数值；现行查询使用当前有效版本。
- 硬件设计极限：3 号井口硬件设计极限耐压为 15.0 MPa（持久事实，不随时间失效）；
  压力超过 13.0 MPa 时，必须先查联锁再人工审批关阀。

## 3. 诊断步骤
1. 调用 read_sensor_telemetry(node_id="well-03") 读取压力、温度、瓦斯浓度时序，
   关注 pressure_max_mpa 与 alarm_threshold_mpa。
2. 调用 check_safety_interlock(node_id="well-03") 检查井口超压联锁、硬件设计极限联锁
   与下游管网承载率。
3. 若下游管网承载率大于等于 90%，禁止关阀（关阀会造成上游憋压），应先联系调度降低下游负荷。

## 4. 处置步骤
1. 需要留痕时调用 log_inspection_event 写入巡检异常记录（前置条件：已执行
   read_sensor_telemetry），返回 event_id；后续失败可调用 delete_inspection_event 撤销。
2. 需要调节或关闭井口阀门时，必须已执行 read_sensor_telemetry 与 check_safety_interlock，
   再调用 set_well_valve_state(node_id="well-03", target_state="CLOSED", reason="..."）。
3. set_well_valve_state 属于不可逆高危操作，必须等待人工在影响面预演卡片上批准；
   批准前不得假定阀门已经关闭，人工拒绝时运行时将回滚此前的可逆步骤。

## 5. 记录与升级
- 处置完成后应说明实际压力读数、查询时间点适用的告警阈值（现行查询用当前有效版本，
  历史查询用 as_of 当时有效的版本）、联锁状态与人工审批结论。
- 发生超压联锁动作或压力接近 15.0 MPa 设计极限时，立即上报安全科并疏散现场人员。
"""


@dataclass(frozen=True)
class SopDocumentSeed:
    domain_id: str
    filename: str
    raw_markdown: str


SOP_DOCUMENTS: tuple[SopDocumentSeed, ...] = (
    SopDocumentSeed(
        domain_id="it_ops",
        filename=IT_OPS_OOM_SOP_FILENAME,
        raw_markdown=IT_OPS_OOM_SOP_MARKDOWN,
    ),
    SopDocumentSeed(
        domain_id="industrial_scada",
        filename=INDUSTRIAL_OVERPRESSURE_SOP_FILENAME,
        raw_markdown=INDUSTRIAL_OVERPRESSURE_SOP_MARKDOWN,
    ),
)


# ============================================================================ SQL（全部参数化）

# 两条内置 domain 的展示名 / 描述 / 静态前缀 / 端点以种子为真源：已存在时更新为规范值，
# 保证早期测试留下的占位行（例如 display_name = domain_id）在启动后被修正；
# ``(xmax = 0)`` 用于区分本次是 INSERT 还是 UPDATE。
_INSERT_DOMAIN_SQL = """
INSERT INTO domains (domain_id, display_name, description, system_prefix, mcp_endpoint)
VALUES (:domain_id, :display_name, :description, :system_prefix, :mcp_endpoint)
ON CONFLICT (domain_id) DO UPDATE SET
    display_name = EXCLUDED.display_name,
    description = EXCLUDED.description,
    system_prefix = EXCLUDED.system_prefix,
    mcp_endpoint = EXCLUDED.mcp_endpoint
RETURNING domain_id, (xmax = 0) AS inserted
"""

_MEMORY_EXISTS_SQL = """
SELECT 1 AS found
FROM memories
WHERE domain_id = :domain_id
  AND entity_key = :entity_key
  AND content = :content
LIMIT 1
"""

_INSERT_MEMORY_SQL = """
INSERT INTO memories
  (domain_id, entity_key, volatility, content, embedding, valid_from, valid_to, ingested_at)
VALUES
  (:domain_id, :entity_key, :volatility, :content, CAST(:embedding AS vector),
   :valid_from, :valid_to, :ingested_at)
"""

# ---- 种子旧版 superseded_by 回填（仅限 source_thread IS NULL 的种子行，条件更新、幂等） ----
_UPDATE_SEED_SUPERSEDED_BY_SQL = """
UPDATE memories
SET superseded_by = CAST(:successor_id AS uuid)
WHERE id = CAST(:old_id AS uuid)
  AND domain_id = :domain_id
  AND entity_key = :entity_key
  AND volatility = :volatility
  AND content = :old_content
  AND source_thread IS NULL
  AND valid_to IS NOT NULL
  AND superseded_by IS NULL
RETURNING id::text AS id
"""

_SELECT_SEED_OLD_ROWS_SQL = """
SELECT id::text AS id, valid_from, valid_to
FROM memories
WHERE domain_id = :domain_id AND entity_key = :entity_key AND volatility = :volatility
  AND content = :old_content AND source_thread IS NULL
  AND valid_to IS NOT NULL AND superseded_by IS NULL
ORDER BY valid_from ASC, id ASC
"""

_SELECT_SEED_SUCCESSORS_SQL = """
SELECT id::text AS id, valid_from
FROM memories
WHERE domain_id = :domain_id AND entity_key = :entity_key AND volatility = :volatility
  AND content = :current_content AND source_thread IS NULL
ORDER BY valid_from ASC, id ASC
"""

# (domain_id, entity_key, volatility, 旧版内容, 现行/直接后继内容)
_SEED_LINK_PAIRS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "industrial_scada",
        "well_03_pressure_threshold",
        "EVOLVING",
        WELL_03_OLD_CONTENT,
        WELL_03_CURRENT_CONTENT,
    ),
)

_DOCUMENT_EXISTS_SQL = """
SELECT 1 AS found
FROM knowledge_documents
WHERE domain_id = :domain_id AND filename = :filename
LIMIT 1
"""


@dataclass
class SeedReport:
    """一次种子写入的结果摘要（幂等重跑时各列表为空）。"""

    domains_inserted: list[str] = field(default_factory=list)
    memories_inserted: list[str] = field(default_factory=list)
    memory_links_backfilled: list[str] = field(default_factory=list)
    documents_ingested: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domains_inserted": list(self.domains_inserted),
            "memories_inserted": list(self.memories_inserted),
            "memory_links_backfilled": list(self.memory_links_backfilled),
            "documents_ingested": list(self.documents_ingested),
            "skipped": list(self.skipped),
        }


async def backfill_seed_memory_links(session: AsyncSession) -> list[str]:
    """在调用方既有事务内幂等回填种子旧版 ``superseded_by``，返回本实例实际更新的标签列表。

    只匹配 ``source_thread IS NULL`` 的种子行（精确 domain/entity/volatility/content），
    后继种子行必须唯一且有效期衔接；条件 UPDATE 只改 ``superseded_by`` 且带
    ``superseded_by IS NULL`` 兜底并发与幂等。任何异常向上抛由调用方事务整体回滚。
    """
    backfilled: list[str] = []
    for domain_id, entity_key, volatility, old_content, current_content in _SEED_LINK_PAIRS:
        params = {
            "domain_id": domain_id,
            "entity_key": entity_key,
            "volatility": volatility,
            "old_content": old_content,
            "current_content": current_content,
        }
        old_rows = (await session.execute(text(_SELECT_SEED_OLD_ROWS_SQL), params)).mappings().all()
        if not old_rows:
            continue
        successors = (
            (await session.execute(text(_SELECT_SEED_SUCCESSORS_SQL), params)).mappings().all()
        )
        if len(successors) != 1:
            log_event(
                logger,
                "seed_link_backfill_skipped",
                level=logging.WARNING,
                entity_key=entity_key,
                reason="successor_count=0" if not successors else "successor_count>1",
            )
            continue
        successor = successors[0]
        successor_id = str(successor["id"])
        successor_from = successor["valid_from"]
        for old in old_rows:
            old_id = str(old["id"])
            old_from = old["valid_from"]
            old_to = old["valid_to"]
            window_ok = (
                old_to is not None
                and successor_from is not None
                and old_from is not None
                and old_to <= successor_from
                and successor_from >= old_from
            )
            if not window_ok:
                log_event(
                    logger,
                    "seed_link_backfill_skipped",
                    level=logging.WARNING,
                    entity_key=entity_key,
                    reason="window_mismatch",
                )
                continue
            updated = (
                await session.execute(
                    text(_UPDATE_SEED_SUPERSEDED_BY_SQL),
                    {
                        "successor_id": successor_id,
                        "old_id": old_id,
                        "domain_id": domain_id,
                        "entity_key": entity_key,
                        "volatility": volatility,
                        "old_content": old_content,
                    },
                )
            ).first()
            if updated is not None:
                backfilled.append(f"{entity_key}:old->current")
    return backfilled


async def bootstrap_seed(
    *,
    session_factory: SessionFactory = async_session_factory,
    embedder: Embedder | None = None,
    ingestion_pipeline: IngestionPipeline | None = None,
    clock: Clock = utcnow,
) -> SeedReport:
    """幂等写入 domains、三条双时态种子记忆与两份 SOP 文档。"""
    if embedder is None:
        raise EmbeddingError("embedder is required for seeding (real 1536-dim embeddings)")
    pipeline = (
        ingestion_pipeline
        if ingestion_pipeline is not None
        else IngestionPipeline(session_factory=session_factory, embedder=embedder)
    )
    now = ensure_utc(clock())
    report = SeedReport()

    # ---- 1) domains（ON CONFLICT DO NOTHING） ----
    async with session_factory() as session:
        async with session.begin():
            for seed in DOMAIN_SEEDS:
                row = (
                    await session.execute(
                        text(_INSERT_DOMAIN_SQL),
                        {
                            "domain_id": seed.domain_id,
                            "display_name": seed.display_name,
                            "description": seed.description,
                            "system_prefix": seed.system_prefix,
                            "mcp_endpoint": str(getattr(settings, seed.mcp_endpoint_setting)),
                        },
                    )
                ).first()
                if row is not None and bool(row[1]):
                    report.domains_inserted.append(seed.domain_id)
                else:
                    report.skipped.append(f"domain:{seed.domain_id}")

    # ---- 2) 双时态种子记忆（真实 Embedding，事务外计算向量） ----
    memory_texts = [seed.content for seed in MEMORY_SEEDS]
    vectors = validate_embedding_vectors(
        await embedder.embed(memory_texts), expected_count=len(memory_texts)
    )
    async with session_factory() as session:
        async with session.begin():
            for seed, vector in zip(MEMORY_SEEDS, vectors, strict=True):
                exists = (
                    await session.execute(
                        text(_MEMORY_EXISTS_SQL),
                        {
                            "domain_id": seed.domain_id,
                            "entity_key": seed.entity_key,
                            "content": seed.content,
                        },
                    )
                ).first()
                if exists is not None:
                    report.skipped.append(f"memory:{seed.label}")
                    continue
                await session.execute(
                    text(_INSERT_MEMORY_SQL),
                    {
                        "domain_id": seed.domain_id,
                        "entity_key": seed.entity_key,
                        "volatility": seed.volatility,
                        "content": seed.content,
                        "embedding": vector_literal(vector),
                        "valid_from": now - timedelta(days=seed.valid_from_days_ago),
                        "valid_to": (
                            now - timedelta(days=seed.valid_to_days_ago)
                            if seed.valid_to_days_ago is not None
                            else None
                        ),
                        "ingested_at": now,
                    },
                )
                report.memories_inserted.append(seed.label)
            # 插入循环之后、同一事务提交之前：全新库与已有库都在此完成指针回填
            report.memory_links_backfilled.extend(await backfill_seed_memory_links(session))

    # ---- 3) 两份 SOP 规程（按 domain + filename 判重，经 IngestionPipeline 入库） ----
    for document in SOP_DOCUMENTS:
        async with session_factory() as session:
            exists = (
                await session.execute(
                    text(_DOCUMENT_EXISTS_SQL),
                    {"domain_id": document.domain_id, "filename": document.filename},
                )
            ).first()
        if exists is not None:
            report.skipped.append(f"document:{document.filename}")
            continue
        await pipeline.ingest_markdown(
            domain_id=document.domain_id,
            filename=document.filename,
            raw_markdown=document.raw_markdown,
        )
        report.documents_ingested.append(document.filename)

    log_event(
        logger,
        "seed_completed",
        domains=len(report.domains_inserted),
        memories=len(report.memories_inserted),
        backfilled=len(report.memory_links_backfilled),
        documents=len(report.documents_ingested),
        skipped=len(report.skipped),
    )
    return report
