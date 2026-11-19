"""AegisFlow 全局配置。

唯一配置入口：所有环境变量都必须经由本模块的 ``Settings`` 读取，
业务代码严禁散落 ``os.getenv()``（docs/conventions/CODING.md §1.1）。

字段分两类：
* 环境变量字段：与 ``.env.example`` 的 14 个变量逐一对应，默认值与 ``.env.example`` 一致，
  因此"没有 .env 文件也能跑起来"。
* 类内常量：DATA_MODEL §2、SPEC §1.6.3 锁定的固定参数（锁 TTL、限流窗口、
  SSE stream TTL、Redis key 前缀）以及连接池尺寸。它们同样可以通过环境变量覆盖，但默认值即规范值。
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """从环境变量 / ``.env`` 加载的强类型配置。

    ``extra="ignore"``：``.env`` 里允许存在 compose 专用变量（如 ``POSTGRES_USER``），
    不应因此启动失败。
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ------------------------------------------------------------------ LLM 与 Embedding
    # 全部走 OpenAI 兼容协议，支持通过 BASE_URL 切换到 DeepSeek / Qwen / vLLM（SPEC 第 2 节）
    OPENAI_API_KEY: str = "sk-your-key"
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    LLM_MODEL: str = "gpt-4o-mini"
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    # 必须与 memories.embedding / knowledge_chunks.embedding 的 vector(1536) 一致
    EMBEDDING_DIM: int = 1536

    # ------------------------------------------------------------------ 数据库与缓存
    DATABASE_URL: str = "postgresql+asyncpg://aegis:aegis_pass@postgres:5432/aegisflow"
    CHECKPOINTER_DB_URI: str = "postgresql://aegis:aegis_pass@postgres:5432/aegisflow"
    REDIS_URL: str = "redis://redis:6379/0"

    # ------------------------------------------------------------------ 上下文与安全策略
    # 超过该 token 数的工具观测触发可逆指针压缩（SPEC §1.6.3）
    COMPACT_THRESHOLD_TOKENS: int = 800
    # 防死循环上限，达到后强制路由至 final_responder（SPEC §1.7.2）
    MAX_AGENT_STEPS: int = 12
    # 滑动窗口限流默认阈值（每分钟请求数，DATA_MODEL §2）
    RATE_LIMIT_RPM: int = 60
    # 语义查询缓存 TTL（秒，DATA_MODEL §2）
    SEMANTIC_CACHE_TTL_SEC: int = 600

    # ------------------------------------------------------------------ MCP 服务端点
    MCP_IT_OPS_URL: str = "http://mcp-it-ops:8101/mcp"
    MCP_INDUSTRIAL_URL: str = "http://mcp-industrial:8102/mcp"

    # ------------------------------------------------------------------ 类内常量（规范值）
    # 写工具分布式锁 TTL：DATA_MODEL §2 锁定 30s。取值需大于单次工具执行的最长超时（10s * 重试），
    # 否则锁会在工具仍在执行时自动过期，导致并发写穿透。
    LOCK_TTL_SEC: int = 30
    # 滑动窗口限流窗口：DATA_MODEL §2 锁定 60s，与 RATE_LIMIT_RPM 的"每分钟"口径一致
    RATE_LIMIT_WINDOW_SEC: int = 60
    # SSE 事件缓冲保留时长：DATA_MODEL §2 锁定 3600s，覆盖客户端断线重连的合理窗口
    SSE_STREAM_TTL_SEC: int = 3600
    # Redis key 统一前缀，避免与同实例上的其他应用（或 Checkpointer）撞键
    REDIS_KEY_PREFIX: str = "aegis:"
    # SQLAlchemy 连接池：常驻连接数与允许的突发溢出数
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """返回进程内唯一的 ``Settings`` 实例（``lru_cache`` 保证只解析一次环境变量）。"""
    return Settings()


# 模块级单例：业务代码统一 ``from app.config import settings``，不要重复实例化
settings: Settings = get_settings()
