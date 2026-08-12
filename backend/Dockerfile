# AegisFlow 后端镜像（SPEC 4.2：backend 构建上下文 ./backend，暴露 8000）
FROM python:3.11-slim

# PYTHONUNBUFFERED：让容器日志实时可见（结构化 JSON 日志经 stdout 输出）
# PYTHONDONTWRITEBYTECODE：挂载宿主 ./backend:/app 时不在宿主目录写 __pycache__
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# build-essential：asyncpg / pgvector / tiktoken 在无预编译 wheel 的平台需要编译工具链
# libpq-dev：PostgreSQL 客户端头文件（psycopg/asyncpg 的构建期依赖）
# curl：容器内排障与 healthcheck 备用
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先只拷依赖声明与源码，让 pip 层尽量可缓存
COPY pyproject.toml ./
COPY app ./app

RUN pip install --no-cache-dir .

EXPOSE 8000

# app.main 由 Stage 3 落地（FastAPI 入口 + lifespan 管理）。Stage 1 该镜像仅构建不启动，
# 由 docker-compose.yml 的 profiles: ["backend"] 门控，因此此处引用尚不存在的模块是有意为之。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
