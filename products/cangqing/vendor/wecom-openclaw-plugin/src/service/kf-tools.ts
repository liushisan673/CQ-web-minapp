import type { AuthContext } from "./auth.js";
import { ServiceError } from "./errors.js";
import type { KfClient } from "./kf.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 微信客服能力的聚合 MCP 工具，按官方「类」拆成六个：
 * - `chat-kf-account`：客服账号管理（账号列表/增删改、客服账号链接）；
 * - `chat-kf-servicer`：接待人员管理；
 * - `chat-kf-session`：会话分配与消息收发（会话状态、sync_msg、发消息/欢迎语、升级服务）；
 * - `chat-kf-customer`：客户基础信息；
 * - `chat-kf-statistic`：客户数据统计；
 * - `chat-kf-knowledge`：知识库分组与问答。
 *
 * 会话状态查询、发文本/媒体、转接待复用既有内核（幂等、会话建档、审计在桥接层完成），
 * 其余接口按官方路径透传参数。全部动作需要 scope `kf.manage`。
 */

type Ctx = { auth: AuthContext };

export type KfCategoryDeps = {
  store: Store;
  /** 微信客服客户端；未注入时扩展动作返回 KF_UNAVAILABLE */
  kf?: KfClient;
};

/** 复用 tools.ts 中已有的客服内核（幂等、会话建档、审计） */
export type KfBridges = {
  listAccounts: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  getState: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  sendText: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  sendMedia: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
  handoff: (payload: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: Ctx) => Promise<unknown>;
};

type KfActionSpec = {
  /** 通用动作的官方接口路径；桥接动作不需要 */
  path?: string;
  method?: "GET" | "POST";
  required: string[];
  requiredAny?: string[];
  /** 走既有内核的桥接动作 */
  bridge?: keyof KfBridges;
};

const ACCOUNT_ACTIONS: Record<string, KfActionSpec> = {
  account_list: { required: [], bridge: "listAccounts" },
  account_add: {
    path: "/cgi-bin/kf/account/add",
    required: ["name", "media_id"],
  },
  account_update: {
    path: "/cgi-bin/kf/account/update",
    required: ["open_kfid"],
  },
  account_delete: {
    path: "/cgi-bin/kf/account/del",
    required: ["open_kfid"],
  },
  account_link: {
    path: "/cgi-bin/kf/add_contact_way",
    required: ["open_kfid"],
  },
};

const SERVICER_ACTIONS: Record<string, KfActionSpec> = {
  servicer_list: {
    path: "/cgi-bin/kf/servicer/list",
    method: "GET",
    required: ["open_kfid"],
  },
  servicer_add: {
    path: "/cgi-bin/kf/servicer/add",
    required: ["open_kfid"],
    requiredAny: ["userid_list", "department_id_list"],
  },
  servicer_delete: {
    path: "/cgi-bin/kf/servicer/del",
    required: ["open_kfid"],
    requiredAny: ["userid_list", "department_id_list"],
  },
};

const SESSION_ACTIONS: Record<string, KfActionSpec> = {
  service_state_get: { required: [], bridge: "getState" },
  service_state_trans: { required: [], bridge: "handoff" },
  sync_msg: {
    path: "/cgi-bin/kf/sync_msg",
    required: [],
  },
  send_text: { required: [], bridge: "sendText" },
  send_media: { required: [], bridge: "sendMedia" },
  send_welcome: {
    path: "/cgi-bin/kf/send_msg_on_event",
    required: ["code", "msgtype"],
  },
  upgrade_config_get: {
    path: "/cgi-bin/kf/customer/get_upgrade_service_config",
    required: ["open_kfid", "external_userid"],
  },
  upgrade_service: {
    path: "/cgi-bin/kf/customer/upgrade_service",
    required: ["open_kfid", "external_userid", "upgrade_service"],
  },
  upgrade_cancel: {
    path: "/cgi-bin/kf/customer/cancel_upgrade_service",
    required: ["open_kfid", "external_userid"],
  },
};

const CUSTOMER_ACTIONS: Record<string, KfActionSpec> = {
  customer_batchget: {
    path: "/cgi-bin/kf/customer/batchget",
    required: ["external_userid_list"],
  },
};

const STATISTIC_ACTIONS: Record<string, KfActionSpec> = {
  corp_statistic: {
    path: "/cgi-bin/kf/get_corp_statistic",
    required: ["start_time", "end_time"],
  },
  servicer_statistic: {
    path: "/cgi-bin/kf/get_servicer_statistic",
    required: ["start_time", "end_time"],
  },
};

