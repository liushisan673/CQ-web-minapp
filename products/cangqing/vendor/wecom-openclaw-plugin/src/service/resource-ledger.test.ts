import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { describe, expect, test } from "vitest";
import type { AuthContext } from "./auth.js";
import { createBotScheduleCategoryTools } from "./bot-schedule-tools.js";
import { openDatabase } from "./db.js";
import { extractCreatedResources, recordCreatedResourcesSafe } from "./resource-ledger.js";
import { resolveResources } from "./resource-resolver.js";
import type { ScheduleAppClient } from "./schedule-app.js";
import { createScheduleCategoryTools } from "./schedule-tools.js";
import { Store } from "./store.js";
import { listAppResourcesView } from "./tools.js";

function makeAuth(scopes: string[], callerId = "caller_1"): AuthContext {
  return { callerId, scopes, requestId: "req_resource_ledger" };
}

function makeStore(): Store {
  return new Store(openDatabase(":memory:"));
}

describe("app_resource 台账存储", () => {
  test("同一资源重复写入幂等，只刷新标题与时间", () => {
    const store = makeStore();
    const first = store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_1",
      title: "旧标题",
      caller: "caller_1",
      sourceAction: "calendar_create",
    });
    const second = store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_1",
      title: "新标题",
      caller: "caller_1",
      sourceAction: "calendar_update",
    });

    expect(second.id).toBe(first.id);
    expect(second.created_at).toBe(first.created_at);
    expect(second.title).toBe("新标题");
    expect(second.source_action).toBe("calendar_update");
    expect(store.findAppResources({ limit: 10 }).total).toBe(1);
  });

  test("按类型、父级、关键字与 caller 过滤", () => {
    const store = makeStore();
    store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_1",
      title: "项目日历",
      caller: "caller_1",
      sourceAction: "calendar_create",
    });
    store.upsertAppResource({
      resourceType: "schedule",
      externalId: "sch_1",
      parentId: "cal_1",
      title: "周会",
      caller: "caller_1",
      sourceAction: "schedule_create",
    });
    store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_2",
      title: "他人日历",
      caller: "caller_2",
      sourceAction: "calendar_create",
    });

    expect(store.findAppResources({ resourceType: "calendar", limit: 10 }).total).toBe(2);
    expect(store.findAppResources({ parentId: "cal_1", limit: 10 }).items[0]?.external_id).toBe("sch_1");
    expect(store.findAppResources({ keyword: "周会", limit: 10 }).total).toBe(1);
    expect(store.findAppResources({ caller: "caller_1", limit: 10 }).total).toBe(2);
  });

  test("分页返回 total 与当前页条目", () => {
    const store = makeStore();
    for (let i = 0; i < 3; i += 1) {
      store.upsertAppResource({
        resourceType: "meeting",
        externalId: `m_${i}`,
        caller: "caller_1",
        sourceAction: "meeting_create",
      });
    }
    const page = store.findAppResources({ limit: 2, offset: 2 });
    expect(page.total).toBe(3);
    expect(page.items).toHaveLength(1);
  });

  test("plane 默认 app，可按平面过滤", () => {
    const store = makeStore();
    store.upsertAppResource({
      resourceType: "doc",
      externalId: "d_app",
      caller: "caller_1",
      sourceAction: "create",
    });
    store.upsertAppResource({
      plane: "bot",
      resourceType: "doc",
      externalId: "d_bot",
      caller: "caller_1",
      sourceAction: "create_with_content",
    });

    expect(store.appResourceByKey("doc", "d_app")?.plane).toBe("app");
    expect(store.appResourceByKey("doc", "d_bot")?.plane).toBe("bot");
    expect(store.findAppResources({ limit: 10 }).total).toBe(2);
    expect(store.findAppResources({ plane: "app", limit: 10 }).total).toBe(1);
    expect(store.findAppResources({ plane: "bot", limit: 10 }).items[0]?.external_id).toBe("d_bot");
  });

  test("老库缺少 plane 列时自动迁移，历史数据按 app 处理", () => {
    const dir = mkdtempSync(join(tmpdir(), "wecom-resource-ledger-"));
    const file = join(dir, "old.db");
    const old = new DatabaseSync(file);
    old.exec(`CREATE TABLE app_resource (
      id TEXT PRIMARY KEY,
      resource_type TEXT NOT NULL,
      external_id TEXT NOT NULL,
      parent_id TEXT,
      title TEXT,
      url TEXT,
      caller TEXT NOT NULL,
      source_action TEXT NOT NULL,
      corp_id TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      UNIQUE (resource_type, external_id)
    )`);
    old.exec(
      "INSERT INTO app_resource VALUES ('res_old','doc','d_old',NULL,NULL,NULL,'caller_1','create','','2026-01-01T00:00:00.000Z','2026-01-01T00:00:00.000Z')",
    );
    old.close();

    const store = new Store(openDatabase(file));
    expect(store.appResourceByKey("doc", "d_old")?.plane).toBe("app");
    try {
      rmSync(dir, { recursive: true, force: true });
    } catch {
      // Windows 下连接未关闭时临时目录可能删不掉，忽略即可
    }
  });
});

