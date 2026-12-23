# AGENTS.md

本项目是**苍擎智能体平台**独立仓库（从 CQ 拆分）。开始前必须先读：

1. `docs/README.md`（文档地图）
2. `docs/STATUS.md`（当前状态与基线）
3. `docs/CQ-Web-miniapp/苍擎消费端整体规划.md`、`docs/CQ-Web-miniapp/01苍擎统一业务规则与数据模型规划.md`、`docs/CQ-Web-miniapp/02-苍擎三端开发阶段拆分与依赖计划.md`
4. 对应端总纲：`docs/CQ-Web-miniapp/Web/`、`minipp/`、`ops/`
5. `docs/83-苍擎项目结构与开发上手.md`

## 当前基线（2026-12-21）

- 仓库由 CQ 拆分迁入：统一后端 `products/cangqing/service` + 管理控制台 `products/cangqing/console` + 三端骨架（`cangqing-web` / `cangqing-miniapp` / `cangqing-ops`）+ `packages/core` + `packages/ui-core` + `contracts/openapi/core.yaml` + `examples/packs`。
- migration `CURRENT_VERSION = "068"`；三端设计规划全部为**规划未开工**，禁止把规划描述为已实现；Core 性能优化按 93 号专项先观测归因，不作为三端开发前置。
- 端口：gateway 8000、产品服务 BFF 8101、scheduler 8004、AI Core 8100；前端 dev：console 5175、web 5176、ops 5177。
- 技术栈：Python 3.13+ / FastAPI；前端 React 19 + Vite 7 + AntD 6。

## 硬边界

- **AI Core 默认稳定、按证据优化**：`packages/core` 与 `contracts/openapi/core.yaml` 与 CQ ERP 共用契约；三端常规开发不修改 Core，只有按 `docs/93-苍擎CoreAI执行引擎性能优化与架构演进专项规划.md`（V1.0）触发归因确认存在 Core 内部性能瓶颈后才独立立项优化，并保持契约兼容、走契约评审并与 CQ 同步；Core 专项优化不作为三端常规开发前置。Core 不得 import `cangqing` / `cangqing_product` / `products`。
- **三端只通过 BFF 接口工作**：`cangqing-web`（`/api/*`）、`cangqing-miniapp`（`/api/*`）、`cangqing-ops`（`/api/ops/*`、`/api/billing/ops/*`）；不直连数据库/Core，不新建微服务（后端路由落在 `products/cangqing/service`）。
- **前端工程相互独立**：`console` / `cangqing-web` / `cangqing-miniapp` / `cangqing-ops` 各自 `package.json`、构建与部署；只共享 `packages/ui-core`，不得相互 import。
- 运营后台与租户控制台分离：独立入口、独立运营身份与会话，不共享租户 Cookie，服务端双重校验，不靠前端隐藏菜单。
- 租户控制台 `products/cangqing/console` 继续维护底层员工/提示词/技能/知识库/模型配置；三端不重复建设。
- 苍擎迁移规则：新增迁移必须 **PG + SQLite 双份**（`products/cangqing/service/migrations/` 与 `migrations/sqlite/`），并更新 `runtime/storage/db.py` 的 `CURRENT_VERSION` 与 `TABLES`。
- 不提交 `.runtime/`、`.env`、真实模型 Key、短信/微信/支付凭据、私钥。
- 前端样式遵循用户偏好：CSS 变量统一维护、单一字体栈、真实后端接口、禁止 mock/写死业务数据；未就绪依赖显示「暂未开通」而非伪造成功。

## 常用命令

```powershell
# Python 测试（需先安装依赖到本仓库 .venv）
python -m pytest packages/core/tests -q
python -m pytest tests/architecture tests/contracts -q
cd products/cangqing/service
python -m pytest tests tests_legacy -q

# 前端构建
cd products/cangqing/console && pnpm build
cd products/cangqing-web && pnpm build
cd products/cangqing-ops && pnpm build

# 本地启动
products/cangqing/deploy/scripts/dev_local.ps1 start
python -m cangqing_product.runtime.storage.cli init   # 在 products/cangqing/service 下
```

## Git

- 一任务一短分支；不直推 `master`、不 force-push；合并/tag 需用户确认。
- 未经用户明确指示，不 commit/push。
- 只提交本仓库相关文件；不把 CQ/ERP 代码或凭据带入本仓库。
