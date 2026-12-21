import crypto from "node:crypto";
import {
  isAppConfigured,
  isAppInboundConfigured,
  isServiceConfigured,
  validateConfig,
  type CallerConfig,
  type ServiceConfig,
} from "./config.js";
import { ServiceError } from "./errors.js";
import { expandScopes, scopeCatalog, type ScopeCatalogItem } from "./scopes.js";
import {
  OWNER_SETTING_KEY,
  SETTING_FIELDS,
  SETTING_GROUPS,
  applySettings,
  getSettingField,
  maskSecret,
  settingValues,
} from "./settings.js";
import type { Store } from "./store.js";
import { runStartupProbe, type StartupProbeStep } from "./startup-probe.js";
import { signToken } from "./token.js";

/**
 * 首次接入配置服务。
 *
 * 设计要点：
 * - env 是兜底，DB 是权威；每次读取都重新合并，避免运行期出现两套配置；
 * - 保存后调用 applyConfig 触发运行时重建（由 main 负责重启 HTTP/worker）；
 * - 没有任何调用方时自动生成 owner 调用方 + 一次性 setup 码，
 *   用户拿码兑换管理令牌后即可在 /setup 或 MCP 工具里完成配置。
 */

export const SETUP_OWNER_ID = "owner";
const SETUP_CODE_TTL_MS = 30 * 60 * 1000;
const SETUP_TOKEN_TTL_SECONDS = 60 * 60;

export type SetupFieldView = {
  key: string;
  group: string;
  label: string;
  type: string;
  secret: boolean;
  required?: boolean;
  hint?: string;
  options?: string[];
  value: string;
  configured: boolean;
  source: "db" | "env" | "default";
};

export type SetupStatus = {
  configured: boolean;
  enabled: boolean;
  tenant_id: string;
  public_base_url: string;
  channels: {
    app: { configured: boolean; inbound: boolean };
    bot: { configured: boolean };
    kf: { configured: boolean };
    robot: { doc: boolean; mail: boolean; schedule: boolean; todo: boolean; meeting: boolean; contact: boolean };
  };
  groups: { id: string; label: string; hint: string; fields: SetupFieldView[] }[];
  callers: { id: string; scopes: string[]; has_api_key: boolean; setup_owner: boolean }[];
  /** 前端展示用的能力（scope）目录，含中文说明与分组 */
  scopes: ScopeCatalogItem[];
  links: {
    setup_page: string;
    callback_path: string;
    callback_url: string;
    kf_callback_path: string;
    bot_callback_path: string;
  };
  next_steps: string[];
};

export type SetupTestResult = {
  ok: boolean;
  steps: StartupProbeStep[];
  configured: boolean;
};

export type SetupPatch = Record<string, unknown>;

export type SetupService = {
  status(): SetupStatus;
  save(patch: SetupPatch, actor: string): SetupStatus;
  test(patch?: SetupPatch): Promise<SetupTestResult>;
  reset(actor: string): SetupStatus;
  revokeOwner(actor: string): SetupStatus;
  exchange(code: string): { token: string; caller_id: string; expires_at: string } | undefined;
  /** 启动时调用：没有调用方则创建 owner 并返回一次性 setup 码 */
  bootstrap(): { code: string; expires_at: string } | undefined;
};

export type SetupServiceOptions = {
  store: Store;
  baseConfig: ServiceConfig;
  getConfig: () => ServiceConfig;
  applyConfig: (next: ServiceConfig) => void;
};

function ownerSecret(store: Store): string | undefined {
  const entry = store.getSetting(OWNER_SETTING_KEY);
  if (!entry) return undefined;
  try {
    const parsed = JSON.parse(entry.value) as { secret?: unknown };
    return typeof parsed.secret === "string" && parsed.secret ? parsed.secret : undefined;
  } catch {
    return undefined;
  }
}

function withOwner(config: ServiceConfig, secret: string | undefined): ServiceConfig {
  if (!secret || config.callers.some((caller) => caller.id === SETUP_OWNER_ID)) return config;
  const owner: CallerConfig = {
    id: SETUP_OWNER_ID,
    secret,
    scopes: expandScopes(["*"]),
    setupOwner: true,
  };
  return { ...config, callers: [...config.callers, owner] };
}