describe("创建结果抽取", () => {
  test("日程与日历从官方返回字段抽取", () => {
    expect(
      extractCreatedResources("calendar_create", { calendar: { summary: "项目日历" } }, {
        cal_id: "cal_1",
      }),
    ).toEqual([{ resourceType: "calendar", externalId: "cal_1", title: "项目日历" }]);

    expect(
      extractCreatedResources(
        "schedule_create",
        { schedule: { cal_id: "cal_1", summary: "周会" } },
        { schedule_id: "sch_1" },
      ),
    ).toEqual([
      { resourceType: "schedule", externalId: "sch_1", parentId: "cal_1", title: "周会" },
    ]);
  });

  test("文档按 doc_type 映射平面资源类型", () => {
    expect(
      extractCreatedResources("create", { doc_type: 4, doc_name: "报表" }, {
        docid: "d_1",
        url: "https://doc.weixin.qq.com/sheet/d_1",
      }),
    ).toEqual([
      {
        resourceType: "sheet",
        externalId: "d_1",
        title: "报表",
        url: "https://doc.weixin.qq.com/sheet/d_1",
      },
    ]);
  });

  test("官方响应缺少 ID 时返回空数组", () => {
    expect(extractCreatedResources("calendar_create", {}, {})).toEqual([]);
  });

  test("机器人平面按各工具返回字段抽取", () => {
    expect(
      extractCreatedResources(
        "create_with_content",
        { doc_type: 3, name: "会议纪要" },
        { docId: "w3_1", title: "会议纪要", url: "https://doc.weixin.qq.com/doc/w3_1" },
        { plane: "bot", category: "DOC" },
      ),
    ).toEqual([
      {
        resourceType: "doc",
        externalId: "w3_1",
        title: "会议纪要",
        url: "https://doc.weixin.qq.com/doc/w3_1",
      },
    ]);

    expect(
      extractCreatedResources(
        "create",
        { name: "数据表" },
        { docid: "w3_sheet" },
        { plane: "bot", category: "SHEET" },
      ),
    ).toEqual([{ resourceType: "sheet", externalId: "w3_sheet", title: "数据表" }]);

    expect(
      extractCreatedResources(
        "calendar_schedules_create",
        { calendar_id: "cal_1", summary: "周会" },
        { schedule_id: "sch_1" },
        { plane: "bot" },
      ),
    ).toEqual([
      { resourceType: "schedule", externalId: "sch_1", parentId: "cal_1", title: "周会" },
    ]);

    expect(
      extractCreatedResources(
        "meeting_create",
        { subject: "需求评审" },
        { data: { meeting_id: "mt_1" } },
        { plane: "bot" },
      ),
    ).toEqual([{ resourceType: "meeting", externalId: "mt_1", title: "需求评审" }]);

    expect(
      extractCreatedResources(
        "todo_create",
        { title: "跟进客户" },
        { todo: { todo_id: "td_1" } },
        { plane: "bot" },
      ),
    ).toEqual([{ resourceType: "todo", externalId: "td_1", title: "跟进客户" }]);
  });
});

