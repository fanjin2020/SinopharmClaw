import { expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { toast } from "sonner";

import { DatabaseSourceDialog } from "@/components/workspace/capabilities/database-source-dialog";
import { fetch } from "@/core/api/fetcher";
import type { DatabaseSource } from "@/core/data-sources/api";
import { zhCN } from "@/core/i18n/locales/zh-CN";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));
rs.mock("sonner", () => ({ toast: { success: rs.fn() } }));

test("内置 SQLite 可单独验证并保存，外部 PostgreSQL 保留连接表单", async () => {
  const source: DatabaseSource = {
    id: "system-hr",
    name: "系统人力数据库",
    kind: "system",
    engine: "sqlite",
    registered: false,
    host: null,
    database: null,
  };
  rs.mocked(fetch)
    .mockResolvedValueOnce(new Response(JSON.stringify(source)))
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ ...source, registered: true })),
    );

  render(
    <QueryClientProvider client={new QueryClient()}>
      <DatabaseSourceDialog systemSource={source} />
    </QueryClientProvider>,
  );

  const copy = zhCN.dataSources;
  const addConnection = () =>
    fireEvent.click(screen.getByRole("button", { name: copy.addConnection }));
  addConnection();
  const dialog = within(await screen.findByRole("dialog"));
  expect(
    dialog.getByRole("combobox", { name: copy.connectionType }),
  ).toHaveProperty("value", "system");
  expect(dialog.getByRole("option", { name: /SQLite/ })).toBeTruthy();
  expect(dialog.queryByLabelText(copy.username)).toBeNull();
  expect(dialog.queryByLabelText(copy.password)).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: copy.verifyConnection }));
  await waitFor(() =>
    expect(toast.success).toHaveBeenCalledWith(copy.systemConnectionVerified),
  );
  const [url, init] = rs.mocked(fetch).mock.calls[0]!;
  expect(
    typeof url === "string" ? url : url instanceof URL ? url.href : url.url,
  ).toContain("/api/v1/admin/database-sources/system-hr/verify");
  expect(init?.method ?? "GET").toBe("GET");
  expect(init?.body).toBeUndefined();
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(dialog.getByRole("button", { name: copy.saveConnection }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining("/api/v1/admin/database-sources/system-hr"),
    { method: "PUT" },
  );
  expect(toast.success).toHaveBeenCalledWith(copy.systemConnectionSaved);

  addConnection();
  const external = within(await screen.findByRole("dialog"));
  fireEvent.change(
    external.getByRole("combobox", { name: copy.connectionType }),
    {
      target: { value: "postgresql" },
    },
  );
  expect(external.getByLabelText(copy.username)).toBeTruthy();
  expect(external.getByLabelText(copy.password)).toBeTruthy();
});