/** env + DB 合并后的实际配置；main 启动与热更新都走这里，避免两套口径 */
export function resolveEffectiveConfig(
  baseConfig: ServiceConfig,
  store: Store,
): ServiceConfig {
  const config = applySettings(baseConfig, settingValues(store.listSettings()));
  return withOwner(config, ownerSecret(store));
}

/** 没有任何调用方时创建引导 owner；返回是否新建 */
export function ensureBootstrapOwner(baseConfig: ServiceConfig, store: Store): boolean {
  const current = resolveEffectiveConfig(baseConfig, store);
  if (current.callers.length > 0) return false;
  store.setSetting({
    key: OWNER_SETTING_KEY,
    value: JSON.stringify({ secret: crypto.randomBytes(24).toString("base64url") }),
    secret: true,
    updatedBy: "bootstrap",
  });
  return true;
}

function hashSetupCode(code: string): string {
  return crypto.createHash("sha256").update(code.trim()).digest("hex");
}

function normalizePatch(patch: SetupPatch): Record<string, string> {
  const values: Record<string, string> = {};
  for (const [key, raw] of Object.entries(patch ?? {})) {
    if (raw === undefined || raw === null) continue;
    const field = getSettingField(key);
    if (!field) {
      throw new ServiceError(
        "INVALID_REQUEST",
        `未知配置项：${key}；可用项见 wecom-setup.status 的 fields[].key`,
      );
    }
    if (Array.isArray(raw)) {
      values[key] = field.type === "csv" ? raw.map(String).join(",") : JSON.stringify(raw);
      continue;
    }
    if (typeof raw === "object") {
      values[key] = JSON.stringify(raw);
      continue;
    }
    values[key] = String(raw);
  }
  return values;
}

type CallerRecordDraft = { id: string; secret?: string; api_key?: string; mtls_subject?: string };

/** 既有凭据来源：DB callers JSON → env callers → 引导 owner；用于"留空沿用旧密钥" */
function previousCallerRecords(store: Store, baseConfig: ServiceConfig): CallerRecordDraft[] {
  const records: CallerRecordDraft[] = [];
  const storedRaw = store.getSetting("callers")?.value;
  if (storedRaw) {
    try {
      const parsed = JSON.parse(storedRaw) as unknown;
      if (Array.isArray(parsed)) {
        for (const item of parsed) {
          const record = item as Record<string, unknown>;
          const id = String(record?.id ?? "").trim();
          if (id) records.push({ id, secret: String(record?.secret ?? "") });
        }
      }
    } catch {
      // 旧值非法时跳过，交由 parseCallers 的校验报错
    }
  }
  for (const caller of baseConfig.callers) {
    records.push({ id: caller.id, secret: caller.secret });
  }
  const owner = ownerSecret(store);
  if (owner) records.push({ id: SETUP_OWNER_ID, secret: owner });
  return records;
}

/**
 * 结构化调用方编辑器提交的记录允许 secret 留空：同 id 的既有凭据沿用旧密钥，
 * api_key / mtls_subject 同理。这样前端不需要（也拿不到）明文旧密钥就能改能力范围。
 * 非法 JSON 原样返回，交由 parseCallers 报错。
 */
function mergeCallerSecrets(raw: string, previous: CallerRecordDraft[]): string {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return raw;
  }
  if (!Array.isArray(parsed)) return raw;
  const merged = parsed.map((item) => {
    const record = { ...(item as Record<string, unknown>) };
    const id = String(record.id ?? "").trim();
    const prev = previous.find((entry) => entry.id === id);
    if (!record.secret && prev?.secret) record.secret = prev.secret;
    if (!record.api_key && prev?.api_key) record.api_key = prev.api_key;
    if (!record.mtls_subject && prev?.mtls_subject) record.mtls_subject = prev.mtls_subject;
    return record;
  });
  return JSON.stringify(merged);
}

