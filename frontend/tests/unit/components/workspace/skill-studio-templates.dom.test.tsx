import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import {
  api,
  type Asset,
  type Blueprint,
  type Context,
  type Workspace,
} from "@/components/workspace/skill-studio/api";
import { Studio } from "@/components/workspace/skill-studio/studio";
import { BlueprintTemplates } from "@/components/workspace/skill-studio/templates";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "test-user", email: "user@example.test" } }),
}));

rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const asset: Asset = {
  id: "people",
  version: 2,
  name: "在岗人数",
  meaning: "已审核的在岗人数",
  unit: "人",
  groups: ["公司"],
  enabled: true,
  allow_export: false,
  minimum_people: 5,
};
const workspace: Workspace = {
  actions: ["author"],
  agents: [],
  assets: [
    asset,
    { ...asset, version: 1 },
    { ...asset, id: "pay", version: 1, name: "总薪酬", unit: "元" },
    { ...asset, id: "retired", name: "待复核人力数据", stale: true },
  ],
  companies: [],
  documents: [],
  drafts: [],
  events: [],
  published: [],
  reviews: [],
};

test("工坊模板仅用本应用的有效版本创建并打开可编辑草稿", async () => {
  const mock = rs.mocked(api);
  mock
    .mockResolvedValueOnce({ admin: false, apps: [{ id: "hr", name: "人力" }] })
    .mockResolvedValueOnce(workspace)
    .mockImplementationOnce(async (...[_path, body]) => ({
      id: "new-draft",
      revision: 1,
      body: (body as { body: Blueprint }).body,
    }))
    .mockResolvedValueOnce(workspace);
  render(<Studio />);
  fireEvent.click(await screen.findByRole("button", { name: "我的草稿" }));
  fireEvent.change(screen.getByLabelText("选择模板"), {
    target: { value: "people" },
  });
  const save = screen.getByRole("button", { name: "保存为可编辑草稿" });
  expect((save as HTMLButtonElement).disabled).toBe(true);
  expect(
    screen.queryAllByRole("option", { name: /待复核人力数据/ }),
  ).toHaveLength(0);

  fireEvent.change(screen.getByLabelText("人员规模指标"), {
    target: { value: "people/2" },
  });
  fireEvent.change(screen.getByLabelText("人员规模指标分组"), {
    target: { value: "公司" },
  });
  const salary = screen.getByLabelText<HTMLSelectElement>("薪酬结构指标");
  expect(
    Array.from(salary.options).find((option) => option.value === "people/1")
      ?.disabled,
  ).toBe(true);
  fireEvent.change(salary, { target: { value: "pay/1" } });
  fireEvent.click(save);

  expect(await screen.findByRole("button", { name: "草稿列表" })).toBeTruthy();
  expect(mock).toHaveBeenCalledWith("/hr/drafts", {
    revision: 0,
    body: expect.objectContaining({
      title: "人员与薪酬结构月报",
      steps: [
        { asset_id: "people", version: 2, group: "公司", chart: "bar" },
        { asset_id: "pay", version: 1, group: "", chart: "bar" },
      ],
    }),
  });
});

const income = {
  ...asset,
  id: "income",
  name: "营业收入（元）",
  meaning: "本月已确认的营业收入",
  unit: "元",
};

function showTemplate(id: string, assets: Asset[]) {
  const context: Context = {
    root: "/hr",
    data: { ...workspace, assets },
    run: (work) => work(),
    busy: false,
    reload: async () => undefined,
  };
  const view = (items: Asset[]) => (
    <BlueprintTemplates
      context={{ ...context, data: { ...context.data, assets: items } }}
      onSaved={rs.fn()}
    />
  );
  const { rerender } = render(view(assets));
  choose("选择模板", id);
  return (items: Asset[]) => rerender(view(items));
}

function field(label: string) {
  return screen.getByLabelText<HTMLSelectElement>(label);
}

function choose(label: string, value: string) {
  fireEvent.change(field(label), { target: { value } });
}

function match() {
  fireEvent.click(screen.getByRole("button", { name: "一键智能匹配指标" }));
}

function saveButton() {
  return screen.getByRole<HTMLButtonElement>("button", {
    name: "保存为可编辑草稿",
  });
}

test("单位、期末及零分项没有业务依据，缺少的用途逐项留空", () => {
  showTemplate("people", [{ ...asset, name: "期末在岗人数" }, income]);
  match();
  expect(field("人员规模指标").value).toBe("people/2");
  expect(field("薪酬结构指标").value).toBe("");
  expect(screen.getByText(/未找到符合.*薪酬结构指标/)).toBeTruthy();
  expect(saveButton().disabled).toBe(true);
  choose("选择模板", "expenses");
  match();
  expect(field("实际费用指标").value).toBe("");
  expect(field("批准预算指标").value).toBe("");
  expect(saveButton().disabled).toBe(true);
  choose("选择模板", "risk");
  match();
  expect(field("期末余额指标").value).toBe("");
});

test("多版本先澄清，手选锁定版本和分组，目录失效不能用另一版补位", () => {
  const refresh = showTemplate("people", workspace.assets);
  match();
  expect(field("人员规模指标").value).toBe("");
  expect(field("薪酬结构指标").value).toBe("pay/1");
  choose("人员规模指标", "people/1");
  choose("薪酬结构指标分组", "");
  match();
  expect(field("人员规模指标").value).toBe("people/1");
  expect(field("人员规模指标分组").value).toBe("");
  expect(field("薪酬结构指标分组").value).toBe("");
  expect(saveButton().disabled).toBe(false);
  refresh(workspace.assets.filter((item) => item !== workspace.assets[1]));
  match();
  expect(field("人员规模指标").value).toBe("");
  expect(saveButton().disabled).toBe(true);
  expect(screen.getByText(/已锁定的版本或分组不可用/)).toBeTruthy();
  choose("人员规模指标", "people/2");
  expect(saveButton().disabled).toBe(false);
});

test("不自动选用单位不相容、仅定义提及、失效或停用的薪酬指标", () => {
  showTemplate("people", [
    asset,
    { ...income, meaning: "计算时不含工资" },
    { ...income, id: "x", name: "薪酬", unit: "%" },
    { ...income, id: "y", name: "薪酬", enabled: false },
    { ...income, id: "z", name: "薪酬", stale: true },
  ]);
  match();
  expect(field("薪酬结构指标").value).toBe("");
});

for (const [direction, label] of [
  ["top", "前5名"],
  ["bottom", "后5名"],
] as const) {
  test(`榜单只写入用户选择的${label}，分组、步骤与文案一致`, () => {
    rs.mocked(api).mockResolvedValue({ id: "ranking" });
    const refresh = showTemplate("ranking", [{ ...income, groups: ["部门"] }]);
    match();
    expect(field("核心经营指标").value).toBe("");
    refresh([income]);
    match();
    expect(field("核心经营指标").value).toBe("income/2");
    expect(saveButton().disabled).toBe(true);
    choose("排名方向", direction);
    fireEvent.click(saveButton());
    expect(api).toHaveBeenCalledWith("/hr/drafts", {
      revision: 0,
      body: expect.objectContaining({
        title: expect.stringContaining(label),
        purpose: expect.stringContaining(label),
        rules: [expect.stringContaining(label)],
        steps: [
          {
            asset_id: "income",
            version: 2,
            group: "公司",
            chart: "bar",
            ranking: direction,
            limit: 5,
          },
        ],
      }),
    });
  });
}
