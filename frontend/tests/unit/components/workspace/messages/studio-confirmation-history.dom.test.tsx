import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { MessageListItem } from "@/components/workspace/messages/message-list-item";
import { writeTextToClipboard } from "@/core/clipboard";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";
import { zhCN } from "@/core/i18n/locales/zh-CN";
import { useSkills } from "@/core/skills/hooks";

rs.mock("@/core/clipboard", () => ({
  installClipboardFallback: rs.fn(),
  writeTextToClipboard: rs.fn(async () => false),
}));
rs.mock("@/core/skills/hooks", () => ({
  useSkills: rs.fn(() => ({ skills: [] })),
}));
rs.mock("@/components/workspace/messages/markdown-content", () => ({
  MarkdownContent: () => null,
}));

const uuid = "685d548b-7e87-4f22-9e9c-3d77c4f9f33d";
const legacy = "af09".repeat(16);

afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

function show(content: string, locale: "zh-CN" | "en-US" = "zh-CN") {
  const t = locale === "zh-CN" ? zhCN : enUS;
  return render(
    <I18nContext.Provider value={{ locale, setLocale: () => undefined, t }}>
      <MessageListItem
        threadId="thread"
        message={{ id: "human", type: "human", content }}
        canEdit
        onEditAndRegenerate={async () => true}
      />
    </I18nContext.Provider>,
  );
}

test.each([
  [
    uuid,
    "2025-12至2026-02同比 公司=甲-1 公司=B_2",
    "2025-12至2026-02 · 同比 · 公司 甲-1、B_2",
  ],
  [uuid, "2026-02环比", "2026-02 · 环比 · 本人全部授权范围"],
  [legacy, "2026-02 公司=A.1", "2026-02 · 不比较 · 公司 A.1"],
  [
    legacy,
    "2026-01至2026-02 同比",
    "2026-01至2026-02 · 同比 · 本人全部授权范围",
  ],
  [uuid, "2026-01至2026-02同比 未知条件", "查询条件无法识别"],
  ["broken", "2026-02", "查询条件无法识别"],
])("历史展示与复制共用追问摘要 %s %s", (proof, params, expected) => {
  const { container } = show(`/studio-confirm ${proof} ${params}`);
  const summary = `沿用上次技能 · ${expected}`;
  expect(screen.getByText(summary)).toBeDefined();
  expect(container.innerHTML).not.toContain("/studio-confirm");
  expect(container.innerHTML).not.toContain(proof);
  expect(useSkills).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: zhCN.clipboard.copyToClipboard }),
  );
  expect(writeTextToClipboard).toHaveBeenCalledExactlyOnceWith(summary);
  expect(
    screen.queryByRole("button", { name: zhCN.common.editAndRerun }),
  ).toBeNull();
});

test("英文界面保留原公司编码和统计区间", () => {
  show(`/studio-confirm ${uuid} 2026-04至2026-05同比 公司=甲`, "en-US");
  expect(
    screen.getByText(
      "Previous skill · 2026-04 to 2026-05 · Year over year · Companies 甲",
    ),
  ).toBeDefined();
});

test.each(["如何使用 /studio-confirm", "/studio-confirmation demo"])(
  "普通消息仍可显示和编辑 %s",
  (text) => {
    show(text);
    expect(screen.getByText(text)).toBeDefined();
    fireEvent.click(
      screen.getByRole("button", { name: zhCN.common.editAndRerun }),
    );
    expect(screen.getByDisplayValue(text)).toBeDefined();
  },
);
