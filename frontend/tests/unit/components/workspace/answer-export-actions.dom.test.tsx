import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { AgentDatabaseCapabilities } from "@/components/workspace/agents/agent-database-capabilities";
import { AnswerExportActions } from "@/components/workspace/messages/answer-export-actions";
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
