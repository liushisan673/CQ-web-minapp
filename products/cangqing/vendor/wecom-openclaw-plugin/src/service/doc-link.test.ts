import { describe, expect, test } from "vitest";
import { resolveDocReference, resolveDocReferenceInput } from "./doc-link.js";

describe("doc link", () => {
  test("解析 doc / sheet / smartpage / smartsheet 链接并忽略查询参数", () => {
    expect(
      resolveDocReference("https://doc.weixin.qq.com/doc/w3_abc123?scode=xyz&foo=1"),
    ).toEqual({ docId: "w3_abc123", type: "doc", fromLink: true });
    expect(resolveDocReference("https://doc.weixin.qq.com/sheet/w3_sheet1")).toMatchObject({
      docId: "w3_sheet1",
      type: "sheet",
    });
    expect(
      resolveDocReference("https://page.weixin.qq.com/smartpage/a1_page1?p=1"),
    ).toMatchObject({ docId: "a1_page1", type: "smartpage" });
    expect(
      resolveDocReference("https://doc.weixin.qq.com/smartsheet/s3_sheet1?scode=x"),
    ).toMatchObject({ docId: "s3_sheet1", type: "smartsheet" });
    expect(
      resolveDocReference("https://page.weixin.qq.com/smartpage/p/b1_page1?scode=x"),
    ).toMatchObject({ docId: "b1_page1", type: "smartpage" });
  });

  test("缺省协议的链接与纯 docid", () => {
    expect(resolveDocReference("doc.weixin.qq.com/doc/w3_abc")).toMatchObject({
      docId: "w3_abc",
      type: "doc",
    });
    expect(resolveDocReference("w3_abc")).toEqual({ docId: "w3_abc", fromLink: false });
  });

  test("非法链接与非法 docid 明确拒绝", () => {
    expect(() => resolveDocReference("https://example.com/doc/w3_abc")).toThrow(
      /doc\.weixin\.qq\.com/,
    );
    expect(() => resolveDocReference("https://doc.weixin.qq.com/doc/")).toThrow(/缺少 docid/);
    expect(() => resolveDocReference("https://doc.weixin.qq.com/unknown/w3_abc")).toThrow(
      /不支持/,
    );
    expect(() => resolveDocReference("ftp://doc.weixin.qq.com/doc/w3_abc")).toThrow(/http/);
    expect(() => resolveDocReference("bad id!")).toThrow(/格式非法/);
  });

  test("doc_id 与 doc_url 二选一", () => {
    expect(() =>
      resolveDocReferenceInput({
        docId: "w3_a",
        docUrl: "https://doc.weixin.qq.com/doc/w3_a",
      }),
    ).toThrow(/二选一/);
    expect(() => resolveDocReferenceInput({})).toThrow(/必填/);
  });
});
