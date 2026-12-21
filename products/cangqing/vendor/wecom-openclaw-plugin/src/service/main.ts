import crypto from "node:crypto";
import { isServiceConfigured, loadConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { log } from "./logger.js";
import { McpServer, runStdioMcp } from "./mcp.js";
import { createRuntime, type Runtime } from "./runtime.js";
import { createSecretCipher } from "./secret-cipher.js";
import {
  createSetupService,
  ensureBootstrapOwner,
  resolveEffectiveConfig,
  type SetupService,
} from "./setup.js";
import { Store } from "./store.js";

function getArg(args: string[], name: string): string | undefined {
  const prefix = `${name}=`;
  const inline = args.find((item) => item.startsWith(prefix));
  if (inline) return inline.slice(prefix.length);
  const index = args.indexOf(name);
  if (index >= 0) return args[index + 1];
  return undefined;
}

async function main(): Promise<void> {
  const args = process.argv.slice(2);
  const stdio = args.includes("--mcp-stdio");

  // env 只提供进程级参数与兜底企业配置；企业/通道配置以 DB（setup 写入）为准
  const baseConfig = loadConfig();
  const cipher = createSecretCipher(baseConfig.secretEncryptionKey);
  const store = new Store(openDatabase(baseConfig.dbPath), cipher);
  if (!cipher.enabled) {
    log.warn("WECOM_SECRET_ENCRYPTION_KEY 未配置：配置与订阅 secret 将以明文存储");
  } else {
    const migrated = store.migrateSecrets();
    if (migrated.subscriptions > 0 || migrated.deliveries > 0) {
      log.info("legacy secrets encrypted", migrated);
    }
  }

  // 没有任何调用方时生成引导 owner，保证首次接入能进入配置；已有凭据的环境不受影响
  const createdOwner = ensureBootstrapOwner(baseConfig, store);
  let runtime: Runtime;
  let reloadChain: Promise<void> = Promise.resolve();

  const setupService: SetupService = createSetupService({
    store,
    baseConfig,
    getConfig: () => runtime.config,
    // 保存后立即重建运行时；放到下一轮事件循环，避免先关掉正在返回本次响应的服务
    applyConfig: () => {
      setImmediate(() => {
        reloadChain = reloadChain
          .then(async () => {
            const next = resolveEffectiveConfig(baseConfig, store);
            const previous = runtime;
            await previous.dispose();
            try {
              const rebuilt = createRuntime(next, store, { setup: setupService });
              await rebuilt.start({ http: !stdio });
              runtime = rebuilt;
              log.info("config reloaded", {
                corp_id_set: Boolean(next.corpId),
                callers: next.callers.map((caller) => caller.id),
              });
            } catch (err) {
              log.error("config reload failed; rolling back", {
                error: err instanceof Error ? err.message : String(err),
              });
              const rollback = createRuntime(previous.config, store, { setup: setupService });
              await rollback.start({ http: !stdio });
              runtime = rollback;
            }
          })
          .catch((err: unknown) => {
            log.error("config reload error", {
              error: err instanceof Error ? err.message : String(err),
            });
          });
      });
    },
  });

  runtime = createRuntime(resolveEffectiveConfig(baseConfig, store), store, {
    setup: setupService,
  });

  if (stdio) {
    const callerId = getArg(args, "--caller") ?? baseConfig.mcpStdioCaller;
    const caller =
      runtime.config.callers.find((item) => item.id === callerId) ??
      runtime.config.callers.find((item) => item.setupOwner);
    if (!caller) {
      throw new Error(
        `stdio MCP 需要已配置的调用方：${callerId}（首次接入请使用启动时生成的 owner）`,
      );
    }
    await runtime.start({ http: false });
    if (caller.setupOwner) {
      log.info("stdio MCP 以引导 owner 启动：可直接调用 wecom-setup 完成企业配置", {
        caller: caller.id,
      });
    }
    runStdioMcp(
      new McpServer(
        () => runtime.tools,
        {
          callerId: caller.id,
          scopes: caller.scopes,
          requestId: `mcp_stdio_${crypto.randomUUID().replace(/-/g, "").slice(0, 12)}`,
        },
        { onAudit: (input) => store.recordAudit(input) },
      ),
    );
    return;
  }

  await runtime.start({ http: true });

  // 首次配置入口：只打印一次（30 分钟有效、兑换一次即作废）
  if (createdOwner) {
    log.info("首次接入：已生成引导凭据 owner", { caller: "owner" });
  }
  const bootstrap = setupService.bootstrap();
  if (bootstrap) {
    const base = runtime.config.publicBaseUrl ?? `http://127.0.0.1:${runtime.config.port}`;
    const alreadyConfigured = isServiceConfigured(runtime.config);
    const fields = {
      setup_url: `${base}/setup`,
      setup_code: bootstrap.code,
      expires_at: bootstrap.expires_at,
      hint: "在浏览器打开 setup_url 并粘贴 setup_code，或调用 MCP 工具 wecom-setup",
    };
    if (alreadyConfigured) {
      log.warn("引导凭据 owner 仍存在：配置完成后请吊销，避免长期保留全权限调用方", fields);
    } else {
      log.info("首次配置入口（一次性 setup 码）", fields);
    }
  }

  const shutdown = (signal: string): void => {
    log.info("shutting down", { signal });
    void runtime.dispose().finally(() => process.exit(0));
    setTimeout(() => process.exit(0), 5000).unref();
  };
  process.on("SIGINT", () => shutdown("SIGINT"));
  process.on("SIGTERM", () => shutdown("SIGTERM"));
}

main().catch((err: unknown) => {
  log.error("service failed to start", { error: err instanceof Error ? err.message : String(err) });
  process.exit(1);
});
