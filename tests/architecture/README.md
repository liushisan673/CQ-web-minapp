# tests/architecture

架构边界回归测试。

- `packages/core` 不得 import `cangqing`、`cangqing_product`、`products/`（AI Core 只提供契约运行时）
- `products/` 不得重新引入旧 legacy `cangqing` 包；三端只通过 BFF HTTP 接口使用后端
- 前端工程 `products/cangqing-web`、`products/cangqing-miniapp`、`products/cangqing-ops` 只允许引用自身源码与 `packages/ui-core`，不得相对 import `products/cangqing/console` 或其他前端工程

建议用 import-linter 或 pytest 扫描 import 图，进 CI。
