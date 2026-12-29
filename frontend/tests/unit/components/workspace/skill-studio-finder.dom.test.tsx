import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import { api } from "@/components/workspace/skill-studio/api";
import { Studio } from "@/components/workspace/skill-studio/studio";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "me" } }),
}));
rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));
rs.mock("@/components/workspace/skill-studio/trial-availability", () => ({
  TrialAvailability: () => null,
}));
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
  window.history.replaceState({}, "", "/");
});

const apps = [
  { id: "a", name: "甲应用" },
  { id: "b", name: "乙应用" },
];
const skill = {
  app_id: "b",
  id: "skill",
  title: "经营月报",
  purpose: "按公司查销售",
  asset_view: "销售额 营业收入",
  agent_id: "agent",
  agent_name: "经营助手",
  revision: 1,
  charts: [],
  last_used_at: "2026-01-31T00:00:00Z",
};
const data = {
  assets: [],
  drafts: [],
  actions: [],
  companies: [],
  reviews: [],
  published: [skill],
  agents: [],
  documents: [],
  events: [],
};
const home = { skills: [skill], drafts: [], author_apps: [] };
const asset = {
  id: "x",
  version: 1,
  name: "销售额",
  unit: "元",
  groups: [],
  enabled: true,
  meaning: "已审核销售",
};
const draft = {
  id: "draft",
  revision: 2,
  body: {
    title: "销售草稿",
    purpose: "核对销售额",
    rules: [],
    questions: [],
    steps: [],
    cases: [],
    references: [],
  },
};
const hint = "你这次想看什么？";

test("多应用先找技能，命中同任务时手选，再到指定应用复核当前版本", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({ apps, home, admin: false })
    .mockResolvedValueOnce(data);
  render(<Studio />);
  const input = await screen.findByLabelText(hint);
  expect(api).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledWith("?home=1");
  expect(screen.getByText("最近使用")).toBeTruthy();
  expect(screen.queryByText("立即执行")).toBeNull();
  fireEvent.change(input, { target: { value: "营业收入" } });
  expect(screen.getByText(/指标口径含“营业收入”/)).toBeTruthy();
  fireEvent.change(input, { target: { value: "按公司查销售" } });
  expect(screen.getByText("已有技能可直接用")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /经营月报/ }));
  expect(await screen.findByText("立即执行")).toBeTruthy();
  expect(api).toHaveBeenLastCalledWith("/b");
  expect(screen.queryByText("新建技能")).toBeNull();
});

test("失效版本不改用新版本，撤权后也不从首页恢复同名草稿", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({
      apps,
      admin: false,
      home: {
        ...home,
        author_apps: ["b"],
        drafts: [{ app_id: "b", id: "draft", revision: 2, title: "销售草稿" }],
      },
    })
    .mockResolvedValueOnce({ ...data, published: [{ ...skill, revision: 2 }] });
  render(<Studio />);
  fireEvent.click(await screen.findByText("经营月报"));
  expect(await screen.findByText(/所选技能已变更/)).toBeTruthy();
  expect(screen.queryByText("立即执行")).toBeNull();
  expect(screen.queryByText(/销售草稿/)).toBeNull();
});

test("普通成员无匹配时不显示草稿、资产管理或不可用的其他应用内容", async () => {
  window.history.replaceState({}, "", "?app=a");
  rs.mocked(api)
    .mockResolvedValueOnce({ apps, admin: false })
    .mockResolvedValueOnce({ ...data, drafts: [draft] });
  render(<Studio />);
  fireEvent.change(await screen.findByLabelText(hint), {
    target: { value: "缺项" },
  });
  expect(
    screen.queryByText(/新建|销售草稿|资产管理|指标中心|去数据源|经营月报/),
  ).toBeNull();
  expect(api).toHaveBeenCalledTimes(2);
});

test("按需建稿只预填需求，返回工坊时能继续刚才的编辑", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({ apps: [apps[1]], admin: false })
    .mockResolvedValueOnce({
      ...data,
      actions: ["author"],
      assets: [asset],
      drafts: [draft],
    });
  render(<Studio />);
  const query = "核对本月人工成本";
  fireEvent.change(await screen.findByLabelText(hint), {
    target: { value: query },
  });
  expect(screen.getByText("当前可用目录中没有匹配的技能")).toBeTruthy();
  fireEvent.click(screen.getByText("用此需求新建草稿"));
  const field = screen.getByLabelText<HTMLTextAreaElement>("访谈需求");
  expect(field.value).toBe(query);
  fireEvent.change(field, { target: { value: "修改中的需求" } });
  fireEvent.click(screen.getByText("执行技能"));
  fireEvent.click(screen.getByText("继续当前编辑"));
  expect(field.value).toBe("修改中的需求");
  expect(api).toHaveBeenCalledTimes(2);
});

test("跨应用继续本人草稿，必须在实际应用中复核修订和编写权", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({
      apps,
      admin: false,
      home: {
        ...home,
        author_apps: ["b"],
        drafts: [{ app_id: "b", id: "draft", revision: 2, title: "销售草稿" }],
      },
    })
    .mockResolvedValueOnce({
      ...data,
      drafts: [draft],
      assets: [asset],
      actions: ["author"],
    });
  render(<Studio />);
  fireEvent.click(await screen.findByRole("button", { name: /销售草稿/ }));
  expect(await screen.findByDisplayValue("销售草稿")).toBeTruthy();
  expect(api).toHaveBeenLastCalledWith("/b");
});
