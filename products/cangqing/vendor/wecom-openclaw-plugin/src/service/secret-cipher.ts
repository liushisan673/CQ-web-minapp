import crypto from "node:crypto";
import { ServiceError } from "./errors.js";

/**
 * 订阅 secret 的静态加密。
 *
 * - AES-256-GCM，12 字节随机 IV，密文格式 `enc:v1:<iv>:<tag>:<data>`（均为 base64）。
 * - 密钥只从配置读取，不落库、不写日志、不进审计。
 * - 未配置密钥时退化为明文实现，保持既有行为；历史明文在解密时原样返回，便于平滑迁移。
 */

const PREFIX = "enc:v1:";
const ALGORITHM = "aes-256-gcm";
const IV_BYTES = 12;
const KEY_BYTES = 32;
const AAD = Buffer.from("wecom-subscription-secret");

export type SecretCipher = {
  /** 是否启用加密；关闭时 encrypt/decrypt 都是恒等操作 */
  readonly enabled: boolean;
  encrypt(plaintext: string): string;
  decrypt(value: string): string;
  isEncrypted(value: string): boolean;
};

export function isEncryptedSecret(value: string): boolean {
  return typeof value === "string" && value.startsWith(PREFIX);
}

/** 支持 32 字节 base64 或 64 位 hex；长度不符直接报错，避免带着错误密钥启动 */
export function parseEncryptionKey(raw: string): Buffer {
  const trimmed = raw.trim();
  const key = /^[0-9a-fA-F]{64}$/.test(trimmed)
    ? Buffer.from(trimmed, "hex")
    : Buffer.from(trimmed, "base64");
  if (key.length !== KEY_BYTES) {
    throw new Error("WECOM_SECRET_ENCRYPTION_KEY 必须是 32 字节（base64 或 64 位 hex）");
  }
  return key;
}

class AesGcmSecretCipher implements SecretCipher {
  readonly enabled = true;

  constructor(private readonly key: Buffer) {}

  encrypt(plaintext: string): string {
    const iv = crypto.randomBytes(IV_BYTES);
    const cipher = crypto.createCipheriv(ALGORITHM, this.key, iv);
    cipher.setAAD(AAD);
    const data = Buffer.concat([cipher.update(plaintext, "utf8"), cipher.final()]);
    const tag = cipher.getAuthTag();
    return `${PREFIX}${iv.toString("base64")}:${tag.toString("base64")}:${data.toString("base64")}`;
  }

  decrypt(value: string): string {
    // 历史明文直接放行，迁移由 Store.migrateSecrets 负责
    if (!isEncryptedSecret(value)) return value;
    const body = value.slice(PREFIX.length);
    const parts = body.split(":");
    if (parts.length !== 3 || !parts[0] || !parts[1] || parts[2] === undefined) {
      throw new ServiceError("SECRET_DECRYPT_FAILED", "secret 密文格式非法");
    }
    const [ivB64, tagB64, dataB64] = parts as [string, string, string];
    try {
      const decipher = crypto.createDecipheriv(ALGORITHM, this.key, Buffer.from(ivB64, "base64"));
      decipher.setAAD(AAD);
      decipher.setAuthTag(Buffer.from(tagB64, "base64"));
      const plain = Buffer.concat([
        decipher.update(Buffer.from(dataB64, "base64")),
        decipher.final(),
      ]);
      return plain.toString("utf8");
    } catch {
      throw new ServiceError(
        "SECRET_DECRYPT_FAILED",
        "secret 解密失败，可能是密钥不匹配或密文被篡改",
      );
    }
  }

  isEncrypted(value: string): boolean {
    return isEncryptedSecret(value);
  }
}

class PlaintextSecretCipher implements SecretCipher {
  readonly enabled = false;

  encrypt(plaintext: string): string {
    return plaintext;
  }

  decrypt(value: string): string {
    return value;
  }

  isEncrypted(): boolean {
    return false;
  }
}

export function createSecretCipher(rawKey?: string | null): SecretCipher {
  const trimmed = rawKey?.trim();
  if (!trimmed) return new PlaintextSecretCipher();
  return new AesGcmSecretCipher(parseEncryptionKey(trimmed));
}
