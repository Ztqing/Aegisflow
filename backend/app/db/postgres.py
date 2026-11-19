"""SQLAlchemy 2.0 异步数据库访问层（连接池 + 会话工厂 + 健康检查）。

事务边界约定（docs/conventions/CODING.md §1.2，**强制**）：

1. ``get_session()`` 只负责**创建并关闭**会话，**不做隐式提交**。因此：

   * 只读查询：直接用 ``session.execute(...)`` 即可，无需显式事务；
   * 多表写入 / 版本链写入（如双时态冲突覆盖的 ``UPDATE old + INSERT new``、
     Saga 步骤落库与主表状态变更）：**必须**包裹在显式事务块内：

     ```python
     async with session.begin():
         await session.execute(...)   # 任一语句抛错则整体回滚
     ```

     不得在事务块外逐条 ``commit()``，否则"旧记录已置 valid_to、新记录未插入"
     这类中间态会真实落库，破坏双时态版本链的完整性（ADR-002）。

2. 会话退出时若仍有未提交事务，``get_session()`` 会 ``rollback()``，
   保证连接归还池子前不残留脏事务。

3. 全链路异步：本模块不 import ``psycopg2`` / ``requests``，驱动固定为 ``asyncpg``。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings

logger = logging.getLogger(__name__)

# pool_pre_ping：每次借出连接前发一次轻量探测，避免拿到被防火墙/数据库重启掐断的死连接
# pool_size / max_overflow：常驻与突发连接数，由 config 统一控制
engine: AsyncEngine = create_async_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_recycle=1800,
    echo=False,
)

# expire_on_commit=False：commit 之后仍可读取 ORM 对象属性，
# 否则 FastAPI 在响应序列化阶段会触发 ``MissingGreenlet``（异步懒加载报错）。
async_session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    expire_on_commit=False,
    autoflush=False,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：产出一个 ``AsyncSession``，并保证异常时回滚、结束时归还连接。

    用法::

        @router.get("/memories")
        async def list_memories(session: AsyncSession = Depends(get_session)) -> ...:
            ...
    """
    async with async_session_factory() as session:
        try:
            yield session
        except Exception:
            # 未提交的事务必须回滚，避免脏事务随连接回到池中被下一个请求复用
            await session.rollback()
            raise


async def check_database_health() -> bool:
    """执行 ``SELECT 1`` 探活；任何数据库异常都折算为 ``False``，不向上抛。"""
    try:
        async with engine.connect() as connection:
            result = await connection.execute(text("SELECT 1"))
            return result.scalar_one() == 1
    except SQLAlchemyError as exc:  # 网络中断、认证失败、库不存在等
        logger.warning("database health check failed: %s", exc)
        return False


async def dispose_engine() -> None:
    """关闭连接池。必须在 FastAPI ``lifespan`` 退出阶段调用，否则进程退出前会有连接泄漏告警。"""
    await engine.dispose()
