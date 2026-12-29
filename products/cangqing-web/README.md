# products/cangqing-web

知题 AI · Web 网页端（正式客户端）。

## 当前实现

- React 19 + TypeScript + Vite 7 + AntD 6，共享 `@cangqing/ui-core` 的 `Markdown`、`WelcomeMark` 与主题。
- 全局壳（`src/components/AppShell.tsx`）：侧栏顶部仅「新建对话」「新建项目」「搜索」+ 我的空间项目/会话树；底部为「我的」「消费记录」「未成年模式」「我的机器人」「定时任务」「设置」及账户行（主题/退出）；不展示 MCP/智能体/团队/管理后台入口。
- 页面：
  - `LoginPage`：知题 AI 教育品牌；登录/注册（用户名+密码+年级，注册必选年级；首次登录未绑定年级进入 `GradeGate` 必选门）。
  - `ChatPage`：首页新对话与对话页（流式输出、过程块、产物卡、审批确认、停止/插话/重新生成、附件、项目文件抽屉；不传 `employee_id`，后端解析默认执行者；SSE 指数退避重连 + `GET /api/runs/{id}` 校准）。
  - `ProjectPage`：个人工作区项目文件（上传/预览/下载/删除、对话列表、重命名/归档恢复/删除；无成员/Diff/回滚/修订）。
  - `ProfilePage`：个人资料，积分与会员显示「暂未开通」，年级绑定读取/修改真实接口。
  - `BillingPage`：消费记录（账单记录/充值记录/充值入口，全部「暂未开通」）。
  - `MinorModePage`：未成年模式占位入口（开关禁用、显示「暂未开通」，仅小程序设置可切换）。
  - `WechatBotPage`：我的机器人，仅保留微信个人号扫码绑定/解绑/启停（复用现有 `channel-accounts` 微信接口，不展示智能体选择/其他平台/授权/会话列表）。
  - `SchedulesPage`：定时任务只读列表与运行记录（创建/编辑/立即运行暂未开通）。
  - `SettingsPage`：账号信息、登录设备管理（`/api/auth/sessions*`）、主题、关于；其他安全项暂未开通。
- 样式：`src/styles/tokens.css`（全部颜色/间距/圆角/阴影变量，浅色+深色）、`base.css`、`layout.css`、`pages.css`；全站单一字体栈，非 token 样式无硬编码色值。

## 边界

- 只调用产品服务 BFF 的 `/api/*`（`products/cangqing/service`），不直连数据库、不直连 AI Core。
- 可共享 `packages/ui-core`；**不 import** `products/cangqing/console`、`products/cangqing/ops`、`products/cangqing-miniapp`、`products/erp-shell`、`modules/*`、`platform/*`。
- 与 `products/cangqing/console` 是两个独立前端工程，各自拥有 `package.json`、构建与部署产物。
- 不引入 Vue；不修改 AI Core（`packages/core` 默认稳定）。
- 未就绪能力显示「暂未开通」，不使用 mock / 写死业务数据。

## 开发 / 构建

```powershell
cd products/cangqing-web
pnpm install
pnpm dev      # http://127.0.0.1:5176 ，/api 代理默认走控制台网关 8000（真实注册/登录）
pnpm build    # tsc --noEmit && vite build
```

环境变量：

| 变量 | 说明 |
|---|---|
| `CQ_PRODUCT_DEV_URL` | dev proxy 目标；默认逻辑：未设置 `CQ_DEV_USER` 时走网关 `http://127.0.0.1:8000`（Cookie 会话由网关验证后注入身份转发 BFF），设置 `CQ_DEV_USER` 时直连 `http://127.0.0.1:8101` |
| `CQ_DEV_USER` / `CQ_DEV_ROLE` / `CQ_DEV_TENANT` | 免登录开发：由 dev server 模拟网关注入身份（后端需 `CQ_TRUST_GATEWAY_HEADERS=1`）；不设置则走真实注册/登录链路 |

本地真实登录链路（推荐）：

```powershell
$env:CQ_AUTH_ENABLED = '1'
products\cangqing\deploy\scripts\dev_local.ps1 start -Python D:\project\cangqing-platform\.venv\Scripts\python.exe
```

- 注册 = 手机号 + 短信验证码 + 年级（未配置短信服务商 `CQ_SMS_*` 时为 dev 模式，验证码回显在前端提示）；
- 登录 = 手机号验证码（主）或 用户名/手机号 + 密码（兼容既有账号）+ 微信扫码（需 `CQ_WECHAT_WEB_APP_ID/SECRET`，未配置显示「暂未开通」）；
- 后端固定租户（`CQ_CONSUMER_TENANT`，默认 `default`），登录页不展示租户；
- 用户全局标识为 `auth_user.user_id`（uuid4 hex，不对外展示），网页端与小程序共用同一 `user_id` 账号体系。

## 目录

```text
src/
├── App.tsx              路由分发 + 鉴权守卫 + 年级必选门 + 主题
├── main.tsx             React 19 + AntD 6 + ConfigProvider
├── router.ts            轻量 Hash 路由
├── workspace.tsx        个人工作区（项目/会话树）上下文
├── api.ts / types.ts    BFF 客户端（含 SSE 重连）与接口类型
├── ProcessBlock.tsx     执行过程块
├── components/          AppShell / GradeGate / FilePreviewModal
├── pages/               LoginPage / ChatPage / ProjectPage / ProfilePage /
│                        BillingPage / MinorModePage / WechatBotPage /
│                        SchedulesPage / SettingsPage / NotFoundPage
└── styles/              tokens.css / base.css / layout.css / pages.css
```
