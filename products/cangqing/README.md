# products/cangqing

苍擎智能体平台核心工程（后端产品服务 + 运行时 + 管理控制台 + 部署）。

## 工程组成（2026-12-21 从 CQ 拆分入本仓库）

“苍擎智能体平台”在本独立仓库内由以下部分组成（三端共享同一后端与 AI 层）：

| 组成 | 位置 | 说明 |
|---|---|---|
| AI Core（共享冻结层） | `packages/core` + `contracts/openapi/core.yaml` | 与 CQ 的 ERP 共用同一冻结契约；本仓库开发阶段不修改，确需变更先改契约并与 CQ 同步 |
| 产品服务 + Agent 运行时 | 本目录 `service/` | BFF + 进程内 runtime（kernel/渠道/技能/知识/团队/审计）+ migrations |
| 管理控制台 | 本目录 `console/` | 运营/管理端 React 应用（端口 5175） |
| 部署与资产 | 本目录 `deploy/`、`vendor/`、根 `examples/packs` | Dockerfile/compose、企微插件、内置场景包、离线嵌入模型 |
| 共享前端组件 | `packages/ui-core` | 仅被苍擎前端使用 |
| 消费端网页版（豆包式） | `products/cangqing-web` | 新建独立前端工程（端口 5176），只调 `/api/*` |
| 小程序端 | `products/cangqing-miniapp` | 工程占位，技术选型待设计规划确认 |
| 平台运营后台 | `products/cangqing-ops` | 工程骨架（端口 5177）：跨租户运营，独立入口/身份；智能体运营、端配置（网页/小程序）、计费运营等；与租户控制台 `console/` 分离 |

边界：三端（`cangqing-web` / `cangqing-miniapp` / `cangqing-ops`）与 `console` 为相互独立的前端工程，只共享 `packages/ui-core`，都只通过产品服务 BFF 的 HTTP 接口工作，不直连数据库/Core；`packages/core` 不 import 产品层。详见 `docs/62-目标仓库目录结构.md`、`docs/83-苍擎项目结构与开发上手.md`。

## 运行

- 旧 `cangqing/` 已于 W10 删除（回滚 tag `legacy-cangqing-2026-12-09`）；当前唯一后端形态为 `service/`。
- 启动脚本：`products/cangqing/deploy/scripts/dev_local.ps1 start`；建表：`python -m cangqing_product.runtime.storage.cli init`。
- 端口：gateway 8000、产品服务 8101、scheduler 8004、AI Core 8100、管理控制台 dev 5175、消费端 Web dev 5176。

## Core HTTP 客户端

`service/` 提供不依赖 Core 内部模块的异步客户端：

```powershell
pip install -e "./products/cangqing/service[test]"
python -m pytest products/cangqing/service/tests -q
```

- `CoreTokenIssuer`：为服务间调用签发短期 HS256 JWT；
- `tenant_uuid`：旧键 `default` 固定映射到开发全局租户 UUID，其他产品键走显式映射；
- `CoreClient`：创建/查询/取消/恢复运行、产物查询和 SSE 事件解码；
- 错误统一转换为 `CoreAPIError`，保留 HTTP 状态、Core 错误码和 request id。
