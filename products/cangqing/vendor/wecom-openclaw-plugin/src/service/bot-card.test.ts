import { describe, expect, test } from "vitest";
import { applyBotCardEventState, buildSelectedOptionMap } from "./bot-card.js";
import type { TemplateCardEvent } from "./bot-card.js";
import { openDatabase } from "./db.js";
import { Store } from "./store.js";

const cardEvent: TemplateCardEvent = {
  task_id: "task_1",
  card_type: "button_selection",
  selected_items: {
    selected_item: [
      { question_key: "q1", option_ids: { option_id: ["opt_a", "opt_b"] } },
      { question_key: "q2", option_ids: { option_id: ["opt_c"] } },
      { question_key: "  ", option_ids: { option_id: ["opt_x"] } },
      { question_key: "q3" },
    ],
  },
};

describe("模板卡片状态更新", () => {
  test("buildSelectedOptionMap 提取 question_key -> option_ids", () => {
    const map = buildSelectedOptionMap(cardEvent);
    expect(map.get("q1")).toEqual(["opt_a", "opt_b"]);
    expect(map.get("q2")).toEqual(["opt_c"]);
    expect(map.get("q3")).toEqual([]);
    expect(map.has("  ")).toBe(false);
    expect(map.size).toBe(3);
  });

  test("buildSelectedOptionMap 容忍空事件", () => {
    expect(buildSelectedOptionMap(undefined).size).toBe(0);
    expect(buildSelectedOptionMap({}).size).toBe(0);
  });

  test("checkbox：禁用并回填选中态", () => {
    const card = {
      card_type: "checkbox",
      task_id: "task_1",
      checkbox: {
        question_key: "q1",
        disable: false,
        option_list: [
          { id: "opt_a", text: "选项A" },
          { id: "opt_b", text: "选项B" },
          { id: "opt_d", text: "选项D" },
        ],
      },
    };
    const next = applyBotCardEventState(card, cardEvent);
    const checkbox = next.checkbox as { disable: boolean; option_list: Array<{ id: string; is_checked: boolean }> };
    expect(checkbox.disable).toBe(true);
    expect(checkbox.option_list).toEqual([
      { id: "opt_a", text: "选项A", is_checked: true },
      { id: "opt_b", text: "选项B", is_checked: true },
      { id: "opt_d", text: "选项D", is_checked: false },
    ]);
  });

  test("select_list：禁用并回填 selected_id", () => {
    const card = {
      card_type: "selection",
      select_list: [
        { question_key: "q2", selected_id: "", disable: false },
        { question_key: "q9", selected_id: "opt_keep" },
      ],
    };
    const next = applyBotCardEventState(card, cardEvent);
    const selectList = next.select_list as Array<{ question_key: string; selected_id?: string; disable?: boolean }>;
    expect(selectList[0]).toMatchObject({ question_key: "q2", selected_id: "opt_c", disable: true });
    expect(selectList[1]).toMatchObject({ question_key: "q9", selected_id: "opt_keep", disable: true });
  });

  test("button_selection：禁用并回填 selected_id", () => {
    const card = {
      card_type: "button_selection",
      task_id: "task_1",
      button_selection: { question_key: "q1", disable: false, selected_id: "" },
      submit_button: { text: "提交" },
    };
    const next = applyBotCardEventState(card, cardEvent);
    expect(next.button_selection).toMatchObject({ disable: true, selected_id: "opt_a" });
    expect(next.submit_button).toEqual({ text: "已提交" });
  });

  test("覆盖 task_id 与 card_type", () => {
    const next = applyBotCardEventState(
      { card_type: "text_notice", task_id: "old", submit_button: { text: "确认" } },
      cardEvent,
    );
    expect(next.task_id).toBe("task_1");
    expect(next.card_type).toBe("button_selection");
    expect(next.submit_button).toEqual({ text: "已提交" });
  });

  test("不修改传入对象", () => {
    const card = {
      card_type: "button_selection",
      button_selection: { question_key: "q1", disable: false, selected_id: "" },
      submit_button: { text: "提交" },
    };
    const snapshot = JSON.parse(JSON.stringify(card)) as Record<string, unknown>;
    applyBotCardEventState(card, cardEvent);
    expect(card).toEqual(snapshot);
  });

  test("缺少 selected_items 时仅禁用控件", () => {
    const card = {
      card_type: "button_selection",
      button_selection: { question_key: "q1", disable: false, selected_id: "keep" },
    };
    const next = applyBotCardEventState(card, { task_id: "task_2" });
    expect(next.button_selection).toMatchObject({ disable: true, selected_id: "keep" });
    expect(next.task_id).toBe("task_2");
  });
});

describe("模板卡片缓存（SQLite 持久化）", () => {
  test("saveTemplateCard 写入、getTemplateCard 读取、upsert 更新", () => {
    const store = new Store(openDatabase(":memory:"));
    const card = { card_type: "button_selection", task_id: "task_1" };
    const saved = store.saveTemplateCard({ taskId: "task_1", chatId: "zhangsan", card });
    expect(saved.task_id).toBe("task_1");
    expect(saved.chat_id).toBe("zhangsan");
    expect(JSON.parse(saved.card_json)).toEqual(card);

    expect(store.getTemplateCard("task_1")?.card_json).toBe(JSON.stringify(card));
    expect(store.getTemplateCard("missing")).toBeUndefined();

    const updated = store.saveTemplateCard({
      taskId: "task_1",
      chatId: "zhangsan",
      card: { ...card, submit_button: { text: "已提交" } },
    });
    expect(JSON.parse(updated.card_json)).toEqual({ ...card, submit_button: { text: "已提交" } });
    expect(store.getTemplateCard("task_1")?.card_json).toBe(updated.card_json);
  });

  test("cleanup 清理超过 24h 的卡片缓存", () => {
    const store = new Store(openDatabase(":memory:"));
    store.saveTemplateCard({ taskId: "task_fresh", card: { card_type: "text_notice" } });
    // 模拟过期：直接把 updated_at 回拨
    const db = (store as unknown as { db: { prepare(sql: string): { run(...args: unknown[]): unknown } } }).db;
    db.prepare("UPDATE template_card SET updated_at = ? WHERE task_id = ?").run(
      new Date(Date.now() - 25 * 3600_000).toISOString(),
      "task_fresh",
    );
    store.saveTemplateCard({ taskId: "task_keep", card: { card_type: "text_notice" } });
    store.cleanup(72);
    expect(store.getTemplateCard("task_fresh")).toBeUndefined();
    expect(store.getTemplateCard("task_keep")).toBeDefined();
  });
});