const KNOWLEDGE_ACTIONS: Record<string, KfActionSpec> = {
  knowledge_group_list: {
    path: "/cgi-bin/kf/knowledge/list_group",
    required: [],
  },
  knowledge_group_add: {
    path: "/cgi-bin/kf/knowledge/add_group",
    required: ["name"],
  },
  knowledge_group_update: {
    path: "/cgi-bin/kf/knowledge/mod_group",
    required: ["group_id", "name"],
  },
  knowledge_group_delete: {
    path: "/cgi-bin/kf/knowledge/del_group",
    required: ["group_id"],
  },
  knowledge_intent_list: {
    path: "/cgi-bin/kf/knowledge/list_intent",
    required: ["group_id"],
  },
  knowledge_intent_add: {
    path: "/cgi-bin/kf/knowledge/add_intent",
    required: ["group_id", "question", "answers"],
  },
  knowledge_intent_update: {
    path: "/cgi-bin/kf/knowledge/mod_intent",
    required: ["intent_id"],
  },
  knowledge_intent_delete: {
    path: "/cgi-bin/kf/knowledge/del_intent",
    required: ["intent_id"],
  },
};

const ACCOUNT_HINTS: Record<string, string> = {
  account_list: "offset?、limit?（1~100，默认 100）；获取客服账号列表与 open_kf_id",
  account_add: "name（≤16 字）、media_id（头像临时素材）；返回 open_kfid",
  account_update: "open_kfid；可选 name、media_id、scene（自定义场景值）",
  account_delete: "open_kfid；删除客服账号",
  account_link: "open_kfid；可选 scene；返回客服账号链接 url，可拼接 scene_param",
};

const SERVICER_HINTS: Record<string, string> = {
  servicer_list: "open_kfid；返回接待人员 userid 与部门 id 列表",
  servicer_add: "open_kfid 必填，userid_list[] / department_id_list[] 至少一个；返回失败项",
  servicer_delete: "open_kfid 必填，userid_list[] / department_id_list[] 至少一个；返回失败项",
};

const SESSION_HINTS: Record<string, string> = {
  service_state_get: "open_kf_id、external_user_id；返回 service_state（0 未处理 / 1 智能助手 / 2 待接入 / 3 接待中 / 4 已结束）",
  service_state_trans:
    "open_kf_id、external_user_id、service_state；转人工（3）需 servicer_user_id；用于接入/结束/转接",
  sync_msg:
    "可选 cursor、token（事件里的欢迎语 token）、limit（≤1000）、open_kfid；读取最近 3 天消息与事件，不返回通过发送接口发出的消息",
  send_text: "open_kf_id、external_user_id、text（≤2048 字节）；支持 idempotency_key",
  send_media: "open_kf_id、external_user_id、media_type、media_id；video 可带 title/description",
  send_welcome: "code（事件 welcome_code）、msgtype 与对应消息体；发送欢迎语等事件响应消息",
  upgrade_config_get: "open_kfid、external_userid；查询「升级服务」配置",
  upgrade_service: "open_kfid、external_userid、upgrade_service；为客户升级服务",
  upgrade_cancel: "open_kfid、external_userid；取消客户已升级的服务",
};

const CUSTOMER_HINTS: Record<string, string> = {
  customer_batchget:
    "external_userid_list[]（≤100）、need_enter_session_context?；返回客户昵称、头像、备注等基础信息",
};

const STATISTIC_HINTS: Record<string, string> = {
  corp_statistic: "start_time、end_time（Unix 秒）、open_kfid?；返回企业汇总的客户数据统计",
  servicer_statistic: "start_time、end_time、open_kfid?、servicer_userid?；返回接待人员明细统计",
};

const KNOWLEDGE_HINTS: Record<string, string> = {
  knowledge_group_list: "cursor?、limit?、group_id?；知识库分组列表",
  knowledge_group_add: "name；新增知识库分组，返回 group_id",
  knowledge_group_update: "group_id、name；修改分组名",
  knowledge_group_delete: "group_id；删除分组",
  knowledge_intent_list: "group_id、cursor?、limit?；分组下的问答列表",
  knowledge_intent_add: "group_id、question、answers[]（最多 5 条）、similar_questions[]?；新增问答",
  knowledge_intent_update: "intent_id 及要修改的 question / answers / similar_questions；修改问答",
  knowledge_intent_delete: "intent_id；删除问答",
};

export function createKfCategoryTools(
  deps: KfCategoryDeps,
  bridges: KfBridges,
): ToolDefinition[] {
  return [
    createCategoryTool(deps, bridges, {
      name: "chat-kf-account",
      actions: ACCOUNT_ACTIONS,
      hints: ACCOUNT_HINTS,
      intro:
        "企业微信「微信客服-客服账号管理」：客服账号列表、增删改与客服账号链接。" +
        "用 action 选择接口，参数放 payload。先 account_list 拿 open_kfid，其余动作都用它定位账号。",
    }),
    createCategoryTool(deps, bridges, {
      name: "chat-kf-servicer",
      actions: SERVICER_ACTIONS,
      hints: SERVICER_HINTS,
      intro:
        "企业微信「微信客服-接待人员管理」：查询、添加、删除接待人员（成员或部门）。" +
        "用 action 选择接口，参数放 payload。",
    }),
    createCategoryTool(deps, bridges, {
      name: "chat-kf-session",
      actions: SESSION_ACTIONS,
      hints: SESSION_HINTS,
      intro:
        "企业微信「微信客服-会话分配与消息收发」：会话状态查询/变更（转人工、结束）、sync_msg 拉取、" +
        "发送文本/媒体/欢迎语、以及「升级服务」配置。用 action 选择接口，参数放 payload。" +
        "发送类动作支持 idempotency_key，重复调用不会重复发送。",
    }),
    createCategoryTool(deps, bridges, {
      name: "chat-kf-customer",
      actions: CUSTOMER_ACTIONS,
      hints: CUSTOMER_HINTS,
      intro:
        "企业微信「微信客服-其他基础信息获取」：按 external_userid 批量查询客户基础信息。" +
        "用 action 选择接口，参数放 payload。",
    }),
    createCategoryTool(deps, bridges, {
      name: "chat-kf-statistic",
      actions: STATISTIC_ACTIONS,
      hints: STATISTIC_HINTS,
      intro:
        "企业微信「微信客服-统计管理」：企业汇总与接待人员明细的客户数据统计。" +
        "用 action 选择接口，参数放 payload。",
    }),
    createCategoryTool(deps, bridges, {
      name: "chat-kf-knowledge",
      actions: KNOWLEDGE_ACTIONS,
      hints: KNOWLEDGE_HINTS,
      intro:
        "企业微信「微信客服-机器人管理」：知识库分组与问答的增删改查。" +
        "用 action 选择接口，参数放 payload。",
    }),
  ];
}

