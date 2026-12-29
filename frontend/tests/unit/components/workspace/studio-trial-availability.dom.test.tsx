import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";

import {
  api,
  type Context,
  type Draft,
  type Published,
  type Step,
  type Trial,
} from "@/components/workspace/skill-studio/api";
import {
  AvailabilityNotice,
  TrialAvailability,
  type Availability,
} from "@/components/workspace/skill-studio/trial-availability";

rs.mock("@/components/workspace/skill-studio/api", () => ({ api: rs.fn() }));

beforeEach(() => {
  rs.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});
afterEach(() => {
  cleanup();
  rs.useRealTimers();
  rs.resetAllMocks();
});

const settle = () => act(() => rs.advanceTimersByTimeAsync(500));
const context: Context = {
  root: "/app",
  busy: false,
  run: (work) => work(),
  reload: () => Promise.resolve(),
  data: {
    actions: [],
    assets: [],
    companies: [],
    agents: [],
    reviews: [],
    drafts: [],
    published: [],
    documents: [],
    events: [],
  },
};
const steps: Step[] = [
  { asset_id: "sales", version: 2, group: "公司", chart: "table" },
];
const published: Published = {
  id: "sales",
  agent_id: "report",
  revision: 3,
  title: "经营统计",
  purpose: "月报",
  skill: "sales",
  agent_name: "报表",
  automatic: false,
  charts: [],
};
const trial: Trial = {
  mode: "live",
  perspective: "self",
  month: "2026-11",
  companies: ["A"],
  comparison: "同比",
};
const closedMetrics = [{ name: "人数", state: "closed" as const }];
const unresolved: Availability = {
  state: "unknown",
  latest_closed: null,
  periods: [
    {
      month: "2026-11",
      baseline: false,
      state: "closed",
      metrics: closedMetrics,
    },
    { month: "2025-11", baseline: true, state: "unknown", metrics: [] },
  ],
};
const pending: Availability = {
  state: "pending",
  latest_closed: "2026-10",
  periods: [
    {
      month: "2026-11",
      baseline: false,
      state: "pending",
      metrics: [...closedMetrics, { name: "人工成本", state: "pending" }],
    },
    {
      month: "2025-11",
      baseline: true,
      state: "closed",
      metrics: closedMetrics,
    },
  ],
};
test("普通成员按发布版本和已选公司核验基期，只在确认后切换单月", async () => {
  rs.mocked(api).mockResolvedValue(pending);
  const onSelect = rs.fn();
  const props = { context, published, steps: [], trial, onSelect };
  const { rerender } = render(<TrialAvailability {...props} />);
  await settle();
  expect(api).toHaveBeenCalledWith(
    "/app/availability",
    {
      skill_id: "sales",
      agent_id: "report",
      revision: 3,
      trial,
    },
    expect.any(AbortSignal),
  );
  expect(screen.getByText(/人数.*已关账.*人工成本.*待结账/)).toBeTruthy();
  expect(onSelect).not.toHaveBeenCalled();
  rerender(
    <TrialAvailability {...props} trial={{ ...trial, companies: ["A"] }} />,
  );
  await settle();
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: /2026-10/ }));
  expect(onSelect).toHaveBeenCalledWith("2026-10", "");
});

test("追问用已有预检显示期间，确认提交前不另发请求", async () => {
  const onSelect = rs.fn();
  const props = {
    result: pending,
    busy: false,
    trial: { month: trial.month, comparison: trial.comparison },
    onSelect,
  };
  const { rerender } = render(<AvailabilityNotice {...props} />);
  await settle();
  expect(api).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "重新核验" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /2026-10/ }));
  expect(onSelect).toHaveBeenCalledWith("2026-10", "");
  rerender(
    <AvailabilityNotice
      {...props}
      trial={{ ...props.trial, month: "2026-10" }}
    />,
  );
  expect(screen.queryByText(/人工成本/)).toBeNull();
  expect(screen.getByText(/关账状态未知/)).toBeTruthy();
});

test("切换公司后，旧范围迟到的预检不会替换当前的关账状态", async () => {
  let complete!: (value: unknown) => void;
  const delayed = new Promise((resolve) => {
    complete = resolve;
  });
  rs.mocked(api).mockReturnValueOnce(delayed).mockResolvedValueOnce(unresolved);
  const props = { context, published, steps: [], trial, onSelect: rs.fn() };
  const { rerender } = render(<TrialAvailability {...props} />);
  await settle();
  const firstSignal = rs.mocked(api).mock.calls[0]?.[2];
  rerender(
    <TrialAvailability {...props} trial={{ ...trial, companies: ["B"] }} />,
  );
  expect(firstSignal?.aborted).toBe(true);
  await settle();
  await act(async () => {
    complete(pending);
    await delayed;
  });
  expect(screen.getByText(/基期.*2025-11.*关账状态未知/)).toBeTruthy();
  expect(screen.queryByText(/人工成本/)).toBeNull();
  expect(screen.queryByRole("button", { name: /2026-10/ })).toBeNull();
});

