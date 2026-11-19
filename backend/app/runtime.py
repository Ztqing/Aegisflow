"""应用运行时容器：依赖装配、图执行驱动与优雅关闭。

FastAPI ``lifespan`` 调用 :func:`create_container` 完成全部外部资源初始化：

1. 配置结构化 JSON 日志；
2. 启动 :class:`McpRegistry`：连接两套 MCP Server 并发现工具；
3. 打开 psycopg 连接池 + ``AsyncPostgresSaver`` 并执行 ``setup()`` 建表；
4. 实例化真实 OpenAI 兼容 Embedder / LLM 与三大核心引擎、Saga 协调器、轨迹记录器；
5. 幂等执行种子数据（失败记录日志并继续启动，由 /health 暴露 degraded 状态）；
6. 读取 domains 配置 ContextManager（静态 system 前缀 + 确定性工具目录）。

关闭时依次：取消未完成的图运行任务 → 关闭 MCP 连接 → 关闭 checkpointer 连接池 →
关闭 Redis → 释放 SQLAlchemy 连接池。
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text

from app.config import Settings, get_settings
from app.core.context.compactor import READ_ARTIFACT_BLOB_SCHEMA, ContextCompactor
from app.core.context.manager import ContextManager
from app.core.graph.builder import (
    AgentGraph,
    GraphDependencies,
    build_agent_graph,
    build_run_config,
)
from app.core.graph.state import GraphContext, initial_state
from app.core.ingestion.pipeline import IngestionPipeline
from app.core.knowledge.retriever import KnowledgeRetriever
from app.core.llm import OpenAICompatibleEmbedder, OpenAICompatibleLLM
from app.core.logging import log_event
from app.core.memory.engine import MemoryEngine
from app.core.ports import RedisEventPublisher, RedisLockManager, ensure_utc, utcnow
from app.core.redaction import redact_text
from app.core.saga.coordinator import SagaCoordinator
from app.core.stream import EVENT_SESSION_INIT
from app.core.tracing import TraceRecorder
from app.db import postgres as postgres_db
from app.db import redis_client as redis_ops
from app.mcp_client.registry import McpRegistry
from app.seed.bootstrap import bootstrap_seed

logger = logging.getLogger(__name__)

_DOMAIN_LOOKUP_SQL = """
SELECT domain_id, system_prefix
FROM domains
ORDER BY domain_id ASC
"""

_TX_STATUS_SQL = """
SELECT status FROM saga_transactions WHERE tx_id = CAST(:tx_id AS uuid)
"""

_SET_SESSION_STATUS_SQL = """
UPDATE sessions SET status = :status, updated_at = :now WHERE thread_id = :thread_id
"""


@dataclass
class AppContainer:
    """进程内单例依赖容器（挂在 ``app.state.container``）。"""

    settings: Settings
    mcp_registry: McpRegistry
    embedder: OpenAICompatibleEmbedder
    llm: OpenAICompatibleLLM
    memory_engine: MemoryEngine
    knowledge_retriever: KnowledgeRetriever
    ingestion_pipeline: Any
    compactor: ContextCompactor
    context_manager: ContextManager
    event_publisher: RedisEventPublisher
    lock_manager: RedisLockManager
    saga_coordinator: SagaCoordinator
    trace_recorder: TraceRecorder
    checkpointer_pool: AsyncConnectionPool
    checkpointer: Any
    agent_graph: AgentGraph
    seed_report: dict[str, Any] | None = None
    seed_error: str | None = None
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)

    @property
    def graph(self) -> Any:
        return self.agent_graph.graph

    # ------------------------------------------------------------------ ContextManager 配置

    async def load_domain_prefixes(self) -> dict[str, str]:
        async with postgres_db.async_session_factory() as session:
            rows = (await session.execute(text(_DOMAIN_LOOKUP_SQL))).all()
        return {str(row[0]): str(row[1]) for row in rows}

    async def refresh_tool_catalog(self) -> None:
        """刷新 ContextManager 的 domain 静态前缀与工具目录（MCP 重连后工具可能变化）。"""
        prefixes = await self.load_domain_prefixes()
        for domain_id, prefix in prefixes.items():
            self.context_manager.set_domain_prefix(domain_id, prefix)
            tools: list[dict[str, Any]] = list(self.mcp_registry.tools_for(domain_id))
            tools.append(dict(READ_ARTIFACT_BLOB_SCHEMA))
            self.context_manager.set_domain_tools(domain_id, tools)

    # ------------------------------------------------------------------ 后台运行任务

    def launch(self, coro: Any, *, name: str) -> asyncio.Task[Any]:
        """把图运行放到独立后台任务：HTTP 断开不会中断运行，事件仍写入 Redis Stream。"""
        task = asyncio.create_task(coro, name=name)
        self.tasks.add(task)

        def _on_done(finished: asyncio.Task[Any]) -> None:
            self.tasks.discard(finished)
            if finished.cancelled():
                return
            exc = finished.exception()
            if exc is not None:  # 正常情况下 run_turn / run_resume 已捕获全部异常
                log_event(
                    logger,
                    "background_run_crashed",
                    level=logging.ERROR,
                    error=type(exc).__name__,
                    error_detail=str(exc)[:300],
                )

        task.add_done_callback(_on_done)
        return task

    async def _publish_session_init(
        self, *, thread_id: str, tx_id: str, domain_id: str
    ) -> None:
        await self.event_publisher.publish(
            thread_id,
            EVENT_SESSION_INIT,
            {"thread_id": thread_id, "tx_id": tx_id, "domain_id": domain_id},
        )

    async def _mark_session(self, thread_id: str, status: str) -> None:
        async with postgres_db.async_session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(_SET_SESSION_STATUS_SQL),
                    {"status": status, "now": ensure_utc(utcnow()), "thread_id": thread_id},
                )

    async def _handle_run_failure(self, *, thread_id: str, tx_id: str, error: str) -> None:
        """图执行异常：写错误轨迹、回滚仍处于 RUNNING 的事务并标记会话 FAILED。"""
        safe_error = redact_text(error)[:500]
        log_event(
            logger,
            "graph_run_failed",
            level=logging.ERROR,
            thread_id=thread_id,
            tx_id=tx_id,
            error=safe_error,
        )
        with suppress(Exception):
            await self.trace_recorder.record(
                thread_id=thread_id,
                checkpoint_id=None,
                node_name="runtime",
                event_type="run_failed",
                payload={"tx_id": tx_id, "error": safe_error},
                latency_ms=0,
            )
        with suppress(Exception):
            async with postgres_db.async_session_factory() as session:
                row = (
                    await session.execute(text(_TX_STATUS_SQL), {"tx_id": tx_id})
                ).first()
            if row is not None and str(row[0]) == "RUNNING":
                await self.saga_coordinator.rollback_transaction(
                    tx_id, reason=f"RUN_FAILED: {safe_error}"
                )
        with suppress(Exception):
            await self._mark_session(thread_id, "FAILED")

    # ------------------------------------------------------------------ 驱动图执行

    async def run_turn(
        self,
        *,
        thread_id: str,
        domain_id: str,
        tx_id: str,
        message: str,
        as_of: Any = None,
    ) -> None:
        """执行一轮新对话：``graph.astream(initial_state, config, context=GraphContext)``。"""
        try:
            await self.refresh_tool_catalog()
            await self._publish_session_init(
                thread_id=thread_id, tx_id=tx_id, domain_id=domain_id
            )
            initial = initial_state(
                thread_id=thread_id, domain_id=domain_id, tx_id=tx_id, message=message
            )
            config = build_run_config(thread_id, max_steps=self.settings.MAX_AGENT_STEPS)
            async for chunk in self.graph.astream(
                initial,
                config,
                context=GraphContext(as_of=as_of),
                stream_mode="updates",
            ):
                if isinstance(chunk, dict) and "__interrupt__" in chunk:
                    log_event(
                        logger,
                        "graph_interrupted",
                        thread_id=thread_id,
                        tx_id=tx_id,
                        node="tool_executor",
                    )
                    return
        except asyncio.CancelledError:
            await self._handle_run_failure(
                thread_id=thread_id, tx_id=tx_id, error="CancelledError: application shutdown"
            )
            raise
        except Exception as exc:
            await self._handle_run_failure(
                thread_id=thread_id,
                tx_id=tx_id,
                error=f"{type(exc).__name__}: {exc}",
            )

    async def run_resume(
        self,
        *,
        thread_id: str,
        domain_id: str,
        tx_id: str,
        decision: dict[str, Any],
    ) -> None:
        """从 PostgreSQL checkpoint 恢复被 HITL 挂起的运行（继续同一 tx）。"""
        try:
            await self._publish_session_init(
                thread_id=thread_id, tx_id=tx_id, domain_id=domain_id
            )
            config = build_run_config(thread_id, max_steps=self.settings.MAX_AGENT_STEPS)
            async for chunk in self.graph.astream(
                Command(resume=decision),
                config,
                context=GraphContext(),
                stream_mode="updates",
            ):
                if isinstance(chunk, dict) and "__interrupt__" in chunk:
                    log_event(
                        logger,
                        "graph_interrupted_again",
                        thread_id=thread_id,
                        tx_id=tx_id,
                        node="tool_executor",
                    )
                    return
        except asyncio.CancelledError:
            await self._handle_run_failure(
                thread_id=thread_id, tx_id=tx_id, error="CancelledError: application shutdown"
            )
            raise
        except Exception as exc:
            await self._handle_run_failure(
                thread_id=thread_id,
                tx_id=tx_id,
                error=f"{type(exc).__name__}: {exc}",
            )


async def create_container() -> AppContainer:
    """构造并启动全部运行时依赖（供 lifespan 调用）。"""
    settings = get_settings()

    # 1) MCP：连接两套 server 并发现工具（失败不阻塞启动，后台自动重连）
    mcp_registry = McpRegistry()
    started_at = time.perf_counter()
    await mcp_registry.start()
    log_event(
        logger,
        "mcp_registry_started",
        domains={domain: mcp_registry.is_connected(domain) for domain in mcp_registry.domains()},
        elapsed_ms=int((time.perf_counter() - started_at) * 1000),
    )

    # 2) LangGraph Checkpointer：psycopg 连接池 + AsyncPostgresSaver.setup()
    # Checkpointer 的 4 张表（checkpoints / checkpoint_blobs / checkpoint_writes /
    # checkpoint_migrations）放在独立的 ``langgraph`` schema 中（连接 search_path =
    # langgraph,public）：这样 public schema 始终恰好保留 DATA_MODEL §1 锁定的 10 张业务表，
    # Stage 1 的 schema 断言与 AsyncPostgresSaver.setup() 可以共存；业务表不受影响。
    async with await AsyncConnection.connect(settings.CHECKPOINTER_DB_URI, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
    pool = AsyncConnectionPool(
        conninfo=settings.CHECKPOINTER_DB_URI,
        max_size=20,
        open=False,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": "-csearch_path=langgraph,public",
        },
    )
    await pool.open(wait=True, timeout=15.0)
    checkpointer = AsyncPostgresSaver(pool)
    await checkpointer.setup()
    log_event(logger, "checkpointer_ready")

    # 3) LLM / Embedder / 核心引擎
    embedder = OpenAICompatibleEmbedder()
    llm = OpenAICompatibleLLM()
    memory_engine = MemoryEngine(embedder=embedder)
    knowledge_retriever = KnowledgeRetriever(embedder=embedder)
    ingestion_pipeline = IngestionPipeline(embedder=embedder)
    event_publisher = RedisEventPublisher()
    lock_manager = RedisLockManager()
    compactor = ContextCompactor(event_publisher=event_publisher)
    context_manager = ContextManager()
    trace_recorder = TraceRecorder()
    saga_coordinator = SagaCoordinator(
        mcp_caller=mcp_registry,
        lock_manager=lock_manager,
        event_publisher=event_publisher,
    )

    container = AppContainer(
        settings=settings,
        mcp_registry=mcp_registry,
        embedder=embedder,
        llm=llm,
        memory_engine=memory_engine,
        knowledge_retriever=knowledge_retriever,
        ingestion_pipeline=ingestion_pipeline,
        compactor=compactor,
        context_manager=context_manager,
        event_publisher=event_publisher,
        lock_manager=lock_manager,
        saga_coordinator=saga_coordinator,
        trace_recorder=trace_recorder,
        checkpointer_pool=pool,
        checkpointer=checkpointer,
        agent_graph=None,  # type: ignore[arg-type]
    )

    # 4) 种子数据：幂等写入（失败不阻塞启动，由 /health 暴露）
    try:
        seed_report = await bootstrap_seed(
            embedder=embedder, ingestion_pipeline=ingestion_pipeline
        )
        container.seed_report = seed_report.to_dict()
    except Exception as exc:
        container.seed_error = f"{type(exc).__name__}: {redact_text(str(exc))[:300]}"
        log_event(
            logger,
            "seed_failed",
            level=logging.ERROR,
            error=type(exc).__name__,
            error_detail=redact_text(str(exc))[:300],
        )

    # 5) ContextManager：静态前缀 + 确定性工具目录（MCP 工具 + 内置 read_artifact_blob）
    try:
        await container.refresh_tool_catalog()
    except Exception as exc:
        log_event(
            logger,
            "context_catalog_refresh_failed",
            level=logging.WARNING,
            error=type(exc).__name__,
        )

    # 6) 编译图（带 AsyncPostgresSaver 持久化）
    deps = GraphDependencies(
        llm=llm,
        memory_engine=memory_engine,
        knowledge_retriever=knowledge_retriever,
        context_manager=context_manager,
        compactor=compactor,
        coordinator=saga_coordinator,
        event_publisher=event_publisher,
        trace_recorder=trace_recorder,
        max_steps=settings.MAX_AGENT_STEPS,
    )
    container.agent_graph = build_agent_graph(deps, checkpointer=checkpointer)
    log_event(logger, "container_ready")
    return container


async def shutdown_container(container: AppContainer) -> None:
    """优雅关闭：取消后台运行任务 → MCP → checkpointer 池 → Redis → SQLAlchemy。"""
    pending = list(container.tasks)
    for task in pending:
        task.cancel()
    if pending:
        with suppress(Exception):
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True), timeout=5.0
            )
    with suppress(Exception):
        await container.mcp_registry.stop()
    with suppress(Exception):
        await container.checkpointer_pool.close()
    with suppress(Exception):
        await redis_ops.close_redis()
    with suppress(Exception):
        await postgres_db.dispose_engine()
    with suppress(Exception):
        await container.embedder.aclose()
    log_event(logger, "container_shutdown")
