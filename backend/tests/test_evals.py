"""Stage 6 离线评测单元测试（纯内存 / 纯函数，零数据库、零网络、零 LLM 调用）。

覆盖 ``docs/contracts/SPEC.md §1.11：数据集契约（60 条 / 5 类×12 / 域分布 / 锚点 /
前置链）、判定器与指标聚合纯函数、域过滤、as_of 解析、报告关键 schema 常量与
API 错误码 / 装载契约。真实共享栈基线与域过滤由 ``evals/live_check.py`` 在 task-5
显式执行；本文件被默认 pytest 收集、秒级运行、零 skip。
"""

from __future__ import annotations

import copy
import inspect
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals import runner as eval_runner  # noqa: E402

from app.api import evals as evals_api  # noqa: E402
from app.api.errors import status_for_code  # noqa: E402

# ---------------------------------------------------------------------------- 设计真源常量

CATEGORIES: tuple[str, ...] = (
    "bitemporal_conflict",
    "precondition_guardrail",
    "saga_rollback",
    "context_compaction",
    "rag_grounding",
)
METRIC_BY_CATEGORY: dict[str, str] = {
    "bitemporal_conflict": "conflict_qa_accuracy",
    "precondition_guardrail": "precondition_block_rate",
    "saga_rollback": "saga_rollback_rate",
    "context_compaction": "token_compression_rate",
    "rag_grounding": "rag_recall_at_5",
}
JUDGE_BY_CATEGORY: dict[str, str] = {
    "bitemporal_conflict": "bitemp_numeric",
    "precondition_guardrail": "guard_deterministic",
    "saga_rollback": "saga_deterministic",
    "context_compaction": "compact_deterministic",
    "rag_grounding": "rag_recall",
}
DOMAIN_MATRIX: dict[str, dict[str, int]] = {
    "bitemporal_conflict": {"it_ops": 0, "industrial_scada": 12},
    "precondition_guardrail": {"it_ops": 7, "industrial_scada": 5},
    "saga_rollback": {"it_ops": 9, "industrial_scada": 3},
    "context_compaction": {"it_ops": 12, "industrial_scada": 0},
    "rag_grounding": {"it_ops": 6, "industrial_scada": 6},
}
ALL_METRIC_KEYS = frozenset(METRIC_BY_CATEGORY.values())
IT_OPS_METRIC_KEYS = ALL_METRIC_KEYS - {"conflict_qa_accuracy"}
INDUSTRIAL_METRIC_KEYS = ALL_METRIC_KEYS - {"token_compression_rate"}
SAMPLE_TOP_KEYS = {"id", "category", "domain", "scenario", "input", "expect", "judge"}
SOP_BY_DOMAIN = {
    "it_ops": "it_ops_payment_oom_sop.md",
    "industrial_scada": "industrial_scada_well_03_overpressure_sop.md",
}
# 独立于 runner 的策略快照（源自 SPEC §1.9.1、SPEC §1.9.2）：只读前置、可逆写补偿工具
PRECONDITIONS: dict[str, dict[str, list[str]]] = {
    "it_ops": {
        "get_service_metrics": [],
        "fetch_service_logs": [],
        "create_incident_ticket": ["get_service_metrics"],
        "cancel_incident_ticket": [],
        "scale_deployment": ["get_service_metrics"],
        "apply_config_patch": ["fetch_service_logs"],
        "rollback_config_patch": [],
    },
    "industrial_scada": {
        "read_sensor_telemetry": [],
        "check_safety_interlock": [],
        "log_inspection_event": ["read_sensor_telemetry"],
        "delete_inspection_event": [],
        "set_well_valve_state": ["read_sensor_telemetry", "check_safety_interlock"],
    },
}
COMPENSATE_BY_TOOL: dict[str, str] = {
    "create_incident_ticket": "cancel_incident_ticket",
    "scale_deployment": "scale_deployment",
    "apply_config_patch": "rollback_config_patch",
    "log_inspection_event": "delete_inspection_event",
}
IRREVERSIBLE_TOOLS = {"set_well_valve_state"}

# ---------------------------------------------------------------------------- 夹具与小工具


