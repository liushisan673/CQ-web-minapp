import { describe, expect, test } from "vitest";
import { assertPublicDeliveryTarget, isPrivateAddress } from "./dns-guard.js";

describe("DNS 投递防护", () => {
  test("isPrivateAddress：识别内网/回环/云元数据地址", () => {
    for (const address of [
      "127.0.0.1",
      "10.1.2.3",
      "172.16.0.1",
      "192.168.1.1",
      "169.254.169.254",
      "100.64.0.1",
      "0.0.0.0",
      "::1",
      "fd00::1",
      "fe80::1",
      "::ffff:127.0.0.1",
      "localhost",
    ]) {
      expect(isPrivateAddress(address)).toBe(true);
    }
    for (const address of ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2001:4860:4860::8888"]) {
      expect(isPrivateAddress(address)).toBe(false);
    }
  });

  test("字面内网地址直接拒绝", async () => {
    await expect(assertPublicDeliveryTarget("https://127.0.0.1/hook")).rejects.toMatchObject({
      code: "INVALID_REQUEST",
    });
    await expect(assertPublicDeliveryTarget("https://169.254.169.254/latest")).rejects.toMatchObject({
      code: "INVALID_REQUEST",
    });
  });

  test("域名解析到内网地址时拒绝（DNS rebinding）", async () => {
    await expect(
      assertPublicDeliveryTarget("https://hook.example/x", {
        resolver: async () => ["10.0.0.5"],
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
  });

  test("多地址中混入内网地址时同样拒绝", async () => {
    await expect(
      assertPublicDeliveryTarget("https://hook.example/x", {
        resolver: async () => ["93.184.216.34", "192.168.0.10"],
      }),
    ).rejects.toMatchObject({ code: "INVALID_REQUEST" });
  });

  test("解析到公网地址时放行", async () => {
    await expect(
      assertPublicDeliveryTarget("https://hook.example/x", {
        resolver: async () => ["93.184.216.34"],
      }),
    ).resolves.toBeUndefined();
  });

  test("解析失败与空结果都拒绝", async () => {
    await expect(
      assertPublicDeliveryTarget("https://hook.example/x", {
        resolver: async () => {
          throw new Error("dns failure");
        },
      }),
    ).rejects.toMatchObject({ code: "WECOM_API_ERROR" });
    await expect(
      assertPublicDeliveryTarget("https://hook.example/x", { resolver: async () => [] }),
    ).rejects.toMatchObject({ code: "WECOM_API_ERROR" });
  });

  test("allowInsecure（本地调试）跳过检查", async () => {
    await expect(
      assertPublicDeliveryTarget("http://127.0.0.1:8080/hook", { allowInsecure: true }),
    ).resolves.toBeUndefined();
  });
});
