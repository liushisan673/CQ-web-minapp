import { ServiceError } from "./errors.js";
import type { SetupPatch, SetupService } from "./setup.js";
import type { ToolDefinition } from "./tools.js";

/**
 * 首次接入配置工具。
 *
 * 与 `wecom-capability` 不同，这里直接读写配置：status 返回可视化所需的字段清单
 * （secret 只回显掩码），save 写入后立即热生效，无需改 .env 或重启进程。
 * 需要 admin.manage；首次接入时用启动日志里的一次性 setup 码兑换到的 owner 令牌调用。
 */

const ACTIONS = ["status", "save", "test", "reset", "revoke_owner"] as const;
type Action = (typeof ACTIONS)[number];

const ACTION_HINTS: Record<Action, string> = {
  status: "无需参数；返回当前配置（secret 掩码）、通道可用性、回调地址与下一步操作",
  save: "fields 为要写入的配置项对象，key 见 status 的 fields[].key；空字符串表示删除该覆盖并回落到 env",
  test: "可选 fields；用传入值（未保存）或当前配置探测 gettoken / agent_get，用于保存前校验",
  reset: "无需参数；清空本服务写入的全部配置覆盖（保留引导 owner）",
  revoke_owner: "无需参数；吊销首次引导 owner，要求已存在另一个具备 admin.manage 的调用方",
};

export function createSetupTools(setup: SetupService): ToolDefinition[] {
  return [
    {
      name: "wecom-setup",
      description:
        "企业微信能力服务首次接入配置：查看/填写企业 ID、自建应用、智能机器人、微信客服、机器人 apikey、入站策略与调用方凭据。" +
        "首次接入没有 .env 企业配置时，用启动日志打印的一次性 setup 码访问 /setup 向导页，或直接用 owner 令牌调用本工具。" +
        "配置保存后立即生效，不需要重启进程。\n\n可选 action：\n" +
        ACTIONS.map((action) => `- ${action} [admin.manage]：${ACTION_HINTS[action]}`).join("\n"),
      scope: "admin.manage",
      inputSchema: {
        type: "object",
        additionalProperties: false,
        properties: {
          action: { type: "string", enum: [...ACTIONS], description: "要执行的配置动作" },
          fields: {
            type: "object",
            additionalProperties: true,
            description: "save / test 使用的配置项，字段名见 status 返回的 groups[].fields[].key",
          },
        },
        required: ["action"],
      },
      handler: async (rawArgs, ctx) => {
        const args = (rawArgs ?? {}) as Record<string, unknown>;
        const action = String(args.action ?? "").trim() as Action;
        if (!ACTIONS.includes(action)) {
          throw new ServiceError(
            "INVALID_REQUEST",
            `不支持的 action：${action || "(空)"}；可选：${ACTIONS.join(" / ")}`,
          );
        }
        const fields = readFields(args.fields);
        switch (action) {
          case "status":
            return setup.status();
          case "save":
            if (Object.keys(fields).length === 0) {
              throw new ServiceError("INVALID_REQUEST", "save 需要 fields，至少包含一个配置项");
            }
            return setup.save(fields, ctx.auth.callerId);
          case "test":
            return setup.test(fields);
          case "reset":
            return setup.reset(ctx.auth.callerId);
          case "revoke_owner":
            return setup.revokeOwner(ctx.auth.callerId);
        }
      },
    },
  ];
}

function readFields(value: unknown): SetupPatch {
  if (value === undefined || value === null) return {};
  if (typeof value !== "object" || Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", "fields 必须是对象");
  }
  return value as SetupPatch;
}
