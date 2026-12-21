import type { AuthContext } from "./auth.js";
import type { ContactsAppClient } from "./contacts-app.js";
import { ServiceError } from "./errors.js";
import type { Store } from "./store.js";
import { requireScopeWithAudit } from "./tool-guards.js";

/**
 * 自建应用通讯录能力的聚合 MCP 工具，按官方「类」拆成五个：
 * - `app-Contacts-users`：成员管理 `/cgi-bin/user/*`（含邀请、二维码、userid 转换）；
 * - `app-Contacts-department`：部门管理 `/cgi-bin/department/*`；
 * - `app-Contacts-tag`：标签管理 `/cgi-bin/tag/*`；
 * - `app-Contacts-batch`：异步批量 `/cgi-bin/batch/*`；
 * - `app-Contacts-export`：异步导出 `/cgi-bin/export/*`。
 *
 * 每个 action 对应一个官方接口，参数放在 `payload` 中按官方字段透传；
 * 服务端只做必填校验、scope 校验与审计。
 *
 * 凭据：写接口需要「通讯录同步」secret（WECOM_CONTACTS_SECRET）；
 * 仅用应用 secret 时自建应用只能读取可见范围内的通讯录。
 */

export type ContactsToolDeps = {
  store: Store;
  /** 自建应用通讯录客户端；未注入时返回 CONTACTS_UNAVAILABLE */
  contactsApp?: ContactsAppClient;
};

type ToolDefinition = {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
  scope?: string;
  handler: (args: Record<string, unknown>, ctx: { auth: AuthContext }) => Promise<unknown>;
};

type ContactsActionSpec = {
  path: string;
  method: "GET" | "POST";
  scope: "directory.read" | "directory.write";
  required: string[];
  /** 至少提供一个才允许调用 */
  requiredAny?: string[];
};

const USER_ACTIONS: Record<string, ContactsActionSpec> = {
  user_create: {
    path: "/cgi-bin/user/create",
    method: "POST",
    scope: "directory.write",
    required: ["userid", "name"],
  },
  user_get: {
    path: "/cgi-bin/user/get",
    method: "GET",
    scope: "directory.read",
    required: ["userid"],
  },
  user_update: {
    path: "/cgi-bin/user/update",
    method: "POST",
    scope: "directory.write",
    required: ["userid"],
  },
  user_delete: {
    path: "/cgi-bin/user/delete",
    method: "GET",
    scope: "directory.write",
    required: ["userid"],
  },
  user_batch_delete: {
    path: "/cgi-bin/user/batchdelete",
    method: "POST",
    scope: "directory.write",
    required: ["useridlist"],
  },
  user_list_simple: {
    path: "/cgi-bin/user/simplelist",
    method: "GET",
    scope: "directory.read",
    required: ["department_id"],
  },
  user_list_detail: {
    path: "/cgi-bin/user/list",
    method: "GET",
    scope: "directory.read",
    required: ["department_id"],
  },
  user_convert_to_openid: {
    path: "/cgi-bin/user/convert_to_openid",
    method: "POST",
    scope: "directory.read",
    required: ["userid"],
  },
  user_convert_to_userid: {
    path: "/cgi-bin/user/convert_to_userid",
    method: "POST",
    scope: "directory.read",
    required: ["openid"],
  },
  user_auth_success: {
    path: "/cgi-bin/user/authsucc",
    method: "GET",
    scope: "directory.write",
    required: ["userid"],
  },
  user_invite: {
    path: "/cgi-bin/batch/invite",
    method: "POST",
    scope: "directory.write",
    required: [],
    requiredAny: ["user", "party", "tag"],
  },
  user_join_qrcode: {
    path: "/cgi-bin/corp/get_join_qrcode",
    method: "GET",
    scope: "directory.read",
    required: [],
  },
  user_get_userid_by_mobile: {
    path: "/cgi-bin/user/getuserid",
    method: "POST",
    scope: "directory.read",
    required: ["mobile"],
  },
  user_get_userid_by_email: {
    path: "/cgi-bin/user/get_userid_by_email",
    method: "POST",
    scope: "directory.read",
    required: ["email", "email_type"],
  },
  user_list_id: {
    path: "/cgi-bin/user/list_id",
    method: "POST",
    scope: "directory.read",
    required: [],
  },
};

