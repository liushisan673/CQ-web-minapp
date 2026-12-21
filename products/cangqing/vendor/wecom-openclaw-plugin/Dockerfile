# 仅构建并运行独立企微能力服务（不编译 OpenClaw 插件）
# 构建：docker build -t wecom-capability-service .
# 运行：docker run --env-file .env -p 8787:8787 -v $PWD/data:/app/data wecom-capability-service
FROM node:24-alpine AS build
WORKDIR /app

# 仓库只提交 yarn.lock，package-lock.json 可能在构建机上不存在：
# 有锁文件用 npm ci，没有则退化为 npm install，避免 docker build 直接失败
COPY package*.json ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY tsconfig.json tsconfig.service.json ./
COPY src/service ./src/service
RUN npm run build:service

FROM node:24-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production

COPY package*.json ./
RUN if [ -f package-lock.json ]; then npm ci --omit=dev; else npm install --omit=dev; fi \
  && npm cache clean --force

COPY --from=build /app/dist ./dist
RUN mkdir -p /app/data && chown -R node:node /app/data

USER node
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:'+(process.env.WECOM_SERVICE_PORT||8787)+'/healthz').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "--env-file-if-exists=.env", "dist/src/service/main.js"]
