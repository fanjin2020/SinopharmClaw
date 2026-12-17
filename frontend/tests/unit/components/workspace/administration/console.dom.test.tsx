import { afterEach, expect, test, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
  waitFor,
} from "@testing-library/react";

import { Sources } from "@/components/workspace/administration/applications/sources";
import { ManagedAgentTree } from "@/components/workspace/administration/managed-agent-tree";
import { UsageGroups } from "@/components/workspace/administration/usage-groups";
import type { Application } from "@/core/organization/applications";
import { directoryApi } from "@/core/organization/directory";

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
  expect(dialog.queryByLabelText("可学习的表或视图")).toBeNull();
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

test("每条数据库连接都有相同操作，授权和草稿分别控制可用状态", () => {
  const source = {
    id: "external",
    kind: "database" as const,
    name: "人力数据",
    connection: "postgresql",
    host: "db.test",
    port: 5433,
    enabled: true,
    revision: 2,
    keywords: [],
    has_secret: true,
    has_draft: false,
    published: false,
  };
  render(
    <Sources
      app={{
        ...app,
        sources: [
          source,
          {
            ...source,
            id: "local",
            name: "内置连接",
            connection: "system-hr",
            host: "",
            has_draft: true,
          },
        ],
        database_targets: [
          {
            host: "db.test",
            port: 5433,
            revision: 0,
            enabled: false,
            active: false,
            blocked: false,
          },
        ],
      }}
      refresh={() => Promise.resolve()}
    />,
  );
  const external = within(screen.getByRole("article", { name: "人力数据" }));
  const local = within(screen.getByRole("article", { name: "内置连接" }));
  for (const name of [
    "验证连接",
    "浏览数据库",
    "选择业务表",
    "全量学习",
    "增量学习",
    "字段管理",
    "关联管理",
    "指标管理",
  ]) {
    expect(
      external.getByRole<HTMLButtonElement>("button", { name }).disabled,
    ).toBe(true);
    expect(
      local.getByRole<HTMLButtonElement>("button", { name }).disabled,
    ).toBe(false);
  }
  fireEvent.click(external.getByText("去授权"));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(/db.test/)).toBeTruthy();
  expect(dialog.getByRole("button", { name: "批准访问" })).toBeTruthy();
});

test("目录提示失效表名，支持搜索、筛选全选和按版本保存", async () => {
  const refresh = rs.fn(async () => undefined);
  const source = {
    id: "one",
    kind: "database" as const,
    name: "人力数据",
    connection: "postgresql",
    host: "db.test",
    port: 5433,
    enabled: true,
    revision: 3,
    keywords: [],
    has_secret: true,
    has_draft: false,
    published: false,
    tables: ["hr"],
  };
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      db_schema: "public",
      saved_schema: "public",
      schemas: ["public"],
      objects: [
        { name: "公司信息表", kind: "table" },
        { name: "员工视图", kind: "view" },
      ],
      missing: ["hr"],
      selected: [],
      revision: 3,
    })
    .mockResolvedValueOnce({ revision: 4 });
  render(
    <Sources
      app={{
        ...app,
        sources: [source],
        database_targets: [
          {
            host: "db.test",
            port: 5433,
            revision: 1,
            enabled: true,
            active: true,
            blocked: false,
          },
        ],
      }}
      refresh={refresh}
    />,
  );
  fireEvent.click(screen.getByText("浏览数据库"));
  const dialog = within(screen.getByRole("dialog"));
  expect(await dialog.findByText(/「hr」/)).toBeTruthy();
  fireEvent.click(dialog.getByText("选择业务表"));
  fireEvent.change(dialog.getByLabelText("搜索表或视图"), {
    target: { value: "员工" },
  });
  fireEvent.click(dialog.getByText("全选筛选结果"));
  fireEvent.click(dialog.getByText("保存选择"));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(directoryApi).toHaveBeenCalledWith(
    "applications/hr/sources/one/selection",
    "PUT",
    { db_schema: "public", revision: 3, tables: ["员工视图"] },
  );
});