const DEPARTMENT_ACTIONS: Record<string, ContactsActionSpec> = {
  department_create: {
    path: "/cgi-bin/department/create",
    method: "POST",
    scope: "directory.write",
    required: ["name", "parentid"],
  },
  department_update: {
    path: "/cgi-bin/department/update",
    method: "POST",
    scope: "directory.write",
    required: ["id"],
  },
  department_delete: {
    path: "/cgi-bin/department/delete",
    method: "GET",
    scope: "directory.write",
    required: ["id"],
  },
  department_list: {
    path: "/cgi-bin/department/list",
    method: "GET",
    scope: "directory.read",
    required: [],
  },
  department_simple_list: {
    path: "/cgi-bin/department/simplelist",
    method: "GET",
    scope: "directory.read",
    required: [],
  },
  department_get: {
    path: "/cgi-bin/department/get",
    method: "GET",
    scope: "directory.read",
    required: ["id"],
  },
};

const TAG_ACTIONS: Record<string, ContactsActionSpec> = {
  tag_create: {
    path: "/cgi-bin/tag/create",
    method: "POST",
    scope: "directory.write",
    required: ["tagname"],
  },
  tag_update: {
    path: "/cgi-bin/tag/update",
    method: "POST",
    scope: "directory.write",
    required: ["tagid", "tagname"],
  },
  tag_delete: {
    path: "/cgi-bin/tag/delete",
    method: "GET",
    scope: "directory.write",
    required: ["tagid"],
  },
  tag_get: {
    path: "/cgi-bin/tag/get",
    method: "GET",
    scope: "directory.read",
    required: ["tagid"],
  },
  tag_add_users: {
    path: "/cgi-bin/tag/addtagusers",
    method: "POST",
    scope: "directory.write",
    required: ["tagid"],
    requiredAny: ["userlist", "partylist"],
  },
  tag_delete_users: {
    path: "/cgi-bin/tag/deltagusers",
    method: "POST",
    scope: "directory.write",
    required: ["tagid"],
    requiredAny: ["userlist", "partylist"],
  },
  tag_list: {
    path: "/cgi-bin/tag/list",
    method: "GET",
    scope: "directory.read",
    required: [],
  },
};

const BATCH_ACTIONS: Record<string, ContactsActionSpec> = {
  batch_sync_user: {
    path: "/cgi-bin/batch/syncuser",
    method: "POST",
    scope: "directory.write",
    required: ["media_id"],
  },
  batch_replace_user: {
    path: "/cgi-bin/batch/replaceuser",
    method: "POST",
    scope: "directory.write",
    required: ["media_id"],
  },
  batch_replace_department: {
    path: "/cgi-bin/batch/replaceparty",
    method: "POST",
    scope: "directory.write",
    required: ["media_id"],
  },
  batch_get_result: {
    path: "/cgi-bin/batch/getresult",
    method: "GET",
    scope: "directory.read",
    required: ["jobid"],
  },
};

const EXPORT_ACTIONS: Record<string, ContactsActionSpec> = {
  export_simple_user: {
    path: "/cgi-bin/export/simple_user",
    method: "POST",
    scope: "directory.read",
    required: ["encoding_aeskey", "block_size"],
  },
  export_user: {
    path: "/cgi-bin/export/user",
    method: "POST",
    scope: "directory.read",
    required: ["encoding_aeskey", "block_size"],
  },
  export_department: {
    path: "/cgi-bin/export/department",
    method: "POST",
    scope: "directory.read",
    required: ["encoding_aeskey", "block_size"],
  },
  export_tag_user: {
    path: "/cgi-bin/export/taguser",
    method: "POST",
    scope: "directory.read",
    required: ["encoding_aeskey", "block_size", "tagid"],
  },
  export_get_result: {
    path: "/cgi-bin/export/get_result",
    method: "GET",
    scope: "directory.read",
    required: ["jobid"],
  },
};

