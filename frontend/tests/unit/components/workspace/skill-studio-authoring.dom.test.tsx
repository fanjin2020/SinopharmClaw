import { afterEach, expect, rs, test } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";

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
rs.mock("@/components/workspace/skill-studio/trial-availability", () => ({
  TrialAvailability: () => null,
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

function ask(message: string) {
  fireEvent.change(screen.getByLabelText("访谈需求"), {
    target: { value: message },
  });
  fireEvent.click(screen.getByText("生成候选卡片"));
}

test("从需求入口建稿只预填输入，不自动发起访谈", () => {
  render(
    <Builder
      context={context}
      initialRequest="按月看销售收入"
      onClose={() => undefined}
    />,
  );
  expect(screen.getByLabelText<HTMLTextAreaElement>("访谈需求").value).toBe(
    "按月看销售收入",
  );
  expect(api).not.toHaveBeenCalled();
});

const sales = context.data.assets[0]!;
const people = {
  ...sales,
  id: "people",
  name: "期末人数",
  version: 1,
  unit: "人",
};
const variants = [
  { ...sales, version: 1, meaning: "已开票", closed_through: "2026-10" },
  { ...sales, meaning: "按确认日统计", closed_through: "2026-11" },
];
const catalog = {
  ...context,
  data: { ...context.data, assets: [people, ...variants] },
};
const existing = { id: "stored", revision: 3, body };

test("标题目的尚空时保留手选人数，同名指标点选版本后原句不变，逐项采纳和撤销", async () => {
  const chosen = { asset_id: "people", version: 1, group: "", chart: "table" };
  rs.mocked(api)
    .mockResolvedValueOnce({
      message: "请选一个销售口径",
      candidates: variants,
      source: "local",
    })
    .mockResolvedValueOnce({
      source: "local",
      message: "请核对新增指标。",
      changed_fields: ["title", "purpose", "steps"],
      proposal: {
        ...body,
        steps: [chosen, ...body.steps],
        cases: [{ month: "2026-01", expected: "available" }],
      },
    });
  render(<Builder context={catalog} onClose={() => undefined} />);
  fireEvent.click(screen.getByLabelText("添加期末人数"));
  ask("再加销售收入");
  const choose = await screen.findByText("选择销售收入 V2");
  expect(screen.getAllByText("按确认日统计").length).toBeGreaterThan(1);
  expect(
    screen.getAllByText(/元 · 公司 · 已关账至 2026-11/).length,
  ).toBeGreaterThan(1);
  fireEvent.click(choose);
  expect(await screen.findByText("请核对新增指标。")).toBeTruthy();
  expect(rs.mocked(api).mock.calls[1]?.[1]).toEqual(
    expect.objectContaining({
      message: "再加销售收入",
      manual_fields: ["steps"],
      editing: expect.objectContaining({
        title: "",
        purpose: "",
        steps: [chosen],
      }),
      selections: [{ asset_id: "sales", version: 2 }],
    }),
  );
  fireEvent.click(screen.getByLabelText("采纳业务任务"));
  fireEvent.click(screen.getByText("采用候选"));
  expect(screen.getByText("1. 期末人数 · V1")).toBeTruthy();
  expect(screen.getByText("2. 销售收入 · V2")).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("技能名称").value).toBe(
    body.title,
  );
  expect(screen.getByLabelText<HTMLTextAreaElement>("业务任务").value).toBe("");
  expect(screen.queryByLabelText("回归月份")).toBeNull();
  fireEvent.click(screen.getByText("逐项撤销"));
  fireEvent.click(screen.getByText("撤销技能名称"));
  expect(screen.getByLabelText<HTMLInputElement>("技能名称").value).toBe("");
  expect(screen.getByText("2. 销售收入 · V2")).toBeTruthy();
  fireEvent.click(screen.getByText("撤销上次采纳"));
  expect(screen.queryByText("2. 销售收入 · V2")).toBeNull();
  expect(screen.getByText("1. 期末人数 · V1")).toBeTruthy();
});

test("仅采纳已匹配项后保留尚缺的口径、原句和手动申请说明", async () => {
  rs.mocked(api).mockResolvedValueOnce({
    message: "已找到销售收入",
    source: "local",
    can_request_metric: true,
    unmet: ["当前目录中没有已确认的预算口径"],
    proposal: body,
  });
  render(<Builder context={context} onClose={() => undefined} />);
  const original = "销售收入与预算对比";
  ask(original);
  fireEvent.click(await screen.findByText("申请补充指标"));
  const request = screen.getByLabelText<HTMLTextAreaElement>("指标申请说明");
  expect(request.value).not.toContain(original);
  fireEvent.change(request, { target: { value: "请补充预算口径" } });
  fireEvent.click(screen.getByText("仅采纳已匹配项"));
  expect(screen.getByLabelText<HTMLTextAreaElement>("访谈需求").value).toBe(
    original,
  );
  expect(screen.getByLabelText<HTMLTextAreaElement>("指标申请说明").value).toBe(
    "请补充预算口径",
  );
  expect(screen.getByText(/仍需补充.*预算口径/)).toBeTruthy();
  expect(screen.getByText("1. 销售收入 · V2")).toBeTruthy();
});

test("手写越界排名保留原输入，修正前不能保存、试跑或继续访谈", () => {
  render(
    <Builder
      context={context}
      initial={existing}
      initialRequest="给我柱状图"
      onClose={() => undefined}
    />,
  );
  fireEvent.change(screen.getByLabelText("排名顺序"), {
    target: { value: "top" },
  });
  const limit = screen.getByLabelText<HTMLInputElement>("显示组数");
  fireEvent.change(limit, { target: { value: "100" } });
  expect(limit.value).toBe("100");
  expect(screen.getByText(/请输入 1 到 80/)).toBeTruthy();
  for (const label of ["保存修订", "本人试跑", "生成候选卡片"])
    expect(screen.getByText(label).hasAttribute("disabled")).toBe(true);
  fireEvent.change(limit, { target: { value: "5" } });
  expect(screen.getByText("保存修订").hasAttribute("disabled")).toBe(false);
  expect(screen.getByText("生成候选卡片").hasAttribute("disabled")).toBe(false);
});

test("已选版本不可用时不会替换成其它版本", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({ message: "选择版本", candidates: variants })
    .mockResolvedValueOnce({
      message: "失效回包",
      proposal: { ...body, steps: [{ ...body.steps[0]!, version: 1 }] },
    });
  render(<Builder context={catalog} onClose={() => undefined} />);
  ask("看销售收入");
  fireEvent.click(await screen.findByText("选择销售收入 V2"));
  expect(await screen.findByText(/候选与已选版本/)).toBeTruthy();
  expect(screen.queryByText("采用候选")).toBeNull();
});

test("模型超时保留需求，按原修订重试；仅试跑只应用比较方式", async () => {
  rs.mocked(api)
    .mockResolvedValueOnce({
      message: "可继续手选",
      source: "local",
      reason: "MODEL_TIMEOUT",
      retryable: true,
    })
    .mockResolvedValueOnce({
      source: "model",
      scope: "trial",
      revision: 3,
      message: "仅试跑",
      comparison: "环比",
      proposal: { ...body, title: "不应覆写", rules: ["新规则"] },
    });
  render(
    <Builder context={context} initial={existing} onClose={() => undefined} />,
  );
  fireEvent.click(screen.getByLabelText("仅本次试跑"));
  ask("改成环比");
  expect(
    await screen.findByText(/本地匹配.*模型暂不可用，已按目录匹配/),
  ).toBeTruthy();
  expect(screen.getByLabelText<HTMLTextAreaElement>("访谈需求").value).toBe(
    "改成环比",
  );
  fireEvent.click(screen.getByText("重试模型建议"));
  expect(await screen.findByText("模型建议")).toBeTruthy();
  expect(rs.mocked(api).mock.calls[1]?.[1]).toEqual({
    message: "改成环比",
    scope: "trial",
    comparison: "",
    current: body,
    draft_id: "stored",
    revision: 3,
  });
  expect(screen.queryByText("采纳技能名称")).toBeNull();
  fireEvent.click(screen.getByText("仅应用到本次试跑"));
  expect(screen.getByLabelText<HTMLSelectElement>("比较方式").value).toBe(
    "环比",
  );
  expect(screen.getByLabelText<HTMLInputElement>("技能名称").value).toBe(
    body.title,
  );
  expect(screen.getByText("保存修订").hasAttribute("disabled")).toBe(true);
});

test("原文冲突保留手写规则；修改需求、草稿、试跑对比、目录或基础修订使建议失效", async () => {
  const reply = {
    proposal: { ...body, rules: ["模型建议的规则"], purpose: "按月复核" },
    message: "确认任务",
    conflicts: ["待核对排名"],
    conflict_fields: ["rules"],
  };
  rs.mocked(api).mockResolvedValue(reply);
  const view = render(
    <Builder context={context} initial={existing} onClose={() => undefined} />,
  );
  const input =
    screen.getByLabelText<HTMLTextAreaElement>(/报告规则（每行一条）/);
  fireEvent.change(input, { target: { value: "不要覆盖原文" } });
  ask("取消排名");
  fireEvent.click(await screen.findByText("采用候选"));
  expect(input.value).toBe("不要覆盖原文");
  expect(screen.getByText(/请核对并修正报告规则/)).toBeTruthy();
  const edits = [
    () =>
      fireEvent.change(screen.getByLabelText("访谈需求"), {
        target: { value: "已更改" },
      }),
    () =>
      fireEvent.change(screen.getByLabelText("技能名称"), {
        target: { value: "手写标题" },
      }),
    () =>
      fireEvent.change(screen.getByLabelText("比较方式"), {
        target: { value: "同比" },
      }),
    () =>
      view.rerender(
        <Builder
          context={catalog}
          initial={existing}
          onClose={() => undefined}
        />,
      ),
    () =>
      view.rerender(
        <Builder
          context={{
            ...catalog,
            data: { ...catalog.data, drafts: [{ ...existing, revision: 4 }] },
          }}
          initial={existing}
          onClose={() => undefined}
        />,
      ),
  ];
  for (const edit of edits) {
    ask("继续修改");
    expect(await screen.findByText("采用候选")).toBeTruthy();
    edit();
    expect(screen.queryByText("采用候选")).toBeNull();
  }
  expect(screen.getByText(/已有更新的草稿修订/)).toBeTruthy();
});

test("迟到的回包和不匹配修订均不得出现可采纳候选", async () => {
  let resolve!: (value: unknown) => void;
  const promise = new Promise<unknown>((done) => {
    resolve = done;
  });
  rs.mocked(api)
    .mockImplementationOnce(() => promise)
    .mockResolvedValueOnce({
      message: "选择一个排名方向",
      unmet: ["选择一个排名方向"],
    })
    .mockResolvedValueOnce({
      revision: 2,
      message: "旧修订",
      proposal: { ...body, title: "旧版本" },
    });
  render(
    <Builder context={context} initial={existing} onClose={() => undefined} />,
  );
  ask("看销售收入");
  ask("前五名及后五名");
  expect(await screen.findByText("选择一个排名方向")).toBeTruthy();
  expect(screen.getAllByText(/选择一个排名方向/)).toHaveLength(1);
  expect(screen.queryByText("申请补充指标")).toBeNull();
  await act(async () => {
    resolve({ message: "迟到的回复", proposal: { ...body, title: "旧需求" } });
    await promise;
  });
  expect(screen.queryByText("迟到的回复")).toBeNull();
  ask("改为前五名");
  expect(await screen.findByText(/修订或修改范围已变化/)).toBeTruthy();
  expect(screen.queryByText("采用候选")).toBeNull();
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
