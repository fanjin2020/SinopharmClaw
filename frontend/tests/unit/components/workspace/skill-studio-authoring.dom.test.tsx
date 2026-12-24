import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import {
  api,
  type Blueprint,
  type Context,
  type Review,
} from "@/components/workspace/skill-studio/api";
import { BlueprintDiff } from "@/components/workspace/skill-studio/blueprint-diff";
import { Builder } from "@/components/workspace/skill-studio/builder";
import { Reviews } from "@/components/workspace/skill-studio/reviews";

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

const body: Blueprint = {
  title: "经营月报",
  purpose: "按月观察销售收入",
  steps: [{ asset_id: "sales", version: 2, chart: "trend", group: "公司" }],
  rules: [],
  questions: [],
  cases: [],
  references: [],
};

const context: Context = {
  root: "/ops",
  data: {
    actions: ["author", "review", "publish"],
    assets: [
      {
        id: "sales",
        version: 2,
        name: "销售收入",
        meaning: "本期确认收入",
        unit: "元",
        groups: ["公司"],
        enabled: true,
        allow_export: false,
        minimum_people: 1,
      },
    ],
    companies: [],
    agents: [],
    drafts: [],
    published: [],
    reviews: [],
    documents: [],
    events: [],
  },
  busy: false,
  run: async (work) => work(),
  reload: async () => undefined,
};

test("采纳访谈建议后用最新蓝图继续访谈，比较方式进入试跑控件", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({
      message: "核对后采纳。",
      proposal: body,
      comparison: "同比",
    })
    .mockResolvedValueOnce({
      message: "已给出候选。",
      proposal: body,
      comparison: "环比",
    });
  render(<Builder context={context} onClose={() => undefined} />);
  const input = screen.getByLabelText("访谈需求");
  fireEvent.change(input, { target: { value: "按公司看销售收入并做同比" } });
  fireEvent.click(screen.getByRole("button", { name: "生成候选卡片" }));
  expect(
    await screen.findByText("销售收入 · V2 · 按公司分组 · 趋势图"),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "采用候选" }));
  const compare = screen.getByLabelText<HTMLSelectElement>("比较方式");
  expect(compare.value).toBe("同比");
  fireEvent.change(input, { target: { value: "改成环比" } });
  fireEvent.click(screen.getByRole("button", { name: "生成候选卡片" }));
  expect(await screen.findByText("试跑对比 · 环比")).toBeTruthy();
  expect(rs.mocked(api).mock.calls[1]).toEqual([
    "/ops/interview",
    { message: "改成环比", current: body },
  ]);
});

test("修订差异用指标和图表中文名称对照版本", () => {
  render(
    <BlueprintDiff
      assets={context.data.assets}
      diff={[
        {
          field: "steps",
          before: [{ ...body.steps[0]!, chart: "bar" }],
          after: body.steps,
        },
      ]}
    />,
  );
  expect(screen.getByText("修改前")).toBeTruthy();
  expect(screen.getByText("销售收入 · V2 · 按公司分组 · 柱状图")).toBeTruthy();
  expect(screen.getByText("销售收入 · V2 · 按公司分组 · 趋势图")).toBeTruthy();
});

test("要求独立发布时，已审核的账号看到提示", () => {
  const item: Review = {
    id: "review",
    revision: 1,
    body,
    author: "author",
    agent_id: "agent",
    own: false,
    status: "approved",
    epoch: 1,
    automatic: false,
    live: false,
    everyone: false,
    changed: false,
    reason: "已核对",
    separate_publisher_needed: true,
  };
  render(
    <Reviews
      context={{ ...context, data: { ...context.data, reviews: [item] } }}
    />,
  );
  expect(screen.getByText("请由其他具备发布权限的账号发布。")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "发布" })).toBeNull();
});
