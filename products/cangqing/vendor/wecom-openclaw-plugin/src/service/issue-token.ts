import { loadConfig } from "./config.js";
import { openDatabase } from "./db.js";
import { createSecretCipher } from "./secret-cipher.js";
import { resolveEffectiveConfig } from "./setup.js";
import { Store } from "./store.js";
import { signToken } from "./token.js";

/**
 * 本地签发调用方令牌：
 *   node dist/src/service/issue-token.js <caller_id> [ttlSeconds] [act_as]
 *
 * 优先读 DB 中由首次配置写入的调用方，env 作为兜底。
 */
const [callerId, ttlRaw, actAs] = process.argv.slice(2);
if (!callerId) {
  console.error("用法: issue-token <caller_id> [ttlSeconds] [act_as]");
  process.exit(1);
}
const base = loadConfig();
const store = new Store(openDatabase(base.dbPath), createSecretCipher(base.secretEncryptionKey));
const config = resolveEffectiveConfig(base, store);
store.close();
const caller = config.callers.find((item) => item.id === callerId);
if (!caller) {
  console.error(
    `未找到调用方 ${callerId}。已配置: ${config.callers.map((item) => item.id).join(", ") || "(空)"}`,
  );
  process.exit(1);
}
const ttlSeconds = Number(ttlRaw ?? 900);
const token = signToken(caller, {
  ttlSeconds: Number.isFinite(ttlSeconds) && ttlSeconds > 0 ? ttlSeconds : 900,
  actAs: actAs || undefined,
});
process.stdout.write(`${token}\n`);