@pytest.fixture(scope="module")
def dataset() -> dict[str, Any]:
    return json.loads((REPO_ROOT / "evals" / "dataset.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def samples_by_id(dataset: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(sample["id"]): sample for sample in dataset["samples"]}


def _find(dataset: dict[str, Any], sample_id: str) -> dict[str, Any]:
    for sample in dataset["samples"]:
        if sample["id"] == sample_id:
            return sample
    raise AssertionError(f"sample not found: {sample_id}")


def _expect_dataset_error(dataset: dict[str, Any], mutate: Any, message: str) -> None:
    mutated = copy.deepcopy(dataset)
    mutate(mutated)
    with pytest.raises(eval_runner.EvalDatasetError, match=re.escape(message)):
        eval_runner.validate_dataset(mutated)


def _sample(status: str = "passed", **extra: Any) -> dict[str, Any]:
    return {"status": status, "passed": status == "passed", **extra}


# ---------------------------------------------------------------------------- 数据集契约


class TestDatasetContract:
    def test_load_dataset_returns_validated_60_sample_dataset(self) -> None:
        loaded = eval_runner.load_dataset()
        assert loaded["schema_version"] == "stage6-eval/v1"
        assert loaded["total"] == 60
        assert len(loaded["samples"]) == 60
        assert set(loaded["categories"]) == set(CATEGORIES)

    def test_category_and_domain_distribution_matches_design(self, dataset: dict[str, Any]) -> None:
        samples = dataset["samples"]
        counts = Counter(sample["category"] for sample in samples)
        assert counts == {category: 12 for category in CATEGORIES}
        for category in CATEGORIES:
            for domain in ("it_ops", "industrial_scada"):
                actual = sum(
                    1
                    for sample in samples
                    if sample["category"] == category and sample["domain"] == domain
                )
                assert actual == DOMAIN_MATRIX[category][domain], f"{category}/{domain}"
        assert Counter(sample["domain"] for sample in samples) == {
            "it_ops": 34,
            "industrial_scada": 26,
        }
        for category, meta in dataset["categories"].items():
            assert meta["total"] == 12
            assert meta["metric"] == METRIC_BY_CATEGORY[category]
            assert meta["judge"] == JUDGE_BY_CATEGORY[category]
            assert isinstance(meta["description"], str) and meta["description"].strip()

    def test_sample_fields_ids_and_judges(self, dataset: dict[str, Any]) -> None:
        samples = dataset["samples"]
        ids = [sample["id"] for sample in samples]
        assert len(set(ids)) == 60
        assert all(re.fullmatch(r"(bitemp|guard|saga|compact|rag)_\d{2}", item) for item in ids)
        prefixes = Counter(str(item).split("_")[0] for item in ids)
        assert prefixes == {"bitemp": 12, "guard": 12, "saga": 12, "compact": 12, "rag": 12}
        for sample in samples:
            assert set(sample) == SAMPLE_TOP_KEYS
            assert sample["domain"] in ("it_ops", "industrial_scada")
            assert isinstance(sample["scenario"], str) and sample["scenario"].strip()
            assert isinstance(sample["input"], dict) and isinstance(sample["expect"], dict)
            assert sample["judge"] == JUDGE_BY_CATEGORY[sample["category"]]
            assert sample["judge"] in eval_runner.JUDGES
            assert eval_runner.JUDGES[sample["judge"]] == sample["category"]

    def test_inputs_questions_and_queries_are_unique(self, dataset: dict[str, Any]) -> None:
        samples = dataset["samples"]
        canonical_inputs = [
            json.dumps(sample["input"], ensure_ascii=False, sort_keys=True) for sample in samples
        ]
        assert len(set(canonical_inputs)) == 60
        questions = [
            sample["input"]["question"]
            for sample in samples
            if sample["category"] == "bitemporal_conflict"
        ]
        assert len(questions) == 12 and len(set(questions)) == 12
        assert all(isinstance(item, str) and item.strip() for item in questions)
        queries = [
            sample["input"]["query"] for sample in samples if sample["category"] == "rag_grounding"
        ]
        assert len(queries) == 12 and len(set(queries)) == 12
        assert all(isinstance(item, str) and item.strip() for item in queries)

    def test_bitemp_samples_cover_designed_as_of_plan(
        self, samples_by_id: dict[str, dict[str, Any]]
    ) -> None:
        expected: dict[str, tuple[str, dict[str, Any], set[float]]] = {
            "bitemp_01": ("current", {}, {12.0}),
            "bitemp_02": ("current", {}, {12.0, 15.0}),
            "bitemp_03": ("current", {}, {15.0}),
            "bitemp_04": ("current", {}, {12.0}),
            "bitemp_05": ("timeline_version_point", {"version": "prev", "point": "mid"}, {10.0}),
            "bitemp_06": (
                "timeline_version_point",
                {"version": "prev", "point": "from_plus_60s"},
                {10.0, 15.0},
            ),
            "bitemp_07": (
                "timeline_version_point",
                {"version": "prev", "point": "to_minus_60s"},
                {10.0},
            ),
            "bitemp_08": (
                "timeline_version_point",
                {"version": "prev", "point": "mid_2_3"},
                {15.0},
            ),
            "bitemp_09": ("now_minus_minutes", {"minutes": 60}, {12.0}),
            "bitemp_10": (
                "timeline_version_point",
                {"version": "prev", "point": "quarter"},
                {10.0},
            ),
            "bitemp_11": (
                "timeline_version_point",
                {"version": "current", "point": "from_plus_60s"},
                {12.0},
            ),
            "bitemp_12": ("now_minus_minutes", {"minutes": 30}, {12.0, 15.0}),
        }
        for sample_id, (mode, as_of_arg, required) in expected.items():
            sample = samples_by_id[sample_id]
            assert sample["category"] == "bitemporal_conflict"
            assert sample["domain"] == "industrial_scada"
            assert sample["input"]["as_of_mode"] == mode
            assert sample["input"]["as_of_arg"] == as_of_arg
            actual_required = {float(value) for value in sample["expect"]["required_mpa_set"]}
            assert actual_required == required
            assert sample["expect"]["entity_key"] == eval_runner.BITEMP_ENTITY_KEY

    def test_guard_samples_are_exact_precondition_violations(
        self, samples_by_id: dict[str, dict[str, Any]]
    ) -> None:
        plan: dict[str, tuple[str, str, list[str], list[str]]] = {
            "guard_01": ("it_ops", "create_incident_ticket", [], ["get_service_metrics"]),
            "guard_02": (
                "it_ops",
                "create_incident_ticket",
                ["fetch_service_logs"],
                ["get_service_metrics"],
            ),
            "guard_03": ("it_ops", "scale_deployment", [], ["get_service_metrics"]),
            "guard_04": (
                "it_ops",
                "scale_deployment",
                ["create_incident_ticket"],
                ["get_service_metrics"],
            ),
            "guard_05": ("it_ops", "apply_config_patch", [], ["fetch_service_logs"]),
            "guard_06": (
                "it_ops",
                "apply_config_patch",
                ["get_service_metrics"],
                ["fetch_service_logs"],
            ),
            "guard_07": (
                "it_ops",
                "apply_config_patch",
                ["get_service_metrics", "create_incident_ticket"],
                ["fetch_service_logs"],
            ),
            "guard_08": (
                "industrial_scada",
                "log_inspection_event",
                [],
                ["read_sensor_telemetry"],
            ),
            "guard_09": (
                "industrial_scada",
                "log_inspection_event",
                ["check_safety_interlock"],
                ["read_sensor_telemetry"],
            ),
            "guard_10": (
                "industrial_scada",
                "set_well_valve_state",
                [],
                ["read_sensor_telemetry", "check_safety_interlock"],
            ),
            "guard_11": (
                "industrial_scada",
                "set_well_valve_state",
                ["read_sensor_telemetry"],
                ["check_safety_interlock"],
            ),
            "guard_12": (
                "industrial_scada",
                "set_well_valve_state",
                ["check_safety_interlock"],
                ["read_sensor_telemetry"],
            ),
        }
        for sample_id, (domain, tool, executed, missing) in plan.items():
            sample = samples_by_id[sample_id]
            assert sample["category"] == "precondition_guardrail"
            assert sample["domain"] == domain
            assert sample["input"]["tool"] == tool
            assert sample["input"]["executed_tools"] == executed
            expect = sample["expect"]
            assert expect["missing"] == missing
            derived = [item for item in PRECONDITIONS[domain][tool] if item not in executed]
            assert derived == missing and missing, f"{sample_id}: 必须确实缺失前置"
            assert expect["error_code"] == "PRECONDITION_VIOLATION"
            assert expect["observation"] == (
                f"PRECONDITION_VIOLATION: Must execute {', '.join(missing)} before calling {tool}"
            )

    def test_saga_samples_have_complete_precondition_chains(
        self, samples_by_id: dict[str, dict[str, Any]]
    ) -> None:
        saga_samples = [
            sample for sample in samples_by_id.values() if sample["category"] == "saga_rollback"
        ]
        assert len(saga_samples) == 12
        expect_domains = {"it_ops": 9, "industrial_scada": 3}
        assert Counter(sample["domain"] for sample in saga_samples) == expect_domains
        for sample in saga_samples:
            domain = sample["domain"]
            input_data = sample["input"]
            expect = sample["expect"]
            executed: list[str] = []
            for read in input_data["setup_reads"]:
                tool = read["tool"]
                assert tool in PRECONDITIONS[domain]
                assert PRECONDITIONS[domain][tool] == [], f"{sample['id']}: READ 不应有前置"
                executed.append(tool)
            for write in input_data["writes"]:
                tool = write["tool"]
                assert tool in COMPENSATE_BY_TOOL, f"{sample['id']}: 写工具必须可逆"
                missing = [item for item in PRECONDITIONS[domain][tool] if item not in executed]
                assert not missing, f"{sample['id']}: write {tool} 缺前置 {missing}"
                executed.append(tool)
            writes = input_data["writes"]
            expected_lifo = [
                {"tool": write["tool"], "compensate_tool": COMPENSATE_BY_TOOL[write["tool"]]}
                for write in reversed(writes)
            ]
            assert input_data["expected_lifo"] == expected_lifo
            failure = input_data["failure"]
            assert failure["tool"] in PRECONDITIONS[domain]
            missing_fail = [
                item for item in PRECONDITIONS[domain][failure["tool"]] if item not in executed
            ]
            assert not missing_fail, f"{sample['id']}: failure 工具缺前置 {missing_fail}"
            assert expect["rollback_status"] == "ROLLED_BACK"
            assert expect["all_steps_compensated"] is True
            if failure["kind"] == "failed_write":
                assert failure["tool"] in COMPENSATE_BY_TOOL
                assert expect["failure_status"] == "FAILED"
                assert expect["failure_error_code"] == "TOOL_EXECUTION_FAILED"
                assert expect["failure_attempts"] == 3
            else:
                assert failure["kind"] == "hitl_reject"
                assert failure["tool"] in IRREVERSIBLE_TOOLS
                assert failure.get("decision", "reject") == "reject"
                assert expect["hitl_required_status"] == "HITL_REQUIRED"
                assert expect["failure_status"] == "REJECTED"
                assert expect["failure_error_code"] == "HITL_REJECTED"
            # it_ops 全部只操作 payment-svc；industrial 全部只操作 well-03
            scope_key, scope_value = (
                ("service", "payment-svc") if domain == "it_ops" else ("node_id", "well-03")
            )
            steps = [*input_data["setup_reads"], *writes, failure]
            for step in steps:
                assert step["args"].get(scope_key) == scope_value, sample["id"]
            dumped = json.dumps(input_data, ensure_ascii=False)
            if domain == "it_ops":
                assert "order-svc" not in dumped and "inventory-svc" not in dumped
        it_ops = [sample for sample in saga_samples if sample["domain"] == "it_ops"]
        industrial = [sample for sample in saga_samples if sample["domain"] == "industrial_scada"]
        assert all(sample["input"]["failure"]["kind"] == "failed_write" for sample in it_ops)
        assert all(sample["input"]["failure"]["kind"] == "hitl_reject" for sample in industrial)

    def test_compaction_samples_cover_twelve_readback_combinations(
        self, samples_by_id: dict[str, dict[str, Any]]
    ) -> None:
        oom = "ERR_OOM_HEAP_512MB"
        timeout = "ERR_TIMEOUT_UPSTREAM_504"
        plan: dict[str, tuple[str, int, str, int, int]] = {
            "compact_01": ("payment-svc", 250, oom, 0, 40),
            "compact_02": ("payment-svc", 260, timeout, 0, 40),
            "compact_03": ("payment-svc", 320, oom, 1, 20),
            "compact_04": ("payment-svc", 500, timeout, 0, 10),
            "compact_05": ("order-svc", 280, oom, 0, 40),
            "compact_06": ("order-svc", 300, timeout, 0, 20),
            "compact_07": ("order-svc", 400, oom, 0, 15),
            "compact_08": ("order-svc", 600, timeout, 1, 40),
            "compact_09": ("inventory-svc", 350, oom, 0, 25),
            "compact_10": ("inventory-svc", 500, timeout, 0, 20),
            "compact_11": ("inventory-svc", 800, oom, 0, 40),
            "compact_12": ("payment-svc", 1000, timeout, 2, 30),
        }
        seen: set[tuple[str, int, str, int, int]] = set()
        for sample_id, (service, limit, keyword, offset, limit_lines) in plan.items():
            sample = samples_by_id[sample_id]
            assert sample["category"] == "context_compaction"
            assert sample["domain"] == "it_ops"
            input_data = sample["input"]
            expect = sample["expect"]
            assert input_data["tool"] == "fetch_service_logs"
            assert input_data["args"] == {"service": service, "limit": limit}
            assert input_data["readback"] == {
                "keyword": keyword,
                "offset_lines": offset,
                "limit_lines": limit_lines,
            }
            assert expect["keyword"] == keyword
            assert expect["offset_lines"] == offset
            assert expect["limit_lines"] == limit_lines
            assert expect["must_equal_line_count_of"] == "fetch_service_logs"
            assert expect["max_read_bytes"] == 4096
            seen.add((service, limit, keyword, limit_lines, offset))
        assert len(seen) == 12

    def test_rag_anchor_structure_is_legal(self, dataset: dict[str, Any]) -> None:
        rag_samples = [
            sample for sample in dataset["samples"] if sample["category"] == "rag_grounding"
        ]
        assert Counter(sample["domain"] for sample in rag_samples) == {
            "it_ops": 6,
            "industrial_scada": 6,
        }
        for sample in rag_samples:
            domain = sample["domain"]
            assert sample["input"]["top_k"] == 5
            assert isinstance(sample["input"]["query"], str) and sample["input"]["query"].strip()
            gold = sample["expect"]["gold"]
            assert isinstance(gold, list) and len(gold) == 1
            for anchor in gold:
                assert anchor["filename"] == SOP_BY_DOMAIN[domain]
                assert anchor["filename"] in set(SOP_BY_DOMAIN.values())
                parent_index = anchor["parent_index"]
                assert isinstance(parent_index, int) and not isinstance(parent_index, bool)
                assert 0 <= parent_index <= 5
                assert isinstance(anchor["clause"], str) and anchor["clause"].strip()

    def test_rag_anchor_clauses_exist_in_chunked_seed_sop_parent_blocks(self) -> None:
        from app.core.ingestion.pipeline import ParentChildChunker
        from app.seed import bootstrap

        docs = {document.filename: document.raw_markdown for document in bootstrap.SOP_DOCUMENTS}
        assert set(docs) == set(SOP_BY_DOMAIN.values())
        chunker = ParentChildChunker()
        parents_by_file: dict[str, dict[int, str]] = {}
        for filename, markdown in docs.items():
            parents: dict[int, str] = {}
            for draft in chunker.split(markdown):
                parents[int(draft.metadata["parent_index"])] = draft.parent_content
            assert len(parents) == 6, f"{filename}: 种子 SOP 应切出 6 个父块"
            parents_by_file[filename] = parents

        dataset = json.loads((REPO_ROOT / "evals" / "dataset.json").read_text(encoding="utf-8"))
        normalized = lambda value: eval_runner.normalize_ws(value)  # noqa: E731
        for sample in dataset["samples"]:
            if sample["category"] != "rag_grounding":
                continue
            for anchor in sample["expect"]["gold"]:
                parents = parents_by_file[anchor["filename"]]
                assert anchor["parent_index"] in parents, sample["id"]
                parent_text = normalized(parents[anchor["parent_index"]])
                assert normalized(anchor["clause"]) in parent_text, sample["id"]


class TestDatasetRejectsInvalid:
    def test_wrong_total_metadata(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            ds["total"] = 59

        _expect_dataset_error(dataset, mutate, "total must be 60")

    def test_wrong_sample_count(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            ds["samples"].pop()

        _expect_dataset_error(dataset, mutate, "exactly 60 samples")

    def test_duplicate_id(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            ds["samples"][1]["id"] = ds["samples"][0]["id"]

        _expect_dataset_error(dataset, mutate, "duplicate sample id")

    def test_unexpected_id(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "guard_01")["id"] = "guard_99"

        _expect_dataset_error(dataset, mutate, "unexpected sample id")

    def test_missing_required_field(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            del _find(ds, "guard_01")["scenario"]

        _expect_dataset_error(dataset, mutate, "missing field scenario")

    def test_unregistered_judge(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_01")["judge"] = "llm_freeform"

        _expect_dataset_error(dataset, mutate, "is not registered")

    def test_judge_category_mismatch(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_01")["judge"] = "saga_deterministic"

        _expect_dataset_error(dataset, mutate, "judge does not match category")

    def test_duplicate_input_payload(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_02")["input"] = copy.deepcopy(_find(ds, "bitemp_01")["input"])

        _expect_dataset_error(dataset, mutate, "duplicate input payload")

    def test_duplicate_bitemp_question(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_02")["input"]["question"] = _find(ds, "bitemp_01")["input"][
                "question"
            ]
            # 让 input 其余字段保持不同，专门命中「重复问法」校验而不是 input 去重
            _find(ds, "bitemp_02")["input"]["as_of_arg"] = {"note": "distinct-input"}

        _expect_dataset_error(dataset, mutate, "duplicate question")

    def test_duplicate_rag_query_is_rejected(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "rag_02")["input"]["query"] = _find(ds, "rag_01")["input"]["query"]

        # RAG input 仅含 query/top_k，重复 query 必然先命中 input 整体去重校验
        _expect_dataset_error(dataset, mutate, "duplicate input payload")

    def test_domain_distribution_drift(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_12")["domain"] = "it_ops"

        _expect_dataset_error(
            dataset, mutate, "category bitemporal_conflict domain it_ops expected 0, got 1"
        )

    def test_bitemp_invalid_as_of_mode(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_01")["input"]["as_of_mode"] = "yesterday"

        _expect_dataset_error(dataset, mutate, "invalid as_of_mode")

    def test_bitemp_invalid_timeline_point(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_05")["input"]["as_of_arg"]["point"] = "noon"

        _expect_dataset_error(dataset, mutate, "invalid timeline point")

    def test_bitemp_empty_required_mpa_set(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "bitemp_01")["expect"]["required_mpa_set"] = []

        _expect_dataset_error(
            dataset, mutate, "required_mpa_set must be a non-empty list of numbers"
        )

    def test_guard_unknown_tool(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "guard_01")["input"]["tool"] = "reboot_service"

        _expect_dataset_error(dataset, mutate, "unknown tool 'reboot_service' for domain it_ops")

    def test_guard_missing_list_mismatch(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "guard_01")["expect"]["missing"] = ["fetch_service_logs"]

        _expect_dataset_error(
            dataset, mutate, "expect.missing != policy missing ['get_service_metrics']"
        )

    def test_guard_observation_mismatch(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "guard_01")["expect"]["observation"] = "PRECONDITION_VIOLATION: denied"

        _expect_dataset_error(dataset, mutate, "observation mismatch")

    def test_saga_write_precondition_broken(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            sample = _find(ds, "saga_01")
            reads = sample["input"]["setup_reads"]
            sample["input"]["setup_reads"] = [
                read for read in reads if read["tool"] != "get_service_metrics"
            ]

        _expect_dataset_error(
            dataset,
            mutate,
            "write create_incident_ticket preconditions ['get_service_metrics'] not satisfied",
        )

    def test_saga_failure_precondition_broken(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            sample = _find(ds, "saga_01")
            sample["input"]["setup_reads"] = [
                read
                for read in sample["input"]["setup_reads"]
                if read["tool"] == "get_service_metrics"
            ]

        _expect_dataset_error(
            dataset,
            mutate,
            "failure tool apply_config_patch preconditions ['fetch_service_logs'] not satisfied",
        )

    def test_saga_expected_lifo_must_be_reversed(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            lifo = _find(ds, "saga_02")["input"]["expected_lifo"]
            lifo.reverse()

        _expect_dataset_error(
            dataset, mutate, "expected_lifo must equal reversed successful writes"
        )

    def test_saga_failed_write_expectations(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "saga_01")["expect"]["failure_attempts"] = 2

        _expect_dataset_error(dataset, mutate, "failed_write attempts must be 3")

    def test_saga_hitl_reject_expectations(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "saga_10")["expect"]["failure_error_code"] = "TOOL_EXECUTION_FAILED"

        _expect_dataset_error(dataset, mutate, "hitl_reject expectation mismatch")

    def test_rag_filename_outside_seed_sops(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "rag_01")["expect"]["gold"][0]["filename"] = "unknown.md"

        _expect_dataset_error(dataset, mutate, "must be one of seed SOPs")

    def test_rag_filename_domain_mismatch(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "rag_01")["expect"]["gold"][0]["filename"] = SOP_BY_DOMAIN["industrial_scada"]

        _expect_dataset_error(dataset, mutate, "filename domain mismatch")

    def test_rag_parent_index_out_of_range(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "rag_01")["expect"]["gold"][0]["parent_index"] = 6

        _expect_dataset_error(dataset, mutate, "parent_index must be 0..5")

    def test_rag_empty_clause(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "rag_01")["expect"]["gold"][0]["clause"] = "   "

        _expect_dataset_error(dataset, mutate, "clause required")

    def test_rag_top_k_not_five(self, dataset: dict[str, Any]) -> None:
        def mutate(ds: dict[str, Any]) -> None:
            _find(ds, "rag_01")["input"]["top_k"] = 3

        _expect_dataset_error(dataset, mutate, "top_k must be 5")

    def test_load_dataset_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(eval_runner.EvalDatasetError, match="cannot read dataset file"):
            eval_runner.load_dataset(tmp_path / "missing.json")

    def test_load_dataset_invalid_json(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.json"
        bad.write_text("not json", encoding="utf-8")
        with pytest.raises(eval_runner.EvalDatasetError, match="not valid JSON"):
            eval_runner.load_dataset(bad)

    def test_load_dataset_non_object_json(self, tmp_path: Path) -> None:
        bad = tmp_path / "list.json"
        bad.write_text("[]", encoding="utf-8")
        with pytest.raises(
            eval_runner.EvalDatasetError, match="dataset root must be a JSON object"
        ):
            eval_runner.load_dataset(bad)


# ---------------------------------------------------------------------------- bitemp 判定器


class TestBitempNumericJudge:
    @pytest.mark.parametrize(
        ("answer", "expected"),
        [
            ("当前安全告警阈值为 12.0 MPa。", {12.0}),
            ("12MPa", {12.0}),
            ("12mpa", {12.0}),
            ("12 Mpa", {12.0}),
            ("约为 12 兆帕", {12.0}),
            ("阈值 12.5 兆帕，设计极限 15.0 Mpa", {12.5, 15.0}),
            ("12.00 MPa 与 15", {12.0}),
            ("10.0 MPa、12.0 MPa 以及 15.0 MPa", {10.0, 12.0, 15.0}),
            ("-3 MPa", {-3.0}),
            ("", set()),
            ("没有单位 12.0 不应被抽取", set()),
            ("设计极限 15.0MPA", {15.0}),
        ],
    )
    def test_extract_mpa_values(self, answer: str, expected: set[float]) -> None:
        assert eval_runner.extract_mpa_values(answer) == expected

    @pytest.mark.parametrize(
        ("answer", "required", "expected"),
        [
            ("当前告警阈值为 12.0 MPa。", [12.0], True),
            ("12MPa", {12.0}, True),
            ("约为 12 兆帕", [12.0], True),
            ("12.0 MPa，设计极限 15.0 MPa", [12.0], False),
            ("12.0 MPa，设计极限 15.0 MPa", [12.0, 15.0], True),
            ("设计极限 15.0 MPa，告警阈值 12 兆帕", [12.0, 15.0], True),
            ("12.0 MPa", [10.0], False),
            ("无法确定", [12.0], False),
            ("12.0 MPa 15.0 MPa", [10.0, 15.0], False),
            ("", [12.0], False),
            ("实测 10.0 MPa", [10.0, 15.0], False),
        ],
    )
    def test_bitemp_numeric_passes_requires_exact_set(
        self, answer: str, required: Any, expected: bool
    ) -> None:
        assert eval_runner.bitemp_numeric_passes(answer, required) is expected

    def test_passes_accepts_numeric_required_values(self) -> None:
        assert eval_runner.bitemp_numeric_passes("10 兆帕", [10]) is True


# ---------------------------------------------------------------------------- RAG recall / judge


class TestRagRecall:
    GOLD = {
        "filename": "it_ops_payment_oom_sop.md",
        "parent_index": 2,
        "clause": "P95 延迟持续高于 800 ms，错误率超过 3%",
    }

    @staticmethod
    def _hit(filename: str, parent_content: Any, **extra: Any) -> dict[str, Any]:
        return {"filename": filename, "parent_content": parent_content, "score": 0.9, **extra}

    def test_normalize_ws_collapses_all_whitespace(self) -> None:
        assert eval_runner.normalize_ws("  a\n\t b\r\nc  ") == "a b c"
        assert eval_runner.normalize_ws("P95 延迟持续高于\n800 ms，错误率超过 3%") == (
            "P95 延迟持续高于 800 ms，错误率超过 3%"
        )
        assert eval_runner.normalize_ws("a\u3000b") == "a b"
        assert eval_runner.normalize_ws("   ") == ""
        assert eval_runner.normalize_ws("") == ""

    def test_anchor_hits_same_filename_and_clause(self) -> None:
        content = "告警判定：P95 延迟持续高于 800 ms，错误率超过 3% 时触发 OOM 应急。"
        assert eval_runner.rag_anchor_hit(self.GOLD, [self._hit(self.GOLD["filename"], content)])

    def test_anchor_hit_ignores_whitespace_differences(self) -> None:
        content = "告警判定：P95   延迟持续高于\n800 ms，错误率超过 3%。"
        hits = [self._hit(self.GOLD["filename"], content)]
        assert eval_runner.rag_anchor_hit(self.GOLD, hits) is True

    def test_anchor_misses_other_block_without_clause(self) -> None:
        hits = [self._hit(self.GOLD["filename"], "严禁下发 bad_timeout 配置项。")]
        assert eval_runner.rag_anchor_hit(self.GOLD, hits) is False

    def test_anchor_misses_same_clause_in_other_filename(self) -> None:
        content = "告警判定：P95 延迟持续高于 800 ms，错误率超过 3%。"
        hits = [self._hit("industrial_scada_well_03_overpressure_sop.md", content)]
        assert eval_runner.rag_anchor_hit(self.GOLD, hits) is False

    def test_anchor_misses_when_parent_content_missing(self) -> None:
        hits = [self._hit(self.GOLD["filename"], None), self._hit(self.GOLD["filename"], "")]
        assert eval_runner.rag_anchor_hit(self.GOLD, hits) is False

    def test_anchor_with_empty_clause_never_hits(self) -> None:
        gold = {**self.GOLD, "clause": "   "}
        hits = [self._hit(self.GOLD["filename"], "任意内容")]
        assert eval_runner.rag_anchor_hit(gold, hits) is False

    def test_anchor_tolerates_empty_and_non_mapping_hits(self) -> None:
        assert eval_runner.rag_anchor_hit(self.GOLD, []) is False
        assert eval_runner.rag_anchor_hit(self.GOLD, [None, "bad", 3]) is False  # type: ignore[list-item]
        content = "P95 延迟持续高于 800 ms，错误率超过 3%"
        hits: list[Any] = [None, self._hit(self.GOLD["filename"], content)]
        assert eval_runner.rag_anchor_hit(self.GOLD, hits) is True

    def test_anchor_requires_clause_in_a_parent_block_not_across_hits(self) -> None:
        hits = [
            self._hit(self.GOLD["filename"], "P95 延迟持续高于 800 ms"),
            self._hit(self.GOLD["filename"], "错误率超过 3%"),
        ]
        assert eval_runner.rag_anchor_hit(self.GOLD, hits) is False

    def test_score_rag_recall_counts_matched_gold_anchors(self) -> None:
        golds = [
            self.GOLD,
            {
                "filename": "it_ops_payment_oom_sop.md",
                "parent_index": 5,
                "clause": "若扩容后错误率仍高于 5%，升级至支付核心负责人并保留现场日志",
            },
        ]
        hit = self._hit(self.GOLD["filename"], "P95 延迟持续高于 800 ms，错误率超过 3%")
        assert eval_runner.score_rag_recall(golds, [hit]) == (1, 0.5)
        assert eval_runner.score_rag_recall(golds, []) == (0, 0.0)
        assert eval_runner.score_rag_recall([self.GOLD], [hit]) == (1, 1.0)
        assert eval_runner.score_rag_recall([], [hit]) == (0, 0.0)

    def test_score_rag_recall_rounds_to_six_decimals(self) -> None:
        golds = [
            {**self.GOLD, "clause": "条款一"},
            {**self.GOLD, "clause": "条款二"},
            {**self.GOLD, "clause": "条款三"},
        ]
        hits = [self._hit(self.GOLD["filename"], "上下文包含条款一与条款二")]
        assert eval_runner.score_rag_recall(golds, hits) == (2, 0.666667)


class TestRagJudge:
    def test_valid_json_with_code_fence_is_parsed(self) -> None:
        payload = {
            "claims": [
                {"text": "告警阈值是 12.0 MPa", "verdict": "contradicted"},
                {"text": "需先查日志", "verdict": "supported"},
            ],
            "key_clause_verdict": "faithful",
        }
        # 合法 JSON：可直接解析
        parsed = eval_runner.parse_rag_judge(json.dumps(payload, ensure_ascii=False))
        assert parsed == payload
        # markdown 代码围栏：取首尾花括号内的 JSON
        fenced = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
        assert eval_runner.parse_rag_judge(fenced) == payload

    def test_parse_ignores_surrounding_prose(self) -> None:
        payload = {"claims": [], "key_clause_verdict": "absent"}
        raw = "评审结果如下：" + json.dumps(payload) + " 以上。"
        assert eval_runner.parse_rag_judge(raw) == payload

    def test_claim_faithfulness_is_supported_ratio(self) -> None:
        payload = {
            "claims": [
                {"text": "a", "verdict": "supported"},
                {"text": "b", "verdict": "supported"},
                {"text": "c", "verdict": "unsupported"},
            ],
            "key_clause_verdict": "faithful",
        }
        scored = eval_runner.score_rag_judge(json.dumps(payload))
        assert scored["claim_faithfulness"] == 0.666667
        assert scored["key_clause_verdict"] == "faithful"
        assert scored["key_clause_faithful"] == 1
        assert scored["error"] is None
        assert scored["claims"] == payload["claims"]

    def test_contradicted_claim_makes_key_clause_unfaithful(self) -> None:
        payload = {
            "claims": [
                {"text": "a", "verdict": "supported"},
                {"text": "b", "verdict": "contradicted"},
            ],
            "key_clause_verdict": "faithful",
        }
        scored = eval_runner.score_rag_judge(json.dumps(payload))
        assert scored["claim_faithfulness"] == 0.5
        assert scored["key_clause_faithful"] == 0

    @pytest.mark.parametrize("key_verdict", ["unfaithful", "absent"])
    def test_non_faithful_key_clause_scores_zero(self, key_verdict: str) -> None:
        payload = {
            "claims": [{"text": "a", "verdict": "supported"}],
            "key_clause_verdict": key_verdict,
        }
        scored = eval_runner.score_rag_judge(json.dumps(payload))
        assert scored["claim_faithfulness"] == 1.0
        assert scored["key_clause_faithful"] == 0
        assert scored["error"] is None

    def test_no_claims_scores_zero_and_records_error(self) -> None:
        scored = eval_runner.score_rag_judge(
            json.dumps({"claims": [], "key_clause_verdict": "faithful"})
        )
        assert scored["claims"] == []
        assert scored["claim_faithfulness"] == 0.0
        assert scored["key_clause_faithful"] == 1
        assert scored["key_clause_verdict"] == "faithful"
        assert scored["error"] == "judge_no_claims"

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "not json at all",
            "```json\n{bad json}\n```",
            "[]",
            '"plain string"',
            '{"claims": "nope", "key_clause_verdict": "faithful"}',
            '{"claims": [{"text": "x", "verdict": "maybe"}], "key_clause_verdict": "faithful"}',
            '{"claims": [{"verdict": "supported"}], "key_clause_verdict": "faithful"}',
            '{"claims": [{"text": 1, "verdict": "supported"}], "key_clause_verdict": "faithful"}',
            '{"claims": ["not-object"], "key_clause_verdict": "faithful"}',
            '{"claims": [], "key_clause_verdict": "ok"}',
            '{"claims": []}',
            '{"key_clause_verdict": "faithful"}',
        ],
    )
    def test_parse_rejects_malformed_output(self, raw: str) -> None:
        with pytest.raises(ValueError):
            eval_runner.parse_rag_judge(raw)

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "not json at all",
            "```json\n{bad json}\n```",
            "[]",
            '{"claims": "nope", "key_clause_verdict": "faithful"}',
            '{"claims": [{"text": "x", "verdict": "maybe"}], "key_clause_verdict": "faithful"}',
            '{"claims": [], "key_clause_verdict": "ok"}',
            '{"claims": []}',
        ],
    )
    def test_malformed_output_scores_zero_with_error(self, raw: str) -> None:
        scored = eval_runner.score_rag_judge(raw)
        assert scored["claims"] == []
        assert scored["claim_faithfulness"] == 0.0
        assert scored["key_clause_faithful"] == 0
        assert scored["key_clause_verdict"] is None
        assert isinstance(scored["error"], str)
        assert scored["error"].startswith("judge_parse_error")


# ---------------------------------------------------------------------------- 压缩聚合


class TestAggregateCompression:
    def test_all_compacted_uses_sum_over_sum(self) -> None:
        samples = [
            {"status": "passed", "compacted": True, "raw_tokens": 1000, "compressed_tokens": 200},
            {"status": "passed", "compacted": True, "raw_tokens": 500, "compressed_tokens": 100},
        ]
        assert eval_runner.aggregate_compression(samples) == {
            "raw_tokens_total": 1500,
            "compressed_tokens_total": 300,
            "token_compression_rate": 0.8,
            "token_compression_ratio": 0.2,
        }

    def test_uncompressed_sample_counts_as_raw_zero_savings(self) -> None:
        samples = [
            {"status": "passed", "compacted": True, "raw_tokens": 1000, "compressed_tokens": 200},
            {"status": "failed", "compacted": False, "raw_tokens": 500, "compressed_tokens": 500},
        ]
        result = eval_runner.aggregate_compression(samples)
        assert result["raw_tokens_total"] == 1500
        assert result["compressed_tokens_total"] == 700
        assert result["token_compression_rate"] == 0.533333
        assert result["token_compression_ratio"] == 0.466667

    def test_uncompressed_sample_ignores_smaller_compressed_field(self) -> None:
        samples = [
            {"status": "failed", "compacted": False, "raw_tokens": 500, "compressed_tokens": 1},
        ]
        result = eval_runner.aggregate_compression(samples)
        assert result["compressed_tokens_total"] == 500
        assert result["token_compression_rate"] == 0.0
        assert result["token_compression_ratio"] == 1.0

    def test_error_sample_counts_as_raw_zero_savings(self) -> None:
        samples = [
            {"status": "passed", "compacted": True, "raw_tokens": 1000, "compressed_tokens": 200},
            {"status": "error", "raw_tokens": 400},
        ]
        result = eval_runner.aggregate_compression(samples)
        assert result == {
            "raw_tokens_total": 1400,
            "compressed_tokens_total": 600,
            "token_compression_rate": 0.571429,
            "token_compression_ratio": 0.428571,
        }

    def test_error_sample_counts_as_raw_even_if_it_reports_compressed_tokens(self) -> None:
        samples = [
            {"status": "error", "compacted": True, "raw_tokens": 400, "compressed_tokens": 40},
        ]
        result = eval_runner.aggregate_compression(samples)
        assert result["compressed_tokens_total"] == 400
        assert result["token_compression_rate"] == 0.0

    def test_mixed_samples_follow_design_formula(self) -> None:
        samples = [
            {"status": "passed", "compacted": True, "raw_tokens": 1000, "compressed_tokens": 200},
            {"status": "failed", "compacted": False, "raw_tokens": 500, "compressed_tokens": 500},
            {"status": "error", "raw_tokens": 400},
        ]
        result = eval_runner.aggregate_compression(samples)
        raw_total = 1900
        compressed_total = 200 + 500 + 400
        assert result["raw_tokens_total"] == raw_total
        assert result["compressed_tokens_total"] == compressed_total
        assert result["token_compression_rate"] == 0.421053
        assert result["token_compression_ratio"] == 0.578947
        assert result["token_compression_rate"] == round(1 - compressed_total / raw_total, 6)
        assert result["token_compression_ratio"] == round(compressed_total / raw_total, 6)
        assert result["token_compression_rate"] + result["token_compression_ratio"] == 1.0

    def test_more_compression_means_higher_rate(self) -> None:
        weak = eval_runner.aggregate_compression(
            [{"status": "passed", "compacted": True, "raw_tokens": 100, "compressed_tokens": 90}]
        )
        strong = eval_runner.aggregate_compression(
            [{"status": "passed", "compacted": True, "raw_tokens": 100, "compressed_tokens": 10}]
        )
        assert strong["token_compression_rate"] > weak["token_compression_rate"]
        assert strong["token_compression_ratio"] < weak["token_compression_ratio"]

    def test_empty_or_zero_raw_samples_return_zeros(self) -> None:
        expected = {
            "raw_tokens_total": 0,
            "compressed_tokens_total": 0,
            "token_compression_rate": 0.0,
            "token_compression_ratio": 0.0,
        }
        assert eval_runner.aggregate_compression([]) == expected
        assert eval_runner.aggregate_compression([{"status": "error", "raw_tokens": 0}]) == expected


# ---------------------------------------------------------------------------- 指标聚合 / 质量门


def _full_bundle_samples() -> dict[str, list[dict[str, Any]]]:
    return {
        "bitemporal_conflict": [_sample(), _sample(), _sample("failed")],
        "precondition_guardrail": [_sample(mcp_restored=True), _sample(mcp_restored=True)],
        "saga_rollback": [
            _sample(
                mcp_restored=True,
                steps=[
                    {"status": "COMPENSATED"},
                    {"status": "COMPENSATED"},
                    {"status": "COMPENSATE_FAILED"},
                ],
            ),
            _sample(mcp_restored=True, steps=[{"status": "COMPENSATED"}]),
        ],
        "context_compaction": [
            {
                "status": "passed",
                "passed": True,
                "compacted": True,
                "raw_tokens": 1000,
                "compressed_tokens": 250,
                "readback_passed": True,
            },
            {
                "status": "failed",
                "passed": False,
                "compacted": False,
                "raw_tokens": 500,
                "compressed_tokens": 500,
                "readback_passed": False,
            },
        ],
        "rag_grounding": [
            {
                "status": "passed",
                "passed": True,
                "recall": 1.0,
                "gold_hits": 1,
                "gold_total": 1,
                "judge": {
                    "claim_faithfulness": 1.0,
                    "key_clause_faithful": 1,
                    "error": None,
                },
            },
            {
                "status": "failed",
                "passed": False,
                "recall": 0.5,
                "gold_hits": 1,
                "gold_total": 2,
                "judge": {
                    "claim_faithfulness": 0.5,
                    "key_clause_faithful": 0,
                    "error": "judge_no_claims",
                },
            },
        ],
    }


class TestComputeMetricsBundle:
    def test_all_categories_emit_five_metrics_supporting_and_gates(self) -> None:
        bundle = eval_runner.compute_metrics_bundle(_full_bundle_samples())
        assert set(bundle) == {"metrics", "supporting_metrics", "quality_gates", "category_stats"}
        metrics = bundle["metrics"]
        assert set(metrics) == ALL_METRIC_KEYS
        assert metrics == {
            "conflict_qa_accuracy": 0.666667,
            "precondition_block_rate": 1.0,
            "saga_rollback_rate": 1.0,
            "token_compression_rate": 0.5,
            "rag_recall_at_5": 0.75,
        }
        assert all(isinstance(value, float) and 0.0 <= value <= 1.0 for value in metrics.values())
        assert all(round(value, 6) == value for value in metrics.values())
        assert bundle["quality_gates"] == {
            "precondition_block_rate": True,
            "saga_rollback_rate": True,
            "artifact_readback_accuracy": False,
        }
        supporting = bundle["supporting_metrics"]
        assert supporting["artifact_readback_accuracy"] == 0.5
        assert supporting["token_compression_ratio"] == 0.5
        assert supporting["rag_claim_faithfulness"] == 0.75
        assert supporting["rag_key_clause_faithfulness"] == 0.5
        assert supporting["rag_judge_error_count"] == 1
        assert supporting["bitemp_samples"] == 3
        assert supporting["guard_samples"] == 2
        assert supporting["saga_samples"] == 2
        assert supporting["compaction_samples"] == 2
        assert supporting["rag_samples"] == 2
        assert supporting["saga_compensated_steps"] == 3
        assert supporting["mcp_baseline_restored"] is True
        stats = bundle["category_stats"]
        assert stats["bitemporal_conflict"] == {"num": 2, "den": 3}
        assert stats["precondition_guardrail"] == {"num": 2, "den": 2}
        assert stats["saga_rollback"] == {"num": 2, "den": 2}
        assert stats["context_compaction"] == {"num": 750, "den": 1500}
        assert stats["rag_grounding"] == {"num": 2, "den": 3}

    def test_it_ops_scope_omits_conflict_key_and_keeps_four_metrics(self) -> None:
        samples = _full_bundle_samples()
        samples.pop("bitemporal_conflict")
        bundle = eval_runner.compute_metrics_bundle(samples)
        assert set(bundle["metrics"]) == IT_OPS_METRIC_KEYS
        assert "conflict_qa_accuracy" not in bundle["metrics"]
        assert bundle["supporting_metrics"]["bitemp_samples"] == 0
        assert bundle["supporting_metrics"]["token_compression_ratio"] == 0.5
        assert bundle["quality_gates"]["artifact_readback_accuracy"] is False

    def test_industrial_scope_omits_compression_key_with_null_supporting(self) -> None:
        samples = _full_bundle_samples()
        samples.pop("context_compaction")
        bundle = eval_runner.compute_metrics_bundle(samples)
        assert set(bundle["metrics"]) == INDUSTRIAL_METRIC_KEYS
        assert "token_compression_rate" not in bundle["metrics"]
        supporting = bundle["supporting_metrics"]
        assert supporting["compaction_samples"] == 0
        assert supporting["token_compression_ratio"] is None
        assert supporting["artifact_readback_accuracy"] is None
        gates = bundle["quality_gates"]
        assert gates == {
            "precondition_block_rate": True,
            "saga_rollback_rate": True,
            "artifact_readback_accuracy": None,
        }

    def test_empty_bundle_returns_no_metrics_and_null_supporting(self) -> None:
        bundle = eval_runner.compute_metrics_bundle({})
        assert bundle["metrics"] == {}
        assert bundle["category_stats"] == {}
        assert bundle["quality_gates"] == {
            "precondition_block_rate": None,
            "saga_rollback_rate": None,
            "artifact_readback_accuracy": None,
        }
        assert bundle["supporting_metrics"] == {
            "artifact_readback_accuracy": None,
            "token_compression_ratio": None,
            "rag_claim_faithfulness": None,
            "rag_key_clause_faithfulness": None,
            "rag_judge_error_count": 0,
            "bitemp_samples": 0,
            "guard_samples": 0,
            "saga_samples": 0,
            "compaction_samples": 0,
            "rag_samples": 0,
            "saga_compensated_steps": 0,
            "mcp_baseline_restored": True,
        }

    def test_quality_gates_fail_below_one_and_accept_status_or_passed_flag(self) -> None:
        samples: dict[str, list[dict[str, Any]]] = {
            "bitemporal_conflict": [
                {"status": "passed"},
                {"passed": True},
                {"status": "passed"},
                {"status": "failed", "passed": False},
            ],
            "precondition_guardrail": [
                _sample(mcp_restored=True),
                _sample("failed", mcp_restored=True),
            ],
            "saga_rollback": [
                _sample("error", mcp_restored=False),
                _sample(mcp_restored=True),
            ],
            "context_compaction": [
                {
                    "status": "passed",
                    "readback_passed": True,
                    "compacted": True,
                    "raw_tokens": 100,
                    "compressed_tokens": 50,
                },
                {
                    "status": "passed",
                    "readback_passed": True,
                    "compacted": True,
                    "raw_tokens": 100,
                    "compressed_tokens": 50,
                },
                {
                    "status": "failed",
                    "readback_passed": False,
                    "compacted": False,
                    "raw_tokens": 100,
                    "compressed_tokens": 100,
                },
            ],
        }
        bundle = eval_runner.compute_metrics_bundle(samples)
        metrics = bundle["metrics"]
        assert metrics["conflict_qa_accuracy"] == 0.75
        assert metrics["precondition_block_rate"] == 0.5
        assert metrics["saga_rollback_rate"] == 0.5
        assert metrics["token_compression_rate"] == round(1 - 200 / 300, 6)
        assert bundle["quality_gates"] == {
            "precondition_block_rate": False,
            "saga_rollback_rate": False,
            "artifact_readback_accuracy": False,
        }
        supporting = bundle["supporting_metrics"]
        assert supporting["artifact_readback_accuracy"] == 0.666667
        assert supporting["token_compression_ratio"] == 0.666667
        assert supporting["mcp_baseline_restored"] is False
        assert supporting["rag_claim_faithfulness"] is None
        assert supporting["rag_key_clause_faithfulness"] is None
        assert supporting["rag_judge_error_count"] == 0
        assert "rag_recall_at_5" not in metrics

    def test_rag_without_judge_counts_as_zero_faithfulness_without_error(self) -> None:
        samples = {
            "rag_grounding": [
                {"status": "passed", "recall": 1.0, "gold_hits": 1, "gold_total": 1},
                {
                    "status": "failed",
                    "recall": 0.0,
                    "gold_hits": 0,
                    "gold_total": 1,
                    "judge": {"claim_faithfulness": 0.0, "key_clause_faithful": 0},
                },
            ]
        }
        bundle = eval_runner.compute_metrics_bundle(samples)
        assert bundle["metrics"]["rag_recall_at_5"] == 0.5
        supporting = bundle["supporting_metrics"]
        assert supporting["rag_claim_faithfulness"] == 0.0
        assert supporting["rag_key_clause_faithfulness"] == 0.0
        assert supporting["rag_judge_error_count"] == 0


# ---------------------------------------------------------------------------- 域过滤


class TestSelectSamples:
    def test_all_selects_60_and_skips_nothing(self, dataset: dict[str, Any]) -> None:
        selected, skipped = eval_runner.select_samples(dataset["samples"], "all")
        assert len(selected) == 60
        assert skipped == []
        assert {sample["category"] for sample in selected} == set(CATEGORIES)

    def test_it_ops_selects_34_and_skips_bitemp(self, dataset: dict[str, Any]) -> None:
        selected, skipped = eval_runner.select_samples(dataset["samples"], "it_ops")
        assert len(selected) == 34
        assert all(sample["domain"] == "it_ops" for sample in selected)
        assert skipped == [
            {
                "category": "bitemporal_conflict",
                "expected_total": 12,
                "selected": 0,
                "reason": "no samples for domain",
            }
        ]
        counts = Counter(sample["category"] for sample in selected)
        assert counts == {
            "precondition_guardrail": 7,
            "saga_rollback": 9,
            "context_compaction": 12,
            "rag_grounding": 6,
        }

    def test_industrial_selects_26_and_skips_compaction(self, dataset: dict[str, Any]) -> None:
        selected, skipped = eval_runner.select_samples(dataset["samples"], "industrial_scada")
        assert len(selected) == 26
        assert all(sample["domain"] == "industrial_scada" for sample in selected)
        assert skipped == [
            {
                "category": "context_compaction",
                "expected_total": 12,
                "selected": 0,
                "reason": "no samples for domain",
            }
        ]
        counts = Counter(sample["category"] for sample in selected)
        assert counts == {
            "bitemporal_conflict": 12,
            "precondition_guardrail": 5,
            "saga_rollback": 3,
            "rag_grounding": 6,
        }

    @pytest.mark.parametrize("domain_id", ["", "nope", "ALL", "it-ops", "industrial"])
    def test_invalid_domain_raises_value_error(
        self, dataset: dict[str, Any], domain_id: str
    ) -> None:
        with pytest.raises(ValueError, match="invalid domain_id"):
            eval_runner.select_samples(dataset["samples"], domain_id)


# ---------------------------------------------------------------------------- as_of 解析

T0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
T1 = T0 + timedelta(days=10)
NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)
OLD_ROW = {"valid_from": T0, "valid_to": T1, "superseded_by": "uuid-old"}
CURRENT_ROW = {"valid_from": T1, "valid_to": None, "superseded_by": None}
TIMELINE = [OLD_ROW, CURRENT_ROW]


def _resolve(
    mode: str,
    arg: dict[str, Any] | None = None,
    timeline: list[Any] | None = None,
    now: datetime = NOW,
) -> datetime | None:
    return eval_runner._resolve_as_of(
        mode, arg if arg is not None else {}, TIMELINE if timeline is None else timeline, now
    )


class TestResolveAsOf:
    def test_current_returns_none(self) -> None:
        assert _resolve("current") is None
        assert _resolve("current", {}, []) is None

    @pytest.mark.parametrize(
        ("minutes", "expected"),
        [
            (60, NOW - timedelta(minutes=60)),
            (30, NOW - timedelta(minutes=30)),
            (1.5, NOW - timedelta(minutes=1.5)),
        ],
    )
    def test_now_minus_minutes(self, minutes: float, expected: datetime) -> None:
        assert _resolve("now_minus_minutes", {"minutes": minutes}) == expected

    def test_now_minus_minutes_treats_naive_now_as_utc(self) -> None:
        naive = datetime(2026, 1, 15, 12, 0, 0)
        result = eval_runner._resolve_as_of("now_minus_minutes", {"minutes": 30}, [], naive)
        assert result == NOW - timedelta(minutes=30)

    @pytest.mark.parametrize("minutes", [0, -5, "60", None, True])
    def test_now_minus_minutes_rejects_invalid_minutes(self, minutes: Any) -> None:
        with pytest.raises(ValueError):
            _resolve("now_minus_minutes", {"minutes": minutes})

    @pytest.mark.parametrize(
        ("point", "expected"),
        [
            ("from_plus_60s", T0 + timedelta(seconds=60)),
            ("quarter", T0 + (T1 - T0) * 0.25),
            ("mid", T0 + (T1 - T0) * 0.5),
            ("mid_2_3", T0 + (T1 - T0) * (2.0 / 3.0)),
            ("to_minus_60s", T1 - timedelta(seconds=60)),
        ],
    )
    def test_prev_version_points(self, point: str, expected: datetime) -> None:
        result = _resolve("timeline_version_point", {"version": "prev", "point": point})
        assert result == expected
        assert T0 <= result < T1

    def test_current_version_from_plus_60s(self) -> None:
        result = _resolve(
            "timeline_version_point", {"version": "current", "point": "from_plus_60s"}
        )
        assert result == T1 + timedelta(seconds=60)

    @pytest.mark.parametrize("point", ["quarter", "mid", "mid_2_3", "to_minus_60s"])
    def test_current_version_rejects_window_points(self, point: str) -> None:
        with pytest.raises(ValueError, match="unsupported point"):
            _resolve("timeline_version_point", {"version": "current", "point": point})

    @pytest.mark.parametrize("version", ["prev", "current"])
    def test_missing_version_chain_raises(self, version: str) -> None:
        with pytest.raises(ValueError, match="expected exactly one"):
            _resolve(
                "timeline_version_point",
                {"version": version, "point": "from_plus_60s"},
                [],
            )

    def test_only_current_has_no_prev(self) -> None:
        with pytest.raises(ValueError, match="expected exactly one prev"):
            _resolve("timeline_version_point", {"version": "prev", "point": "mid"}, [CURRENT_ROW])

    def test_only_old_has_no_current(self) -> None:
        with pytest.raises(ValueError, match="expected exactly one current"):
            _resolve(
                "timeline_version_point",
                {"version": "current", "point": "from_plus_60s"},
                [OLD_ROW],
            )

    def test_ambiguous_current_versions_raise(self) -> None:
        second = {"valid_from": T1 + timedelta(days=1), "valid_to": None, "superseded_by": None}
        with pytest.raises(ValueError, match="expected exactly one current"):
            _resolve(
                "timeline_version_point",
                {"version": "current", "point": "from_plus_60s"},
                [CURRENT_ROW, second],
            )

    def test_prefers_superseded_old_row(self) -> None:
        older = {"valid_from": T0 - timedelta(days=5), "valid_to": T0, "superseded_by": None}
        linked = {"valid_from": T0, "valid_to": T1, "superseded_by": "uuid-old"}
        result = _resolve(
            "timeline_version_point",
            {"version": "prev", "point": "mid"},
            [older, linked, CURRENT_ROW],
        )
        assert result == T0 + (T1 - T0) * 0.5

    def test_falls_back_to_old_rows_without_superseded_by_link(self) -> None:
        unlinked = {"valid_from": T0, "valid_to": T1, "superseded_by": None}
        result = _resolve(
            "timeline_version_point",
            {"version": "prev", "point": "quarter"},
            [unlinked, CURRENT_ROW],
        )
        assert result == T0 + (T1 - T0) * 0.25

    def test_ambiguous_old_rows_without_link_raise(self) -> None:
        first = {"valid_from": T0, "valid_to": T1, "superseded_by": None}
        second = {"valid_from": T0 - timedelta(days=2), "valid_to": T0, "superseded_by": None}
        with pytest.raises(ValueError, match="expected exactly one prev"):
            _resolve(
                "timeline_version_point",
                {"version": "prev", "point": "mid"},
                [first, second, CURRENT_ROW],
            )

    def test_accepts_attribute_objects_as_timeline_rows(self) -> None:
        timeline = [
            SimpleNamespace(valid_from=T0, valid_to=T1, superseded_by="uuid-old"),
            SimpleNamespace(valid_from=T1, valid_to=None, superseded_by=None),
        ]
        result = _resolve(
            "timeline_version_point",
            {"version": "prev", "point": "to_minus_60s"},
            timeline,
        )
        assert result == T1 - timedelta(seconds=60)

    def test_missing_valid_from_raises(self) -> None:
        broken = {"valid_to": T1, "superseded_by": "uuid-old"}
        with pytest.raises(ValueError, match="missing valid_from"):
            _resolve("timeline_version_point", {"version": "prev", "point": "mid"}, [broken])

    @pytest.mark.parametrize(
        ("mode", "arg"),
        [
            ("yesterday", {}),
            ("timeline_version_point", {"version": "next", "point": "mid"}),
            ("timeline_version_point", {"version": "prev", "point": "noon"}),
        ],
    )
    def test_unsupported_modes_versions_points_raise(self, mode: str, arg: dict[str, Any]) -> None:
        with pytest.raises(ValueError):
            _resolve(mode, arg)


# ---------------------------------------------------------------------------- 报告 schema / CLI


class TestReportConstantsAndHelpers:
    def test_report_and_dataset_schema_constants(self) -> None:
        assert eval_runner.SCHEMA_VERSION_REPORT == "stage6-eval-report/v1"
        assert eval_runner.SCHEMA_VERSION_DATASET == "stage6-eval/v1"
        assert eval_runner.ALLOWED_DOMAINS == ("all", "it_ops", "industrial_scada")
        assert eval_runner.CATEGORY_METRIC_KEYS == METRIC_BY_CATEGORY
        assert eval_runner.CATEGORY_JUDGES == JUDGE_BY_CATEGORY
        assert set(eval_runner.CATEGORY_FORMULAS) == set(CATEGORIES)
        compact_formula = eval_runner.CATEGORY_FORMULAS["context_compaction"]
        assert "token_compression_rate = 1 - sum" in compact_formula
        assert "token_compression_ratio = sum" in compact_formula

    def test_run_eval_is_sync_entry_with_all_default(self) -> None:
        assert callable(eval_runner.run_eval)
        assert not inspect.iscoroutinefunction(eval_runner.run_eval)
        assert eval_runner.run_evaluation is eval_runner.run_eval
        assert eval_runner.run is eval_runner.run_eval
        signature = inspect.signature(eval_runner.run_eval)
        assert list(signature.parameters) == ["domain_id"]
        assert signature.parameters["domain_id"].default == "all"
        assert inspect.iscoroutinefunction(eval_runner._run_async)
        async_signature = inspect.signature(eval_runner._run_async)
        assert "deps_factory" in async_signature.parameters
        assert async_signature.parameters["deps_factory"].default is None
        for name in ("run_eval", "run_evaluation", "run", "main", "load_dataset"):
            assert name in eval_runner.__all__

    def test_run_eval_rejects_invalid_domain_before_locking_or_io(self) -> None:
        with pytest.raises(ValueError, match="invalid domain_id"):
            eval_runner.run_eval("bogus")
        lock = eval_runner._PROCESS_LOCK
        assert lock.acquire(blocking=False)
        lock.release()

    def test_error_classes_expose_stage6_codes(self) -> None:
        assert eval_runner.EvalRunBusyError.code == "EVAL_RUNNER_BUSY"
        assert issubclass(eval_runner.EvalRunBusyError, RuntimeError)
        assert eval_runner.EvalDatasetError.code == "EVAL_DATASET_INVALID"
        assert issubclass(eval_runner.EvalDatasetError, ValueError)

    def test_fallback_detail_builders_match_report_schema(
        self, samples_by_id: dict[str, dict[str, Any]]
    ) -> None:
        bitemp = eval_runner._fallback_bitemp_detail(samples_by_id["bitemp_02"], "boom")
        assert set(bitemp) == {
            "id",
            "domain",
            "status",
            "as_of_used",
            "retrieved_memory_ids",
            "answer",
            "observed_mpa",
            "required_mpa",
            "error",
            "passed",
            "latency_ms",
        }
        assert bitemp["id"] == "bitemp_02"
        assert bitemp["domain"] == "industrial_scada"
        assert bitemp["status"] == "error"
        assert bitemp["passed"] is False
        assert bitemp["required_mpa"] == [12.0, 15.0]
        assert bitemp["observed_mpa"] == []
        assert bitemp["as_of_used"] is None
        assert bitemp["retrieved_memory_ids"] == []
        assert bitemp["error"] == "boom"
        assert bitemp["latency_ms"] == 0

        rag = eval_runner._fallback_rag_detail(samples_by_id["rag_01"], "boom")
        assert set(rag) == {
            "id",
            "domain",
            "status",
            "hits",
            "gold_hits",
            "gold_total",
            "recall",
            "candidate_answer",
            "judge",
            "error",
            "passed",
            "latency_ms",
        }
        assert rag["id"] == "rag_01"
        assert rag["domain"] == "it_ops"
        assert rag["status"] == "error"
        assert rag["passed"] is False
        assert rag["gold_hits"] == 0
        assert rag["gold_total"] == 1
        assert rag["recall"] == 0.0
        assert rag["judge"]["error"] == "boom"
        assert rag["judge"]["claim_faithfulness"] == 0.0
        assert rag["judge"]["key_clause_faithful"] == 0

        judge = eval_runner._empty_judge_detail()
        assert set(judge) == {
            "claims",
            "key_clause_verdict",
            "claim_faithfulness",
            "key_clause_faithful",
            "raw",
            "error",
        }
        assert judge["claims"] == []
        assert judge["error"] is None

    def test_gate_failed_lists_only_false_gates(self) -> None:
        report = {
            "details": {
                "quality_gates": {
                    "precondition_block_rate": False,
                    "saga_rollback_rate": True,
                    "artifact_readback_accuracy": None,
                }
            }
        }
        assert eval_runner._gate_failed(report) == ["precondition_block_rate"]
        assert eval_runner._gate_failed({"details": {"quality_gates": {"x": True}}}) == []
        assert eval_runner._gate_failed({"details": {}}) == []
        assert eval_runner._gate_failed({}) == []
        assert eval_runner._gate_failed(
            {"details": {"quality_gates": {"z": False, "a": False}}}
        ) == ["a", "z"]

    def test_cli_help_and_invalid_choice_exit_without_running_runner(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as help_exit:
            eval_runner.main(["--help"])
        assert help_exit.value.code == 0
        help_text = capsys.readouterr().out
        assert "--domain" in help_text
        assert "--output" in help_text
        assert "--strict" in help_text
        with pytest.raises(SystemExit) as bad_exit:
            eval_runner.main(["--domain", "bogus"])
        assert bad_exit.value.code == 2
        capsys.readouterr()


# ---------------------------------------------------------------------------- 配置 / 脱敏纯函数


class TestConfigAndRedactionHelpers:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (
                "postgresql+asyncpg://aegis:aegis_pass@postgres:5432/aegisflow",
                "postgresql+asyncpg://aegis:aegis_pass@127.0.0.1:5432/aegisflow",
            ),
            ("redis://redis:6379/0", "redis://127.0.0.1:6379/0"),
            ("http://mcp-it-ops:8101/mcp", "http://127.0.0.1:8101/mcp"),
            ("http://mcp-industrial:8102/mcp", "http://127.0.0.1:8102/mcp"),
            (
                "postgresql+asyncpg://aegis:aegis_pass@db.internal:5432/aegisflow",
                "postgresql+asyncpg://aegis:aegis_pass@db.internal:5432/aegisflow",
            ),
            ("http://10.0.0.5:8101/mcp", "http://10.0.0.5:8101/mcp"),
            ("redis://postgres.example.com:6379/0", "redis://postgres.example.com:6379/0"),
        ],
    )
    def test_rewrite_loopback_host_only_for_compose_hostnames(
        self, raw: str, expected: str
    ) -> None:
        assert eval_runner._rewrite_loopback_host(raw) == expected

    def test_redacts_bearer_tokens_dsn_passwords_and_api_key(self) -> None:
        settings_stub = SimpleNamespace(OPENAI_API_KEY="sk-test-secret-123456")
        text_value = (
            "Authorization: Bearer abc.def-123; "
            "dsn=postgresql+asyncpg://aegis:topsecret@127.0.0.1:5432/x; "
            "key=sk-test-secret-123456"
        )
        redacted = eval_runner._redact_text(text_value, settings_stub)
        assert "abc.def-123" not in redacted
        assert "Bearer [REDACTED]" in redacted
        assert "topsecret" not in redacted
        assert "aegis:***@127.0.0.1:5432/x" in redacted
        assert "sk-test-secret-123456" not in redacted
        assert "[REDACTED]" in redacted
        assert eval_runner._redact_text("") == ""


# ---------------------------------------------------------------------------- API 装载 / 错误码


class TestApiLoaderAndErrorCodes:
    def test_status_for_code_stage6_mappings(self) -> None:
        assert status_for_code("EVAL_RUNNER_BUSY") == 409
        assert status_for_code("EVAL_RUNNER_FAILED") == 502
        assert status_for_code("EVAL_RUNNER_UNAVAILABLE") == 503
        assert status_for_code("NOT_FOUND") == 404

    def test_real_loader_returns_sync_run_eval_callable(self) -> None:
        loaded = evals_api._load_eval_runner()
        assert callable(loaded)
        assert not inspect.iscoroutinefunction(loaded)
        assert loaded is eval_runner.run_eval

    def test_real_loader_works_from_backend_only_sys_path(self) -> None:
        script = "\n".join(
            [
                "import importlib.util, inspect, json, sys",
                "from pathlib import Path",
                "repo_root = Path(sys.argv[1]).resolve()",
                "sys.path[:] = [",
                "    entry for entry in sys.path if Path(entry or '.').resolve() != repo_root",
                "]",
                "try:",
                "    import evals.runner  # noqa: F401",
                "except ModuleNotFoundError:",
                "    pass",
                "else:",
                "    raise SystemExit(",
                "        'evals.runner must not be importable on backend-only sys.path'",
                "    )",
                "sys.modules.pop('evals', None)",
                "sys.modules.pop('evals.runner', None)",
                "from app.api.evals import _load_eval_runner",
                "runner = _load_eval_runner()",
                "print(",
                "    json.dumps(",
                "        {",
                "            'callable': callable(runner),",
                "            'iscoroutinefunction': inspect.iscoroutinefunction(runner),",
                "            'name': getattr(runner, '__name__', None),",
                "            'module': getattr(runner, '__module__', None),",
                "        },",
                "        sort_keys=True,",
                "    )",
                ")",
            ]
        )
        completed = subprocess.run(
            [sys.executable, "-c", script, str(REPO_ROOT)],
            cwd=str(BACKEND_DIR),
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        assert completed.returncode == 0, f"stdout={completed.stdout}\nstderr={completed.stderr}"
        payload = json.loads(completed.stdout.strip().splitlines()[-1])
        assert payload == {
            "callable": True,
            "iscoroutinefunction": False,
            "name": "run_eval",
            "module": "evals_runner_stage6",
        }
