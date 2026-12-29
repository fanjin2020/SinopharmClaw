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
  download,
  type Context,
  type Draft,
  type Published,
  type Result,
} from "@/components/workspace/skill-studio/api";
import { MetricRequest } from "@/components/workspace/skill-studio/metric-request";
import { TrialPanel } from "@/components/workspace/skill-studio/trial";

rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const published: Published = {
  id: "monthly",
  agent_id: "agent",
  agent_name: "核算",
  title: "月报",
  revision: 3,
  skill: "report",
  purpose: "试算",
  charts: [],
  automatic: false,
};
const context: Context = {
  root: "/ops",
  data: {
    actions: [],
    agents: [],
    assets: [],
    drafts: [],
    events: [],
    documents: [],
    published: [published],
    reviews: [],
    companies: [
      { code: "A", name: "甲公司" },
      { code: "B", name: "乙公司" },
    ],
  },
  busy: false,
  run: (work) => work(),
  reload: async () => undefined,
};
const draft: Draft = {
  id: "draft",
  revision: 1,
  body: {
    title: "月报",
    purpose: "核对经营",
    steps: [{ asset_id: "a", version: 1, group: "", chart: "table" }],
    questions: [],
    rules: [],
    references: [],
    cases: [],
  },
};
function reply(code: string): Result {
  return {
    title: code + " 公司月报",
    mode: "live",
    companies: [code],
    proof: "receipt-" + code,
    cells: [],
    citations: [],
    export_allowed: true,
  };
}
function control() {
  const requests: {
    resolve: (result: Result) => void;
    signal?: AbortSignal;
  }[] = [];
  rs.mocked(api).mockImplementation(async (...[path, , signal]) => {
    if (path.endsWith("/availability"))
      return { state: "unknown", latest_closed: null, periods: [] };
    return new Promise<Result>((resolve) => {
      requests.push({ resolve, signal });
    });
  });
  return requests;
}

test("甲公司请求迟到不能覆盖乙公司结果或导出，条件变更也中止下载", async () => {
  const requests = control();
  const onTrialChange = rs.fn();
  render(
    <TrialPanel
      context={context}
      steps={[]}
      published={published}
      onTrialChange={onTrialChange}
    />,
  );
  fireEvent.change(screen.getByLabelText("统计月份"), {
    target: { value: "2026-11" },
  });
  fireEvent.change(screen.getByLabelText("比较方式"), {
    target: { value: "环比" },
  });
  const first = screen.getByLabelText(/甲公司/);
  fireEvent.click(first);
  fireEvent.click(screen.getByText("立即执行"));
  fireEvent.click(first);
  fireEvent.click(screen.getByLabelText(/乙公司/));
  expect(onTrialChange).toHaveBeenLastCalledWith(
    expect.objectContaining({
      month: "2026-11",
      companies: ["B"],
      comparison: "环比",
    }),
  );
  expect(requests[0]?.signal?.aborted).toBe(true);
  fireEvent.click(screen.getByText("立即执行"));
  await act(async () => {
    requests[1]?.resolve(reply("B"));
  });
  await act(async () => {
    requests[0]?.resolve(reply("A"));
  });
  const heading = screen.getByRole("heading", { name: /B 公司月报/ });
  expect(heading.textContent).toContain("乙公司");
  expect(heading.textContent).toContain("2026-11");
  expect(heading.textContent).toContain("环比");
  expect(heading.textContent).toContain("2026-10");
  expect(screen.queryByText(/receipt-A/)).toBeNull();
  fireEvent.click(screen.getByText("导出 PDF"));
  expect(download).toHaveBeenCalledWith(
    "/ops/published/agent/monthly",
    expect.objectContaining({
      companies: ["B"],
      comparison: "环比",
    }),
    "receipt-B",
    "pdf",
    expect.any(AbortSignal),
  );
  fireEvent.change(screen.getByLabelText("统计月份"), {
    target: { value: "2026-12" },
  });
  expect(rs.mocked(download).mock.calls[0]?.[4]?.aborted).toBe(true);
  expect(screen.queryByText("导出 PDF")).toBeNull();
});

