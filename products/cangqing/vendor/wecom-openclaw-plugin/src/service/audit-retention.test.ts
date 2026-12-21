import { describe, expect, test } from "vitest";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

function seedAudit(store: Store, count: number): void {
  for (let index = 0; index < count; index += 1) {
    store.recordAudit({
      requestId: `req_${index}`,
      caller: "tester",
      action: "DOC_READ",
      decision: "ALLOW",
      result: "SUCCESS",
    });
  }
}

describe("audit retention", () => {
  test("留存期内的审计不会被清理", () => {
    const store = new Store(openDatabase(":memory:"));
    seedAudit(store, 3);

    const result = store.cleanup(72, { auditRetentionDays: 180 });
    expect(result.auditDeleted).toBe(0);
    expect(store.listAudit({ limit: 10 })).toHaveLength(3);
  });

  test("超过留存天数的审计被清理", () => {
    const store = new Store(openDatabase(":memory:"));
    seedAudit(store, 2);

    // 以 181 天后的时间为参考，180 天留存窗口应覆盖并清理当前审计
    const future = Date.now() + 181 * 24 * 3600 * 1000;
    const result = store.cleanup(72, { auditRetentionDays: 180, nowMs: future });
    expect(result.auditDeleted).toBe(2);
    expect(store.listAudit({ limit: 10 })).toHaveLength(0);
  });

  test("可按配置缩短留存天数", () => {
    const store = new Store(openDatabase(":memory:"));
    seedAudit(store, 1);

    const future = Date.now() + 8 * 24 * 3600 * 1000;
    const result = store.cleanup(72, { auditRetentionDays: 7, nowMs: future });
    expect(result.auditDeleted).toBe(1);
  });
});