const USER_HINTS: Record<string, string> = {
  user_create:
    "userid、name 必填；可选 department[]、mobile、email、position、gender、alias、telephone、address、main_department、extattr 等按官方字段透传",
  user_get: "userid；读取成员详情（姓名、部门、职位、手机号、邮箱、扩展属性等）",
  user_update: "userid 及要修改的字段；覆盖式更新，未传字段保持不变",
  user_delete: "userid；删除成员",
  user_batch_delete: "useridlist[]（最多 200 个）；批量删除成员",
  user_list_simple: "department_id（1=根部门）、fetch_child?；获取部门成员（仅 userid/name/department）",
  user_list_detail: "department_id、fetch_child?；获取部门成员详情",
  user_convert_to_openid: "userid；userid 转 openid",
  user_convert_to_userid: "openid；openid 转 userid",
  user_auth_success: "userid；二次验证成功后上报（登录二次验证场景）",
  user_invite: "user[] / party[] / tag[] 至少一个；可选 invite_tips；批量邀请成员加入",
  user_join_qrcode: "可选 size_type（1-4，默认 1）；获取加入企业二维码链接",
  user_get_userid_by_mobile: "mobile；手机号查 userid",
  user_get_userid_by_email: "email、email_type（1 企业邮箱 / 2 个人邮箱）；邮箱查 userid",
  user_list_id: "可选 cursor、limit（1~10000）；分页拉取全量成员 ID",
};

const DEPARTMENT_HINTS: Record<string, string> = {
  department_create:
    "name、parentid 必填；可选 name_en、order、id（指定部门 id）、department_leader[]",
  department_update:
    "id 必填；可选 name、name_en、parentid、order、department_leader[]；修改父部门时子部门随之移动",
  department_delete: "id；删除部门（需先清空成员与子部门）",
  department_list: "可选 id（指定部门及其子部门）；获取部门列表",
  department_simple_list: "可选 id；获取子部门 ID 列表",
  department_get: "id；获取单个部门详情",
};

const TAG_HINTS: Record<string, string> = {
  tag_create: "tagname（≤32 字符）；可选 tagid；创建标签",
  tag_update: "tagid、tagname；更新标签名字",
  tag_delete: "tagid；删除标签",
  tag_get: "tagid；获取标签成员（userlist / partylist）",
  tag_add_users: "tagid 必填，userlist[] / partylist[] 至少一个；增加标签成员",
  tag_delete_users: "tagid 必填，userlist[] / partylist[] 至少一个；删除标签成员",
  tag_list: "获取企业标签列表",
};

const BATCH_HINTS: Record<string, string> = {
  batch_sync_user:
    "media_id（CSV 文件，字段 userid/name/department/mobile 等）与可选 to_invite；增量更新成员",
  batch_replace_user: "media_id；全量覆盖成员（未在文件中的成员会被删除）",
  batch_replace_department: "media_id；全量覆盖部门",
  batch_get_result: "jobid；查询异步任务结果（status 0 未处理 / 1 处理中 / 2 已完成 / 3 失败）",
};

const EXPORT_HINTS: Record<string, string> = {
  export_simple_user: "encoding_aeskey（EncodingAESKey）、block_size（1~20000）；发起成员导出，返回 jobid",
  export_user: "encoding_aeskey、block_size；导出成员详情，返回 jobid",
  export_department: "encoding_aeskey、block_size；导出部门，返回 jobid",
  export_tag_user: "encoding_aeskey、block_size、tagid；导出标签成员，返回 jobid",
  export_get_result: "jobid；获取导出结果（status 与数据 url）",
};

export function createContactsCategoryTools(deps: ContactsToolDeps): ToolDefinition[] {
  return [
    createCategoryTool(deps, {
      name: "app-Contacts-users",
      resource: "contacts:users",
      actions: USER_ACTIONS,
      hints: USER_HINTS,
      description:
        "企业微信自建应用「通讯录-成员管理」接口：成员增删改查、部门成员列表、userid/openid 转换、" +
        "手机号/邮箱查 userid、邀请成员与加入企业二维码。用 action 选择接口，参数放 payload。" +
        "写接口需要通讯录同步 secret（WECOM_CONTACTS_SECRET）；仅用应用 secret 时只能读取可见范围。",
    }),
    createCategoryTool(deps, {
      name: "app-Contacts-department",
      resource: "contacts:department",
      actions: DEPARTMENT_ACTIONS,
      hints: DEPARTMENT_HINTS,
      description:
        "企业微信自建应用「通讯录-部门管理」接口：创建/更新/删除部门、获取部门列表、子部门 ID 列表与单个部门详情。" +
        "用 action 选择接口，参数放 payload。写接口需要通讯录同步 secret（WECOM_CONTACTS_SECRET）。",
    }),
    createCategoryTool(deps, {
      name: "app-Contacts-tag",
      resource: "contacts:tag",
      actions: TAG_ACTIONS,
      hints: TAG_HINTS,
      description:
        "企业微信自建应用「通讯录-标签管理」接口：创建/更新/删除标签、获取标签列表与标签成员、增减标签成员。" +
        "用 action 选择接口，参数放 payload。写接口需要通讯录同步 secret（WECOM_CONTACTS_SECRET）。",
    }),
    createCategoryTool(deps, {
      name: "app-Contacts-batch",
      resource: "contacts:batch",
      actions: BATCH_ACTIONS,
      hints: BATCH_HINTS,
      description:
        "企业微信自建应用「通讯录-异步批量」接口：增量更新成员、全量覆盖成员/部门、查询异步任务结果。" +
        "先把 CSV 通过素材接口上传拿到 media_id，再执行批量任务。写接口需要通讯录同步 secret（WECOM_CONTACTS_SECRET）。",
    }),
    createCategoryTool(deps, {
      name: "app-Contacts-export",
      resource: "contacts:export",
      actions: EXPORT_ACTIONS,
      hints: EXPORT_HINTS,
      description:
        "企业微信自建应用「通讯录-异步导出」接口：导出成员/成员详情/部门/标签成员并查询导出结果。" +
        "导出任务为异步，先用导出 action 拿 jobid，再用 export_get_result 取结果 URL。" +
        "需通讯录同步 secret（WECOM_CONTACTS_SECRET）。",
    }),
  ];
}

