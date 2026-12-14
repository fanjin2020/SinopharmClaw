import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  render,
  screen,
  fireEvent,
  waitFor,
} from "@testing-library/react";

import { DispatchConsole } from "@/components/workspace/administration/routing/console";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});
const seed = {
  agents: [
    {
      id: "a",
      name: "人力顾问",
      description: "人事分析",
      app: "hr",
      skills: { payroll: "薪资统计", staff: "员工分布" },
    },
    {
      id: "b",
      name: "财务顾问",
      app: "fin",
      description: "财务分析",
      skills: { sales: "销售分析" },
    },
  ],
  samples: [],
  events: [],
  versions: [],
  active: "",
  revision: 0,
  settings: {
    enabled: true,
    auto_agents: true,
    auto_skills: true,
    threshold: 0.44,
    margin: 0.07,
    inherit: true,
    scheduled: false,
  },
};
test("系统管理员可以试问并同时看到智能体和技能，不触发模型训练", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce(seed)
    .mockResolvedValueOnce({
      state: "skill",
      agent: "a",
      skill: "payroll",
      score: 0.93,
      candidates: [{ name: "人力顾问", id: "a", score: 0.93 }],
      period: "2026年",
      intent: "报告",
      sources: [],
    });
  render(<DispatchConsole />);
  fireEvent.change(await screen.findByLabelText("试问内容"), {
    target: { value: "2026年薪资报告" },
  });
  fireEvent.click(screen.getByText("测试调度"));
  expect(await screen.findByText("人力顾问 / payroll")).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledWith("dispatch/preview", "POST", {
    question: "2026年薪资报告",
  });
  expect(directoryApi).toHaveBeenCalledTimes(2);
});

test("切换标注智能体后，已选择的旧技能不随样本提交", async () => {
  rs.mocked(directoryApi).mockResolvedValue(seed);
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("训练样本"));
  fireEvent.change(screen.getByLabelText("目标智能体"), {
    target: { value: "a" },
  });
  fireEvent.change(screen.getByLabelText("目标技能"), {
    target: { value: "payroll" },
  });
  fireEvent.change(screen.getByLabelText("目标智能体"), {
    target: { value: "b" },
  });
  expect(screen.queryByRole("option", { name: /payroll/ })).toBeNull();
  fireEvent.change(screen.getByLabelText("样本问法"), {
    target: { value: "应收账款报告" },
  });
  fireEvent.click(screen.getByText("保存待审样本"));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "dispatch/samples",
      "POST",
      expect.objectContaining({
        agent_id: "b",
        skill: "",
        question: "应收账款报告",
      }),
    ),
  );
});

test("试问用临时上文并展示多任务分流，不直接执行", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce(seed)
    .mockResolvedValueOnce({
      state: "multi_task",
      agent: "",
      skill: "",
      score: 0,
      candidates: [],
      sources: [],
      tasks: [
        { agent: "a", skill: "payroll", app: "hr" },
        { agent: "b", skill: "sales", app: "fin" },
      ],
    });
  render(<DispatchConsole />);
  fireEvent.change(await screen.findByLabelText("上一轮问题"), {
    target: { value: "去年工资总额" },
  });
  fireEvent.change(screen.getByLabelText("试问内容"), {
    target: { value: "今年工资和销售额" },
  });
  fireEvent.click(screen.getByText("测试调度"));
  expect(await screen.findByText("财务顾问 / sales")).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledWith("dispatch/preview", "POST", {
    previous_question: "去年工资总额",
    question: "今年工资和销售额",
  });
});

test("同一分类可按行导入多条问法并统一送审", async () => {
  rs.mocked(directoryApi).mockResolvedValue(seed);
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("训练样本"));
  fireEvent.change(screen.getByLabelText("目标智能体"), {
    target: { value: "a" },
  });
  fireEvent.change(screen.getByLabelText("目标技能"), {
    target: { value: "payroll" },
  });
  fireEvent.change(screen.getByLabelText("样本问法"), {
    target: { value: "各月总收入\n去年发了多少奖金" },
  });
  fireEvent.click(screen.getByText("批量送审 2 条"));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "dispatch/samples/import",
      "POST",
      {
        rows: ["各月总收入", "去年发了多少奖金"].map((question) => ({
          agent_id: "a",
          skill: "payroll",
          question,
          validation: false,
        })),
      },
    ),
  );
});
