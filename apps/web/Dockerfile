# AegisFlow Web 控制台镜像（docs/contracts/SPEC.md §1.4.2；唯一默认构建路径）
#
# 构建上下文为仓库根（docker compose 中 web.build.context: .），由根 .dockerignore 裁剪：
#   * build 阶段：corepack 激活 pnpm@9.15.4，按根 package.json / pnpm-lock.yaml /
#     pnpm-workspace.yaml 安装 workspace 依赖，再构建 @aegisflow/agent-sdk 与 @aegisflow/web；
#   * runtime 阶段：仅拷贝 apps/web/dist 与 apps/web/server.mjs（零第三方运行依赖）。
# 不新增任何 npm 依赖，不依赖 nginx，不使用 offline compose / Dockerfile 覆盖。

FROM node:24-bookworm-slim AS build

WORKDIR /app

ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0

# 固定 pnpm 版本与 package.json 的 packageManager 一致
RUN corepack enable && corepack prepare pnpm@9.15.4 --activate

# 先只拷贝依赖清单，让依赖安装层尽量可缓存
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY apps/web/package.json ./apps/web/package.json
COPY packages/agent-sdk/package.json ./packages/agent-sdk/package.json

RUN pnpm install --frozen-lockfile

# 再拷贝源码（.dockerignore 已排除 node_modules 与 dist，不会覆盖已安装的依赖链接）
COPY apps/web ./apps/web
COPY packages/agent-sdk ./packages/agent-sdk

RUN pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build

FROM node:24-bookworm-slim AS runtime

WORKDIR /app

ENV NODE_ENV=production \
    PORT=5173 \
    BACKEND_URL=http://backend:8000

COPY --from=build /app/apps/web/dist ./dist
COPY apps/web/server.mjs ./server.mjs

# 宿主源码文件权限可能为 0600：Docker COPY 会保留该权限，而 runtime 以非 root 的 node
# 用户运行。显式把入口与静态产物设为世界可读（目录保持可进入），避免 EACCES。
RUN chmod 0644 /app/server.mjs && chmod -R a+rX /app/dist

USER node

EXPOSE 5173

CMD ["node", "/app/server.mjs"]
