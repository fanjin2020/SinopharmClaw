import { describe, expect, test } from "@rstest/core";

import {
  resolveAuthNextPath,
  validateAuthNextPath,
} from "@/core/auth/next-path";

describe("auth next path validation", () => {
  test("accepts local absolute paths", () => {
    expect(validateAuthNextPath("/workspace")).toBe("/workspace");
    expect(validateAuthNextPath("/workspace/chats/new?tab=recent#top")).toBe(
      "/workspace/chats/new?tab=recent#top",
    );
  });

  test("rejects external and ambiguous redirects", () => {
    expect(validateAuthNextPath(null)).toBeNull();
    expect(validateAuthNextPath("workspace")).toBeNull();
    expect(validateAuthNextPath("//evil.example")).toBeNull();
    expect(validateAuthNextPath("https://evil.example")).toBeNull();
    expect(validateAuthNextPath("/:evil")).toBeNull();
    expect(validateAuthNextPath("/\\evil.example")).toBeNull();
    expect(validateAuthNextPath("/foo\\bar")).toBeNull();
  });

  test("rejects control characters the URL parser would delete", () => {
    // Tab, LF 和 CR 在解析前被删除， 将每个被解析后
    // 变为协议相对关系 URL 对于 evil.example.
    expect(validateAuthNextPath("/\t//evil.example")).toBeNull();
    expect(validateAuthNextPath("/\n//evil.example")).toBeNull();
    expect(validateAuthNextPath("/\r//evil.example")).toBeNull();
    expect(validateAuthNextPath("/\n/evil.example")).toBeNull();
    expect(validateAuthNextPath("/workspace\u0000")).toBeNull();
    expect(validateAuthNextPath("/workspace\u007f")).toBeNull();
    // 百分数编码表不由解码器解码，并留在本地。
    expect(validateAuthNextPath("/%0A//evil.example")).toBe(
      "/%0A//evil.example",
    );
  });

  test("falls back for unsafe paths", () => {
    expect(resolveAuthNextPath("/\\evil.example")).toBe("/workspace");
    expect(resolveAuthNextPath("/\n//evil.example")).toBe("/workspace");
    expect(resolveAuthNextPath("/safe", "/fallback")).toBe("/safe");
  });
});
