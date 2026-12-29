import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import {
  api,
  type Case,
  type Context,
} from "@/components/workspace/skill-studio/api";
import { describeCase } from "@/components/workspace/skill-studio/blueprint-diff";
import { TrialPanel } from "@/components/workspace/skill-studio/trial";

rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));
// 这里只断言试算条件，期间核验的异步请求由独立用例覆盖。
rs.mock("@/components/workspace/skill-studio/trial-availability", () => ({
  TrialAvailability: () => null,
}));

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const context: Context = {
  root: "/app",
  busy: false,
  run: (work) => work(),
  reload: () => Promise.resolve(),
  data: {
    actions: ["author"],
    companies: [{ code: "A", name: "甲公司" }],
    assets: [],
    agents: [],
    drafts: [],
    reviews: [],
    published: [],
    documents: [],
    events: [],
  },
};

const month = "2026-01";
const response = {
  mode: "live",
  cells: [],
  companies: ["A"],
  citations: [],
  checks: [{ month, passed: true, actual: "available" }],
};

test("已保存的混合用例分开列出缺数原因，旧版用例不推测逐组状态", () => {
  expect(describeCase({ month, expected: "available" }, [])).toEqual([]);
  const item: Case = {
    month,
    expected: "mixed",
    states: [
      { asset_id: "a", group_key: "a".repeat(64), state: "pending" },
      { asset_id: "b", group_key: "b".repeat(64), state: "unavailable" },
      { asset_id: "b", group_key: "c".repeat(64), state: "undefined" },
    ],
  };
  expect(describeCase(item, [])).toEqual([
    "a · 待结账 1 格",
    "b · 无可披露数据 1 格",
    "b · 不可计算 1 格",
  ]);
});

test("有筛选和排名的预览须先按回归范围重新试算，保存服务端逐组预期", async () => {
  const save = rs.fn();
  const passed = rs.fn();
  const candidate: Case = {
    month,
    expected: "mixed",
    states: [
      { asset_id: "sales", group_key: "a".repeat(64), state: "pending" },
      { asset_id: "sales", group_key: "b".repeat(64), state: "value" },
    ],
  };
  rs.mocked(api)
    .mockResolvedValueOnce(response)
    .mockResolvedValueOnce({
      ...response,
      case_candidate: candidate,
      unverified_assets: ["sales"],
    });
  render(
    <TrialPanel
      context={context}
      record={{
        id: "draft",
        revision: 2,
        body: {
          title: "月报",
          purpose: "核对收入",
          steps: [],
          rules: [],
          cases: [],
          questions: [],
          references: [],
        },
      }}
      steps={[
        {
          asset_id: "sales",
          version: 1,
          group: "公司",
          ranking: "top",
          chart: "table",
        },
      ]}
      onAddCase={save}
      onPassed={passed}
    />,
  );
  fireEvent.change(screen.getByLabelText("统计月份"), {
    target: { value: month },
  });
  fireEvent.change(screen.getByLabelText(/结束月/), {
    target: { value: "2026-02" },
  });
  fireEvent.change(screen.getByLabelText(/比较方式/), {
    target: { value: "同比" },
  });
  fireEvent.click(screen.getByLabelText(/甲公司/));
  expect(
    screen.getByText(/逐个单月.*全部授权公司.*不比较.*不截断排名/, {
      selector: "dd",
    }),
  ).toBeTruthy();
  fireEvent.click(screen.getByText("本人试跑"));
  const retry = await screen.findByText("按回归口径重新试算");
  expect(screen.queryByText(/存为回归用例/)).toBeNull();
  expect(
    screen.getByText(
      /回归范围为 2026-01 单月、全部授权公司，不比较、不截断排名。/,
    ),
  ).toBeTruthy();
  fireEvent.click(retry);
  fireEvent.click(await screen.findByText(/存为回归用例/));
  expect(api).toHaveBeenLastCalledWith(
    "/app/drafts/draft/2/test",
    {
      month,
      mode: "live",
      companies: [],
      perspective: "self",
      regression: true,
    },
    expect.any(AbortSignal),
  );
  expect(save).toHaveBeenCalledWith(candidate);
  expect(passed).toHaveBeenLastCalledWith(false);
});
