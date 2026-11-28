"""AegisFlow FastAPI 入口（SPEC §1.3、SPEC §1.4.2、API_SSE §2）。

``lifespan`` 负责：结构化日志 → MCP 连接与工具发现 → Checkpointer 建表 → 引擎装配 →
幂等种子数据 → ContextManager 配置 → 编译 LangGraph 图；关闭时释放 MCP / checkpointer /
Redis / 数据库连接。所有路由统一挂在 ``/api/v1`` 前缀下。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import chat, domains, evals, health, knowledge, memory
from app.api.errors import register_exception_handlers
from app.core.logging import configure_logging, log_event
from app.runtime import create_container, shutdown_container

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    log_event(logger, "application_startup")
    container = await create_container()
    app.state.container = container
    try:
        yield
    finally:
        await shutdown_container(container)
        app.state.container = None
        log_event(logger, "application_shutdown")


def create_app() -> FastAPI:
    configure_logging()
    application = FastAPI(
        title="AegisFlow",
        description="高可靠通用多智能体运行时：双时态记忆 + Saga 补偿 + 可逆指针上下文",
        version="1.0.0",
        lifespan=lifespan,
    )
    register_exception_handlers(application)
    application.include_router(health.router)
    application.include_router(domains.router)
    application.include_router(memory.router)
    application.include_router(knowledge.router)
    application.include_router(chat.router)
    application.include_router(evals.router)
    return application


app = create_app()
