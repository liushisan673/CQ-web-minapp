# 苍擎智能体平台（cangqing-platform）

苍擎智能体平台独立仓库：**一套统一业务后端 + 三个前端入口 + AI Core（冻结层）**。

- 网页版（豆包式消费端）：`products/cangqing-web`
- 微信小程序：`products/cangqing-miniapp`
- 平台运营后台：`products/cangqing-ops`
- 统一产品后端 + Agent 运行时：`products/cangqing/service`
- 租户管理控制台（底层员工/提示词/技能/知识/模型配置，继续复用）：`products/cangqing/console`
- AI Core 契约运行时（冻结，不修改）：`packages/core`
- 共享前端组件：`packages/ui-core`

本仓库于 2026-12-21 从 CQ 单仓按白名单拆出（全新快照初始提交）；ERP 相关代码未迁入。`packages/core` 与 `contracts/openapi/core.yaml` 与 CQ 的 ERP 共用同一冻结契约，本仓库开发阶段不修改 Core；如确需变更，必须先改契约并与 CQ 同步。

## 文档入口

- 文档地图：`docs/README.md`
- 当前状态：`docs/STATUS.md`
- **三端设计规划（总纲 + 数据模型 + 阶段计划 + 端规划）**：`docs/CQ-Web-miniapp/`
  - `苍擎消费端整体规划.md`
  - `01苍擎统一业务规则与数据模型规划.md`
  - `02-苍擎三端开发阶段拆分与依赖计划.md`
  - `Web/`（P0–P6）、`minipp/`（M0–M6）、`ops/`（O0–O6）
  - `第三方身份认证与微信集成登录.md`、`智能体平台积分与用量计费中心实施规划.md`
- 结构与上手：`docs/83-苍擎项目结构与开发上手.md`
- 仓库目录约定：`docs/62-目标仓库目录结构.md`

## 目录结构

```text
packages/
├─ core/                  AI Core 契约运行时（cangqing-core，冻结）
└─ ui-core/               共享 React 组件/主题（@cangqing/ui-core）
contracts/openapi/core.yaml   AI Core 唯一 HTTP/SSE 契约
products/
├─ cangqing/
│  ├─ service/            产品服务 BFF + 运行时（migration PG + SQLite 双份）
│  ├─ console/            租户管理控制台（Vite，端口 5175）
│  ├─ deploy/             Dockerfile / compose / dev_local / 离线模型
│  └─ vendor/             企微 Node MCP 工具集
├─ cangqing-web/          消费端网页版工程骨架（Vite，端口 5176）
├─ cangqing-miniapp/      小程序端工程占位（技术栈待拍板）
└─ cangqing-ops/          平台运营后台工程骨架（Vite，端口 5177）
examples/packs/           内置场景包（控制台「一键上岗」）
docs/                     设计与上手文档
tests/                    架构边界与契约测试
```

## 运行与端口

```powershell
# 建表 + 启动后端（gateway 8000 / product 8101 / scheduler 8004 / Core 8100）
cd products/cangqing/service
python -m cangqing_product.runtime.storage.cli init
.\products\cangqing\deploy\scripts\dev_local.ps1 start

# 前端（各自独立工程，按需启动）
cd products/cangqing/console && pnpm install && pnpm dev   # 5175
cd products/cangqing-web     && pnpm install && pnpm dev   # 5176
cd products/cangqing-ops     && pnpm install && pnpm dev   # 5177
```

开发环境变量与本地中间件见 `docs/61-开发环境准备.md`、`products/cangqing/deploy/.env.example`；凭据与密钥只走环境变量，不提交。

## 测试与构建

```powershell
# Python（建议使用本仓库独立 .venv）
pip install -e "packages/core[test]" -e "products/cangqing/service[test]" pyyaml
python -m pytest packages/core/tests -q
python -m pytest tests/architecture tests/contracts -q
cd products/cangqing/service && python -m pytest tests tests_legacy -q

# 前端
cd products/cangqing/console && pnpm build
cd products/cangqing-web && pnpm build
cd products/cangqing-ops && pnpm build
```

## 当前基线（2026-12-21）

- migration `CURRENT_VERSION = "068"`（PG + SQLite 双份，77 张表）。
- 三端规划（`docs/CQ-Web-miniapp/`）为**未开工**状态：Web P0–P6 / 小程序 M0–M6 / 运营 O0–O6 与后端 B0–B6 均待实施；当前仅工程骨架。
- `packages/core`、`contracts/openapi/core.yaml`、`products/cangqing/service` 为从 CQ 同步的快照。
