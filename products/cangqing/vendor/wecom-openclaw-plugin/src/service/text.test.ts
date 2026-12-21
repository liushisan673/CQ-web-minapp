import { describe, expect, test } from "vitest";
import { splitTextByBytes } from "./text.js";

describe("text chunking", () => {
  test("空文本不产生分片", () => {
    expect(splitTextByBytes("")).toEqual([]);
  });

  test("不切断多字节字符", () => {
    const text = "你好世界".repeat(300);
    const chunks = splitTextByBytes(text, 2048);
    expect(chunks.length).toBeGreaterThan(1);
    for (const chunk of chunks) {
      expect(Buffer.byteLength(chunk, "utf8")).toBeLessThanOrEqual(2048);
    }
    expect(chunks.join("")).toBe(text);
  });

  test("单字符超过上限时仍能输出", () => {
    expect(splitTextByBytes("a", 1)).toEqual(["a"]);
  });
});
