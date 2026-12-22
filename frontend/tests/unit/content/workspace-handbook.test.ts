import { readFile } from "node:fs/promises";
import path from "node:path";

import { describe, expect, test } from "@rstest/core";

import { AUTH_DISABLED_USER } from "@/core/auth/auth-disabled-user";
import { STATIC_WEBSITE_USER } from "@/core/auth/static-user";
import {
  canReadHandbook,
  getHandbookChapter,
  handbookChapters,
} from "@/core/handbook/catalog";
import { parseHandbook, searchHandbook } from "@/core/handbook/text";

describe("登录后操作手册", () => {
  test("只有已登录且可用的业务账号可以读取手册", () => {
    expect(canReadHandbook(null)).toBe(false);
    expect(canReadHandbook(STATIC_WEBSITE_USER)).toBe(false);
    expect(canReadHandbook(AUTH_DISABLED_USER)).toBe(false);
    const user = {
      ...AUTH_DISABLED_USER,
      id: "handbook-test-user",
      system_role: "user" as const,
    };
    expect(canReadHandbook(user)).toBe(true);
    expect(canReadHandbook({ ...user, disabled: true })).toBe(false);
  });

  test("只使用登记的章节读取文档", () => {
    expect(getHandbookChapter()?.slug).toBe("start");
    expect(getHandbookChapter(["learning"])?.slug).toBe("learning");
    expect(getHandbookChapter(["..", "passwords"])).toBeUndefined();
    expect(getHandbookChapter(["unknown"])).toBeUndefined();
  });

  test("搜索保留字段下划线并定位重名标题", () => {
    const chapter = getHandbookChapter(["operations"])!;
    const parsed = parseHandbook(`
# 运行管理

## 字段说明

| 字段 | 用途 |
| --- | --- |
| chat_history_turns | 历史 |

\`\`\`md
## 不参与目录的示例
\`\`\`

## 字段说明

| run_max_steps | 每轮步数 |
`);
    expect(parsed.outline.map(({ id }) => id)).toEqual([
      "字段说明",
      "字段说明-1",
    ]);
    const matches = searchHandbook("RUN_MAX_STEPS 步数", [
      { chapter, rows: parsed.rows },
    ]);
    expect(matches).toHaveLength(1);
    expect(matches[0]?.anchor).toBe("字段说明-1");
    expect(
      searchHandbook("不存在的关键词", [{ chapter, rows: parsed.rows }]),
    ).toEqual([]);
  });

  test("导航章节都可读取，手册内链指向已登记的章节", async () => {
    await Promise.all(
      handbookChapters.map(async (chapter) => {
        const content = await readFile(
          path.join(process.cwd(), "src", "handbook", `${chapter.slug}.md`),
          "utf8",
        );
        expect(content).toMatch(/^# [^\n]+/);
        expect(parseHandbook(content).outline.length).toBeGreaterThan(2);
        for (const [, segment] of content.matchAll(
          /\]\(\/workspace\/handbook\/([\w-]+)/g,
        )) {
          expect(getHandbookChapter([segment!])).toBeDefined();
        }
      }),
    );
  });
});
