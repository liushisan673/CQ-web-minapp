# products/cangqing-miniapp

苍擎智能体平台 · 小程序端产品工程（占位）。

> 状态：仅建立工程目录与边界说明（2026-12-21 按方案 1 逻辑拆分）；规划已完成并拆分阶段文件，待技术栈等拍板后按 M0 初始化，当前不放业务代码，不虚构 mock 数据。
>
> 规划文档（权威）：`docs/CQ-Web-miniapp/minipp/`（总纲 + 阶段总览 + M0–M6 阶段文件）与《苍擎消费端整体规划》V2.4；产品口径以《苍擎消费端整体规划》与阶段文件为准（固定单租户原则已定、具体取值待确认，前端不传租户参数；工作区按用户个人的个人私有工作区并按 `user_id` 隔离；知识库为租户级只读；小程序不做 Diff/变更审查）。

## 边界

- 作为独立前端工程存在，只通过产品服务 BFF 的 `/api/*` 使用苍擎平台能力，不直接依赖后端 Python 包或数据库。
- 可共享 `packages/ui-core` 中与小程序兼容的纯逻辑/常量；**不 import** `products/cangqing/console`、`products/cangqing-web`、`products/erp-shell`、`modules/*`、`platform/*`。
- 与网页版共享同一套平台后端与 AI 层（`products/cangqing/service` + `packages/core`），不复制后端代码。
- 固定单租户（`CQ_PRODUCT_TENANT`，具体取值待确认、参数化）：Web 与小程序共用账号体系（手机号 + 微信，同一 `user_id`）；**工作区按用户个人的个人私有工作区（按 `user_id` 隔离，同一 `user_id` 与 Web 共用）**；知识库为租户级只读（运营后台上线前配置，前端无上传/删除/重建入口）。

## 待定项（设计规划阶段拍板）

1. 小程序技术栈与目标平台（推荐微信原生 + TypeScript；是否多端待拍板，见规划总纲 §11 D1）。
2. 登录方式已规划：`wx.login` → `/api/auth/miniapp/session` + 手机 OTP 绑定（`第三方身份认证与微信集成登录.md` V1.5，依赖 migration `069`），待后端落地后联调。
3. 页面范围与接口契约见阶段文件 [00-阶段总览与索引.md](../../docs/CQ-Web-miniapp/minipp/00-阶段总览与索引.md) 及 M0–M6。
