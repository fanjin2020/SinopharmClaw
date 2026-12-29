import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import {
  api,
  type Context,
  type Published,
  type Step,
} from "@/components/workspace/skill-studio/api";
import { CopyDraft } from "@/components/workspace/skill-studio/copy-draft";

rs.mock("@/components/workspace/skill-studio/api", () => ({ api: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const step: Step = {
  asset_id: "income",
  version: 2,
  group: "公司",
  chart: "bar",
  ranking: "top",
  limit: 5,
};
const published = {
  id: "base",
  title: "收入月报",
  purpose: "核对营业收入",
  revision: 3,
  skill: "studio-base",
  automatic: true,
  agent_id: "a",
  agent_name: "经营分析",
  charts: [{ ...step, restricted: "不公开的附加信息" }],
  rules: ["受限规则原文"],
  baselines: [{ basis: "独立台账原文" }],
  review_id: "ticket",
};
const context: Context = {
  root: "/ops",
  busy: false,
  run: (work) => work(),
  reload: rs.fn(async () => undefined),
  data: {
    actions: ["author"],
    assets: [],
    companies: [],
    agents: [],
    documents: [],
    drafts: [],
    published: [published],
    reviews: [],
    events: [],
  },
};
const onSaved = rs.fn();
const view = (skill: Published = published, ctx = context) => (
  <CopyDraft context={ctx} published={skill} onSaved={onSaved} />
);
const click = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));

test("预览继承内容、补充项和权限，取消或来源修订变化均不创建草稿", () => {
  const { rerender } = render(view());
  click("复制为我的草稿");
  expect(screen.getByText("收入月报（副本）")).toBeTruthy();
  expect(screen.getByText("核对营业收入")).toBeTruthy();
  expect(screen.getByText(/回归用例.*独立对账基准/)).toBeTruthy();
  expect(screen.getByText(/审批.*发布权/)).toBeTruthy();
  expect(screen.queryByText(/原文|不公开的附加信息/)).toBeNull();
  click("取消");
  expect(screen.queryByRole("dialog")).toBeNull();
  click("复制为我的草稿");
  rerender(view({ ...published, revision: 4 }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(api).not.toHaveBeenCalled();
});

test("确认后只创建私有修订，保留指标版本和排名，剔除其余数据", async () => {
  const body = {
    title: "收入月报（副本）",
    purpose: published.purpose,
    steps: [step],
    rules: [],
    questions: [],
    cases: [],
    references: [],
  };
  const saved = { id: "new", revision: 1, body };
  rs.mocked(api).mockResolvedValueOnce(saved);
  render(view());
  click("复制为我的草稿");
  expect(api).not.toHaveBeenCalled();
  click("确认创建草稿");
  await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
  expect(api).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledWith("/ops/drafts", { revision: 0, body });
  expect(context.reload).toHaveBeenCalledTimes(1);
});

test("失去编写权后关闭预览并撤下复制入口", () => {
  const { rerender } = render(view());
  click("复制为我的草稿");
  rerender(
    view(published, { ...context, data: { ...context.data, actions: [] } }),
  );
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText("复制为我的草稿")).toBeNull();
  expect(api).not.toHaveBeenCalled();
});
