import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import SkillHistoryDialog from "@/components/workspace/capabilities/skill-history-dialog";
import { zhCN } from "@/core/i18n/locales/zh-CN";
import { skillDocumentDiff } from "@/core/skills/history";

const api = rs.hoisted(() => ({ fetch: rs.fn(), success: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({
  useI18n: () => ({ t: zhCN, locale: "zh-CN" }),
}));
rs.mock("@/core/api/fetcher", () => ({ fetch: api.fetch }));
rs.mock("@/core/config", () => ({ getBackendBaseURL: () => "" }));
rs.mock("sonner", () => ({ toast: { success: api.success } }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

const snapshot = {
  current_content: "# 标题\nB",
  revision: "a".repeat(64),
  history: [
    { file_path: "notes.md", prev_content: "配套文件" },
    { prev_content: "# 标题\nA" },
    { prev_content: "# 标题\nB", action: "rollback" },
    { prev_content: "未生效", scanner: { decision: "block" } },
    { action: "host_commit" },
  ],
};

function setup() {
  const client = new QueryClient();
  const invalidate = rs.spyOn(client, "invalidateQueries");
  const close = rs.fn();
  const view = render(
    <QueryClientProvider client={client}>
      <SkillHistoryDialog name="test-hr" userId="admin" onClose={close} />
    </QueryClientProvider>,
  );
  return { close, invalidate, view, client };
}

test("倒序展示可恢复的正文，预览并确认后按原下标恢复", async () => {
  api.fetch
    .mockResolvedValueOnce(Response.json(snapshot))
    .mockResolvedValueOnce(Response.json({ content: "# 标题\nA" }));
  const { close, invalidate, client } = setup();
  const select = await screen.findByRole("combobox");
  expect(screen.getAllByRole("option")).toHaveLength(2);
  expect(screen.getByText("此版本与当前正文相同。")).toBeTruthy();
  fireEvent.change(select, { target: { value: "1" } });
  expect(screen.getByText("− B")).toBeTruthy();
  expect(screen.getByText("+ A")).toBeTruthy();
  fireEvent.click(screen.getByText("恢复此版本"));
  expect(api.fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("确认恢复"));
  await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
  expect(api.fetch).toHaveBeenCalledWith(
    "/api/skills/custom/test-hr/rollback",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({
        history_index: 1,
        expected_revision: snapshot.revision,
      }),
    }),
  );
  expect(api.success).toHaveBeenCalledTimes(1);
  expect(invalidate).toHaveBeenCalledWith({
    queryKey: ["skill-diagnostics", "admin"],
  });
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["agents"] });
  expect(client.getQueryCache().getAll()).toHaveLength(0);
});

test("版本冲突后清空预览，重新读取时撤权不展示正文", async () => {
  api.fetch
    .mockResolvedValueOnce(Response.json(snapshot))
    .mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(Response.json({}, { status: 403 }));
  setup();
  fireEvent.change(await screen.findByRole("combobox"), {
    target: { value: "1" },
  });
  fireEvent.click(screen.getByText("恢复此版本"));
  fireEvent.click(screen.getByText("确认恢复"));
  expect(await screen.findByText(/技能或历史已变更/)).toBeTruthy();
  expect(screen.queryByText("+ A")).toBeNull();
  fireEvent.click(screen.getByText(zhCN.extensions.retry));
  expect(await screen.findByText(/无法查看历史/)).toBeTruthy();
  expect(screen.queryByText("恢复此版本")).toBeNull();
  expect(api.success).not.toHaveBeenCalled();
});

test("关闭历史弹窗会终止当前请求", () => {
  let signal = new AbortController().signal;
  api.fetch.mockImplementationOnce((_url: string, init: RequestInit) => {
    signal = init.signal!;
    return new Promise(() => undefined);
  });
  const { view } = setup();
  view.unmount();
  expect(signal.aborted).toBe(true);
});

test("逐行比较保留中间相同行，大文件仍展示两侧全文", () => {
  expect(skillDocumentDiff("A\n公共行\nB", "C\n公共行\nD")).toEqual([
    "− A",
    "+ C",
    "  公共行",
    "− B",
    "+ D",
  ]);
  const text = "旧\n".repeat(4001);
  expect(skillDocumentDiff(text, "新")).toEqual([
    "− " + text.replaceAll("\n", "\n− "),
    "+ 新",
  ]);
});
