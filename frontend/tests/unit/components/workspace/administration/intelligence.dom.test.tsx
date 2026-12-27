import { afterEach, expect, test, rs } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { ApiMapping } from "@/components/workspace/administration/applications/api-mapping";
import { JointEditor } from "@/components/workspace/administration/applications/joint-editor";
import { QualityPanel } from "@/components/workspace/administration/applications/quality-panel";
import { AnalysisFeedback } from "@/components/workspace/messages/analysis-feedback";
import { fetch as fetchWithAuth } from "@/core/api/fetcher";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
rs.mock("@/core/config", () => ({ getBackendBaseURL: () => "" }));
rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

const resources = {
  sources: [
    {
      app_id: "a",
      app: "经营",
      source_id: "s1",
      name: "财务数据库",
      metrics: [{ name: "收入", unit: "元" }],
    },
    {
      app_id: "b",
      app: "人力",
      source_id: "s2",
      name: "员工接口",
      metrics: [{ name: "在职人数", unit: "人" }],
    },
  ],
  roles: [{ id: "r", name: "经营分析" }],
  rules: [],
};

test("导入接口定义只生成待核对的字段映射", async () => {
  rs.mocked(directoryApi).mockResolvedValue([
    {
      path: "rows",
      route: "/sales",
      method: "GET",
      company_field: "org",
      value_field: "amt",
      title: "销售",
      parameters: ["page", "size"],
      columns: { amt: { label: "金额", type: "number" } },
    },
  ]);
  render(<ApiMapping />);
  fireEvent.change(screen.getByLabelText("接口定义 JSON"), {
    target: { value: '{"openapi":"3.0.0"}' },
  });
  fireEvent.click(screen.getByText("解析接口定义"));
  fireEvent.click(await screen.findByText("使用此映射"));
  expect(screen.getByLabelText<HTMLInputElement>("公司编码字段").value).toBe(
    "org",
  );
  expect(directoryApi).toHaveBeenCalledTimes(1);
});

test("联合指标草稿引用两个具体来源，不会自行发布", async () => {
  const run = rs.fn().mockResolvedValue(true);
  render(
    <JointEditor
      base="applications/a/"
      catalog={resources}
      run={run}
      busy={false}
    />,
  );
  fireEvent.change(screen.getByLabelText("联合指标名称"), {
    target: { value: "人均收入" },
  });
  fireEvent.change(screen.getByLabelText("输入 1 来源"), {
    target: { value: "s1" },
  });
  fireEvent.change(screen.getByLabelText("输入 2 来源"), {
    target: { value: "s2" },
  });
  fireEvent.change(screen.getByLabelText("联合计算公式"), {
    target: { value: "[A]/[B]" },
  });
  fireEvent.click(screen.getByLabelText("经营分析"));
  fireEvent.click(screen.getByText("保存联合草稿"));
  await waitFor(() =>
    expect(run).toHaveBeenCalledWith(
      "joint",
      "POST",
      expect.objectContaining({
        name: "人均收入",
        roles: ["r"],
        parts: [
          expect.objectContaining({ metric: "收入" }),
          expect.objectContaining({ metric: "在职人数" }),
        ],
      }),
    ),
  );
  expect(run).toHaveBeenCalledTimes(1);
});

test("反馈只带诊断编号和用户主动提供的词条", async () => {
  rs.mocked(fetchWithAuth).mockResolvedValue(
    new Response("{}", { status: 200 }),
  );
  render(
    <AnalysisFeedback context={{ feedback_id: "id1", metric: "在职人数" }} />,
  );
  fireEvent.click(screen.getByText("问答反馈"));
  fireEvent.change(screen.getByLabelText("业务用语或纠正建议"), {
    target: { value: "实有人数" },
  });
  fireEvent.click(screen.getByText("建议别名"));
  await waitFor(() =>
    expect(fetchWithAuth).toHaveBeenCalledWith(
      "/api/v1/analysis/feedback/id1",
      expect.objectContaining({
        body: JSON.stringify({ rating: "suggest", suggestion: "实有人数" }),
      }),
    ),
  );
});

