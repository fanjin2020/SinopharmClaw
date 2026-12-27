import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { AgentDatabaseCapabilities } from "@/components/workspace/agents/agent-database-capabilities";
import {
  AnswerExportActions,
  canExportAnswer,
} from "@/components/workspace/messages/answer-export-actions";
import { defaultDatabaseCapabilities } from "@/core/agents/types";
import { zhCN } from "@/core/i18n/locales/zh-CN";

const calls = rs.hoisted(() => ({ fetch: rs.fn(), error: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));
rs.mock("@/core/api/fetcher", () => ({ fetch: calls.fetch }));
rs.mock("@/core/config", () => ({ getBackendBaseURL: () => "" }));
rs.mock("sonner", () => ({ toast: { error: calls.error } }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
  rs.restoreAllMocks();
});

test("切换单项格式和调度不改变其他授权", () => {
  const change = rs.fn();
  render(
    <AgentDatabaseCapabilities
      value={defaultDatabaseCapabilities}
      onChange={change}
    />,
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "Word" }));
  expect(change).toHaveBeenCalledWith({
    ...defaultDatabaseCapabilities,
    export_formats: ["pdf", "xlsx"],
  });
  fireEvent.click(screen.getByRole("checkbox", { name: "智能任务调度" }));
  expect(change).toHaveBeenCalledWith({
    ...defaultDatabaseCapabilities,
    auto_route: false,
  });
});
test("只请求授权格式和选定消息标识，不传入对话正文", async () => {
  calls.fetch.mockResolvedValue(
    new Response("pdf", {
      headers: { "content-disposition": "attachment; filename=report.pdf" },
    }),
  );
  rs.spyOn(URL, "createObjectURL").mockReturnValue("blob:report");
  const click = rs
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => undefined);
  render(
    <AnswerExportActions
      threadId="th1"
      messageId="answer / &"
      formats={["pdf"]}
    />,
  );
  expect(screen.getAllByRole("button")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "导出 PDF" }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(calls.fetch).toHaveBeenCalledWith(
    "/api/threads/th1/report?message_id=answer+%2F+%26&format=pdf",
    { cache: "no-store" },
  );
});
test("服务端撤销权限后拒绝下载并提示", async () => {
  calls.fetch.mockResolvedValue(new Response("denied", { status: 403 }));
  render(<AnswerExportActions threadId="th1" messageId="a2" />);
  fireEvent.click(screen.getByRole("button", { name: "导出 Excel" }));
  await waitFor(() =>
    expect(calls.error).toHaveBeenCalledWith(
      zhCN.agents.databaseCapabilities.denied,
    ),
  );
});

test("区分等待、重查与超限，仅提示获准的替代格式", async () => {
  const copy = zhCN.agents.databaseCapabilities;
  const view = render(
    <AnswerExportActions
      threadId="th1"
      messageId="a2"
      formats={["pdf", "xlsx"]}
    />,
  );
  async function rejected(status: number, reason: string, message: string) {
    calls.fetch.mockResolvedValueOnce(
      new Response("internal", {
        status,
        headers: { "X-Report-Error": reason },
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "导出 PDF" }));
    await waitFor(() => expect(calls.error).toHaveBeenCalledWith(message));
  }
  await rejected(409, "pending", copy.pending);
  await rejected(409, "stale", copy.stale);
  await rejected(422, "limit", copy.alternative("Excel"));
  view.rerender(
    <AnswerExportActions threadId="th1" messageId="a2" formats={["pdf"]} />,
  );
  await rejected(422, "limit", copy.limit);
});

test("预览只显示已授权的 PDF，关闭后释放对象地址", async () => {
  calls.fetch.mockResolvedValue(
    new Response("pdf", {
      headers: {
        "content-disposition": "attachment; filename=report.pdf",
        "content-type": "application/pdf",
      },
    }),
  );
  rs.spyOn(URL, "createObjectURL").mockReturnValue("blob:preview");
  const revoke = rs
    .spyOn(URL, "revokeObjectURL")
    .mockImplementation(() => undefined);
  const view = render(
    <AnswerExportActions
      threadId="th"
      messageId="a"
      formats={["xlsx"]}
      showPreview
    />,
  );
  expect(screen.queryByRole("button", { name: "预览报告" })).toBeNull();
  view.rerender(
    <AnswerExportActions
      threadId="th"
      messageId="a"
      formats={["pdf"]}
      showPreview
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "预览报告" }));
  const frame = await screen.findByTitle("预览报告");
  expect(frame.getAttribute("src")).toBe("blob:preview");
  expect(calls.fetch).toHaveBeenCalledTimes(1);
  view.unmount();
  expect(revoke).toHaveBeenCalledWith("blob:preview");
});

test("本人、不可导出和核验失败的回答不提供下载或预览", () => {
  expect(canExportAnswer(undefined)).toBe(true);
  expect(canExportAnswer({ export_allowed: true })).toBe(true);
  expect(canExportAnswer({ personal_profile: true })).toBe(false);
  expect(canExportAnswer({ export_allowed: false })).toBe(false);
  expect(canExportAnswer({ delivery_blocked: true })).toBe(false);
  expect(canExportAnswer({ report_download: true })).toBe(false);
});