export function createSetupService(options: SetupServiceOptions): SetupService {
  const { store, baseConfig, getConfig, applyConfig } = options;

  /** save/test 共用：补齐 callers 中留空的 secret，避免掩码回显导致旧凭据丢失 */
  function normalizeWithSecrets(patch: SetupPatch): Record<string, string> {
    const values = normalizePatch(patch);
    if (values.callers) {
      values.callers = mergeCallerSecrets(
        values.callers,
        previousCallerRecords(store, baseConfig),
      );
    }
    return values;
  }
  function effectiveFromStore(patch: Record<string, string> = {}): ServiceConfig {
    const stored = settingValues(store.listSettings());
    const merged = { ...stored, ...patch };
    // 空字符串表示删除覆盖，回落到 env
    for (const [key, value] of Object.entries(patch)) {
      if (value === "") delete merged[key];
    }
    const config = applySettings(baseConfig, merged);
    return withOwner(config, ownerSecret(store));
  }

  function validateOrThrow(config: ServiceConfig): void {
    try {
      validateConfig(config);
    } catch (err) {
      throw new ServiceError(
        "INVALID_REQUEST",
        err instanceof Error ? err.message : String(err),
      );
    }
  }

  function buildStatus(config: ServiceConfig): SetupStatus {
    const entries = store.listSettings();
    const stored = new Map(entries.map((entry) => [entry.key, entry]));
    const values = settingValues(entries);
    const groups = SETTING_GROUPS.map((group) => ({
      id: group.id,
      label: group.label,
      hint: group.hint,
      fields: SETTING_FIELDS.filter((field) => field.group === group.id).map((field) => {
        const dbValue = values[field.key];
        const envValue = process.env[field.env]?.trim();
        const fromDb = stored.has(field.key);
        const effective = dbValue ?? envValue ?? "";
        return {
          key: field.key,
          group: field.group,
          label: field.label,
          type: field.type,
          secret: field.secret === true,
          ...(field.required ? { required: true } : {}),
          ...(field.hint ? { hint: field.hint } : {}),
          ...(field.options ? { options: field.options } : {}),
          value: field.secret ? maskSecret(effective) : effective,
          configured: Boolean(effective),
          source: fromDb ? "db" : envValue ? "env" : "default",
        } satisfies SetupFieldView;
      }),
    }));

    const publicBase = config.publicBaseUrl ?? "";
    const callbackPath = config.callbackPath;
    const kfCallbackPath = config.kfCallbackPath ?? "/wecom/kf/callback";
    const botCallbackPath = config.botCallbackPath ?? "/wecom/bot/callback";
    const appConfigured = isAppConfigured(config);
    const appInbound = isAppInboundConfigured(config);
    const botConfigured = Boolean(config.botId && config.botSecret);
    const kfConfigured = Boolean(config.corpId && config.kfSecret);
    const robotConfigured = {
      doc: Boolean(config.docRobotApiKey),
      mail: Boolean(config.botMailApiKey || config.docRobotApiKey),
      schedule: Boolean(config.botScheduleApiKey || config.docRobotApiKey),
      todo: Boolean(config.botTodoApiKey || config.docRobotApiKey),
      meeting: Boolean(config.botMeetingApiKey || config.docRobotApiKey),
      contact: Boolean(config.botContactApiKey || config.docRobotApiKey),
    };

    const nextSteps: string[] = [];
    if (!publicBase) {
      nextSteps.push("填写「对外公网地址」后，向导会显示可直接粘贴到企微后台的完整回调 URL");
    }
    if (!appConfigured) {
      nextSteps.push("填写自建应用四项：企业 ID、AgentId、应用 Secret，并保存");
    }
    if (appConfigured && !appInbound) {
      nextSteps.push("补齐回调 Token 与 43 位 EncodingAESKey，并在企微后台「接收消息服务器配置」保持完全一致");
    }
    if (appConfigured) {
      nextSteps.push(
        `把回调 URL ${publicBase ? `${publicBase}${callbackPath}` : callbackPath} 配置到企微后台，并把出口 IP 加入可信 IP`,
      );
    }
    if (!botConfigured && !config.docRobotApiKey) {
      nextSteps.push("如需智能机器人平面（文档/表格/邮件/日程/会议/待办/通讯录），再填写机器人 ID/Secret 或对应 apikey");
    }
    if (config.callers.length === 0) {
      nextSteps.push("配置至少一个调用方凭据（callers），供外部 Agent 通过 REST/MCP 调用本服务");
    }
    nextSteps.push(
      "配置完成后建议吊销首次引导 owner：wecom-setup 的 revoke_owner，或在向导页点击「吊销引导凭据」",
    );

    return {
      configured: isServiceConfigured(config),
      enabled: config.enabled,
      tenant_id: config.tenantId,
      public_base_url: publicBase,
      channels: {
        app: { configured: appConfigured, inbound: appInbound },
        bot: { configured: botConfigured },
        kf: { configured: kfConfigured },
        robot: robotConfigured,
      },
      groups,
      callers: config.callers.map((caller) => ({
        id: caller.id,
        scopes: caller.scopes,
        has_api_key: Boolean(caller.apiKey),
        setup_owner: caller.setupOwner === true,
      })),
      scopes: scopeCatalog(),
      links: {
        // 智能体通过 MCP 工具把这个链接输出给用户；配置了公网地址时给出完整 URL
        setup_page: publicBase ? `${publicBase}/setup` : "/setup",
        callback_path: callbackPath,
        callback_url: publicBase ? `${publicBase}${callbackPath}` : callbackPath,
        kf_callback_path: kfCallbackPath,
        bot_callback_path: botCallbackPath,
      },
      next_steps: nextSteps,
    };
  }

  return {
    status(): SetupStatus {
      return buildStatus(getConfig());
    },

    save(patch: SetupPatch, actor: string): SetupStatus {
      const values = normalizeWithSecrets(patch);
      const next = effectiveFromStore(values);
      validateOrThrow(next);

      for (const [key, value] of Object.entries(values)) {
        const field = getSettingField(key)!;
        if (value === "") {
          store.deleteSettings([key]);
          continue;
        }
        store.setSetting({
          key,
          value,
          secret: field.secret === true,
          updatedBy: actor,
        });
      }
      store.recordAudit({
        requestId: `setup_${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`,
        caller: actor,
        action: "SETUP_SAVE",
        resource: "service_setting",
        decision: "ALLOW",
        result: "SUCCESS",
        detail: { keys: Object.keys(values).filter((key) => values[key] !== "") },
      });
      applyConfig(next);
      return buildStatus(next);
    },

    async test(patch?: SetupPatch): Promise<SetupTestResult> {
      const values = normalizeWithSecrets(patch ?? {});
      const next = effectiveFromStore(values);
      validateOrThrow(next);
      if (!isAppConfigured(next)) {
        return {
          ok: false,
          steps: [
            {
              name: "app_credentials",
              ok: false,
              detail: "缺少企业 ID / AgentId / 应用 Secret，无法探测 gettoken",
            },
          ],
          configured: isServiceConfigured(next),
        };
      }
      const probe = await runStartupProbe(next);
      return { ok: probe.ok, steps: probe.steps, configured: isServiceConfigured(next) };
    },

    reset(actor: string): SetupStatus {
      store.deleteSettings(
        SETTING_FIELDS.map((field) => field.key),
      );
      store.recordAudit({
        requestId: `setup_${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`,
        caller: actor,
        action: "SETUP_RESET",
        resource: "service_setting",
        decision: "ALLOW",
        result: "SUCCESS",
      });
      const next = effectiveFromStore();
      applyConfig(next);
      return buildStatus(next);
    },

    revokeOwner(actor: string): SetupStatus {
      const others = getConfig().callers.filter(
        (caller) => !caller.setupOwner && caller.scopes.includes("admin.manage"),
      );
      if (others.length === 0) {
        throw new ServiceError(
          "INVALID_REQUEST",
          "至少还需要一个具备 admin.manage 的调用方，才能吊销首次引导凭据",
        );
      }
      store.deleteSettings([OWNER_SETTING_KEY]);
      store.recordAudit({
        requestId: `setup_${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`,
        caller: actor,
        action: "SETUP_OWNER_REVOKED",
        resource: "service_setting",
        decision: "ALLOW",
        result: "SUCCESS",
      });
      const next = effectiveFromStore();
      applyConfig(next);
      return buildStatus(next);
    },

    exchange(code: string) {
      const trimmed = code.trim();
      if (!trimmed) return undefined;
      if (!store.consumeSetupCode(hashSetupCode(trimmed))) return undefined;
      const config = getConfig();
      const owner = config.callers.find((caller) => caller.setupOwner);
      if (!owner) return undefined;
      const token = signToken(owner, { ttlSeconds: SETUP_TOKEN_TTL_SECONDS });
      return {
        token,
        caller_id: owner.id,
        expires_at: new Date(Date.now() + SETUP_TOKEN_TTL_SECONDS * 1000).toISOString(),
      };
    },

    bootstrap() {
      // owner 由 ensureBootstrapOwner 在启动时创建；这里只签发一次性兑换码
      if (!ownerSecret(store)) return undefined;
      const code = crypto.randomBytes(18).toString("base64url");
      const { expiresAt } = store.createSetupCode(hashSetupCode(code), SETUP_CODE_TTL_MS);
      return { code, expires_at: expiresAt };
    },
  };
}
