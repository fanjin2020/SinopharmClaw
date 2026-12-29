import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import {
  api,
  type Context,
  type Review,
  type Workspace,
} from "@/components/workspace/skill-studio/api";
import { Reviews } from "@/components/workspace/skill-studio/reviews";

rs.mock("@/components/workspace/skill-studio/api", () => ({ api: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const review: Review = {
  id: "ticket",
  draft_id: "draft",
  revision: 7,
  author: "owner",
  target: "经营助手",
  agent_id: "agent",
  own: false,
  status: "pending",
  epoch: 3,
  automatic: false,
  live: false,
  everyone: false,
  changed: false,
  reason: "",
  asset_names: ["月销售"],
  asset_details: [
    { definition: "按签收日期归属", unit: "元", require_balance: true },
  ],
  body: {
    title: "经营月报",
    purpose: "复核各公司销售情况",
    steps: [
      {
        asset_id: "sales",
        version: 2,
        chart: "bar",
        group: "公司",
        ranking: "top",
        limit: 5,
      },
    ],
    rules: ["沿用的规则", "展示前五名"],
    questions: ["月销售前五名"],
    references: [],
    cases: [{ month: "2026-11", expected: "available" }],
  },
};
function context(item: Review, extra: Partial<Workspace> = {}): Context {
  return {
    root: "/ops",
    data: {
      actions: ["review", "publish"],
      assets: [],
      companies: [],
      agents: [],
      drafts: [],
      published: [],
      documents: [],
      events: [],
      reviews: [item],
      ...extra,
    },
    run: async (work) => work(),
    reload: async () => undefined,
    busy: false,
  };
}

test("只比较服务端返回的同一绑定，展示获准口径、逐月核验和调度影响，折叠沿用的规则", () => {
  const item: Review = {
    ...review,
    baseline: {
      revision: 2,
      live: true,
      automatic: true,
      asset_names: ["月销售"],
      asset_details: [
        { definition: "按发货日期归属", unit: "元", require_balance: true },
      ],
      body: {
        ...review.body,
        purpose: "复核总体销售情况",
        steps: [{ asset_id: "sales", version: 1, chart: "table", group: "" }],
        rules: ["沿用的规则", "展示汇总"],
      },
    },
    checks: [
      {
        month: "2026-11",
        passed: true,
        compared: 4,
        matched: 4,
        missing: 0,
        matched_assets: ["sales"],
      },
    ],
    compared: 4,
  };
  const { container } = render(<Reviews context={context(item)} />);
  const diff = within(screen.getByRole("region", { name: "版本对比" }));
  expect(diff.getByText(/当前绑定 V2/)).toBeTruthy();
  expect(diff.getByText(/拟发布 V7/)).toBeTruthy();
  expect(diff.getByText(/按发货日期归属/)).toBeTruthy();
  expect(diff.getByText(/按签收日期归属/)).toBeTruthy();
  expect(diff.getByText(/月销售 · V1 · 汇总 · 表格/)).toBeTruthy();
  expect(
    diff.getByText(/月销售 · V2 · 按公司分组 · 柱状图 · 前5名/),
  ).toBeTruthy();
  expect(diff.getByText(/展示汇总/)).toBeTruthy();
  expect(diff.getByText(/展示前五名/)).toBeTruthy();
  expect(diff.queryByText(/沿用的规则/)).toBeNull();
  expect(screen.getByText(/沿用的规则/).closest("details")?.open).toBe(false);
  expect(screen.getByText(/2026-11 · 通过 · 数字相符 4\/4/)).toBeTruthy();
  expect(screen.getByText(/必核指标已核对.*月销售/)).toBeTruthy();
  expect(screen.getByText(/改为仅手选/)).toBeTruthy();
  expect(screen.getByText(/受影响订阅数未提供/)).toBeTruthy();
  expect(container.textContent).not.toContain("sales");
  expect(api).not.toHaveBeenCalled();
});

test("缺少证据时不认作首次发布、无缺口或本版已验证，不根据近期执行推断准确率", () => {
  const event = {
    created_at: "2026-12-28T00:00:00Z",
    operation: "test",
    target: "secret-org",
    outcome: "ok",
  };
  const { container } = render(
    <Reviews
      context={context(review, {
        events: [
          event,
          { ...event, operation: "execute", outcome: "403" },
          { ...event, operation: "unknown-internal", outcome: "raw-error" },
        ],
      })}
    />,
  );
  expect(screen.getByText(/未提供可比较的绑定版本/)).toBeTruthy();
  expect(screen.getByText(/未提供逐月回归结果/)).toBeTruthy();
  expect(screen.getByText(/必核指标待确认.*月销售/)).toBeTruthy();
  expect(screen.getByText(/复核执行权限/)).toBeTruthy();
  expect(container.textContent).not.toMatch(
    /secret-org|unknown-internal|raw-error|首次发布|准确率|2026-11 · 通过/,
  );
});

test("逐月回归异常与必核缺口分开提示，不从其他指标的核对数推断通过", () => {
  render(
    <Reviews
      context={context({
        ...review,
        baseline: null,
        compared: 3,
        checks: [
          {
            month: "2026-11",
            passed: false,
            compared: 3,
            matched: 2,
            missing: 1,
            states_matched: false,
            matched_assets: ["another"],
          },
        ],
      })}
    />,
  );
  expect(screen.getByText(/首次发布/)).toBeTruthy();
  expect(screen.getByText(/2026-11 · 未通过 · 数字相符 2\/3/)).toBeTruthy();
  expect(screen.getByText(/缺少 1 项必核基准/)).toBeTruthy();
  expect(screen.getByText(/请补充独立基准.*月销售/)).toBeTruthy();
  expect(screen.getByText(/预期状态不符/)).toBeTruthy();
});

test("受限内容不进入对比、审批动作或编辑入口", () => {
  const { container } = render(
    <Reviews
      context={context({
        ...review,
        content_restricted: true,
        own: false,
        baseline: { ...review, revision: 1 },
      })}
      onEdit={rs.fn()}
    />,
  );
  expect(screen.getByText(/无权查看完整业务口径/)).toBeTruthy();
  expect(container.textContent).not.toMatch(
    /月销售|签收日期|经营月报|查看审核内容/,
  );
  expect(screen.queryByRole("button", { name: "审核通过" })).toBeNull();
  expect(api).not.toHaveBeenCalled();
});

test("选择退回位置不提交申请，需手填理由并单独点击驳回", async () => {
  rs.mocked(api).mockResolvedValue({ conflicts: 0 });
  render(<Reviews context={context(review)} />);
  fireEvent.change(screen.getByLabelText("退回修改项"), {
    target: { value: "rules" },
  });
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "驳回" }).disabled,
  ).toBe(true);
  fireEvent.change(screen.getByLabelText("审核或变更理由"), {
    target: { value: "请修正规则" },
  });
  expect(api).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "驳回" }));
  await waitFor(() =>
    expect(api).toHaveBeenCalledWith("/ops/reviews/ticket", {
      action: "reject",
      reason: "【报告规则】请修正规则",
      epoch: 3,
    }),
  );
  expect(api).toHaveBeenCalledTimes(1);
});