test("切回原范围也不接收旧请求，切换修订废弃已在途结果", async () => {
  const requests = control();
  const { rerender } = render(
    <TrialPanel context={context} steps={[]} published={published} />,
  );
  fireEvent.click(screen.getByText("立即执行"));
  const company = screen.getByLabelText(/甲公司/);
  fireEvent.click(company);
  fireEvent.click(company);
  await act(async () => {
    requests[0]?.resolve(reply("A"));
  });
  expect(screen.queryByText("导出 PDF")).toBeNull();
  fireEvent.click(screen.getByText("立即执行"));
  rerender(
    <TrialPanel
      context={context}
      steps={[]}
      published={{ ...published, revision: 4 }}
    />,
  );
  await act(async () => {
    requests[1]?.resolve(reply("B"));
  });
  expect(screen.queryByText("导出 PDF")).toBeNull();
});

test("未明确筛选时订阅使用实际公司快照，修改条件后不再沿用", async () => {
  const requests = control();
  const onTrialChange = rs.fn();
  render(
    <TrialPanel
      context={context}
      steps={[]}
      published={published}
      onTrialChange={onTrialChange}
    />,
  );
  fireEvent.click(screen.getByText("立即执行"));
  await act(async () => {
    requests[0]?.resolve(reply("A"));
  });
  expect(onTrialChange).toHaveBeenLastCalledWith(
    expect.objectContaining({ companies: ["A"] }),
  );
  fireEvent.change(screen.getByLabelText("比较方式"), {
    target: { value: "同比" },
  });
  expect(onTrialChange).toHaveBeenLastCalledWith(
    expect.objectContaining({ companies: [], comparison: "同比" }),
  );
});

test("回包的实际公司超出固定范围时拒绝展示和导出", async () => {
  const requests = control();
  render(<TrialPanel context={context} steps={[]} published={published} />);
  fireEvent.click(screen.getByLabelText(/甲公司/));
  fireEvent.click(screen.getByText("立即执行"));
  await act(async () => {
    requests[0]?.resolve(reply("B"));
  });
  expect(screen.queryByText(/receipt-B/)).toBeNull();
  expect(screen.queryByText("导出 PDF")).toBeNull();
  expect(screen.getByText(/返回的范围或版本/)).toBeTruthy();
});

test("按公司、区间及排名的预览不能保存预期，明确切换回归口径后才能确认", async () => {
  const requests = control();
  const onAddCase = rs.fn();
  render(
    <TrialPanel
      context={context}
      steps={draft.body.steps.map((step) => ({
        ...step,
        ranking: "top",
        limit: 5,
      }))}
      record={draft}
      onAddCase={onAddCase}
    />,
  );
  fireEvent.change(screen.getByLabelText("统计月份"), {
    target: { value: "2026-01" },
  });
  fireEvent.change(screen.getByLabelText(/^结束月/), {
    target: { value: "2026-03" },
  });
  fireEvent.change(screen.getByLabelText("比较方式"), {
    target: { value: "环比" },
  });
  fireEvent.click(screen.getByLabelText(/甲公司/));
  expect(screen.getByText(/环比基期 2025-10 至 2025-12/)).toBeTruthy();
  fireEvent.click(screen.getByText("本人试跑"));
  const candidate = { month: "2026-01", expected: "available" as const };
  await act(async () => {
    requests[0]?.resolve({ ...reply("A"), case_candidate: candidate });
  });
  expect(screen.queryByText("将 2026-01 存为回归用例")).toBeNull();
  fireEvent.click(screen.getByText("按回归口径重新试算"));
  expect(api).toHaveBeenCalledWith(
    "/ops/drafts/draft/1/test",
    {
      month: "2026-01",
      mode: "live",
      perspective: "self",
      companies: [],
      regression: true,
    },
    expect.any(AbortSignal),
  );
  await act(async () => {
    requests[1]?.resolve({
      ...reply("A"),
      case_candidate: candidate,
      export_allowed: false,
    });
  });
  expect(screen.getByText("将 2026-01 存为回归用例")).toBeTruthy();
  expect(onAddCase).not.toHaveBeenCalled();
  expect(screen.queryByText("导出 PDF")).toBeNull();
});

