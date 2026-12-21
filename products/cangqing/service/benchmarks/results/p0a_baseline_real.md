# P0-A 基线报告（自动生成）

- 生成时间：2026-12-18T11:40:30+0800
- 模型模式：real / `deepseek-flash`
- DB：sqlite(temp file)
- 耗时：126.33s

## 指标口径

- First Model Delta：模型请求发出 → 首个模型 delta（含隐藏思考）
- User-visible TTFT：BFF `/api/runs` 入口 → 客户端 SSE 首个可见 `model_delta`
- Total Latency：BFF `/api/runs` 入口 → 客户端收到 `run_finished` 且终态持久化完成

## 场景结果

| 场景 | 温度 | n | 完成 | 失败 | 取消 | User-visible TTFT P50/P95 (ms) | First Model Delta P50/P95 (ms) | Total Latency P50/P95 (ms) | runtime_prepare P50/P95 (ms) | prompt_tokens P50 |
|---|---|---:|---:|---:|---:|---|---|---|---|---|
| 1 普通问候（不需要工具） | cold | 1 | 1 | 0 | 0 | 3936.194/3936.194 | 598.584/598.584 | 3936.305/3936.305 | 2688.549/2688.549 | 1592.0 |
| 1 普通问候（不需要工具） | warm | 3 | 3 | 0 | 0 | 652.188/775.153 | 353.542/567.414 | 652.264/775.174 | 51.76/71.994 | 1679.0 |
| 2 普通知识问答（不调用外部工具） | cold | 1 | 1 | 0 | 0 | 1390.459/1390.459 | 315.566/315.566 | 1390.781/1390.781 | 78.869/78.869 | 1600.0 |
| 2 普通知识问答（不调用外部工具） | warm | 3 | 3 | 0 | 0 | 1783.093/4335.404 | 1318.722/3847.358 | 1783.399/4335.695 | 53.833/55.713 | 1858.0 |
| 3 单个内部工具调用（kb.search） | cold | 1 | 0 | 1 | 0 | - | - | - | - | 0 |
| 3 单个内部工具调用（kb.search） | warm | 3 | 0 | 3 | 0 | - | - | - | - | 0 |
| 4 企业微信单个只读工具调用 | - | - | - | - | - | skipped: wecom_credentials_not_configured | - | - | - | - |
| 5 企业微信多工具组合调用（含多轮回环） | - | - | - | - | - | skipped: wecom_credentials_not_configured | - | - | - | - |
| 6 多外部平台环境只调用一个平台 | cold | 1 | 0 | 1 | 0 | - | - | - | - | 0 |
| 6 多外部平台环境只调用一个平台 | warm | 3 | 0 | 3 | 0 | - | - | - | - | 0 |
| 7 复杂任务需要任务规划（≥2 成员/多阶段） | cold | 1 | 1 | 0 | 0 | 16019.006/16019.006 | 500.978/500.978 | 16021.298/16021.298 | 1764.492/1764.492 | 11912.0 |
| 7 复杂任务需要任务规划（≥2 成员/多阶段） | warm | 3 | 3 | 0 | 0 | 5789.83/8036.522 | 329.198/433.62 | 5791.475/8038.873 | 1931.884/3198.411 | 13426.0 |
| 8 长会话问答（>40 条消息历史） | cold | 1 | 1 | 0 | 0 | 1990.938/1990.938 | 228.989/228.989 | 1991.106/1991.106 | 56.808/56.808 | 1902.0 |
| 8 长会话问答（>40 条消息历史） | warm | 3 | 3 | 0 | 0 | 7425.739/8550.18 | 516.145/540.44 | 7425.842/8550.326 | 46.52/49.767 | 2146.0 |
| 9 需要知识库检索的问答（首次 + 热检索） | cold | 1 | 0 | 1 | 0 | - | - | - | - | 0 |
| 9 需要知识库检索的问答（首次 + 热检索） | warm | 3 | 0 | 3 | 0 | - | - | - | - | 0 |
| 10 多用户/多会话并发执行（共享常驻连接器） | cold | 1 | 1 | 0 | 0 | 2454.363/2454.363 | 2097.152/2097.152 | 2454.401/2454.401 | 71.524/71.524 | 1589.0 |
| 10 多用户/多会话并发执行（共享常驻连接器） | warm | 9 | 9 | 0 | 0 | 760.595/1173.333 | 321.292/617.91 | 760.715/1173.452 | 113.305/120.562 | 1668.0 |

## 失败/取消样本

- 场景 3 cold: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: e978e628-6dcd-4c57-881f-c25be6dc1acc)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 3 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: 348ed1dd-9c6d-43de-afe3-8d13940c6b75)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 3 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: eb31ac36-7d8e-42ad-a4e1-dd9c4f811039)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 3 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: c8f6e667-0bb3-4ab9-9e34-c05163677ff9)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 6 cold: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: f954a748-fcaf-4e17-95b7-464043ae830a)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 6 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: 89dfa9a0-8257-49a0-86bf-24bd23d4121d)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 6 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: 12628561-551b-422f-9a78-042218cb2801)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 6 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: e811c7b7-f43a-4b8f-b7e8-2243e44e7abb)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 9 cold: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: 216579e0-edd2-402e-83f4-a9003c8747a1)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 9 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: 6d39d90b-acee-48b0-87df-1f277bde048b)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 9 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: 48c4732f-6ba8-4de3-8f2f-001a2ec2bc6f)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}
- 场景 9 warm: status=failed error=RuntimeError: 模型接口返回 400：{"error":{"message":"The `reasoning_content` in the thinking mode must be passed back to the API. (request_id: 75ffa4a0-4399-45fe-ba54-3c111e9bfe83)","type":"invalid_request_error","param":null,"code":"invalid_request_error"}}

## 说明

- real 模式使用真实 OpenAI 兼容模型；工具类场景首轮为脚本化 tool_call，最终回复由真实模型生成
- 场景 4/5 企微需要真实凭据与工具参数夹具，P0-A 基线中标注 skipped，不编造指标
- 历史值（1284ms/3477ms/4256ms 等）为混合口径参考，未混入本报告统计
