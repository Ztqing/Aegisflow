# AegisFlow 后端镜像（SPEC §1.4.2：backend 构建上下文 ./backend，暴露 8000）
FROM python:3.11-slim

# PYTHONUNBUFFERED：让容器日志实时可见（结构化 JSON 日志经 stdout 输出）
# PYTHONDONTWRITEBYTECODE：挂载宿主 ./backend:/app 时不在宿主目录写 __pycache__
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# 说明：asyncpg / pgvector / tiktoken / langgraph / psycopg 等依赖均有 manylinux 预编译 wheel，
# 无需 build-essential / libpq-dev 编译工具链（也避免 apt 访问 deb.debian.org 大索引时构建中断）。
# psycopg（LangGraph AsyncPostgresSaver 的驱动）通过 [binary] extra 自带 libpq，不依赖系统 libpq5。
# 容器健康检查使用基础镜像自带的 python（urllib 请求 /api/v1/health），无需额外安装 curl。
WORKDIR /app

# 先只拷依赖声明与源码，让 pip 层尽量可缓存
COPY pyproject.toml ./
COPY app ./app

RUN pip install --no-cache-dir "psycopg[binary]>=3.2" .

EXPOSE 8000

# app.main:app 由 Stage 3 落地：FastAPI 入口 + lifespan（Checkpointer / MCP / 种子数据）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