test("仅允许作者从退回意见打开同一草稿的最新修订，且不自动提交", async () => {
  const item = {
    ...review,
    own: true,
    status: "rejected",
    reason: "【报告规则】请修正规则",
  };
  const draft = {
    id: "draft",
    revision: 9,
    body: { ...review.body, references: [] },
  };
  const data = {
    actions: ["author"],
    drafts: [{ ...draft, id: "other" }, draft],
  };
  const edit = rs.fn();
  const { rerender } = render(
    <>
      <Reviews context={context(item, data)} onEdit={edit} />
      <div data-review-draft="draft">
        <label data-review-field="rules">
          报告规则输入
          <textarea />
        </label>
      </div>
    </>,
  );
  fireEvent.click(screen.getByRole("button", { name: /修改报告规则/ }));
  expect(edit).toHaveBeenCalledWith(draft);
  await waitFor(() =>
    expect(document.activeElement).toBe(screen.getByLabelText("报告规则输入")),
  );
  rerender(
    <Reviews context={context({ ...item, own: false }, data)} onEdit={edit} />,
  );
  expect(screen.queryByRole("button", { name: /修改报告规则/ })).toBeNull();
  expect(api).not.toHaveBeenCalled();
});

test("筛选及清空筛选都按新授权读取，不恢复旧审批动作和近期操作", async () => {
  const events = [
    {
      created_at: "2026-12-28T00:00:00Z",
      operation: "test",
      target: "draft",
      outcome: "ok",
    },
  ];
  const narrowed = context(
    { ...review, own: true },
    { actions: ["author"], events: [] },
  ).data;
  rs.mocked(api).mockResolvedValue(narrowed);
  render(<Reviews context={context(review, { events })} />);
  expect(screen.getByText(/本应用最近 1 条操作/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "审核通过" })).toBeTruthy();
  for (const state of ["pending", ""]) {
    fireEvent.change(screen.getByLabelText("筛选状态"), {
      target: { value: state },
    });
    fireEvent.click(screen.getByRole("button", { name: "按条件查询" }));
    expect(await screen.findByText(/我的申请/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "审核通过" })).toBeNull();
    expect(screen.queryByText(/本应用最近/)).toBeNull();
  }
  expect(api).toHaveBeenCalledTimes(2);
});

test("同名同版指标替换仍提示变更，保留操作人分离约束", () => {
  const step = review.body.steps[0]!;
  const baseline = {
    ...review,
    body: { ...review.body, steps: [{ ...step, asset_id: "other" }] },
    revision: 2,
    live: true,
  };
  render(
    <Reviews
      context={context({
        ...review,
        baseline,
        status: "approved",
        separate_publisher_needed: true,
      })}
    />,
  );
  expect(screen.getByText(/所用指标、分解因子或顺序已变更/)).toBeTruthy();
  expect(screen.getByText(/请由其他具备发布权限/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "发布" })).toBeNull();
  expect(api).not.toHaveBeenCalled();
});
