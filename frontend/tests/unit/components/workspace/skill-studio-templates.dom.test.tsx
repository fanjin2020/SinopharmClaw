import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import {
  api,
  type Asset,
  type Blueprint,
  type Workspace,
} from "@/components/workspace/skill-studio/api";
import { Studio } from "@/components/workspace/skill-studio/studio";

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
