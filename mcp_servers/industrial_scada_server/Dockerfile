# AegisFlow · 矿场/石油 SCADA MCP Server 镜像
# （SPEC §1.4.2：构建上下文 ./mcp_servers/industrial_scada_server，暴露 8102）
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 官方 Python MCP SDK（Streamable HTTP）+ uvicorn。
# 版本区间说明：SPEC 第 2 节锁定下限 mcp>=1.2，但 mcp 2.x 已把 FastMCP 重命名为 MCPServer
# 并改动了 streamable_http_app 相关 API，SPEC §1.9.1、SPEC §1.9.2 指定的 `from mcp.server.fastmcp import
# FastMCP` 在 2.x 上直接 ModuleNotFoundError。因此上界收敛到 <2，锁在 1.x（当前 1.30.0）。
RUN pip install --no-cache-dir "mcp>=1.2,<2" "uvicorn[standard]"

COPY server.py ./server.py

EXPOSE 8102

# 用 TCP 探测而非 HTTP 探测：streamable HTTP 端点（/mcp）只接受带 Accept 协商与
# 初始化握手的 POST，裸 GET 会返回错误码，用 HTTP 探活会把健康服务误判为 unhealthy。
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=6 \
    CMD python -c "import socket;socket.create_connection(('127.0.0.1',8102),3)"

CMD ["python", "server.py"]