describe("工具写台账", () => {
  class FakeScheduleApp implements ScheduleAppClient {
    async call(path: string) {
      if (path.endsWith("/calendar/add")) return { errcode: 0, cal_id: "cal_1" };
      if (path.endsWith("/schedule/add")) return { errcode: 0, schedule_id: "sch_1" };
      return { errcode: 0 };
    }
  }

  test("日程创建成功后写入台账，失败不影响主流程", async () => {
    const store = makeStore();
    const tool = createScheduleCategoryTools({
      store,
      scheduleApp: new FakeScheduleApp(),
    }).find((item) => item.name === "app-schedule")!;
    const auth = makeAuth(["schedule.read", "schedule.write"]);

    await tool.handler(
      { action: "calendar_create", payload: { calendar: { summary: "项目日历", color: "#FF3030" } } },
      { auth },
    );
    await tool.handler(
      {
        action: "schedule_create",
        payload: { schedule: { cal_id: "cal_1", summary: "周会", start_time: 1, end_time: 2 } },
      },
      { auth },
    );

    const calendar = store.appResourceByKey("calendar", "cal_1");
    expect(calendar?.title).toBe("项目日历");
    expect(calendar?.caller).toBe("caller_1");
    expect(store.appResourceByKey("schedule", "sch_1")?.parent_id).toBe("cal_1");
  });

  test("机器人日程创建成功后按 bot 平面写入台账", async () => {
    const store = makeStore();
    const tool = createBotScheduleCategoryTools({
      store,
      botSchedule: { invoke: async () => ({ schedule_id: "sch_bot" }) },
    }).find((item) => item.name === "bot-schedule")!;

    await tool.handler(
      {
        action: "calendar_schedules_create",
        payload: { calendar_id: "cal_1", summary: "机器人周会", start_time: 1, end_time: 2 },
      },
      { auth: makeAuth(["schedule.read", "schedule.write"]) },
    );

    const row = store.appResourceByKey("schedule", "sch_bot");
    expect(row?.plane).toBe("bot");
    expect(row?.parent_id).toBe("cal_1");
    expect(row?.source_action).toBe("calendar_schedules_create");
  });
});

describe("resolve 按名字查台账", () => {
  function seedLedger(store: Store) {
    store.upsertAppResource({
      plane: "bot",
      resourceType: "doc",
      externalId: "w3_bot",
      title: "季度总结",
      url: "https://doc.weixin.qq.com/doc/w3_bot",
      caller: "caller_1",
      sourceAction: "create_with_content",
    });
    store.upsertAppResource({
      plane: "app",
      resourceType: "sheet",
      externalId: "w3_app",
      title: "季度报表",
      caller: "caller_1",
      sourceAction: "create",
    });
    store.upsertAppResource({
      plane: "bot",
      resourceType: "calendar",
      externalId: "cal_1",
      title: "季度日历",
      caller: "caller_1",
      sourceAction: "calendar_create",
    });
  }

  test("只给文档名时解析出 docid、类型与平面", async () => {
    const store = makeStore();
    seedLedger(store);

    const items = await resolveResources({ store, callerId: "caller_1" }, { keyword: "季度总结" });
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({
      external_id: "w3_bot",
      type: "doc",
      plane: "robot",
      title: "季度总结",
      url: "https://doc.weixin.qq.com/doc/w3_bot",
      source: "ledger",
    });

    const sheet = await resolveResources({ store, callerId: "caller_1" }, { keyword: "季度报表" });
    expect(sheet[0]).toMatchObject({ external_id: "w3_app", type: "sheet", plane: "app" });
  });

  test("日历/日程也能按名称从台账解析出句柄", async () => {
    const store = makeStore();
    seedLedger(store);
    store.upsertAppResource({
      plane: "app",
      resourceType: "schedule",
      externalId: "sch_1",
      parentId: "cal_1",
      title: "企业例会",
      caller: "caller_1",
      sourceAction: "schedule_create",
    });

    const calendar = await resolveResources({ store, callerId: "caller_1" }, { keyword: "季度日历" });
    expect(calendar[0]).toMatchObject({
      external_id: "cal_1",
      type: "calendar",
      plane: "robot",
      title: "季度日历",
      source: "ledger",
    });

    const schedule = await resolveResources(
      { store, callerId: "caller_1" },
      { keyword: "企业例会", type: "schedule" },
    );
    expect(schedule).toHaveLength(1);
    expect(schedule[0]).toMatchObject({
      external_id: "sch_1",
      parent_id: "cal_1",
      type: "schedule",
      plane: "app",
      title: "企业例会",
      source: "ledger",
    });
  });

  test("只解析当前调用方创建的资源", async () => {
    const store = makeStore();
    seedLedger(store);
    const items = await resolveResources({ store, callerId: "caller_2" }, { keyword: "季度" });
    expect(items).toEqual([]);
  });

  test("plane 过滤生效：plane=app 不返回机器人侧台账", async () => {
    const store = makeStore();
    seedLedger(store);
    const items = await resolveResources(
      { store, callerId: "caller_1" },
      { keyword: "季度", plane: "app" },
    );
    expect(items.map((item) => item.external_id)).toEqual(["w3_app"]);
  });

  test("显式 docid 命不中引用索引时，用台账判定平面", async () => {
    const store = makeStore();
    seedLedger(store);
    const items = await resolveResources({ store }, { docId: "w3_app" });
    expect(items[0]).toMatchObject({ external_id: "w3_app", plane: "app", source: "doc_id" });
  });
});

