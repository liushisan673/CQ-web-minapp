# 当前状态（docs/STATUS.md）

> 最后核对：2026-12-23（B0-0 仓库源码跟踪整改已完成并暂存待提交；规划基线 V1.0 已冻结；代码/迁移基线仍为 2026-12-21 的 migration 068，未改业务代码/Core/部署） ｜ 本文件是仓库唯一当前状态入口

## 0. 一句话

本仓库为从 CQ 拆出的**苍擎智能体平台**新仓库（全新快照初始提交），包含统一后端 + AI Core（冻结）+ 管理控制台 + 三端前端骨架；三端设计规划（`docs/CQ-Web-miniapp/`）处于**规划未开工**，代码实现待按 `02-苍擎三端开发阶段拆分与依赖计划.md` 推进。

## 1. 基线

| 项 | 状态 |
|---|---|
| 拆分日期 | 2026-12-21；来源 CQ 分支 `feat/cangqing-consumer-platform`（commit `42bea28` 为拆分快照） |
| 迁移版本 | `CURRENT_VERSION = "068"`（PG + SQLite 双份，`products/cangqing/service/migrations/`） |
| 后端 | `products/cangqing/service`（BFF + 进程内 runtime）；`products/cangqing/console`（租户管理控制台） |
| AI Core | `packages/core`（`cangqing_core`，默认稳定；三端常规开发不修改，真实性能瓶颈按 [93](93-苍擎CoreAI执行引擎性能优化与架构演进专项规划.md) V1.0 触发/归因/契约评审后独立优化）+ `contracts/openapi/core.yaml` |
| 共享前端 | `packages/ui-core` |
| 三端骨架 | `products/cangqing-web`（占位）、`products/cangqing-miniapp`（README 占位）、`products/cangqing-ops`（占位） |
| 规划基线 | **V1.0 规划基线已冻结（有条件通过冻结，2026-12-23）**：入口 [苍擎 V1.0 规划基线清单.md](苍擎%20V1.0%20规划基线清单.md)；变更按 [CHANGELOG-ARCHITECTURE.md](CHANGELOG-ARCHITECTURE.md)；验收见 [冻结与 B0 收口验收报告](苍擎消费端%20V1.0%20规划基线冻结与%20B0%20收口验收报告.md)。条件：① **B0-0 仓库源码跟踪整改已完成（2026-12-23，暂存待提交）**：原 `.gitignore` 第 24 行未锚定 `runtime/` 误忽略 `cangqing_product/runtime/**` 210 个源码文件，现改为锚定 `/runtime/`（现 `.gitignore` 第 24–26 行），210 个 runtime 源码文件已纳入 Git 暂存，并从 CQ 恢复 `.dockerignore` 与 `.github/workflows/ci.yml`；B0 其余（基线落地/契约规范等）尚未完成，三端仍规划未开工；② D 类产品/法务/外部决定在对应模块上线前确认。 |
| 设计文档 | `docs/CQ-Web-miniapp/`（整体规划 V2.4、01 数据模型 V2.2、02 阶段计划 V1.4、Web V1.5/小程序 V1.6/运营 V1.5、身份 V1.5、计费 V2.7）+ `docs/91`–`docs/97`（架构/性能/Core/自动路由/MCP/微信渠道/用户运营/设备隐私/基础设施/提示词安全）+ `docs/anothers/` 历史专题；**规划冻结（2026-12-23）仅文档，不代表已实现** |
| 未开工 | 后端 B0–B9（B7-1 适配/B7-2 `background_job`/`cleanup_job` 任务治理/B7-3 安全基线；B8-1 自动路由/B8-2 MCP/B8-3 微信渠道；B9 用户运营/设备隐私）；Web P0–P6；小程序 M0–M6；运营 O0–O6；各新增专项能力均为规划未实现 |
| 仓库源码跟踪（B0-0 已整改，2026-12-23，暂存待提交） | 原 CQ 工作区对比：`cangqing_product` 226/226、`runtime/**` 210/210 逐文件 MD5 一致（缺失 0/差异 0，另有 `packages/core` 19/19、`console` 37/37、`deploy` 14/14、`examples/packs` 53/53 一致）；`.gitignore` 原第 24 行未锚定 `runtime/` 已改为锚定 `/runtime/`（现第 26 行），保留 `/products/cangqing/service/runtime/`（第 29 行）、`/products/cangqing/service/data/`（第 30 行）、`.runtime/` 等运行数据忽略；`git ls-files cangqing_product/runtime` = **210**（与 CQ 已跟踪清单一致），`cangqing_product` 跟踪 226/226；`contracts` 差异 20 个经核对为 ERP 域契约（events/module-manifest/platform.yaml），消费端零引用、不迁入；`git status` 无未跟踪源码（未跟踪项均为 docs）。本轮验证：compileall 通过、关键模块与 runtime 子模块（207 个）导入成功、migration 001–068 连续（PG/SQLite 各 68）、`tests/architecture tests/contracts` 10 passed、`packages/core/tests` 25 passed、service `tests` 563 passed/5 skipped、本地 Clone+暂存索引副本验证通过（210 runtime/配置/入口/迁移/导入/10+25 测试）。**未执行**：提交后的全新 Clone、前端构建、Docker/Compose、`tests_legacy` 全量、真实服务/数据库验证；本轮未提交 Git |

## 2. 边界提醒

- Core 默认稳定：三端常规开发不修改 `packages/core` 与 `contracts/openapi/core.yaml`；确需优化/变更按 [93](93-苍擎CoreAI执行引擎性能优化与架构演进专项规划.md)（V1.0）先触发归因、走契约评审并与 CQ 同步；Core 专项优化不作为三端常规开发前置。
- 三端只通过 BFF 接口使用后端；运营后台独立身份/入口，不与租户控制台共享会话。
- 新增迁移必须 PG + SQLite 双份并更新 `runtime/storage/db.py`。