test("外部改比较方式再切回时旧的通过回执不可复现", async () => {
  const requests = control();
  const panel = (value: "" | "同比") => (
    <TrialPanel
      context={context}
      record={draft}
      steps={draft.body.steps}
      comparisonControl={{ value, onChange: rs.fn() }}
    />
  );
  const view = render(panel(""));
  fireEvent.click(screen.getByText("本人试跑"));
  await act(async () => {
    requests[0]?.resolve(reply("A"));
  });
  expect(screen.getByText("导出 PDF")).toBeTruthy();
  view.rerender(panel("同比"));
  view.rerender(panel(""));
  expect(screen.queryByText("导出 PDF")).toBeNull();
});

test("指标申请只整理业务说明，无隐式提交或预填敏感信息", () => {
  render(<MetricRequest />);
  const input = screen.getByLabelText<HTMLTextAreaElement>("指标申请说明");
  expect(input.value).toContain("所需指标及业务定义");
  fireEvent.change(input, { target: { value: "" } });
  expect(screen.getByText("复制申请说明").hasAttribute("disabled")).toBe(true);
  expect(api).not.toHaveBeenCalled();
});

test("预览范围与回归核验并列，待结账候选只在明确确认后加入", async () => {
  const requests = control();
  const onAddCase = rs.fn();
  render(
    <TrialPanel
      context={context}
      steps={draft.body.steps}
      record={draft}
      onAddCase={onAddCase}
    />,
  );
  fireEvent.change(screen.getByLabelText("统计月份"), {
    target: { value: "2026-11" },
  });
  expect(screen.getByText("本次预览")).toBeTruthy();
  expect(screen.getByText("回归核验")).toBeTruthy();
  expect(screen.getByText(/尚未设置预期/)).toBeTruthy();
  fireEvent.click(screen.getByText("本人试跑"));
  const candidate = {
    month: "2026-11",
    expected: "pending" as const,
    states: [{ asset_id: "a", group_key: "g", state: "pending" as const }],
  };
  await act(async () => {
    requests[0]?.resolve({ ...reply("A"), case_candidate: candidate });
  });
  expect(onAddCase).not.toHaveBeenCalled();
  expect(screen.getByText(/预期为待结账/)).toBeTruthy();
  fireEvent.click(screen.getByText("将 2026-11 存为回归用例"));
  expect(onAddCase).toHaveBeenCalledWith(candidate);
  expect(rs.mocked(api).mock.calls[0]?.[1]).not.toHaveProperty("baselines");
});

test("缺基准可直接定位独立台账，试跑实际值不自动写入", async () => {
  const requests = control();
  const data = {
    ...context.data,
    assets: [
      {
        id: "a",
        name: "营业额",
        version: 1,
        unit: "元",
        meaning: "财务统计",
        groups: [],
        minimum_people: 1,
        enabled: true,
        allow_export: false,
      },
    ],
  };
  render(
    <TrialPanel
      context={{ ...context, data }}
      steps={draft.body.steps}
      record={draft}
      cases={[{ month: "2026-01", expected: "available" }]}
    />,
  );
  fireEvent.click(screen.getByText("本人试跑"));
  await act(async () => {
    requests[0]?.resolve({
      ...reply("A"),
      unverified_assets: ["a"],
      checks: [
        { month: "2026-01", actual: "available", passed: false, missing: 1 },
      ],
    });
  });
  fireEvent.click(screen.getByText("补充独立基准"));
  expect(screen.getByText(/数字对账/).closest("details")?.open).toBe(true);
  fireEvent.click(screen.getByText("添加对账基准"));
  expect(screen.getByLabelText<HTMLInputElement>("基准值（元）").value).toBe(
    "",
  );
  expect(screen.getByLabelText<HTMLSelectElement>("回归月份").value).toBe(
    "2026-01",
  );
});
