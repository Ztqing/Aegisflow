"""离线评测接口（API_SSE §2）：读取评测记录 + 预留 Stage 6 真实 runner 集成。

Stage 6 尚未实现 ``evals/runner.py`` 时，``POST /api/v1/evals/run`` 返回结构化
``503 EVAL_RUNNER_UNAVAILABLE``，绝不编造任何指标。Stage 6 落地后，只要 ``evals.runner``
可被导入且暴露 ``run_eval(domain_id)`` / ``run_evaluation(domain_id)`` / ``run(domain_id)``
之一（同步或异步），本接口即调用真实 runner 并返回 ``{"run_id", "metrics"}``。
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import text

from app.api.errors import error_response
from app.api.schemas import EvalRunRequest
from app.core.errors import AegisError
from app.db import postgres as postgres_db

router = APIRouter(prefix="/api/v1", tags=["evals"])

_LATEST_EVALS_SQL = """
SELECT run_id::text AS run_id, domain_id, total_cases, metrics_json, details_json, created_at
FROM eval_runs
ORDER BY created_at DESC, run_id DESC
LIMIT 20
"""


def _decode_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return {}
    return {}


def _load_eval_runner() -> Callable[[str], Any] | None:
    """尝试加载 Stage 6 的 ``evals.runner``；不存在时返回 ``None``。"""
    module: Any = None
    try:
        module = importlib.import_module("evals.runner")
    except ModuleNotFoundError as exc:
        missing = str(exc.name or "")
        if not (missing == "evals" or missing.startswith("evals.")):
            raise
        # 兼容从仓库根直接运行后端（evals/ 不在 sys.path 上）的情况
        candidate = Path(__file__).resolve().parents[3] / "evals" / "runner.py"
        if not candidate.is_file():
            return None
        spec = importlib.util.spec_from_file_location("evals_runner_stage6", candidate)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        # 先注册 sys.modules 再执行：模块内 dataclass / pydantic 在 exec 期需要按
        # __module__ 找到本模块；exec 失败时清理，避免留下半成品条目
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(spec.name, None)
            raise
    if module is None:
        return None
    for attr in ("run_eval", "run_evaluation", "run"):
        candidate_fn = getattr(module, attr, None)
        if callable(candidate_fn):
            return candidate_fn
    return None


@router.get("/evals/latest")
async def evals_latest(request: Request) -> dict[str, Any]:
    """返回最近 20 次评测记录（按创建时间倒序）。"""
    async with postgres_db.async_session_factory() as session:
        rows = (await session.execute(text(_LATEST_EVALS_SQL))).mappings().all()
    runs = [
        {
            "run_id": str(row["run_id"]),
            "domain_id": row["domain_id"],
            "total_cases": int(row["total_cases"]),
            "metrics": _decode_json(row["metrics_json"]),
            "details": _decode_json(row["details_json"]),
            "created_at": row["created_at"].isoformat(),
        }
        for row in rows
    ]
    return {"runs": runs}


@router.post("/evals/run")
async def evals_run(payload: EvalRunRequest, request: Request) -> Any:
    """触发真实离线评测（Stage 6 runner）；尚未实现时返回结构化 503，不伪造指标。"""
    try:
        runner = _load_eval_runner()
    except Exception as exc:
        return error_response(
            "EVAL_RUNNER_UNAVAILABLE",
            f"evals.runner could not be loaded: {type(exc).__name__}",
            {"stage": "Stage 6", "domain_id": payload.domain_id},
        )
    if runner is None:
        return error_response(
            "EVAL_RUNNER_UNAVAILABLE",
            "offline evaluation runner (evals.runner) is not available yet (Stage 6); "
            "no metrics were produced or fabricated.",
            {"stage": "Stage 6", "domain_id": payload.domain_id},
        )
    try:
        if inspect.iscoroutinefunction(runner):
            result = await runner(payload.domain_id)
        else:
            result = await asyncio.to_thread(runner, payload.domain_id)
    except NotImplementedError:
        return error_response(
            "EVAL_RUNNER_UNAVAILABLE",
            "evals.runner is not implemented yet (Stage 6); no metrics were produced.",
            {"stage": "Stage 6", "domain_id": payload.domain_id},
        )
    except Exception as exc:
        # 单飞占用：按异常类名或 code 识别，避免 backend 反向依赖 evals 包
        if (
            type(exc).__name__ == "EvalRunBusyError"
            or getattr(exc, "code", "") == "EVAL_RUNNER_BUSY"
        ):
            return error_response(
                "EVAL_RUNNER_BUSY",
                "evaluation already running",
                {"stage": "Stage 6", "domain_id": payload.domain_id},
                status_code=409,
            )
        raise AegisError(
            "EVAL_RUNNER_FAILED",
            f"evaluation runner failed: {type(exc).__name__}",
            {"stage": "Stage 6", "domain_id": payload.domain_id},
        ) from exc
    if not isinstance(result, Mapping) or "run_id" not in result or "metrics" not in result:
        raise AegisError(
            "EVAL_RUNNER_FAILED",
            "evaluation runner returned an unexpected result; expected {'run_id', 'metrics'}",
        )
    return {"run_id": str(result["run_id"]), "metrics": result["metrics"]}
