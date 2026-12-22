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
import { useState } from "react";

import { Sources } from "@/components/workspace/administration/applications/sources";
import { ManagedAgentTree } from "@/components/workspace/administration/managed-agent-tree";
import { UsageGroups } from "@/components/workspace/administration/usage-groups";
import { zhCN } from "@/core/i18n/locales/zh-CN";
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
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));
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

function renderSources(content: React.ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      {content}
    </QueryClientProvider>,
  );
}

test("新增数据库使用弹窗，切换引擎清空参数，连接不再配置角色", async () => {
  renderSources(<Sources app={app} refresh={() => Promise.resolve()} />);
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

test("主操作随连接进度变化，未授权的连接不能验证、选表或管理字段", () => {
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
  renderSources(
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
  fireEvent.click(external.getByText("更多操作"));
  fireEvent.click(local.getByText("更多操作"));
  expect(local.getByRole("button", { name: "维护数据" })).toBeTruthy();
  for (const name of [
    "验证连接",
    "浏览并选表",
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
  fireEvent.click(external.getByRole("button", { name: "批准访问" }));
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
  renderSources(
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
  expect(screen.queryByRole("button", { name: "选择业务表" })).toBeNull();
  expect(screen.queryByRole("button", { name: "浏览数据库" })).toBeNull();
  const browse = screen.queryByRole("button", { name: "浏览并选表" });
  if (!browse) fireEvent.click(screen.getByText("更多操作"));
  fireEvent.click(screen.getByRole("button", { name: "浏览并选表" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(await dialog.findByText(/「hr」/)).toBeTruthy();
  expect(dialog.queryByRole("button", { name: "选择业务表" })).toBeNull();
  expect(dialog.getByLabelText("员工视图")).toBeTruthy();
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

const catalog = {
  revision: 3,
  db_schema: "public",
  saved_schema: "public",
  schemas: ["public", "finance"],
  objects: [
    { name: "部门表", kind: "table" },
    { name: "人工成本表", kind: "table" },
    { name: "费用视图", kind: "view" },
  ],
  missing: [],
  selected: ["部门表"],
};
function openCatalog(hasDraft = false) {
  const refresh = rs.fn(async () => undefined);
  renderSources(
    <Sources
      app={{
        ...app,
        sources: [
          {
            id: "one",
            kind: "database",
            name: "人力数据",
            connection: "system-hr",
            tables: ["部门表"],
            revision: 3,
            enabled: true,
            keywords: [],
            has_secret: false,
            has_draft: hasDraft,
            published: hasDraft,
          },
        ],
      }}
      refresh={refresh}
    />,
  );
  const browse = screen.queryByRole("button", { name: "浏览并选表" });
  if (!browse) fireEvent.click(screen.getByText("更多操作"));
  fireEvent.click(screen.getByRole("button", { name: "浏览并选表" }));
  return { dialog: within(screen.getByRole("dialog")), refresh };
}

test("同一窗口加载已选对象，只浏览或撤销后关闭都不提交", async () => {
  rs.mocked(directoryApi).mockClear().mockResolvedValueOnce(catalog);
  const { dialog, refresh } = openCatalog();
  const existing = await dialog.findByLabelText<HTMLInputElement>("部门表");
  const save = dialog.getByRole<HTMLButtonElement>("button", {
    name: "保存选择",
  });
  expect(existing.checked).toBe(true);
  expect(save.disabled).toBe(true);
  fireEvent.click(dialog.getByLabelText("人工成本表"));
  expect(save.disabled).toBe(false);
  fireEvent.click(dialog.getByRole("button", { name: "恢复原选择" }));
  expect(save.disabled).toBe(true);
  fireEvent.click(dialog.getByRole("button", { name: "关闭" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(directoryApi).toHaveBeenCalledTimes(1);
  expect(refresh).not.toHaveBeenCalled();
});

test("选表可跨页、搜索和筛选视图，取消本页选择不丢失其他页", async () => {
  const objects = Array.from({ length: 40 }, (_, i) => ({
    name: "业务表" + (i + 1),
    kind: "table",
  }));
  rs.mocked(directoryApi)
    .mockClear()
    .mockResolvedValueOnce({
      ...catalog,
      objects: [...objects, ...catalog.objects],
      selected: ["业务表1"],
    })
    .mockResolvedValueOnce({ revision: 4 });
  const { dialog, refresh } = openCatalog();
  await dialog.findByLabelText("业务表1");
  fireEvent.click(dialog.getByRole("button", { name: "下一页" }));
  fireEvent.click(dialog.getByLabelText("费用视图"));
  fireEvent.change(dialog.getByLabelText("搜索表或视图"), {
    target: { value: "成本" },
  });
  fireEvent.click(dialog.getByLabelText("人工成本表"));
  fireEvent.change(dialog.getByLabelText("搜索表或视图"), {
    target: { value: "" },
  });
  fireEvent.change(dialog.getByLabelText("对象类型"), {
    target: { value: "view" },
  });
  fireEvent.click(dialog.getByRole("button", { name: "取消本页选择" }));
  fireEvent.change(dialog.getByLabelText("对象类型"), {
    target: { value: "all" },
  });
  fireEvent.click(dialog.getByLabelText("只看已选"));
  expect(dialog.getByLabelText<HTMLInputElement>("人工成本表").checked).toBe(
    true,
  );
  expect(dialog.getByLabelText<HTMLInputElement>("业务表1").checked).toBe(true);
  expect(dialog.queryByLabelText("费用视图")).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: "保存选择" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(directoryApi).toHaveBeenCalledTimes(2);
  expect(directoryApi).toHaveBeenLastCalledWith(
    "applications/hr/sources/one/selection",
    "PUT",
    { db_schema: "public", tables: ["业务表1", "人工成本表"], revision: 3 },
  );
});

test("跨模式浏览各自记住勾选，只保存当前模式，替换已发布范围必须确认", async () => {
  const finance = { ...catalog, db_schema: "finance", selected: [] };
  rs.mocked(directoryApi)
    .mockClear()
    .mockResolvedValueOnce(catalog)
    .mockResolvedValueOnce(finance)
    .mockResolvedValueOnce(catalog)
    .mockResolvedValueOnce(finance)
    .mockResolvedValueOnce({ revision: 4 });
  const confirm = rs
    .spyOn(window, "confirm")
    .mockReturnValueOnce(false)
    .mockReturnValue(true);
  try {
    const { dialog, refresh } = openCatalog(true);
    fireEvent.click(await dialog.findByLabelText("人工成本表"));
    const changeSchema = (name: string) =>
      fireEvent.change(dialog.getByLabelText("模式"), {
        target: { value: name },
      });
    changeSchema("finance");
    const other = await dialog.findByLabelText<HTMLInputElement>("人工成本表");
    expect(other.checked).toBe(false);
    fireEvent.click(dialog.getByLabelText("费用视图"));
    changeSchema("public");
    expect(
      (await dialog.findByLabelText<HTMLInputElement>("人工成本表")).checked,
    ).toBe(true);
    changeSchema("finance");
    expect(
      (await dialog.findByLabelText<HTMLInputElement>("费用视图")).checked,
    ).toBe(true);
    fireEvent.click(dialog.getByRole("button", { name: "保存选择" }));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("角色授权"));
    expect(directoryApi).toHaveBeenCalledTimes(4);
    fireEvent.click(dialog.getByRole("button", { name: "保存选择" }));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(directoryApi).toHaveBeenLastCalledWith(
      "applications/hr/sources/one/selection",
      "PUT",
      { db_schema: "finance", tables: ["费用视图"], revision: 3 },
    );
  } finally {
    confirm.mockRestore();
  }
});

test("保存失败保留勾选，误关窗口可取消，再试只提交一次新版本", async () => {
  rs.mocked(directoryApi)
    .mockClear()
    .mockResolvedValueOnce(catalog)
    .mockRejectedValueOnce(new Error("目录暂时不可用"))
    .mockResolvedValueOnce({ revision: 4 });
  const confirm = rs.spyOn(window, "confirm").mockReturnValue(false);
  try {
    const { dialog, refresh } = openCatalog();
    fireEvent.click(await dialog.findByLabelText("人工成本表"));
    fireEvent.click(dialog.getByRole("button", { name: "保存选择" }));
    await dialog.findByText("目录暂时不可用");
    fireEvent.click(dialog.getByRole("button", { name: "关闭" }));
    expect(confirm).toHaveBeenCalledOnce();
    expect(dialog.getByLabelText<HTMLInputElement>("人工成本表").checked).toBe(
      true,
    );
    fireEvent.click(dialog.getByRole("button", { name: "保存选择" }));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(screen.queryByRole("dialog")).toBeNull();
  } finally {
    confirm.mockRestore();
  }
});

test("一个模式到达 128 个对象时仍可取消，不能继续添加", async () => {
  const names = Array.from({ length: 129 }, (_, i) => "列举对象" + (i + 1));
  rs.mocked(directoryApi)
    .mockClear()
    .mockResolvedValueOnce({
      ...catalog,
      selected: names.slice(0, 128),
      objects: names.map((name) => ({ name, kind: "table" })),
    });
  const { dialog } = openCatalog();
  const search = await dialog.findByLabelText("搜索表或视图");
  fireEvent.change(search, { target: { value: "列举对象129" } });
  expect(dialog.getByLabelText<HTMLInputElement>("列举对象129").disabled).toBe(
    true,
  );
  fireEvent.change(search, { target: { value: "列举对象128" } });
  fireEvent.click(dialog.getByLabelText("列举对象128"));
  fireEvent.change(search, { target: { value: "列举对象129" } });
  expect(dialog.getByLabelText<HTMLInputElement>("列举对象129").disabled).toBe(
    false,
  );
  fireEvent.click(dialog.getByLabelText("列举对象129"));
  expect(
    dialog.getByRole<HTMLButtonElement>("button", { name: "保存选择" })
      .disabled,
  ).toBe(false);
  expect(directoryApi).toHaveBeenCalledTimes(1);
});

test("目录版本变化后不使用旧来源的勾选或草稿状态保存", async () => {
  rs.mocked(directoryApi)
    .mockClear()
    .mockResolvedValueOnce({ ...catalog, revision: 4 });
  const { dialog } = openCatalog();
  expect((await dialog.findByRole("alert")).textContent).toContain(
    "连接配置已变更",
  );
  expect(dialog.queryByText("保存选择")).toBeNull();
  expect(directoryApi).toHaveBeenCalledTimes(1);
});

test("指标深链接只读取当前应用已有字典的来源，来源移除后不回退到其他来源", async () => {
  const source = {
    id: "people",
    kind: "database" as const,
    name: "人员档案",
    keywords: [],
    has_secret: false,
    published: false,
    enabled: true,
    connection: "system-hr",
    has_draft: true,
    revision: 1,
  };
  rs.mocked(directoryApi).mockReset();
  rs.mocked(directoryApi).mockResolvedValue({
    revision: 1,
    tables: {
      staff: { label: "人员档案", enabled: true, mode: "code", fields: {} },
    },
    relations: [],
    metrics: [],
  });
  const refresh = () => Promise.resolve();
  renderSources(
    <Sources
      app={{ ...app, sources: [source] }}
      tab="metrics"
      requestedSource="people"
      requestedMetric="月末在岗人数"
      onSourceChange={rs.fn()}
      refresh={refresh}
    />,
  );
  const search = await screen.findByPlaceholderText("搜索名称、别名或口径");
  expect((search as HTMLInputElement).value).toBe("月末在岗人数");
  expect(rs.mocked(directoryApi).mock.calls[0]?.[0]).toMatch(
    /applications\/hr\/sources\/people\/knowledge$/,
  );
  cleanup();
  rs.mocked(directoryApi).mockClear();
  renderSources(
    <Sources
      app={{ ...app, sources: [source] }}
      tab="metrics"
      requestedSource="removed"
      onSourceChange={rs.fn()}
      refresh={refresh}
    />,
  );
  expect(screen.getByRole("alert").textContent).toContain(
    "数据源或字典已不可用",
  );
  expect(directoryApi).not.toHaveBeenCalled();
});

test("新外部连接先批准目标地址，再验证，验证成功后才进入选表", async () => {
  const source = {
    id: "new",
    kind: "database" as const,
    name: "待接入",
    connection: "postgresql",
    host: "data.example.test",
    port: 5432,
    enabled: true,
    revision: 1,
    has_secret: true,
    has_draft: false,
    published: false,
    keywords: [],
  };
  const secretTarget = {
    host: "other.example.test",
    port: 5432,
    revision: 1,
    enabled: true,
    active: true,
    blocked: false,
  };
  const target = {
    host: source.host,
    port: source.port,
    revision: 0,
    enabled: false,
    active: false,
    blocked: false,
  };
  const checked = {
    ok: true,
    checked_at: "2026-12-22T01:00:00Z",
    message: "连接成功",
  };
  rs.mocked(directoryApi).mockReset();
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({})
    .mockResolvedValueOnce(checked);
  const consent = rs.spyOn(window, "confirm").mockReturnValue(true);

  function Fixture() {
    const [phase, advance] = useState(0);
    const record = phase > 1 ? { ...source, last_check: checked } : source;
    return (
      <Sources
        app={{
          ...app,
          sources: [record],
          database_targets: [
            { ...target, active: phase > 0, enabled: phase > 0 },
            secretTarget,
          ],
        }}
        refresh={async () => {
          advance((value) => value + 1);
        }}
      />
    );
  }

  renderSources(<Fixture />);
  fireEvent.click(screen.getByRole("button", { name: "批准访问" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.queryByText(/other.example.test/)).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: "批准访问" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(directoryApi).toHaveBeenCalledTimes(1);
  expect(directoryApi).toHaveBeenCalledWith(
    "applications/hr/database-targets",
    "PUT",
    { host: target.host, port: target.port, revision: 0, enabled: true },
  );
  fireEvent.click(screen.getByRole("button", { name: "验证连接" }));
  await screen.findByRole("button", { name: "浏览并选表" });
  expect(directoryApi).toHaveBeenNthCalledWith(
    2,
    "applications/hr/sources/new/verify",
    "POST",
  );
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "浏览并选表" })
      .disabled,
  ).toBe(false);
  consent.mockRestore();
});
