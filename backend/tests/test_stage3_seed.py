"""Stage 3 种子数据测试（SPEC 9.3）：临时真实 PostgreSQL 库验证首次写入与幂等重跑，
以及对共享库既有种子数据的只读核验（绝不删除/覆盖共享种子）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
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
                "SELECT domain_id, entity_key, volatility, content, valid_from, valid_to, "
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
            "SELECT entity_key, volatility, content, valid_from, valid_to, superseded_by "
            "FROM memories WHERE domain_id = 'industrial_scada' AND content = ANY($1::text[]) "
            "ORDER BY entity_key, valid_from",
            [WELL_03_OLD_CONTENT, WELL_03_CURRENT_CONTENT, WELL_03_LIMIT_CONTENT],
        )
        assert len(rows) == 3, f"共享库种子记忆应有 3 条匹配，实际 {len(rows)}"
        now = datetime.now(UTC)
        by_content = {r["content"]: r for r in rows}
        old = by_content[WELL_03_OLD_CONTENT]
        current = by_content[WELL_03_CURRENT_CONTENT]
        limit = by_content[WELL_03_LIMIT_CONTENT]
        assert old["entity_key"] == "well_03_pressure_threshold"
        assert old["volatility"] == "EVOLVING" and old["valid_to"] is not None
        assert old["valid_from"] <= now - timedelta(days=13)
        assert now - timedelta(days=2) <= old["valid_to"] <= now
        assert current["volatility"] == "EVOLVING" and current["valid_to"] is None
        assert now - timedelta(days=2) <= current["valid_from"] <= now
        assert limit["entity_key"] == "well_03_max_design_limit"
        assert limit["volatility"] == "PERSISTENT" and limit["valid_to"] is None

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
