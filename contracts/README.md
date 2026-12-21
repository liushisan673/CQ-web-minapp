# contracts

语言中立的契约目录，不含实现代码。

```text
contracts/
└─ openapi/
   └─ core.yaml    # AI Core API（HTTP/JSON + SSE）唯一契约
```

## 规则

- `openapi/core.yaml` 是 AI Core 的唯一来源；`packages/core` 实现与契约测试以此为准。
- 本仓库开发阶段不修改 Core 契约；确需变更需先改契约并与 CQ 仓库同步。
- 破坏性变更走新版本；新增可选字段保持向后兼容。