describe("wecom-resource.list", () => {
  test("按 plane 过滤，非法 plane 被拒绝", () => {
    const store = makeStore();
    store.upsertAppResource({
      resourceType: "doc",
      externalId: "d_app",
      caller: "caller_1",
      sourceAction: "create",
    });
    store.upsertAppResource({
      plane: "bot",
      resourceType: "doc",
      externalId: "d_bot",
      caller: "caller_1",
      sourceAction: "create_with_content",
    });

    const bot = listAppResourcesView({ store }, makeAuth(["directory.read"]), { plane: "bot" });
    expect(bot.total).toBe(1);
    expect(bot.items[0]?.external_id).toBe("d_bot");
    expect(bot.items[0]?.plane).toBe("bot");

    const all = listAppResourcesView({ store }, makeAuth(["directory.read"]), {});
    expect(all.total).toBe(2);

    expect(() =>
      listAppResourcesView({ store }, makeAuth(["directory.read"]), { plane: "robot" }),
    ).toThrowError(/不支持的 plane/);
  });

  test("默认跨调用方共享，caller=me 只看自己", () => {
    const store = makeStore();
    store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_1",
      caller: "caller_1",
      sourceAction: "calendar_create",
    });
    store.upsertAppResource({
      resourceType: "calendar",
      externalId: "cal_2",
      caller: "caller_2",
      sourceAction: "calendar_create",
    });

    // 默认共享：拆分部署的两个智能体使用不同调用方也能互相看到
    const shared = listAppResourcesView({ store }, makeAuth(["directory.read"]), {});
    expect(shared.total).toBe(2);

    const mine = listAppResourcesView({ store }, makeAuth(["directory.read"]), {
      caller: "me",
    });
    expect(mine.total).toBe(1);
    expect(mine.items[0]?.external_id).toBe("cal_1");

    // 隔离模式：默认只看自己
    const isolated = listAppResourcesView(
      { store },
      makeAuth(["directory.read"]),
      {},
      { shared: false },
    );
    expect(isolated.total).toBe(1);
  });

  test("隔离模式下 caller=all 需要 admin.manage，共享模式不需要", () => {
    const store = makeStore();
    expect(() =>
      listAppResourcesView({ store }, makeAuth(["directory.read"]), { caller: "all" }, { shared: false }),
    ).toThrowError(/admin\.manage/);

    const isolated = listAppResourcesView(
      { store },
      makeAuth(["directory.read", "admin.manage"]),
      { caller: "all" },
      { shared: false },
    );
    expect(isolated.total).toBe(0);

    const shared = listAppResourcesView({ store }, makeAuth(["directory.read"]), {
      caller: "all",
    });
    expect(shared.total).toBe(0);
  });

  test("非法 type 被拒绝", () => {
    const store = makeStore();
    expect(() =>
      listAppResourcesView({ store }, makeAuth(["directory.read"]), { type: "unknown" }),
    ).toThrowError(/INVALID_REQUEST|不支持的 type/);
  });

  test("recordCreatedResourcesSafe 忽略不支持的动作", () => {
    const store = makeStore();
    recordCreatedResourcesSafe(store, makeAuth(["schedule.read"]), {
      action: "schedule_get",
      payload: { schedule_id: "sch_1" },
      result: { schedule_list: [] },
    });
    expect(store.findAppResources({ limit: 10 }).total).toBe(0);
  });
});
