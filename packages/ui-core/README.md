# packages/ui-core

共享前端组件与设计系统（源码包，不单独构建）。

- 苍擎控制台与 ERP Shell 共用；模块 UI 不直接复制这些组件。
- 只放**跨产品通用**能力，不放业务逻辑或业务请求。

## 当前导出

| 导出 | 用途 | 复用证据 |
|---|---|---|
| `WelcomeMark` | 工作区欢迎水印（指针跟随光斑） | 苍擎 ChatPage 3 处 |
| `Markdown` | 统一 GFM 渲染（`components` 可注入代码块皮肤） | ChatPage 4 处 + EmployeesPage 1 处 |
| `baseTheme` / `workspaceTheme()` / `adminTheme()` | AntD 主题 token 与组件密度 | console `main.tsx` 1 处 + `App.tsx` 2 处 |

## 引用方式（当前）

不从 npm 安装，由应用用 Vite alias + tsconfig paths 指向 `packages/ui-core/src`：

```ts
// products/cangqing/console/vite.config.ts
resolve: {
  alias: { '@cangqing/ui-core': fileURLToPath(new URL('../../../packages/ui-core/src', import.meta.url)) },
  dedupe: ['react', 'react-dom', 'antd', '@ant-design/icons'],
}
```

原因：两个前端工程刻意保持独立（各自 `package.json` / lockfile / 构建产物），不建根 pnpm workspace；源码 alias 可保证 React/AntD 单实例，且不侵入 lockfile。若未来需要独立发布/版本化，再升级为 workspace 或 `file:` 依赖。

## 约束

- 组件只依赖 `react`、`antd`、`react-markdown`、`remark-gfm`（peerDependencies）。
- 不 import `cangqing/`、`products/erp-shell`、`modules/*`。
- 新增组件必须有至少两处真实复用再抽，不做“空组件库先行”。
