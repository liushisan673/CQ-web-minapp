# products/cangqing-web

苍擎智能体平台 · 消费端 Web 工程（豆包式网页版）。

> 状态：工程骨架（2026-12-21 按方案 1 逻辑拆分建立）；界面与交互设计待确认，无 mock 数据。

## 边界

- 只调用苍擎产品服务 BFF 的 `/api/*`（`products/cangqing/service`），不直连数据库、不直连 AI Core。
- 可共享 `packages/ui-core`；**不 import** `products/cangqing/console`、`products/erp-shell`、`modules/*`、`platform/*`。
- 与 `products/cangqing/console` 是两个独立前端工程，各自拥有 `package.json`、构建与部署产物。
- 本工程属于“苍擎智能体平台”逻辑边界，AI 层唯一来源仍为根目录 `packages/core`（与 ERP 共用，冻结区）。

## 开发 / 构建

```powershell
cd products/cangqing-web
pnpm install
pnpm dev      # http://127.0.0.1:5176 ，/api 代理到产品服务 BFF（默认 8101）
pnpm build    # tsc --noEmit && vite build
```

环境变量：

| 变量 | 说明 |
|---|---|
| `CQ_PRODUCT_DEV_URL` | dev proxy 目标（默认 `http://127.0.0.1:8101`） |
| `CQ_DEV_USER` / `CQ_DEV_ROLE` / `CQ_DEV_TENANT` | 本机绕过 gateway 直连 BFF 时，由 dev server 模拟网关注入身份（不设置则不注入） |

## 目录

```text
src/
├── App.tsx        当前仅为拆分占位页
├── main.tsx       React 19 + AntD 6 + ConfigProvider（baseTheme）
└── styles.css     仅使用 CSS 变量，单一字体栈
```
