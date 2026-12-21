# 苍擎统一镜像（W10）：gateway / product / scheduler 共用，入口参数区分组件。
#
# 构建上下文 = 仓库根（见 docker-compose.yml 的 build.context: ../..）。
# - 运行时：products/cangqing/service（Python 包 cangqing_product，含 W8 runtime）
# - Core：packages/core（Python 包 cangqing_core）
# - 控制台：products/cangqing/console（多阶段 pnpm build，产物供 gateway 托管）
FROM node:22-slim AS console-build

RUN npm install -g pnpm@12.18.0
WORKDIR /src
COPY products/cangqing/console/package.json products/cangqing/console/pnpm-lock.yaml products/cangqing/console/pnpm-workspace.yaml ./products/cangqing/console/
COPY packages/ui-core ./packages/ui-core
WORKDIR /src/products/cangqing/console
RUN pnpm install --frozen-lockfile
COPY products/cangqing/console ./
RUN pnpm build


# 企微 Node MCP 工具集（docs/85 §23）：构建 vendor 裁剪版工具并裁剪为生产依赖
FROM node:22-slim AS wecom-plugin-build

WORKDIR /plugin
COPY products/cangqing/vendor/wecom-openclaw-plugin/package.json products/cangqing/vendor/wecom-openclaw-plugin/yarn.lock ./
RUN yarn install --frozen-lockfile
COPY products/cangqing/vendor/wecom-openclaw-plugin/tsconfig.json products/cangqing/vendor/wecom-openclaw-plugin/tsconfig.service.json ./
COPY products/cangqing/vendor/wecom-openclaw-plugin/src/service ./src/service
RUN yarn build:service && yarn install --production --frozen-lockfile


FROM python:3.13-slim

ARG PIP_INDEX_URL=https://pypi.org/simple
WORKDIR /app
# 系统依赖：libpq5（psycopg）+ cairo/pango（技能用 cairosvg 把 SVG 转 PNG）+ libstdc++6（Node 运行时）
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 libcairo2 libpango-1.0-0 libpangocairo-1.0-0 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
# 技能执行：容器内调宿主 docker（运行时挂 /var/run/docker.sock）
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
COPY packages/core /app/packages/core
COPY products/cangqing/service /app/products/cangqing/service
# 知识库离线嵌入模型（docs/86）：all-MiniLM-L6-v2 ONNX，随镜像分发，零网络下载
COPY products/cangqing/deploy/models /app/models
# 本地可信技能（local-trusted）在本进程内跑脚本，绘图/矢量转换依赖装进运行时：
#   matplotlib/schemdraw → 电路图与教材配图；cairosvg → SVG 转 PNG
RUN pip install --no-cache-dir --index-url "$PIP_INDEX_URL" --timeout 60 --retries 3 \
    /app/packages/core /app/products/cangqing/service \
    "matplotlib>=3.8" "schemdraw>=0.19" "cairosvg>=2.7"
COPY --from=console-build /src/products/cangqing/console/dist /app/products/cangqing/console/dist
# 内置场景包（控制台「一键上岗」读 examples/packs/<id>）
COPY examples /app/examples
# 企微 MCP 工具集：Node 22 运行时 + vendor 构建产物（默认入口 .../vendor/wecom-openclaw-plugin/dist/src/service/tools-stdio.js）
COPY --from=wecom-plugin-build /usr/local/bin/node /usr/local/bin/node
COPY --from=wecom-plugin-build /plugin/package.json /app/products/cangqing/vendor/wecom-openclaw-plugin/package.json
COPY --from=wecom-plugin-build /plugin/dist /app/products/cangqing/vendor/wecom-openclaw-plugin/dist
COPY --from=wecom-plugin-build /plugin/node_modules /app/products/cangqing/vendor/wecom-openclaw-plugin/node_modules

ENV PYTHONPATH=/app/products/cangqing/service \
    CQ_CONSOLE_DIST=/app/products/cangqing/console/dist \
    CQ_KB_MODEL_DIR=/app/models/all-MiniLM-L6-v2/onnx \
    CQ_DB_URL=postgresql://cangqing:cangqing@postgres:5432/cangqing \
    CQ_QDRANT_URL=http://qdrant:6333

# 每容器指定组件：
#   gateway   -> python -m cangqing_product.runtime.services gateway
#   product   -> python -m cangqing_product.bff
#   scheduler -> python -m cangqing_product.runtime.services scheduler
EXPOSE 8000 8004 8101
