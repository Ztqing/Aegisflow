"""Stage 3 REST API 测试（API_SSE §2）：domains / memories / knowledge / evals /
trace / 错误体与限流。全部走进程内真实 FastAPI app + 真实 PG/Redis。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from backend_support import (  # noqa: F401
    Stage3Harness,
    assert_http_error,
    events_as_pairs,
    llm_result,
    make_harness,
    post_chat_stream,
    wait_tasks,
)
from conftest import deterministic_vector, ensure_domain

from app.api import evals as evals_api
from app.config import settings as app_settings
from app.core.ports import vector_literal

IT_OPS_POLICY_SPEC: dict[str, tuple[str, list[str], str | None]] = {
    "get_service_metrics": ("READ", [], None),
    "fetch_service_logs": ("READ", [], None),
    "create_incident_ticket": (
        "WRITE_REVERSIBLE",
        ["get_service_metrics"],
        "cancel_incident_ticket",
    ),
    "cancel_incident_ticket": ("READ", [], None),
    "scale_deployment": ("WRITE_REVERSIBLE", ["get_service_metrics"], "scale_deployment"),
    "apply_config_patch": ("WRITE_REVERSIBLE", ["fetch_service_logs"], "rollback_config_patch"),
    "rollback_config_patch": ("READ", [], None),
}
INDUSTRIAL_POLICY_SPEC: dict[str, tuple[str, list[str], str | None]] = {
    "read_sensor_telemetry": ("READ", [], None),
    "check_safety_interlock": ("READ", [], None),
    "log_inspection_event": (
        "WRITE_REVERSIBLE",
        ["read_sensor_telemetry"],
        "delete_inspection_event",
    ),
    "delete_inspection_event": ("READ", [], None),
    "set_well_valve_state": (
        "IRREVERSIBLE",
        ["read_sensor_telemetry", "check_safety_interlock"],
        None,
    ),
}
POLICY_FIELDS = {
    "tool_name",
    "domain_id",
    "risk_level",
    "preconditions",
    "compensate_tool",
    "compensate_arg_map",
    "timeout_sec",
    "max_retries",
}
MEMORY_ITEM_FIELDS = {
    "id",
    "domain_id",
    "entity_key",
    "volatility",
    "content",
    "valid_from",
    "valid_to",
    "ingested_at",
    "superseded_by",
    "source_thread",
}


def _assert_policies(domain_id: str, tools: list[dict[str, Any]], spec: dict[str, Any]) -> None:
    assert [tool["tool_name"] for tool in tools] == sorted(spec), "工具清单应按 tool_name 升序"
    assert len(tools) == len(spec)
    for tool in tools:
        assert set(tool.keys()) == POLICY_FIELDS, f"{domain_id}.{tool.get('tool_name')} 字段不符"
        assert tool["domain_id"] == domain_id
        risk, preconditions, compensate = spec[tool["tool_name"]]
        assert tool["risk_level"] == risk
        assert tool["preconditions"] == preconditions
        assert tool["compensate_tool"] == compensate
        assert isinstance(tool["compensate_arg_map"], dict)
        assert isinstance(tool["timeout_sec"], int) and tool["timeout_sec"] >= 1
        assert isinstance(tool["max_retries"], int) and tool["max_retries"] >= 0
        if risk == "WRITE_REVERSIBLE":
            assert tool["compensate_tool"], "WRITE_REVERSIBLE 必须声明补偿工具"


@pytest_asyncio.fixture
async def stage3_harness(pg: Any, redis: Any) -> Any:
    h = await make_harness(pg=pg, redis=redis)
    try:
        yield h
    finally:
        await h.cleanup()


class TestDomains:
    async def test_domains_returns_both_domains_with_spec_tool_policies(
        self, stage3_harness: Stage3Harness
    ) -> None:
        h = stage3_harness
        resp = await h.client.get("/api/v1/domains")
        assert resp.status_code == 200
        body = resp.json()
        assert set(body.keys()) == {"domains"}
        domains = {item["domain_id"]: item for item in body["domains"]}
        assert set(domains.keys()) >= {"it_ops", "industrial_scada"}
        for domain_id, expected_name in (
            ("it_ops", "IT 运维排障"),
            ("industrial_scada", "矿场与石油监控"),
        ):
            item = domains[domain_id]
            assert set(item.keys()) == {"domain_id", "display_name", "description", "tools"}
            assert item["display_name"] == expected_name
            assert isinstance(item["description"], str) and item["description"]
        _assert_policies("it_ops", domains["it_ops"]["tools"], IT_OPS_POLICY_SPEC)
        _assert_policies(
            "industrial_scada",
            domains["industrial_scada"]["tools"],
            INDUSTRIAL_POLICY_SPEC,
        )

        tools_resp = await h.client.get("/api/v1/domains/it_ops/tools")
        assert tools_resp.status_code == 200
        tools_body = tools_resp.json()
        assert tools_body["domain_id"] == "it_ops"
        _assert_policies("it_ops", tools_body["tools"], IT_OPS_POLICY_SPEC)

        unknown = await h.client.get("/api/v1/domains/no_such_domain/tools")
        await assert_http_error(unknown, 404, "DOMAIN_NOT_FOUND")


class TestMemories:
    async def test_memories_filters_and_timeline_ordering(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        domain_id = h.new_domain_id("qa-mem")
        await ensure_domain(pg, domain_id, display_name="QA 记忆域")
        now = datetime.now(UTC)
        v1_from, v1_to = now - timedelta(days=10), now - timedelta(days=5)
        v2_from = now - timedelta(days=5)
        other_from = now - timedelta(days=1)
        records = [
            ("qa_entity_key", "EVOLVING", "旧阈值 10.0", v1_from, v1_to),
            ("qa_entity_key", "EVOLVING", "现行阈值 12.0", v2_from, None),
            ("qa_other_key", "PERSISTENT", "硬件设计极限 15.0", other_from, None),
        ]
        inserted_ids: list[str] = []
        for entity_key, volatility, content, valid_from, valid_to in records:
            row = await pg.fetchrow(
                "INSERT INTO memories (domain_id, entity_key, volatility, content, embedding, "
                "valid_from, valid_to, ingested_at, source_thread) "
                "VALUES ($1, $2, $3, $4, CAST($5 AS vector), $6, $7, $8, $9) "
                "RETURNING id::text AS id",
                domain_id,
                entity_key,
                volatility,
                content,
                vector_literal(deterministic_vector(content)),
                valid_from,
                valid_to,
                now,
                "qa-seed-thread",
            )
            inserted_ids.append(row["id"])
        assert len(inserted_ids) == 3
        await pg.execute(
            "UPDATE memories SET superseded_by = CAST($1 AS uuid) WHERE id = CAST($2 AS uuid)",
            inserted_ids[1],
            inserted_ids[0],
        )

        active = await h.client.get("/api/v1/memories", params={"domain_id": domain_id})
        assert active.status_code == 200
        active_body = active.json()
        assert set(active_body.keys()) == {"items"}
        active_items = active_body["items"]
        assert [item["content"] for item in active_items] == ["现行阈值 12.0", "硬件设计极限 15.0"]
        assert all(item["valid_to"] is None for item in active_items)
        for item in active_items:
            assert set(item.keys()) == MEMORY_ITEM_FIELDS

        all_resp = await h.client.get(
            "/api/v1/memories", params={"domain_id": domain_id, "active_only": "false"}
        )
        assert all_resp.status_code == 200
        all_items = all_resp.json()["items"]
        assert [item["content"] for item in all_items] == [
            "旧阈值 10.0",
            "现行阈值 12.0",
            "硬件设计极限 15.0",
        ]
        assert all_items[0]["valid_to"] is not None

        timeline = await h.client.get(
            "/api/v1/memories/qa_entity_key/timeline", params={"domain_id": domain_id}
        )
        assert timeline.status_code == 200
        timeline_body = timeline.json()
        assert set(timeline_body.keys()) == {"entity_key", "versions"}
        assert timeline_body["entity_key"] == "qa_entity_key"
        versions = timeline_body["versions"]
        assert [item["content"] for item in versions] == ["旧阈值 10.0", "现行阈值 12.0"]
        assert [datetime.fromisoformat(item["valid_from"]) for item in versions] == sorted(
            datetime.fromisoformat(item["valid_from"]) for item in versions
        )
        assert versions[-1]["valid_to"] is None
        assert versions[0]["superseded_by"] is not None

        # entity_key 规范化（大写/连字符）
        normalized = await h.client.get(
            "/api/v1/memories/QA-Entity-Key/timeline", params={"domain_id": domain_id}
        )
        assert normalized.status_code == 200
        assert normalized.json()["entity_key"] == "qa_entity_key"
        assert len(normalized.json()["versions"]) == 2

        missing = await h.client.get(
            "/api/v1/memories/not_exist_key/timeline", params={"domain_id": domain_id}
        )
        assert missing.status_code == 200
        assert missing.json() == {"entity_key": "not_exist_key", "versions": []}

        invalid_key = await h.client.get(
            "/api/v1/memories/---/timeline", params={"domain_id": domain_id}
        )
        await assert_http_error(invalid_key, 400, "INVALID_ARGUMENTS")

        unknown_domain = await h.client.get("/api/v1/memories", params={"domain_id": "no_domain"})
        await assert_http_error(unknown_domain, 404, "DOMAIN_NOT_FOUND")
        missing_query = await h.client.get("/api/v1/memories")
        await assert_http_error(missing_query, 422, "INVALID_ARGUMENTS")

    async def test_seed_readonly_timeline_orders_old_before_current(
        self, stage3_harness: Stage3Harness
    ) -> None:
        h = stage3_harness
        resp = await h.client.get(
            "/api/v1/memories/well_03_pressure_threshold/timeline",
            params={"domain_id": "industrial_scada"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["entity_key"] == "well_03_pressure_threshold"
        versions = body["versions"]
        contents = [item["content"] for item in versions]
        old_text = "3 号井口安全告警阈值为 10.0 MPa"
        new_text = "经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa"
        assert old_text in contents and new_text in contents
        assert contents.index(old_text) < contents.index(new_text)
        valid_froms = [datetime.fromisoformat(item["valid_from"]) for item in versions]
        assert valid_froms == sorted(valid_froms), "timeline 必须按 valid_from 升序"
        assert all(item["volatility"] == "EVOLVING" for item in versions)

        limit = await h.client.get(
            "/api/v1/memories/well_03_max_design_limit/timeline",
            params={"domain_id": "industrial_scada"},
        )
        assert limit.status_code == 200
        limit_versions = limit.json()["versions"]
        assert any(
            "15.0 MPa" in item["content"] and item["volatility"] == "PERSISTENT"
            for item in limit_versions
        )


class TestKnowledge:
    async def test_upload_multipart_returns_doc_id_and_chunks_count(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        domain_id = h.new_domain_id("qa-know")
        await ensure_domain(pg, domain_id, display_name="QA 知识域")
        markdown = (
            "# QA 检修安全规程\n\n"
            "## 1. 总则\n\n"
            "所有检修作业必须先执行安全联锁检查，确认下游管网承载率低于 90% 后方可操作阀门。\n\n"
            "## 2. 处置步骤\n\n"
            "第一步读取传感遥测；第二步核对硬件设计极限；第三步提交人工审批并记录处置结论。\n"
        )
        resp = await h.client.post(
            "/api/v1/knowledge/upload",
            data={"domain_id": domain_id},
            files={"file": ("qa_safety_sop.md", markdown.encode("utf-8"), "text/markdown")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body.keys()) == {"doc_id", "chunks_count"}
        doc_id = body["doc_id"]
        parsed_uuid = uuid.UUID(doc_id)
        assert isinstance(body["chunks_count"], int) and body["chunks_count"] >= 1

        doc_row = await pg.fetchrow(
            "SELECT doc_id::text AS doc_id, domain_id, filename, raw_markdown "
            "FROM knowledge_documents WHERE doc_id = $1",
            parsed_uuid,
        )
        assert doc_row is not None
        assert doc_row["domain_id"] == domain_id
        assert doc_row["filename"] == "qa_safety_sop.md"
        assert doc_row["raw_markdown"] == markdown
        chunk_count = int(
            await pg.fetchval(
                "SELECT COUNT(*) FROM knowledge_chunks WHERE doc_id = $1", parsed_uuid
            )
        )
        assert chunk_count == body["chunks_count"]

        search = await h.client.get(
            "/api/v1/knowledge/search",
            params={"domain_id": domain_id, "q": "检修安全联锁", "top_k": 3},
        )
        assert search.status_code == 200
        search_body = search.json()
        assert set(search_body.keys()) == {"domain_id", "query", "items"}
        items = search_body["items"]
        assert items and all(item["filename"] == "qa_safety_sop.md" for item in items)
        assert items[0]["parent_content"] and items[0]["child_content"]
        scores = [item["score"] for item in items]
        assert scores == sorted(scores, reverse=True)

        unknown = await h.client.post(
            "/api/v1/knowledge/upload",
            data={"domain_id": "no_such_domain"},
            files={"file": ("x.md", b"# x\n\ncontent", "text/markdown")},
        )
        await assert_http_error(unknown, 404, "DOMAIN_NOT_FOUND")

        empty = await h.client.post(
            "/api/v1/knowledge/upload",
            data={"domain_id": domain_id},
            files={"file": ("empty.md", b"   \n", "text/markdown")},
        )
        await assert_http_error(empty, 400, "INVALID_ARGUMENTS")


class TestEvals:
    @staticmethod
    def _use_runner(monkeypatch: pytest.MonkeyPatch, runner: Any) -> None:
        monkeypatch.setattr(evals_api, "_load_eval_runner", lambda: runner)

    async def test_latest_evals_contract_and_real_runner_loadable(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        run_id = uuid.uuid4()
        await pg.execute(
            "INSERT INTO eval_runs (run_id, domain_id, total_cases, metrics_json, details_json) "
            "VALUES ($1, $2, $3, CAST($4 AS jsonb), CAST($5 AS jsonb))",
            run_id,
            "it_ops",
            5,
            json.dumps({"rollback_success_rate": 1.0}),
            json.dumps({"note": "qa-test"}),
        )
        try:
            latest = await h.client.get("/api/v1/evals/latest")
            assert latest.status_code == 200
            body = latest.json()
            assert set(body.keys()) == {"runs"}
            assert isinstance(body["runs"], list)
            matched = [run for run in body["runs"] if run["run_id"] == str(run_id)]
            assert len(matched) == 1
            run = matched[0]
            assert run["domain_id"] == "it_ops"
            assert run["total_cases"] == 5
            assert run["metrics"] == {"rollback_success_rate": 1.0}
            assert run["details"] == {"note": "qa-test"}
            assert isinstance(run["created_at"], str)
        finally:
            await pg.execute("DELETE FROM eval_runs WHERE run_id = $1", run_id)

        # Stage 6 runner 已落地：真实 loader 必须返回同步 callable（而非协程函数）
        runner = evals_api._load_eval_runner()
        assert callable(runner), "Stage 6 runner 已存在，_load_eval_runner() 不应返回 None"
        assert not inspect.iscoroutinefunction(runner)
        assert getattr(runner, "__name__", "") in {"run_eval", "run_evaluation", "run"}

        bad_resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "nope"})
        await assert_http_error(bad_resp, 422, "INVALID_ARGUMENTS")

    async def test_run_with_sync_stub_returns_200_strict_contract(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness
        run_id = str(uuid.uuid4())
        received: list[str] = []
        metrics = {"rag_recall_at_5": 0.83, "token_compression_rate": 0.42}

        def sync_stub(domain_id: str) -> dict[str, Any]:
            received.append(domain_id)
            return {
                "run_id": run_id,
                "metrics": metrics,
                "domain_id": domain_id,
                "details": {"must_not_leak": True},
            }

        self._use_runner(monkeypatch, sync_stub)
        resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "it_ops"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body.keys()) == {"run_id", "metrics"}
        assert body == {"run_id": run_id, "metrics": metrics}
        assert received == ["it_ops"]

        default_resp = await h.client.post("/api/v1/evals/run", json={})
        assert default_resp.status_code == 200, default_resp.text
        assert set(default_resp.json().keys()) == {"run_id", "metrics"}
        assert received == ["it_ops", "all"]

    async def test_run_with_async_stub_returns_200(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness
        run_id = str(uuid.uuid4())
        received: list[str] = []

        async def async_stub(domain_id: str) -> dict[str, Any]:
            await asyncio.sleep(0)
            received.append(domain_id)
            return {"run_id": run_id, "metrics": {"saga_rollback_rate": 1.0}}

        self._use_runner(monkeypatch, async_stub)
        resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "industrial_scada"})
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"run_id": run_id, "metrics": {"saga_rollback_rate": 1.0}}
        assert received == ["industrial_scada"]

    async def test_run_runner_runtime_error_returns_502_without_metrics(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness

        def boom(domain_id: str) -> dict[str, Any]:
            raise RuntimeError("runner crashed")

        self._use_runner(monkeypatch, boom)
        resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "it_ops"})
        body = await assert_http_error(resp, 502, "EVAL_RUNNER_FAILED")
        assert body["detail"].get("stage") == "Stage 6"
        assert body["detail"].get("domain_id") == "it_ops"
        assert "metrics" not in body
        assert "metrics" not in body["detail"]
        assert "run_id" not in body

        async def async_boom(domain_id: str) -> dict[str, Any]:
            raise RuntimeError("async runner crashed")

        self._use_runner(monkeypatch, async_boom)
        resp2 = await h.client.post("/api/v1/evals/run", json={"domain_id": "all"})
        body2 = await assert_http_error(resp2, 502, "EVAL_RUNNER_FAILED")
        assert body2["detail"].get("stage") == "Stage 6"
        assert "metrics" not in body2
        assert "metrics" not in body2["detail"]

    async def test_run_runner_busy_returns_409(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness

        class EvalRunBusyError(RuntimeError):
            code = "EVAL_RUNNER_BUSY"

        def busy(domain_id: str) -> dict[str, Any]:
            raise EvalRunBusyError("evaluation already running")

        self._use_runner(monkeypatch, busy)
        resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "all"})
        body = await assert_http_error(resp, 409, "EVAL_RUNNER_BUSY")
        assert body["detail"].get("stage") == "Stage 6"
        assert body["detail"].get("domain_id") == "all"
        assert "metrics" not in body
        assert "metrics" not in body["detail"]

    async def test_run_unexpected_runner_result_returns_502(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness
        for bad_result in (None, {}, {"run_id": "only-id"}, {"metrics": {}}, ["not", "mapping"]):
            self._use_runner(monkeypatch, lambda domain_id, value=bad_result: value)
            resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "all"})
            body = await assert_http_error(resp, 502, "EVAL_RUNNER_FAILED")
            assert "metrics" not in body
            assert "metrics" not in body["detail"]

    async def test_run_loader_none_returns_503(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness
        self._use_runner(monkeypatch, None)
        resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "it_ops"})
        body = await assert_http_error(resp, 503, "EVAL_RUNNER_UNAVAILABLE")
        assert body["detail"].get("stage") == "Stage 6"
        assert body["detail"].get("domain_id") == "it_ops"
        assert "metrics" not in body
        assert "metrics" not in body["detail"]

    async def test_run_not_implemented_returns_503(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness

        def not_implemented(domain_id: str) -> dict[str, Any]:
            raise NotImplementedError("Stage 6 runner not implemented")

        self._use_runner(monkeypatch, not_implemented)
        resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "all"})
        body = await assert_http_error(resp, 503, "EVAL_RUNNER_UNAVAILABLE")
        assert body["detail"].get("stage") == "Stage 6"
        assert "metrics" not in body
        assert "metrics" not in body["detail"]

        async def async_not_implemented(domain_id: str) -> dict[str, Any]:
            raise NotImplementedError("async runner not implemented")

        self._use_runner(monkeypatch, async_not_implemented)
        resp2 = await h.client.post("/api/v1/evals/run", json={"domain_id": "it_ops"})
        body2 = await assert_http_error(resp2, 503, "EVAL_RUNNER_UNAVAILABLE")
        assert body2["detail"].get("stage") == "Stage 6"
        assert "metrics" not in body2
        assert "metrics" not in body2["detail"]

    async def test_run_loader_exception_returns_503(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness

        def broken_loader() -> Any:
            raise ImportError("broken runner module")

        monkeypatch.setattr(evals_api, "_load_eval_runner", broken_loader)
        resp = await h.client.post("/api/v1/evals/run", json={"domain_id": "all"})
        body = await assert_http_error(resp, 503, "EVAL_RUNNER_UNAVAILABLE")
        assert body["detail"].get("stage") == "Stage 6"
        assert "ImportError" in body["message"]
        assert "metrics" not in body
        assert "metrics" not in body["detail"]

    async def test_invalid_domain_returns_422_without_invoking_runner(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness
        invoked: list[str] = []

        def stub(domain_id: str) -> dict[str, Any]:
            invoked.append(domain_id)
            return {"run_id": str(uuid.uuid4()), "metrics": {}}

        self._use_runner(monkeypatch, stub)
        for bad_domain in ("nope", "", "ALL", "it-ops"):
            resp = await h.client.post("/api/v1/evals/run", json={"domain_id": bad_domain})
            await assert_http_error(resp, 422, "INVALID_ARGUMENTS")
        assert invoked == []


class TestErrorsHealthAndRateLimit:
    async def test_error_contract_for_invalid_requests(
        self, stage3_harness: Stage3Harness, pg: Any
    ) -> None:
        h = stage3_harness
        health = await h.client.get("/api/v1/health")
        assert health.status_code == 200
        health_body = health.json()
        assert health_body["status"] == "ok"
        assert health_body["checks"]["database"] is True
        assert health_body["checks"]["redis"] is True
        assert health_body["checks"]["mcp"] == {"it_ops": True, "industrial_scada": True}
        assert health_body["checks"]["seed"] == "ok"
        assert health_body["seed_error"] is None

        not_found = await h.client.get("/api/v1/no-such-route")
        await assert_http_error(not_found, 404, "NOT_FOUND")
        wrong_method = await h.client.delete("/api/v1/domains")
        await assert_http_error(wrong_method, 405, "METHOD_NOT_ALLOWED")

        unknown_domain = await h.client.post(
            "/api/v1/chat/stream",
            json={"domain_id": "nope", "message": "hello"},
            headers={"x-client-id": h.new_client_id("qa-err")},
        )
        await assert_http_error(unknown_domain, 404, "DOMAIN_NOT_FOUND")

        empty_message = await h.client.post(
            "/api/v1/chat/stream",
            json={"domain_id": "it_ops", "message": "   "},
            headers={"x-client-id": h.new_client_id("qa-err")},
        )
        await assert_http_error(empty_message, 400, "INVALID_ARGUMENTS")

        missing_message = await h.client.post(
            "/api/v1/chat/stream",
            json={"domain_id": "it_ops"},
            headers={"x-client-id": h.new_client_id("qa-err")},
        )
        await assert_http_error(missing_message, 422, "INVALID_ARGUMENTS")

        resume_unknown = await h.client.post(
            "/api/v1/chat/no-such-thread/resume",
            json={"decision": "approve"},
            headers={"x-client-id": h.new_client_id("qa-err")},
        )
        await assert_http_error(resume_unknown, 404, "THREAD_NOT_FOUND")

        # 已完成的普通线程无 pending interrupt → resume 409
        h.llm.script_stream([llm_result("正常回答完毕。")])
        h.llm.script_invoke([[]])
        thread_id = h.new_thread_id("stage3-resume-not-interrupted")
        parsed = await post_chat_stream(h, domain_id="it_ops", message="你好", thread_id=thread_id)
        await wait_tasks(h)
        assert events_as_pairs(parsed)[-1][0] == "run_complete"
        resume_done = await h.client.post(
            f"/api/v1/chat/{thread_id}/resume",
            json={"decision": "approve"},
            headers={"x-client-id": h.new_client_id("qa-err")},
        )
        await assert_http_error(resume_done, 409, "THREAD_NOT_INTERRUPTED")

    async def test_chat_rate_limit_returns_429_with_retry_after(
        self, stage3_harness: Stage3Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h = stage3_harness
        monkeypatch.setattr(app_settings, "RATE_LIMIT_RPM", 1)
        client_id = h.new_client_id("qa-rate-limit")
        headers = {"x-client-id": client_id}
        first = await h.client.post(
            "/api/v1/chat/stream",
            json={"domain_id": "it_ops", "message": "   "},
            headers=headers,
        )
        await assert_http_error(first, 400, "INVALID_ARGUMENTS")

        second = await h.client.post(
            "/api/v1/chat/stream",
            json={"domain_id": "it_ops", "message": "你好"},
            headers=headers,
        )
        body = await assert_http_error(second, 429, "RATE_LIMIT_EXCEEDED")
        assert second.headers.get("retry-after")
        assert int(second.headers["retry-after"]) >= 1
        assert body["detail"]["limit"] == 1
        assert isinstance(body["detail"]["retry_after_sec"], int)
