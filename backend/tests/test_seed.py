"""Stage 3 种子数据测试（SPEC §1.9.3）：临时真实 PostgreSQL 库验证首次写入与幂等重跑，
以及对共享库既有种子数据的只读核验（绝不删除/覆盖共享种子）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
from conftest import FakeEmbedder, asyncpg_dsn
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.ingestion.pipeline import IngestionPipeline
from app.seed.bootstrap import (
    INDUSTRIAL_OVERPRESSURE_SOP_FILENAME,
    INDUSTRIAL_OVERPRESSURE_SOP_MARKDOWN,
    IT_OPS_OOM_SOP_FILENAME,
    IT_OPS_OOM_SOP_MARKDOWN,
    WELL_03_CURRENT_CONTENT,
    WELL_03_LIMIT_CONTENT,
    WELL_03_OLD_CONTENT,
    backfill_seed_memory_links,
    bootstrap_seed,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _db_url(base: str, database: str) -> str:
    prefix, _sep, _old = base.rpartition("/")
    return f"{prefix}/{database}"


async def _noop_bump(_domain_id: str) -> int:
    return 1


def _fixed_clock(fixed_now: datetime) -> Any:
    def clock() -> datetime:
        return fixed_now

    return clock


@pytest_asyncio.fixture
async def seed_temp_db() -> Any:
    """独立临时真实 PostgreSQL 库（执行完整 init.sql），用例结束强制删除。"""
    suffix = uuid.uuid4().hex[:10]
    db_name = f"aegisflow_qa_seedfix_{suffix}"
    admin_dsn = _db_url(asyncpg_dsn(), "postgres")
    temp_dsn = _db_url(asyncpg_dsn(), db_name)
    admin = await asyncpg.connect(admin_dsn, timeout=10)
    engine = None
    temp_conn = None
    try:
        await admin.execute(f'CREATE DATABASE "{db_name}"')
        init_sql = (BACKEND_DIR / "app" / "db" / "init.sql").read_text(encoding="utf-8")
        temp_conn = await asyncpg.connect(temp_dsn, timeout=10)
        await temp_conn.execute(init_sql)
        engine = create_async_engine(temp_dsn, pool_pre_ping=True)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        embedder = FakeEmbedder()
        fixed_now = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
        pipeline = IngestionPipeline(
            session_factory=factory,
            embedder=embedder,
            clock=_fixed_clock(fixed_now),
            bump_version=_noop_bump,
        )
        yield {
            "conn": temp_conn,
            "factory": factory,
            "embedder": embedder,
            "now": fixed_now,
            "pipeline": pipeline,
        }
    finally:
        if temp_conn is not None:
            await temp_conn.close()
        if engine is not None:
            await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        await admin.close()


async def _snapshot_memories(conn: Any) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT id, domain_id, entity_key, volatility, content, embedding::text AS embedding, "
        "valid_from, valid_to, ingested_at, superseded_by, source_thread "
        "FROM memories ORDER BY id"
    )
    return [dict(row) for row in rows]


class TestBootstrapFreshDatabase:
    async def test_first_write_counts_content_timestamps_and_idempotent_rerun(self) -> None:
        suffix = uuid.uuid4().hex[:10]
        db_name = f"aegisflow_qa_seed_{suffix}"
        admin_dsn = _db_url(asyncpg_dsn(), "postgres")
        temp_dsn = _db_url(asyncpg_dsn(), db_name)
        admin = await asyncpg.connect(admin_dsn, timeout=10)
        engine = None
        temp_conn = None
        try:
            await admin.execute(f'CREATE DATABASE "{db_name}"')
            init_sql = (BACKEND_DIR / "app" / "db" / "init.sql").read_text(encoding="utf-8")
            temp_conn = await asyncpg.connect(temp_dsn, timeout=10)
            await temp_conn.execute(init_sql)

            engine = create_async_engine(temp_dsn, pool_pre_ping=True)
            factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
            embedder = FakeEmbedder()
            fixed_now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
            pipeline = IngestionPipeline(
                session_factory=factory,
                embedder=embedder,
                clock=_fixed_clock(fixed_now),
                bump_version=_noop_bump,
            )

            first = await bootstrap_seed(
                session_factory=factory,
                embedder=embedder,
                ingestion_pipeline=pipeline,
                clock=_fixed_clock(fixed_now),
            )
            assert sorted(first.domains_inserted) == ["industrial_scada", "it_ops"]
            assert first.memories_inserted == [
                "well_03_pressure_threshold:old",
                "well_03_pressure_threshold:current",
                "well_03_max_design_limit:persistent",
            ]
            assert first.documents_ingested == [
                IT_OPS_OOM_SOP_FILENAME,
                INDUSTRIAL_OVERPRESSURE_SOP_FILENAME,
            ]
            assert first.skipped == []

            domain_rows = await temp_conn.fetch(
                "SELECT domain_id, display_name, description, system_prefix, mcp_endpoint "
                "FROM domains ORDER BY domain_id"
            )
            assert [row["domain_id"] for row in domain_rows] == ["industrial_scada", "it_ops"]
            assert domain_rows[0]["display_name"] == "矿场与石油监控"
            assert domain_rows[1]["display_name"] == "IT 运维排障"
            for row in domain_rows:
                assert row["description"] and row["system_prefix"]
                assert row["mcp_endpoint"].startswith("http") and row["mcp_endpoint"].endswith(
                    "/mcp"
                )

            memory_rows = await temp_conn.fetch(
                "SELECT id, domain_id, entity_key, volatility, content, valid_from, valid_to, "
                "ingested_at, superseded_by FROM memories ORDER BY entity_key, valid_from"
            )
            assert len(memory_rows) == 3
            by_content = {row["content"]: row for row in memory_rows}
            old = by_content[WELL_03_OLD_CONTENT]
            current = by_content[WELL_03_CURRENT_CONTENT]
            limit = by_content[WELL_03_LIMIT_CONTENT]
            assert (old["entity_key"], old["volatility"]) == (
                "well_03_pressure_threshold",
                "EVOLVING",
            )
            assert old["domain_id"] == "industrial_scada"
            assert old["valid_from"] == fixed_now - timedelta(days=14)
            assert old["valid_to"] == fixed_now - timedelta(days=1)
            assert old["ingested_at"] == fixed_now
            assert (current["entity_key"], current["volatility"]) == (
                "well_03_pressure_threshold",
                "EVOLVING",
            )
            assert current["valid_from"] == fixed_now - timedelta(days=1)
            assert current["valid_to"] is None
            assert current["ingested_at"] == fixed_now
            assert (limit["entity_key"], limit["volatility"]) == (
                "well_03_max_design_limit",
                "PERSISTENT",
            )
            assert limit["valid_to"] is None
            assert "15.0 MPa" in limit["content"] and "13.0 MPa" in limit["content"]
            assert old["valid_to"] == current["valid_from"], "旧/现行阈值应在时间轴上首尾衔接"
            assert old["valid_from"] < old["valid_to"] <= current["valid_from"]
            assert old["superseded_by"] == current["id"]
            assert current["superseded_by"] is None
            assert limit["superseded_by"] is None
            assert first.memory_links_backfilled == ["well_03_pressure_threshold:old->current"]
            assert first.to_dict()["memory_links_backfilled"] == [
                "well_03_pressure_threshold:old->current"
            ]
            snapshot_after_first = await _snapshot_memories(temp_conn)

            docs = await temp_conn.fetch(
                "SELECT doc_id, domain_id, filename, raw_markdown FROM knowledge_documents "
                "ORDER BY filename"
            )
            assert sorted(row["filename"] for row in docs) == sorted(
                [IT_OPS_OOM_SOP_FILENAME, INDUSTRIAL_OVERPRESSURE_SOP_FILENAME]
            )
            doc_by_name = {row["filename"]: row for row in docs}
            assert doc_by_name[IT_OPS_OOM_SOP_FILENAME]["raw_markdown"] == IT_OPS_OOM_SOP_MARKDOWN
            assert (
                doc_by_name[INDUSTRIAL_OVERPRESSURE_SOP_FILENAME]["raw_markdown"]
                == INDUSTRIAL_OVERPRESSURE_SOP_MARKDOWN
            )
            assert doc_by_name[IT_OPS_OOM_SOP_FILENAME]["domain_id"] == "it_ops"
            assert (
                doc_by_name[INDUSTRIAL_OVERPRESSURE_SOP_FILENAME]["domain_id"] == "industrial_scada"
            )
            chunk_rows = await temp_conn.fetch(
                "SELECT doc_id, COUNT(*) AS n FROM knowledge_chunks GROUP BY doc_id"
            )
            chunk_counts = {str(row["doc_id"]): int(row["n"]) for row in chunk_rows}
            total_chunks = sum(chunk_counts.values())
            assert total_chunks > 0
            for doc in docs:
                assert chunk_counts.get(str(doc["doc_id"]), 0) > 0, (
                    f"种子文档 {doc['filename']} 应写入至少 1 个 chunk"
                )

            # ---- 第二次执行：不重复写入 ----
            second = await bootstrap_seed(
                session_factory=factory,
                embedder=embedder,
                ingestion_pipeline=pipeline,
                clock=_fixed_clock(fixed_now),
            )
            assert second.domains_inserted == []
            assert second.memories_inserted == []
            assert second.memory_links_backfilled == []
            assert second.to_dict()["memory_links_backfilled"] == []
            assert second.documents_ingested == []
            assert set(second.skipped) == {
                "domain:industrial_scada",
                "domain:it_ops",
                "memory:well_03_pressure_threshold:old",
                "memory:well_03_pressure_threshold:current",
                "memory:well_03_max_design_limit:persistent",
                f"document:{IT_OPS_OOM_SOP_FILENAME}",
                f"document:{INDUSTRIAL_OVERPRESSURE_SOP_FILENAME}",
            }

            assert int(await temp_conn.fetchval("SELECT COUNT(*) FROM domains")) == 2
            assert int(await temp_conn.fetchval("SELECT COUNT(*) FROM memories")) == 3
            assert int(await temp_conn.fetchval("SELECT COUNT(*) FROM knowledge_documents")) == 2
            chunks_after = int(await temp_conn.fetchval("SELECT COUNT(*) FROM knowledge_chunks"))
            assert chunks_after == total_chunks, (
                f"幂等重跑后 knowledge_chunks 数量变化：{total_chunks} -> {chunks_after}"
            )
            # 旧阈值未被重新开启/覆盖
            old_after = await temp_conn.fetchrow(
                "SELECT valid_to FROM memories WHERE content = $1", WELL_03_OLD_CONTENT
            )
            assert old_after["valid_to"] == fixed_now - timedelta(days=1)
            assert await _snapshot_memories(temp_conn) == snapshot_after_first
        finally:
            if temp_conn is not None:
                await temp_conn.close()
            if engine is not None:
                await engine.dispose()
            await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
            await admin.close()


class TestSharedDatabaseSeedReadOnly:
    async def test_shared_database_contains_spec_seed_data(self, pg: Any) -> None:
        domain_rows = await pg.fetch(
            "SELECT domain_id, display_name FROM domains "
            "WHERE domain_id IN ('it_ops', 'industrial_scada') ORDER BY domain_id"
        )
        assert [(r["domain_id"], r["display_name"]) for r in domain_rows] == [
            ("industrial_scada", "矿场与石油监控"),
            ("it_ops", "IT 运维排障"),
        ]

        rows = await pg.fetch(
            "SELECT entity_key, volatility, content, valid_from, valid_to, superseded_by, "
            "ingested_at FROM memories WHERE domain_id = 'industrial_scada' "
            "AND content = ANY($1::text[]) ORDER BY entity_key, valid_from",
            [WELL_03_OLD_CONTENT, WELL_03_CURRENT_CONTENT, WELL_03_LIMIT_CONTENT],
        )
        assert len(rows) == 3, f"共享库种子记忆应有 3 条匹配，实际 {len(rows)}"
        now = datetime.now(UTC)
        by_content = {r["content"]: r for r in rows}
        old = by_content[WELL_03_OLD_CONTENT]
        current = by_content[WELL_03_CURRENT_CONTENT]
        limit = by_content[WELL_03_LIMIT_CONTENT]
        # 共享库种子为幂等写入（已存在不刷新）：SPEC §1.9.3 的相对时间窗必须以种子行自身
        # 的 ingested_at 为锚做精确核验，不能用 wall-clock now-2d（种子写入超过 2 天后
        # 会自然过期而误报，与种子/产品行为无关）。
        anchors = {old["ingested_at"], current["ingested_at"], limit["ingested_at"]}
        assert len(anchors) == 1, f"三条种子记忆应为同一批写入（ingested_at 一致）：{anchors}"
        anchor = next(iter(anchors))
        assert anchor.tzinfo is not None, "ingested_at 应带时区"
        assert anchor <= now, f"种子 ingested_at {anchor} 不应晚于当前时间 {now}"
        # 旧阈值 [anchor-14d, anchor-1d)（EVOLVING）；现行阈值 [anchor-1d, NULL)；
        # 持久设计极限 [anchor-14d, NULL)（PERSISTENT）。
        assert old["entity_key"] == "well_03_pressure_threshold"
        assert old["volatility"] == "EVOLVING" and old["valid_to"] is not None
        assert old["valid_from"] == anchor - timedelta(days=14)
        assert old["valid_to"] == anchor - timedelta(days=1)
        assert anchor - timedelta(days=1) <= now, "旧版失效点应已经到达（相对种子锚点）"
        assert current["entity_key"] == "well_03_pressure_threshold"
        assert current["volatility"] == "EVOLVING" and current["valid_to"] is None
        assert current["valid_from"] == anchor - timedelta(days=1)
        assert old["valid_to"] == current["valid_from"], "旧版失效点应与现行版生效点衔接"
        assert limit["entity_key"] == "well_03_max_design_limit"
        assert limit["volatility"] == "PERSISTENT" and limit["valid_to"] is None
        assert limit["valid_from"] == anchor - timedelta(days=14)
        assert old["valid_from"] == limit["valid_from"], "旧版阈值与持久上限应同一回溯起点"

        doc_rows = await pg.fetch(
            "SELECT d.domain_id, d.filename, COUNT(c.chunk_id) AS chunks "
            "FROM knowledge_documents d LEFT JOIN knowledge_chunks c ON c.doc_id = d.doc_id "
            "WHERE d.filename = ANY($1::text[]) GROUP BY d.domain_id, d.filename",
            [IT_OPS_OOM_SOP_FILENAME, INDUSTRIAL_OVERPRESSURE_SOP_FILENAME],
        )
        by_name = {r["filename"]: r for r in doc_rows}
        assert set(by_name) == {IT_OPS_OOM_SOP_FILENAME, INDUSTRIAL_OVERPRESSURE_SOP_FILENAME}
        assert by_name[IT_OPS_OOM_SOP_FILENAME]["domain_id"] == "it_ops"
        assert by_name[INDUSTRIAL_OVERPRESSURE_SOP_FILENAME]["domain_id"] == "industrial_scada"
        for row in doc_rows:
            assert int(row["chunks"]) > 0


# ============================================================================ Stage 5 缺陷 F


class TestSeedMemoryLinkBackfill:
    async def test_existing_database_upgrade_changes_only_old_pointer_and_is_idempotent(
        self, seed_temp_db: Any
    ) -> None:
        conn = seed_temp_db["conn"]
        factory = seed_temp_db["factory"]
        embedder = seed_temp_db["embedder"]
        pipeline = seed_temp_db["pipeline"]
        fixed_now = seed_temp_db["now"]
        await bootstrap_seed(
            session_factory=factory,
            embedder=embedder,
            ingestion_pipeline=pipeline,
            clock=_fixed_clock(fixed_now),
        )
        # 模拟 Stage 5 现状：三条种子已存在，但旧版 superseded_by 为 NULL
        await conn.execute(
            "UPDATE memories SET superseded_by = NULL WHERE content = $1", WELL_03_OLD_CONTENT
        )
        before = await _snapshot_memories(conn)
        old_before = next(row for row in before if row["content"] == WELL_03_OLD_CONTENT)
        assert old_before["superseded_by"] is None

        later_now = fixed_now + timedelta(days=5)
        upgraded = await bootstrap_seed(
            session_factory=factory,
            embedder=embedder,
            ingestion_pipeline=pipeline,
            clock=_fixed_clock(later_now),
        )
        assert upgraded.memories_inserted == []
        assert upgraded.memory_links_backfilled == ["well_03_pressure_threshold:old->current"]
        assert upgraded.to_dict()["memory_links_backfilled"] == [
            "well_03_pressure_threshold:old->current"
        ]
        after = await _snapshot_memories(conn)
        assert len(after) == len(before) == 3
        by_content = {row["content"]: row for row in after}
        old = by_content[WELL_03_OLD_CONTENT]
        current = by_content[WELL_03_CURRENT_CONTENT]
        limit = by_content[WELL_03_LIMIT_CONTENT]
        assert old["superseded_by"] == current["id"]
        assert old["valid_to"] <= current["valid_from"]
        assert current["superseded_by"] is None and current["valid_to"] is None
        assert limit["superseded_by"] is None and limit["valid_to"] is None
        # 逐字段：仅旧版 superseded_by 一处变化，其余字段（含时间戳/向量/内容）完全相等
        for old_row, new_row in zip(before, after, strict=True):
            for key in old_row:
                if key == "superseded_by" and old_row["content"] == WELL_03_OLD_CONTENT:
                    continue
                assert new_row[key] == old_row[key], f"字段 {key} 不应变化"

        again = await bootstrap_seed(
            session_factory=factory,
            embedder=embedder,
            ingestion_pipeline=pipeline,
            clock=_fixed_clock(later_now),
        )
        assert again.memories_inserted == []
        assert again.memory_links_backfilled == []
        assert await _snapshot_memories(conn) == after

    async def test_user_rows_other_entities_and_existing_pointer_are_not_touched(
        self, seed_temp_db: Any
    ) -> None:
        conn = seed_temp_db["conn"]
        factory = seed_temp_db["factory"]
        embedder = seed_temp_db["embedder"]
        pipeline = seed_temp_db["pipeline"]
        fixed_now = seed_temp_db["now"]
        clock = _fixed_clock(fixed_now)
        await bootstrap_seed(
            session_factory=factory, embedder=embedder, ingestion_pipeline=pipeline, clock=clock
        )
        await conn.execute(
            "UPDATE memories SET superseded_by = NULL WHERE content = $1", WELL_03_OLD_CONTENT
        )
        # 1) 同内容但 source_thread 非空的用户行（带 valid_to、指针 NULL）
        await conn.execute(
            "INSERT INTO memories (domain_id, entity_key, volatility, content, embedding, "
            "valid_from, valid_to, ingested_at, source_thread) "
            "SELECT domain_id, entity_key, volatility, content, embedding, valid_from, valid_to, "
            "ingested_at, 'user-thread-1' FROM memories WHERE content = $1",
            WELL_03_OLD_CONTENT,
        )
        # 2) 同内容、source_thread IS NULL 但其他 entity_key 的断链行
        await conn.execute(
            "INSERT INTO memories (domain_id, entity_key, volatility, content, embedding, "
            "valid_from, valid_to, ingested_at, source_thread) "
            "SELECT domain_id, 'other_entity', volatility, content, embedding, valid_from, "
            "valid_to, ingested_at, NULL FROM memories WHERE content = $1",
            WELL_03_OLD_CONTENT,
        )
        user_row_id = await conn.fetchval(
            "SELECT id FROM memories WHERE source_thread = 'user-thread-1'"
        )
        other_row_id = await conn.fetchval(
            "SELECT id FROM memories WHERE entity_key = 'other_entity'"
        )
        result = await bootstrap_seed(
            session_factory=factory, embedder=embedder, ingestion_pipeline=pipeline, clock=clock
        )
        assert result.memory_links_backfilled == ["well_03_pressure_threshold:old->current"]
        rows = await conn.fetch(
            "SELECT id, content, superseded_by, source_thread, entity_key FROM memories"
        )
        by_id = {row["id"]: row for row in rows}
        seed_old = next(
            row
            for row in rows
            if row["content"] == WELL_03_OLD_CONTENT
            and row["source_thread"] is None
            and row["entity_key"] == "well_03_pressure_threshold"
        )
        current_id = next(row["id"] for row in rows if row["content"] == WELL_03_CURRENT_CONTENT)
        assert seed_old["superseded_by"] == current_id
        assert by_id[user_row_id]["superseded_by"] is None
        assert by_id[user_row_id]["source_thread"] == "user-thread-1"
        assert by_id[other_row_id]["superseded_by"] is None
        assert by_id[other_row_id]["entity_key"] == "other_entity"

        # 已有非空指针不被覆盖：把种子旧版指针指向 PERSISTENT 行后再次 bootstrap
        limit_id = next(row["id"] for row in rows if row["content"] == WELL_03_LIMIT_CONTENT)
        await conn.execute(
            "UPDATE memories SET superseded_by = $1 WHERE id = $2", limit_id, seed_old["id"]
        )
        again = await bootstrap_seed(
            session_factory=factory, embedder=embedder, ingestion_pipeline=pipeline, clock=clock
        )
        assert again.memory_links_backfilled == []
        assert (
            await conn.fetchval("SELECT superseded_by FROM memories WHERE id = $1", seed_old["id"])
            == limit_id
        )
        assert (
            await conn.fetchval("SELECT superseded_by FROM memories WHERE id = $1", user_row_id)
            is None
        )
        assert (
            await conn.fetchval("SELECT superseded_by FROM memories WHERE id = $1", other_row_id)
            is None
        )

    async def test_ambiguous_successor_and_window_mismatch_skip_without_error(
        self, seed_temp_db: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        conn = seed_temp_db["conn"]
        factory = seed_temp_db["factory"]
        embedder = seed_temp_db["embedder"]
        pipeline = seed_temp_db["pipeline"]
        fixed_now = seed_temp_db["now"]
        clock = _fixed_clock(fixed_now)
        await bootstrap_seed(
            session_factory=factory, embedder=embedder, ingestion_pipeline=pipeline, clock=clock
        )
        await conn.execute(
            "UPDATE memories SET superseded_by = NULL WHERE content = $1", WELL_03_OLD_CONTENT
        )
        # 复制一条 source_thread IS NULL 的现行种子行 → 后继不唯一
        await conn.execute(
            "INSERT INTO memories (domain_id, entity_key, volatility, content, embedding, "
            "valid_from, valid_to, ingested_at, source_thread) "
            "SELECT domain_id, entity_key, volatility, content, embedding, "
            "valid_from + interval '1 second', valid_to, ingested_at, NULL "
            "FROM memories WHERE content = $1",
            WELL_03_CURRENT_CONTENT,
        )
        with caplog.at_level("WARNING", logger="app.seed.bootstrap"):
            ambiguous = await bootstrap_seed(
                session_factory=factory,
                embedder=embedder,
                ingestion_pipeline=pipeline,
                clock=clock,
            )
        assert ambiguous.memory_links_backfilled == []
        assert (
            await conn.fetchval(
                "SELECT superseded_by FROM memories WHERE content = $1 AND source_thread IS NULL",
                WELL_03_OLD_CONTENT,
            )
            is None
        )
        skipped = [r for r in caplog.records if r.getMessage() == "seed_link_backfill_skipped"]
        assert any(getattr(r, "reason", "") == "successor_count>1" for r in skipped)
        await conn.execute(
            "DELETE FROM memories WHERE content = $1 AND valid_from > "
            "(SELECT min(valid_from) FROM memories WHERE content = $1)",
            WELL_03_CURRENT_CONTENT,
        )
        # 有效期不衔接：旧版 valid_to 晚于后继 valid_from
        await conn.execute(
            "UPDATE memories SET valid_to = valid_to + interval '1 day' WHERE content = $1",
            WELL_03_OLD_CONTENT,
        )
        caplog.clear()
        with caplog.at_level("WARNING", logger="app.seed.bootstrap"):
            mismatch = await bootstrap_seed(
                session_factory=factory,
                embedder=embedder,
                ingestion_pipeline=pipeline,
                clock=clock,
            )
        assert mismatch.memory_links_backfilled == []
        assert (
            await conn.fetchval(
                "SELECT superseded_by FROM memories WHERE content = $1 AND source_thread IS NULL",
                WELL_03_OLD_CONTENT,
            )
            is None
        )
        skipped = [r for r in caplog.records if r.getMessage() == "seed_link_backfill_skipped"]
        assert any(getattr(r, "reason", "") == "window_mismatch" for r in skipped)

    async def test_transaction_rolls_back_backfill_on_injected_exception(
        self, seed_temp_db: Any
    ) -> None:
        conn = seed_temp_db["conn"]
        factory = seed_temp_db["factory"]
        embedder = seed_temp_db["embedder"]
        pipeline = seed_temp_db["pipeline"]
        fixed_now = seed_temp_db["now"]
        clock = _fixed_clock(fixed_now)
        await bootstrap_seed(
            session_factory=factory, embedder=embedder, ingestion_pipeline=pipeline, clock=clock
        )
        await conn.execute(
            "UPDATE memories SET superseded_by = NULL WHERE content = $1", WELL_03_OLD_CONTENT
        )
        before = await _snapshot_memories(conn)
        with pytest.raises(RuntimeError, match="injected"):
            async with factory() as session:
                async with session.begin():
                    updated = await backfill_seed_memory_links(session)
                    assert updated == ["well_03_pressure_threshold:old->current"]
                    raise RuntimeError("injected failure after backfill")
        after = await _snapshot_memories(conn)
        assert after == before
        assert (
            await conn.fetchval(
                "SELECT superseded_by FROM memories WHERE content = $1", WELL_03_OLD_CONTENT
            )
            is None
        )
