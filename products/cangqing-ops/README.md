# products/cangqing-ops

知题 AI · 平台运营管理端（内部管理系统，独立运营身份）。

## 当前实现（运营端重建）

- 已移除从 `products/cangqing/console` 直接迁移的页面与 API；按运营端规划（`docs/CQ-Web-miniapp/ops/`）从零重建前端工程。
- 技术栈：React 19 + TypeScript + Vite 7 + AntD 6，共享 `@cangqing/ui-core` 的 `adminTheme`。
- 已实现 O0 工程基础：
  - 设计 token：`src/styles/tokens.css`（唯一色值来源，浅色/深色变量）、`base.css`、`layout.css`；
  - `AppShell`：232/64px 可折叠侧栏、按 9 个一级展示模块固定顺序分组的菜单（可视化面板 / 用户管理 / 套餐设置 / 智能体管理 / 知识库管理 / 模型管理 / 内容运营 / 文件管理 / 操作审计）、顶栏（面包屑/标题、计费模式徽标、刷新、主题切换、账号菜单）；「个人与系统」保留在顶栏账号菜单，不作为一级业务模块；
  - Hash 路由与守卫：未登录跳登录并回跳、无权限页（显示缺少的权限码）、404、模块未开通页；
  - API 客户端：`credentials: include`（运营会话 Cookie `cq_ops_session`）、错误归一化、401/403/429、`Idempotency-Key`、`AbortSignal`、`ops_reauth_required` 重放；
  - 独立运营鉴权上下文：读取 `GET /api/ops/auth/me`、`GET /api/ops/system/status`；
  - O0 页面：运营登录、工作台、个人与系统、无权限、404；
  - 敏感操作组件族：`ConfirmDangerModal`、`ReasonModal`、`ReauthModal`、`SensitiveAction`、`DiffSummary`。
- 已实现 **内部智能体运营**（`#/agents`、`#/agents/:employeeId`）：复用 kernel 既有员工/技能能力（`cangqing_product/ops_agents.py` 受控转发 `/api/ops/agents*` → `/employees*`）：
  - 智能体列表、直接上传场景包（`.zip` / `.yaml` / `.yml` / `.json`）导入、直接新建轻量智能体、查看详情；
  - 修改能力卡、系统提示词与上岗知识（official 区，下一轮生效）、上岗/下岗；
  - 技能配置：新增/编辑/删除、启用/停用、导入 `.md`/`.zip` 技能、测试、历史版本与回滚。
- 其余 O1–O9 路由为页面骨架（`src/router/routes.tsx`），按 9 个展示模块组织：O1 可视化面板（可视化总览/经营分析）；O2 用户管理（用户列表/用户反馈/未成年人模式）；O3 套餐设置（会员套餐与积分规则/定价/计费规则/支付渠道/模拟器/账户/订单/退款/对账/报表）；O4 智能体管理（内部智能体/能力配置[平台 MCP]；分类标签与路由策略暂不展示）；O5 知识库管理（知识库列表/详情、题库管理、图库与素材、教材版本与课标、教育模板与提示词、内容抽检与质量看板、内容与外部能力配置）；O6 模型管理（模型与供应商）；O7 内容运营（公告管理/隐私与协议/端配置/通知管理/微信渠道/内容与合规）；O8 文件管理（文件概览/水印配置/文件策略）；O9 操作审计（审计中心/运营账号与角色）；页面如实显示「暂未开通」与依赖说明。
- 后端已落地 **O0 独立运营身份**（`cangqing_product/ops.py` + migration `070_ops_identity_rbac`）：`POST /api/ops/auth/login`、`POST /logout`、`GET /me`、`POST /password`、`POST /reauth`、登录设备会话、登录记录、`GET /api/ops/permissions`、`GET /api/ops/system/status`、`GET /api/ops/dashboard/overview`；使用独立 Cookie `cq_ops_session`，不复用租户控制台 `cq_session`。
- 未实现模块不展示 mock 数据或假成功态。

## 本地启动与登录

```powershell
# 1. 启动本地后端（gateway 8000 / product 8101 / scheduler 8004）
& products\cangqing\deploy\scripts\dev_local.ps1 start -Python "d:\project\cangqing-platform\.venv\Scripts\python.exe"

# 2. 创建初始运营账号（无默认弱密码；不传 --password 会生成随机密码并只展示一次）
$env:PYTHONPATH = "d:\project\cangqing-platform;d:\project\cangqing-platform\products\cangqing\service"
$env:CQ_DB_URL = "sqlite:///D:/project/cangqing-platform/.runtime/cangqing/cangqing.db"
d:\project\cangqing-platform\.venv\Scripts\python.exe -m cangqing_product.ops create-admin --username opsadmin --password "<你的密码>" --no-force-change

# 3. 启动前端（5177，/api 代理到产品服务 8101）
cd products\cangqing-ops
pnpm install
pnpm dev
```

- 正常模式：打开 `http://127.0.0.1:5177`，使用上述运营账号登录（独立 `cq_ops_session`，与消费端/租户控制台会话隔离）。
- 本地只读壳预览（显式开关，默认关闭；仅用于核对布局，页面显著标识「本地开发身份 · 只读壳」）：

```powershell
$env:CQ_OPS_DEV_MODE = '1'
pnpm dev
```

- dev 时 `/api` 代理到产品服务 BFF（`CQ_PRODUCT_DEV_URL`，默认 `http://127.0.0.1:8101`）。
- `pnpm build`（`tsc --noEmit && vite build`）。

## 边界

- 只调用 BFF 的 `/api/ops/*` 与 `/api/billing/ops/*`；不调用控制台/租户接口或消费端接口；不直连数据库/Core。
- **不 import** `products/cangqing/console`、`products/cangqing-web`、`products/cangqing-miniapp`、`products/erp-shell`、`modules/*`、`platform/*`；只共享 `packages/ui-core`。
- 需要复用既有能力时，由后端在 `products/cangqing/service` 复用/抽取苍擎领域逻辑并通过运营接口提供，不在前端复制页面或跨工程 import。
- 运营身份与会话独立（`ops_account`/`cq_ops_session`），不共享租户控制台 `cq_session`。
- 样式全部引用 `tokens.css` 变量、全站单一字体栈、类名前缀 `cq-ops-`；无 mock、无写死业务数据。