function createCategoryTool(
  deps: KfCategoryDeps,
  bridges: KfBridges,
  config: {
    name: string;
    actions: Record<string, KfActionSpec>;
    hints: Record<string, string>;
    intro: string;
  },
): ToolDefinition {
  return {
    name: config.name,
    description: buildDescription(config.actions, config.hints, config.intro),
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        action: {
          type: "string",
          enum: Object.keys(config.actions),
          description: "要执行的客服接口动作",
        },
        payload: {
          type: "object",
          additionalProperties: true,
          description: "按官方字段透传的动作参数；字段名见各 action 说明",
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

      const payload = { ...asRecord(args.payload) };
      validateRequired(action, spec, payload);

      if (spec.bridge) {
        return bridges[spec.bridge](payload, ctx);
      }

      requireScopeWithAudit(deps.store, ctx.auth, "kf.manage", auditAction(action), config.name);
      if (!deps.kf) {
        throw new ServiceError(
          "KF_UNAVAILABLE",
          "微信客服能力未启用；配置 WECOM_KF_SECRET 后由服务注入真实客户端",
        );
      }

      const started = Date.now();
      try {
        const result = await deps.kf.call(spec.path!, payload, spec.method ?? "POST");
        deps.store.recordAudit({
          requestId: ctx.auth.requestId,
          caller: ctx.auth.callerId,
          action: auditAction(action),
          resource: config.name,
          decision: "ALLOW",
          result: "SUCCESS",
          latencyMs: Date.now() - started,
          detail: { action, method: spec.method ?? "POST" },
        });
        return { action, data: result };
      } catch (err) {
        const error = err instanceof ServiceError ? err : null;
        deps.store.recordAudit({
          requestId: ctx.auth.requestId,
          caller: ctx.auth.callerId,
          action: auditAction(action),
          resource: config.name,
          decision: "ALLOW",
          result: "FAILURE",
          ...(error ? { errorCode: error.code } : {}),
          latencyMs: Date.now() - started,
        });
        throw err;
      }
    },
  };
}

function buildDescription(
  actions: Record<string, KfActionSpec>,
  hints: Record<string, string>,
  intro: string,
): string {
  const lines = Object.entries(actions).map(([action, spec]) => {
    const hint = hints[action] ?? "";
    return `- ${action} [kf.manage]${hint ? `：${hint}` : ""}`;
  });
  return `${intro}\n\n可选 action：\n${lines.join("\n")}`;
}

function validateRequired(
  action: string,
  spec: KfActionSpec,
  payload: Record<string, unknown>,
): void {
  for (const key of spec.required) {
    const value = payload[key];
    if (value === undefined || value === null || value === "") {
      throw new ServiceError("INVALID_REQUEST", `action=${action} 缺少必填参数：${key}`);
    }
  }

  if (!spec.requiredAny) return;
  const present = spec.requiredAny.some((key) => {
    const value = payload[key];
    if (value === undefined || value === null || value === "") return false;
    if (Array.isArray(value)) return value.length > 0;
    return true;
  });
  if (!present) {
    throw new ServiceError(
      "INVALID_REQUEST",
      `action=${action} 需要至少提供 ${spec.requiredAny.join(" / ")} 之一`,
    );
  }
}

function auditAction(action: string): string {
  return `KF_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：动作清单 */
export function listKfToolActions(): Record<string, string[]> {
  return {
    "chat-kf-account": Object.keys(ACCOUNT_ACTIONS),
    "chat-kf-servicer": Object.keys(SERVICER_ACTIONS),
    "chat-kf-session": Object.keys(SESSION_ACTIONS),
    "chat-kf-customer": Object.keys(CUSTOMER_ACTIONS),
    "chat-kf-statistic": Object.keys(STATISTIC_ACTIONS),
    "chat-kf-knowledge": Object.keys(KNOWLEDGE_ACTIONS),
  };
}
