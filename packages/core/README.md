# packages/core

AI Core 目标包。

- Agent Runtime、模型网关、Tool Runtime、Memory、Knowledge/RAG
- Policy hooks、Approval 原语、Audit/Trace、Eval
- 对外唯一入口：Core API（OpenAPI + SSE）

从 `cangqing/kernel` 抽取；不得 import `products/`、`modules/` 或旧 `cangqing/`。
