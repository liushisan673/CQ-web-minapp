import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";

/**
 * 平台级聚合 MCP 工具（自建应用与智能机器人共用）：
 * - `wecom-resource`：资源解析、会话目录与别名；
 * - `wecom-action`：待确认操作的查询、确认与取消；
 * - `wecom-capability`：服务与调用方能力清单。
 *
 * 业务逻辑、scope 校验与审计仍复用 tools.ts / capabilities.ts 中的既有实现，
 * 这里只负责 action 路由与必填参数校验。
 */

type Ctx = { auth: AuthContext };

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
};

export type PlatformBridges = {
  resolve: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  resourceList: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  conversationsList: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  aliasSet: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  aliasList: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  aliasDelete: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  actionList: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  actionMine: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  actionMineStatus: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  actionConfirm: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  actionCancel: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  capabilityGet: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
};

type PlatformActionSpec = {
  bridge: keyof PlatformBridges;
  scope: string;
  required?: string[];
  hint: string;
};

const RESOURCE_ACTIONS: Record<string, PlatformActionSpec> = {
  resolve: {
    bridge: "resolve",
    scope: "公共",
    hint:
      "doc_id/docid、doc_url、keyword/title、alias_type?(chat|user|kf)、alias_name、" +
      "type?(doc|sheet|smartpage|smartsheet|calendar|schedule|meeting|chat|user|kf)、plane?、limit?；" +
      "返回 resource_key、external_id 与内部句柄。日历/日程/会议没有官方「按名查询」接口，" +
      "只给名称时查当前服务的创建台账（source=ledger，日程/会议额外返回 parent_id 日历句柄）",
  },
  conversations_list: {
    bridge: "conversationsList",
    scope: "directory.read",
    hint: "kind?(user|chat|kf)、channel?(app|wecom_bot|wecom_kf)、keyword?、limit?、offset?",
  },
  list: {
    bridge: "resourceList",
    scope: "directory.read",
    hint:
      "plane?(app|bot)、type?、parent_id?、keyword?、caller?(me|all，默认 me)、limit?（1-200）、offset?；" +
      "列出本服务创建过的资源（自建应用与智能机器人两个平面：日历/日程/会议/会议室预定/文档/智能表格/邮件群组/公共邮箱/待办），" +
      "caller=all 需要 admin.manage",
  },
  alias_set: {
    bridge: "aliasSet",
    scope: "admin.manage",
    required: ["alias_type", "external_id", "display_name"],
    hint: "alias_type(chat|user|kf)、external_id、display_name",
  },
  alias_list: {
    bridge: "aliasList",
    scope: "directory.read",
    hint: "alias_type?(chat|user|kf)、limit?",
  },
  alias_delete: {
    bridge: "aliasDelete",
    scope: "admin.manage",
    required: ["id"],
    hint: "id，来自 alias_list",
  },
};

const ACTION_ACTIONS: Record<string, PlatformActionSpec> = {
  list: {
    bridge: "actionList",
    scope: "admin.manage",
    hint: "status?(PENDING|ALL)、limit?；列出待确认操作",
  },
  mine: {
    bridge: "actionMine",
    scope: "action.read",
    hint: "status?(PENDING|ALL)、limit?；查看当前调用方自己创建的操作",
  },
  mine_status: {
    bridge: "actionMineStatus",
    scope: "action.read",
    required: ["action_id"],
    hint: "action_id；查询当前调用方自己创建的单个操作",
  },
  confirm: {
    bridge: "actionConfirm",
    scope: "admin.manage",
    required: ["action_id"],
    hint: "action_id；确认并执行待确认操作",
  },
  cancel: {
    bridge: "actionCancel",
    scope: "admin.manage",
    required: ["action_id"],
    hint: "action_id；取消待确认操作",
  },
};

const CAPABILITY_ACTIONS: Record<string, PlatformActionSpec> = {
  get: {
    bridge: "capabilityGet",
    scope: "公共",
    hint: "无需参数；返回通道可用性、调用方 scope 与未启用原因",
  },
};

export function createPlatformCategoryTools(bridges: PlatformBridges): ToolDefinition[] {
  return [
    createCategoryTool(bridges, {
      name: "wecom-resource",
      intro:
        "企业微信平台级资源工具：把文档链接、docid、标题、群名、姓名或客服名解析成稳定的 resource_key，" +
        "并管理会话目录与别名映射。自建应用与智能机器人共用。用 action 选择动作，参数放 payload。",
      actions: RESOURCE_ACTIONS,
    }),
    createCategoryTool(bridges, {
      name: "wecom-action",
      intro:
        "企业微信平台级待确认操作：查询、确认或取消高风险操作（如 L2 群发、批量写入）。" +
        "自建应用与智能机器人共用。用 action 选择动作，参数放 payload。",
      actions: ACTION_ACTIONS,
    }),
    createCategoryTool(bridges, {
      name: "wecom-capability",
      intro:
        "企业微信平台级能力清单：查询各通道是否可用、未启用原因以及当前调用方是否具备对应权限。" +
        "任意已认证调用方均可调用。用 action 选择动作，参数放 payload。",
      actions: CAPABILITY_ACTIONS,
    }),
  ];
}

function createCategoryTool(
  bridges: PlatformBridges,
  config: { name: string; intro: string; actions: Record<string, PlatformActionSpec> },
): ToolDefinition {
  return {
    name: config.name,
    description: buildDescription(config.intro, config.actions),
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        action: {
          type: "string",
          enum: Object.keys(config.actions),
          description: "要执行的平台动作",
        },
        payload: {
          type: "object",
          additionalProperties: true,
          description: "按动作说明传参；字段名见各 action 说明",
        },
      },
      required: ["action"],
    },
    handler: async (rawArgs, ctx) => {
      const args = asRecord(rawArgs);
      const action = String(args.action ?? "").trim();
      const spec = config.actions[action];
      if (!spec) {
        throw new ServiceError(
          "INVALID_REQUEST",
          `不支持的 action：${action || "(空)"}；可选：${Object.keys(config.actions).join(" / ")}`,
        );
      }
      const payload = { ...asRecord(args.payload ?? {}) };
      validateRequired(action, spec, payload);
      return bridges[spec.bridge](payload, ctx);
    },
  };
}

function buildDescription(
  intro: string,
  actions: Record<string, PlatformActionSpec>,
): string {
  const lines = Object.entries(actions).map(
    ([action, spec]) => `- ${action} [${spec.scope}]：${spec.hint}`,
  );
  return `${intro}\n\n可选 action：\n${lines.join("\n")}`;
}

function validateRequired(
  action: string,
  spec: PlatformActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required ?? []) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new ServiceError("INVALID_REQUEST", "payload 必须是对象");
  }
  return value as Record<string, unknown>;
}
