import { afterEach, expect, test, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";

import { Sources } from "@/components/workspace/administration/applications/sources";
import { ManagedAgentTree } from "@/components/workspace/administration/managed-agent-tree";
import { UsageGroups } from "@/components/workspace/administration/usage-groups";
import type { Application } from "@/core/organization/applications";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "owner" } }),
}));
rs.mock("@/core/data-sources/api", () => ({
  DATABASE_SOURCE_QUERY_KEY: ["test"],
  loadDatabaseSources: () =>
    Promise.resolve([
      { registered: true, id: "system-hr", kind: "system", engine: "SQLite" },
    ]),
}));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));

const app: Application = {
  id: "hr",
  name: "人力资源",
  revision: 1,
  keywords: [],
  sources: [],
  enabled: true,
  agents: {},
  company_ids: [],
  user_ids: [],
  description: "",
};
afterEach(cleanup);

test("新增数据库使用弹窗，切换引擎清空参数，连接不再配置角色", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Sources app={app} refresh={() => Promise.resolve()} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "新增数据库连接" }));
  const dialog = within(screen.getByRole("dialog"));
  await dialog.findByText(/系统人力库 · SQLite/);
  expect(dialog.queryByText(/来源角色/)).toBeNull();
  fireEvent.change(dialog.getByLabelText("主机"), {
    target: { value: "old.example.org" },
  });
  fireEvent.click(dialog.getByRole("button", { name: "Oracle" }));
  expect(dialog.getByLabelText("服务名")).toBeTruthy();
  expect(dialog.getByLabelText<HTMLInputElement>("主机").value).toBe("");
  fireEvent.click(dialog.getByRole("button", { name: "达梦 DM" }));
  expect(dialog.getByLabelText<HTMLInputElement>("端口").value).toBe("5236");
  fireEvent.click(dialog.getByRole("button", { name: "MySQL" }));
  expect(dialog.queryByLabelText("模式")).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: "海量 Vastbase" }));
  expect(dialog.getByLabelText<HTMLInputElement>("端口").value).toBe("5432");
  fireEvent.click(dialog.getByRole("button", { name: "取消" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("智能体树保留应用和智能体主键", () => {
  const choose = rs.fn();
  render(
    <ManagedAgentTree
      apps={[app]}
      rows={[
        {
          id: "one",
          description: "",
          soul: "",
          app_id: "hr",
          app_name: "人力资源",
          owner: "admin",
          display_name: "人员助手",
          follow_up: true,
          all_members: false,
          updated_at: "",
        },
      ]}
      value={{}}
      choose={choose}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "人员助手" }));
  expect(choose).toHaveBeenCalledWith({ app: "hr", agent: "one" });
  expect(screen.getByText("未归属应用")).toBeTruthy();
});

test("公司用量下钻使用公司主键", () => {
  const next = rs.fn();
  render(
    <UsageGroups
      view="company"
      rows={[
        {
          company_id: "c1",
          company_name: "北京公司",
          records: 2,
          users: 1,
          llm_call_count: 3,
          total_tokens: 125,
          total_input_tokens: 100,
          total_output_tokens: 25,
        },
      ]}
      total={500}
      onSelect={next}
    />,
  );
  expect(screen.getByText("25.0%")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "账号" }));
  expect(next).toHaveBeenCalledWith("account", {
    company_id: "c1",
    label: "北京公司",
  });
});