function createCategoryTool(
  deps: ContactsToolDeps,
  config: {
    name: string;
    resource: string;
    actions: Record<string, ContactsActionSpec>;
    hints: Record<string, string>;
    description: string;
  },
): ToolDefinition {
  return {
    name: config.name,
    description: buildDescription(config.actions, config.hints, config.description),
    inputSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        action: {
          type: "string",
          enum: Object.keys(config.actions),
          description: "要执行的通讯录接口动作",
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
      requireScopeWithAudit(deps.store, ctx.auth, spec.scope, auditAction(action), config.resource);

      if (!deps.contactsApp) {
        throw new ServiceError(
          "CONTACTS_UNAVAILABLE",
          "自建应用通讯录客户端未配置（需要 WECOM_CORP_ID + WECOM_CONTACTS_SECRET 或 WECOM_APP_SECRET）",
        );
      }

      const started = Date.now();
      try {
        const result = await deps.contactsApp.call(spec.path, payload, spec.method);
        deps.store.recordAudit({
          requestId: ctx.auth.requestId,
          caller: ctx.auth.callerId,
          action: auditAction(action),
          resource: config.resource,
          decision: "ALLOW",
          result: "SUCCESS",
          latencyMs: Date.now() - started,
          detail: { action, method: spec.method },
        });
        return { action, data: result };
      } catch (err) {
        const error = err instanceof ServiceError ? err : null;
        deps.store.recordAudit({
          requestId: ctx.auth.requestId,
          caller: ctx.auth.callerId,
          action: auditAction(action),
          resource: config.resource,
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
  actions: Record<string, ContactsActionSpec>,
  hints: Record<string, string>,
  intro: string,
): string {
  const lines = Object.entries(actions).map(([action, spec]) => {
    const hint = hints[action] ?? "";
    return `- ${action} [${spec.scope}]${hint ? `：${hint}` : ""}`;
  });
  return `${intro}\n\n可选 action：\n${lines.join("\n")}`;
}

function validateRequired(
  action: string,
  spec: ContactsActionSpec,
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
  return `CONTACTS_${action}`.toUpperCase().slice(0, 64);
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

/** 供测试与外部引用：动作清单 */
export function listContactsToolActions(): Record<string, string[]> {
  return {
    "app-Contacts-users": Object.keys(USER_ACTIONS),
    "app-Contacts-department": Object.keys(DEPARTMENT_ACTIONS),
    "app-Contacts-tag": Object.keys(TAG_ACTIONS),
    "app-Contacts-batch": Object.keys(BATCH_ACTIONS),
    "app-Contacts-export": Object.keys(EXPORT_ACTIONS),
  };
}

/** 供测试与外部引用：动作 scope */
export function contactsScopeOfAction(action: string): string | undefined {
  const all = [
    USER_ACTIONS,
    DEPARTMENT_ACTIONS,
    TAG_ACTIONS,
    BATCH_ACTIONS,
    EXPORT_ACTIONS,
  ];
  for (const group of all) {
    const spec = group[action];
    if (spec) return spec.scope;
  }
  return undefined;
}
