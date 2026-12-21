# 当前状态（docs/STATUS.md）

> 最后核对：2026-12-21 ｜ 本文件是仓库唯一当前状态入口

## 0. 一句话

本仓库为从 CQ 拆出的**苍擎智能体平台**新仓库（全新快照初始提交），包含统一后端 + AI Core（冻结）+ 管理控制台 + 三端前端骨架；三端设计规划（`docs/CQ-Web-miniapp/`）处于**规划未开工**，代码实现待按 `02-苍擎三端开发阶段拆分与依赖计划.md` 推进。

## 1. 基线

| 项 | 状态 |
|---|---|
| 拆分日期 | 2026-12-21；来源 CQ 分支 `feat/cangqing-consumer-platform`（commit `42bea28` 为拆分快照） |
| 迁移版本 | `CURRENT_VERSION = "068"`（PG + SQLite 双份，`products/cangqing/service/migrations/`） |
| 后端 | `products/cangqing/service`（BFF + 进程内 runtime）；`products/cangqing/console`（租户管理控制台） |
| AI Core | `packages/core`（`cangqing_core`，冻结，不修改）+ `contracts/openapi/core.yaml` |
| 共享前端 | `packages/ui-core` |
| 三端骨架 | `products/cangqing-web`（占位）、`products/cangqing-miniapp`（README 占位）、`products/cangqing-ops`（占位） |
| 设计文档 | `docs/CQ-Web-miniapp/`（整体规划、01 数据模型、02 阶段计划、Web/小程序/运营端、身份、计费） |
| 未开工 | 后端 B0–B6；Web P0–P6；小程序 M0–M6；运营 O0–O6 |

## 2. 边界提醒

- 不修改 `packages/core` 与 `contracts/openapi/core.yaml`；确需变更走契约评审并与 CQ 同步。
- 三端只通过 BFF 接口使用后端；运营后台独立身份/入口，不与租户控制台共享会话。
- 新增迁移必须 PG + SQLite 双份并更新 `runtime/storage/db.py`。
