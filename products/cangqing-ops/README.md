# products/cangqing-ops

苍擎智能体平台 · 平台运营后台（跨租户运营）。

> 状态：工程骨架（2026-12-21 建立）；页面与接口设计待规划确认，无 mock 数据。

## 为什么需要它（三类后台/控制台的分工）

| 工程 | 面向谁 | 职责 | 现状 |
|---|---|---|---|
| `products/cangqing/console` | 租户内管理员/成员 | 已有管理控制台：员工/智能体、技能、知识库、模型、渠道、连接器、治理、租户/角色等配置 | ✅ 已有，继续复用与扩展 |
| `products/cangqing-ops`（本工程） | 平台运营（跨租户） | 平台级配置与运营：智能体运营（上架/分类/推荐）、端配置（网页版/小程序）、套餐与积分计费运营、跨租户审计/对账等 | 仅骨架 |
| `products/cangqing-web` / `products/cangqing-miniapp` | C 端用户 | 豆包式网页版与小程序端消费界面，只读取平台配置与能力 | 骨架 / 占位 |

结论：**网页端与小程序端不需要各自单独的后台**；智能体基础配置短期直接复用现有租户控制台（员工/技能/知识/模型接口），消费端差异化的“运营配置”由本独立运营后台承担。平台运营与租户控制台必须分离（`docs/89` D11）：独立入口、独立运营身份与会话，不共享租户 Cookie，服务端双重校验（运营身份 + 权限码），不能只靠前端隐藏菜单。

## 边界

- 只通过产品服务 BFF 接口工作（规划 `/api/ops/*`、`/api/billing/ops/*`）；**不新建微服务**，后端路由后续落在 `products/cangqing/service`。
- **不 import** `products/cangqing/console`、`products/cangqing-web`、`products/cangqing-miniapp`、`products/erp-shell`、`modules/*`、`platform/*`；只能共享 `packages/ui-core`。
- 与 ERP 管理端（`docs/管理端-admin/设计.md` 规划的 `products/erp-admin`）是两个独立运营端，不共用工程与身份。
- 不复制 AI 层：AI Core 唯一来源仍为根目录 `packages/core`。

## 待设计规划确认的模块（暂不实现）

1. 智能体运营：上架/下架、分类标签、推荐位/排序、展示信息（名称/简介/头像/开场白）。
2. 端配置：网页版与小程序端开关、首页推荐、快捷入口、公告与提示语。
3. 平台计费运营（对齐 `docs/89` §11）：积分规则、模型倍率、套餐商品、支付渠道、订单/退款/对账、模拟器。
4. 内容与合规：会话/内容审核、用户反馈、异常消费。
5. 跨租户审计与运营账号/权限管理。

## 开发 / 构建

```powershell
cd products/cangqing-ops
pnpm install
pnpm dev      # http://127.0.0.1:5177 ，/api 代理到产品服务 BFF（默认 8101）
pnpm build    # tsc --noEmit && vite build
```

环境变量：`CQ_PRODUCT_DEV_URL`（dev proxy 目标，默认 `http://127.0.0.1:8101`）。运营身份鉴权待后端接口就绪后接入，前端不持有租户控制台会话。
