import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import { SourceLineage } from "@/components/workspace/administration/applications/source-lineage";

const read = rs.fn();
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "admin" } }),
}));
rs.mock("@/core/organization/directory", () => ({
  directoryApi: (path: string) => read(path),
}));

afterEach(() => {
  cleanup();
  read.mockReset();
});

test("高亮本页多级下游并保留来源级可能和授权影响", async () => {
  const metricDestination = {
    app: "app-a",
    source: "source-a",
    metric: "指标甲",
    section: "metrics",
  };
  const root = {
    id: "f",
    label: "t.c",
    kind: "field",
    stage: "published",
    version: "v1",
  };
  const metric = {
    ...root,
    id: "m",
    label: "指标甲",
    kind: "metric",
    destination: metricDestination,
  };
  const asset = { ...root, id: "a", label: "资产甲", kind: "asset" };
  const skill = { ...root, id: "s", label: "技能甲", kind: "skill" };
  const role = { ...root, id: "r", label: "角色甲", kind: "role" };
  const edge = {
    id: "e1",
    version: "e1-v1",
    kind: "field_input",
    certainty: "exact",
    source: "f",
    target: "m",
    status: "有效",
    purposes: [],
  };
  const onlyColumns = {
    fields: [{ table: "t", column: "c" }],
    next_offset: null,
    revision: 4,
    published: true,
    warnings: [],
  };
  const diagram = {
    ...onlyColumns,
    nodes: [root, metric, asset, skill, role],
    edges: [
      edge,
      {
        ...edge,
        id: "e2",
        version: "e2-v1",
        kind: "metric_asset",
        source: "m",
        target: "a",
      },
      {
        ...edge,
        id: "e3",
        version: "e3-v1",
        kind: "asset_step",
        source: "a",
        target: "s",
        certainty: "possible",
      },
      {
        ...edge,
        id: "e4",
        version: "e4-v1",
        kind: "role_impact",
        target: "r",
        purposes: ["group"],
      },
    ],
    snapshot: "a".repeat(64),
    next_offset: 40,
  };
  read.mockImplementation(async (path: string) =>
    path.includes("column=c") ? diagram : onlyColumns,
  );
  const { container } = render(
    <QueryClientProvider client={new QueryClient()}>
      <SourceLineage appId="app-a" sourceId="source-a" />
    </QueryClientProvider>,
  );
  const details = container.querySelector("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle"));
  const field = await screen.findByRole("combobox", { name: "物理列" });
  fireEvent.change(field, {
    target: { value: JSON.stringify(onlyColumns.fields[0]) },
  });
  fireEvent.click(
    await screen.findByRole("button", { name: "基础指标 指标甲" }),
  );
  const relationships = within(screen.getByRole("table"));
  expect(relationships.getByText("技能甲")).toBeTruthy();
  expect(relationships.getByText("来源级可能 · 有效")).toBeTruthy();
  expect(relationships.queryByText("角色甲")).toBeNull();
  expect(
    screen.getByRole("link", { name: "打开管理页" }).getAttribute("href"),
  ).toMatch(/app=app-a.*source=source-a.*section=metrics/);
  fireEvent.click(screen.getByRole("button", { name: "列表" }));
  fireEvent.click(screen.getByRole("button", { name: "显示本页全部" }));
  expect(relationships.getByText("授权影响 · 分组")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "下一页关系" }));
  await waitFor(() =>
    expect(
      read.mock.calls.some(
        ([path]) =>
          path.includes("offset=40") &&
          path.includes("snapshot=" + diagram.snapshot),
      ),
    ).toBe(true),
  );
}, 20000);
