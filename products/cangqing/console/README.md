# products/cangqing/console

苍擎控制台前端（从 legacy `cangqing/console` 迁入，W6）。

- 独立 `package.json` / Vite config / `dist` / 部署；
- 只共享 `packages/ui-core` 与 `contracts/`；
- 不 import `products/erp-shell` 或 `modules/*/ui`。

> 苍擎和 ERP 是两个独立前端应用，不共用一个 App、路由或构建产物。

## 开发 / 构建

```powershell
cd products/cangqing/console
pnpm install
pnpm dev      # http://127.0.0.1:5175 ，/api 代理到产品服务 BFF（默认 8101）
pnpm build    # tsc --noEmit && vite build
```

环境变量：

| 变量 | 说明 |
|---|---|
| `CQ_PRODUCT_DEV_URL` | dev proxy 目标（默认 `http://127.0.0.1:8101`） |
| `CQ_DEV_USER` / `CQ_DEV_ROLE` / `CQ_DEV_TENANT` | 本机绕过 gateway 直连 BFF 时，由 dev server 模拟网关注入身份（不设置则不注入） |
| `CQ_PRODUCT_PORT`（后端） | 产品服务端口 |

## API 约定

- 全部走产品服务 `/api/*`（W1–W6 门面）：项目/会话/聊天、员工/技能、知识、模型/能力/员工包、用户/审计、渠道/连接器、调度、license、用量、`/api/runs*`。
- 不再直接使用 `/api/kernel/*`、`/api/channel/*`；旧前缀仅保留为后端兼容别名。
- 生产入口切换（gateway 反代 `/api/*` + 静态目录）属 W7，本阶段不改启动脚本。