test("未保存的草稿仅传步骤，已保存的草稿绑定修订，跨年切换保持期间长度", async () => {
  const range = {
    ...trial,
    month: "2026-02",
    end_month: "2026-04",
    comparison: "" as const,
  };
  const onSelect = rs.fn();
  const props = { context, steps, trial: range, onSelect };
  rs.mocked(api).mockResolvedValue({
    state: "pending",
    latest_closed: "2026-01",
    periods: ["2026-02", "2026-03", "2026-04"].map((month) => ({
      month,
      baseline: false,
      state: "pending",
      metrics: [],
    })),
  });
  const { rerender } = render(<TrialAvailability {...props} steps={[]} />);
  await settle();
  expect(api).not.toHaveBeenCalled();
  rerender(<TrialAvailability {...props} />);
  await settle();
  expect(api).toHaveBeenCalledWith(
    "/app/availability",
    { steps, trial: range },
    expect.any(AbortSignal),
  );
  fireEvent.click(screen.getByRole("button", { name: /2025-11 至 2026-01/ }));
  expect(onSelect).toHaveBeenCalledWith("2025-11", "2026-01");
  const record: Draft = {
    id: "draft",
    revision: 2,
    body: {
      title: "月报",
      purpose: "统计",
      steps,
      rules: [],
      questions: [],
      cases: [],
      references: [],
    },
  };
  rerender(<TrialAvailability {...props} record={record} />);
  expect(screen.queryByRole("button", { name: /2026-01/ })).toBeNull();
  await settle();
  expect(api).toHaveBeenLastCalledWith(
    "/app/availability",
    {
      skill_id: "draft",
      revision: 2,
      trial: range,
    },
    expect.any(AbortSignal),
  );
});

test("非法期间不请求，预检失败和证据缺失都能重试且不回显内部错误", async () => {
  rs.mocked(api)
    .mockRejectedValueOnce(new Error("不公开的内部错误"))
    .mockResolvedValueOnce({ state: "closed" })
    .mockResolvedValueOnce(unresolved);
  const props = { context, published, steps: [], trial, onSelect: rs.fn() };
  const { rerender } = render(
    <TrialAvailability {...props} trial={{ ...trial, end_month: "2026-01" }} />,
  );
  await settle();
  expect(api).not.toHaveBeenCalled();
  rerender(<TrialAvailability {...props} />);
  await settle();
  expect(screen.queryByText(/内部错误/)).toBeNull();
  for (let i = 0; i < 2; i++) {
    expect(screen.getByText(/关账状态未知/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重新核验" }));
    await settle();
  }
  expect(screen.getByText(/基期.*2025-11.*关账状态未知/)).toBeTruthy();
  expect(props.onSelect).not.toHaveBeenCalled();
});

test("区间环比按等长基期核验，错月或缺少关账依据不能建议已关账期间", async () => {
  const sample = {
    state: "closed",
    latest_closed: "2026-03",
    periods: ["2026-01", "2026-02", "2025-11", "2025-12"].map(
      (month, index) => ({
        month,
        baseline: index >= 2,
        state: "closed",
        metrics: closedMetrics,
      }),
    ),
  };
  rs.mocked(api)
    .mockResolvedValueOnce({
      ...sample,
      periods: sample.periods.map((p) =>
        p.baseline ? { ...p, month: "2025-12" } : p,
      ),
    })
    .mockResolvedValueOnce({
      ...sample,
      periods: sample.periods.map((p) => ({ ...p, metrics: [] })),
    })
    .mockResolvedValueOnce(sample);
  render(
    <TrialAvailability
      context={context}
      published={published}
      trial={{
        ...trial,
        comparison: "环比",
        month: "2026-01",
        end_month: "2026-02",
      }}
      onSelect={rs.fn()}
    />,
  );
  await settle();
  for (let i = 0; i < 2; i++) {
    expect(screen.queryByRole("button", { name: /2026-03/ })).toBeNull();
    expect(screen.getByText(/关账状态未知/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重新核验" }));
    await settle();
  }
  expect(
    screen.getByRole("button", { name: /2026-02 至 2026-03/ }),
  ).toBeTruthy();
});
