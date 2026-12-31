# 知题 AI · 微信小程序端（products/cangqing-miniapp）

> 当前状态：**M0 工程初始化与 M1/M3/M4/M5/M6 已落地**（对话主链路、工作区与回收站、登录与账号安全、积分/会员/充值、消息中心与公告弹窗均已接入真实 BFF 接口；详见 `docs/STATUS.md`）。未就绪能力（未成年模式规则、文稿/组稿等）按阶段显示「暂未开通」，不伪造数据。修改 `.ts` 后需执行 `pnpm typecheck` 与 `pnpm build` 生成同目录 `.js`。

## 技术栈与工程约定

- 微信原生小程序 + TypeScript + WXSS（CSS 变量）+ 自定义组件；不引入多端框架、不引入 UI 框架整包。
- 单一字体栈；所有颜色/圆角/间距/阴影走 `app.wxss` token；组件与页面 WXSS 不写死色值（`app.json` tabBar 静态镜像、`theme.json` 为登记例外）。
- 所有接口只走统一 BFF `/api/*`；不直连数据库 / AI Core；不 import `products/cangqing-web`、`products/cangqing/console`、`modules/*`、`platform/*`。
- 无 mock / 写死业务数据；后端未就绪的入口显示「暂未开通」或隐藏，不伪造成功态。
- 消费端边界：底部 Tab 为 **对话 / 我的**；不展示 MCP、知识库、微信 AI 渠道、智能体广场/选择；不做通用 Diff 审查。

## 在微信开发者工具中查看

1. 打开微信开发者工具，导入项目，目录选择本目录：`products/cangqing-miniapp`。
2. AppID：`project.config.json` 已写入测试账号 `wx179b70874efc8b9a`（可直接使用；如需替换只改此字段，不要把 AppSecret 写入仓库）。
3. 本地设置勾选「不校验合法域名、web-view（业务域名）、TLS 版本以及 HTTPS 证书」（本地接口默认 `http://127.0.0.1:8000`，仅 `develop` 环境）。
4. 基础库建议 `3.6.4`（`project.config.json` 的 `libVersion`，可切换到开发者工具已有版本）。
5. 无需启动后端也可查看初始化界面：首页会显示「未连接本地服务」内联提示与重试，不阻断界面预览；启动本机 gateway 后重试即可显示本地开发身份 / 登录态。
6. 预览页面：
   - **对话（Tab1）**：顶部品牌栏、欢迎区、输入工作台、附件/推理强度占位、过程块占位、认证/连接状态提示。
   - **我的（Tab2）**：资料卡（真实身份或本地开发身份）、外观主题（浅色/深色/跟随系统，本地持久化）、分组入口（年级绑定、未成年模式、会员状态、消费/充值记录、每日签到、我的工作区、文稿/组稿、消息中心、账号与安全、隐私与协议、关于知题 AI）。
   - **登录占位页**：说明登录将在 M4 接入；**404 页**：异常兜底。

## 本地校验

```powershell
cd products/cangqing-miniapp
pnpm install
pnpm typecheck   # tsc --noEmit
pnpm build       # 将 TS 编译为同名 .js（微信开发者工具直接运行生成后的 .js）
```

> 说明：微信开发者工具当前直接运行 `.ts` 同级的编译产物 `.js`（已随本目录提供）；修改 `.ts` 后请重新执行 `pnpm build`（或 `pnpm dev` 监听编译）再在开发者工具中编译。

## 目录结构

```text
products/cangqing-miniapp/
├── app.json / app.ts / app.wxss / theme.json / sitemap.json
├── project.config.json           # 微信开发者工具配置（含测试 AppID）
├── tsconfig.json  package.json
├── config/
│   ├── env.ts                    # 环境接口地址与超时/重连/轮询配置（集中维护）
│   ├── constants.ts              # 页面路径、storage keys、错误文案、推理强度
│   └── agent-ui.ts               # Agent UI 样式基线能力开关（集中配置）
├── api/
│   ├── auth.ts                   # fetchMe（GET /api/auth/me）
│   └── types.ts
├── utils/
│   ├── request.ts                # wx.request 封装、ApiError、幂等键、Bearer 预留
│   ├── sse.ts                    # enableChunked 分帧解析 + abort + 重连骨架
│   ├── store.ts                  # 轻量全局 store
│   ├── auth.ts                   # 身份三态守卫（不伪造登录态）
│   ├── theme.ts                  # 本地主题偏好（cq_mini_theme）
│   ├── nav.ts                    # 自定义导航栏尺寸计算
│   └── format.ts
├── components/
│   ├── nav-bar/                  # 自定义导航栏
│   ├── empty-state/  error-state/  skeleton/
│   └── chat/                     # Agent UI 样式基线壳层
│       ├── chat-header/
│       ├── welcome-panel/
│       ├── chat-composer/
│       └── process-block/
├── pages/
│   ├── home/                     # Tab1 对话首页（居中标题 + 输入框 + 最近对话）
│   ├── mine/                     # Tab2 我的（界面骨架 + 主题切换）
│   ├── login/                    # 登录占位（M4 接入）
│   └── not-found/                # 404
├── pkg-chat/pages/
│   ├── chat/                     # 对话页（发送/SSE 流式/停止/插话/审批确认）
│   └── sessions/                 # 历史对话
├── api/chat.ts                   # 项目/会话/Run/SSE 流与终态校准
└── assets/tabbar/                # tabBar 本地 PNG 图标
```

## 规划与文档

- 小程序总纲：[苍擎消费端小程序设计与实施规划.md](../../docs/CQ-Web-miniapp/minipp/苍擎消费端小程序设计与实施规划.md)（V1.8）
- 阶段索引：[00-阶段总览与索引.md](../../docs/CQ-Web-miniapp/minipp/00-阶段总览与索引.md)（V2.0）
- 阶段文档：[M0-工程基础与设计系统.md](../../docs/CQ-Web-miniapp/minipp/M0-工程基础与设计系统.md)、[M1-对话主链路.md](../../docs/CQ-Web-miniapp/minipp/M1-对话主链路.md)、[M2-教育场景与文稿组稿.md](../../docs/CQ-Web-miniapp/minipp/M2-教育场景与文稿组稿.md)、[M3-工作区与文件.md](../../docs/CQ-Web-miniapp/minipp/M3-工作区与文件.md)、[M4-登录与账号安全.md](../../docs/CQ-Web-miniapp/minipp/M4-登录与账号安全.md)、[M5-积分中心与充值.md](../../docs/CQ-Web-miniapp/minipp/M5-积分中心与充值.md)、[M6-收尾与可选能力.md](../../docs/CQ-Web-miniapp/minipp/M6-收尾与可选能力.md)
- 页面样式基线：[页面样式.md](../../docs/CQ-Web-miniapp/minipp/页面样式.md)

## 当前未实现（后续阶段）

- 未成年模式切换与受限规则（P-01 待产品确认，当前只读占位「暂未开通」）。
- 教育场景「文稿 / 组稿」（M2）页面与入口，当前在「我的」中显示「暂未开通」。
- 真实微信/支付宝支付渠道（资质未就绪，非开发环境仅展示真实渠道，不展示测试替身）。