test("业务评价选择口径错误时只提交诊断分类", async () => {
  rs.mocked(fetchWithAuth).mockResolvedValue(new Response("{}"));
  render(
    <AnalysisFeedback context={{ feedback_id: "id2", metric: "敏感名称" }} />,
  );
  fireEvent.click(screen.getByText("问答反馈"));
  fireEvent.change(screen.getByLabelText("纠正原因"), {
    target: { value: "metric" },
  });
  fireEvent.click(screen.getByText("需要纠正"));
  await waitFor(() =>
    expect(fetchWithAuth).toHaveBeenCalledWith(
      "/api/v1/analysis/feedback/id2",
      expect.objectContaining({
        body: JSON.stringify({
          rating: "wrong",
          suggestion: "",
          reason: "metric",
        }),
      }),
    ),
  );
});

test("质量用例由管理员手动回归", async () => {
  const run = rs.fn().mockResolvedValue(true);
  render(
    <QualityPanel
      catalog={resources}
      run={run}
      busy={false}
      data={{
        stats: [],
        terms: [],
        pending: [],
        cases: [
          { id: "q", question: "202601收入", expected: "60", tolerance: "0" },
        ],
      }}
    />,
  );
  expect(run).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("复测"));
  expect(run).toHaveBeenCalledWith("quality/cases/q/run", "POST");
});

test("刷新导致来源顺序变化时，审批仍绑定原来选择的来源和指标", () => {
  const run = rs.fn().mockResolvedValue(true);
  const data = {
    stats: [],
    terms: [],
    cases: [],
    pending: [
      {
        id: "s",
        created_at: "2026-12-13T00:00:00Z",
        metric: "",
        suggestion: "总营收",
        outcome: "miss",
      },
    ],
  };
  const panel = (catalog: typeof resources) => (
    <QualityPanel catalog={catalog} run={run} busy={false} data={data} />
  );
  const { rerender } = render(panel(resources));
  const option = screen.getByText<HTMLOptionElement>("财务数据库 / 收入");
  fireEvent.change(screen.getByLabelText("目标指标"), {
    target: { value: option.value },
  });
  rerender(panel({ ...resources, sources: [...resources.sources].reverse() }));
  fireEvent.click(screen.getByText("批准别名"));
  expect(run).toHaveBeenCalledWith("quality/review/s", "POST", {
    accept: true,
    source_id: "s1",
    metric: "收入",
    alias: "总营收",
  });
});

test("普通聊天回答没有诊断编号时不显示反馈入口", () => {
  render(<AnalysisFeedback context={{ metric: "无来源" }} />);
  expect(screen.queryByText("问答反馈")).toBeNull();
});

test("旧口径通过的用例不会计入当前验收摘要", () => {
  const run = rs.fn(async () => true);
  render(
    <QualityPanel
      catalog={{ sources: [], roles: [], rules: [] }}
      busy={false}
      run={run}
      data={{
        stats: [],
        pending: [],
        terms: [],
        cases: [
          {
            id: "numeric",
            question: "202601 人数",
            expected: "12",
            tolerance: "0",
            last_result: {
              passed: true,
              stale: true,
              outcome: "ok",
              at: "2026-12-20T01:00:00Z",
            },
          },
          {
            id: "clarify",
            question: "人数",
            expected: "澄清",
            tolerance: "0",
            last_result: {
              passed: true,
              stale: false,
              outcome: "condition",
              at: "2026-12-21T01:00:00Z",
            },
          },
        ],
      }}
    />,
  );
  expect(screen.getByText(/当前口径通过 1 条 · 待复测 1 条/)).toBeTruthy();
  expect(screen.getByText(/待复测 · 来源或指标口径已变更/)).toBeTruthy();
});
