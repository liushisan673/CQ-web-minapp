# products/cangqing/deploy —— 苍擎部署底座（W10）

设计依据：`docs/73` W7/W10、`docs/STATUS.md` §1.19–1.20。W10 起部署拓扑为
**gateway + product（进程内 kernel/channel/gateway 认证）+ scheduler + postgres + qdrant**，
不再有 8001/8002/8003 容器。

## 目录
```
products/cangqing/deploy/
├── docker-compose.yml        # gateway:8000 / product:8101 / scheduler:8004 + postgres/qdrant
├── Dockerfile                # 多阶段：pnpm 构建控制台 + Python 运行时（镜像单入口多组件）
├── .env.example              # 私有化部署环境变量模板
├── docker/skill-runtime/     # 技能沙箱镜像（cangqing-skill-runtime:latest）
└── scripts/
    ├── dev_local.ps1         # Windows 直连进程启动/停止/巡检
    └── dev_local.sh          # Linux/macOS 对应脚本
```

数据库 migration 在 `products/cangqing/service/migrations/`（PG + sqlite 双版本），
不再位于 deploy 目录。

## 部署形态（两形态同入口同接口）
| 形态 | 适用 | 启动 |
|---|---|---|
| docker compose | 有 docker 的目标环境（私有化交付态） | `docker compose -f products/cangqing/deploy/docker-compose.yml --profile base up -d`（本地模型加 `--profile local-model`） |
| 直连进程 | 本机/无 docker 环境 | `.\products\cangqing\deploy\scripts\dev_local.ps1 start`（`stop` / `status`） |

组件入口：
- gateway：`python -m cangqing_product.runtime.services gateway`
- product：`python -m cangqing_product.bff`（`CQ_RUNTIME_INPROCESS=1`）
- scheduler：`python -m cangqing_product.runtime.services scheduler`

## 关键环境变量
| 变量 | 说明 | 默认 |
|---|---|---|
| `CQ_DB_URL` | `postgresql://...` 或 `sqlite:///...` | compose 内 PG；直连脚本默认 SQLite |
| `CQ_QDRANT_URL` | qdrant 服务地址（设了且客户端可用才走 qdrant） | 空 → 内存向量降级 |
| `CQ_PG_PASSWORD` | compose postgres 密码 | `cangqing` |
| `CQ_GATEWAY_PORT` | gateway 对外端口 | `8000` |
| `CQ_PRODUCT_PORT` | product 对外端口 | `8101` |
| `CQ_PRODUCT_URL` | gateway → product 反代目标 | compose：`http://cangqing-product:8101` |
| `CQ_RUNTIME_INPROCESS` | product 进程内挂载 kernel/channel/gateway 认证 | compose/直连默认 `1`；`0` 回退旧多进程 |
| `CQ_CONSOLE_DIST` | 控制台构建产物目录 | 镜像内 `/app/products/cangqing/console/dist` |
| `CQ_LLM_PROVIDER` | 模型接入：`db`（控制台维护）/ `mock` / `openai_compatible` | `db` |
| `CQ_LICENSE_FILE` / `CQ_LICENSE_PUBLIC_KEY` | License 文件与公钥；compose 挂载到 `/app/license` | 内置 dev license |

> 模型接入细节见 `docs/07-模型接入-nanobot对齐.md`。生产建议只读挂载密钥，不要把 key 打进镜像。

## 控制台
- 镜像构建阶段自动执行 `pnpm install && pnpm build`（多阶段，产物进入 gateway 托管目录）。
- gateway 同源托管：`/` → 控制台 index；`/assets/*` 静态；`/api/*` 反代 product
  （旧 `/api/kernel/*`、`/api/channel/*` 也由 product 承接）。
- 开发态：`cd products/cangqing/console && pnpm dev`（5175，`/api` 代理到 product:8101）。

## 健康检查
- gateway/scheduler/kernel 等 legacy 组件健康端点仍为 `/healthz`；product 为 `/health`。
- 容器内探针：`python -m cangqing_product.runtime.services.probe <component>`；
  product 使用 Python urllib 请求 `/health`。

## 沙箱降级
- postgres → SQLite（stdlib，migration 双版本）；qdrant → 进程内余弦检索适配层。
- 恢复路径：`CQ_DB_URL` 指向真实 PG / `CQ_QDRANT_URL` 指向 qdrant，重跑 init 即切回。
