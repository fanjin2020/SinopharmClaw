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
  fireEvent.click(await screen.findByText("高级管理"));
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
  fireEvent.click(await screen.findByText("高级管理"));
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

test("新候选只允许先回归评估，不能直接启用", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      ...seed,
      settings: { ...seed.settings, router_v3: true },
      versions: [
        {
          id: "draft",
          status: "candidate",
          engine_type: "sc_router_2_5",
          summary: { size: 8, validation: { total: 0 } },
        },
      ],
    })
    .mockResolvedValueOnce({ passed_gate: false, failures: ["标准用例回退"] });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("高级管理"));
  fireEvent.click(await screen.findByText("模型版本"));
  expect(screen.queryByText("启用此版本")).toBeNull();
  fireEvent.click(screen.getByText("运行回归评估"));
  expect(await screen.findByText(/标准用例回退/)).toBeTruthy();
});

test("偏好对由管理员选择审核，不自动通过", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce(seed)
    .mockResolvedValueOnce({
      items: [
        {
          id: "p1",
          review: "pending",
          prompt_messages: [{ content: "人员梯队" }],
          chosen_dag: { steps: [{ target: "hr::a::staff" }] },
          rejected_dag: { steps: [] },
          failure_type: "MISS_APP",
        },
      ],
      more: false,
    });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("高级管理"));
  fireEvent.click(await screen.findByText("偏好审核"));
  expect(await screen.findByText("人员梯队")).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledTimes(2);
});

test("查看效果时区分实际调度量和独立验证准确率，空分母不显示百分比", async () => {
  rs.mocked(directoryApi)
    .mockResolvedValueOnce(seed)
    .mockResolvedValueOnce({
      active: "",
      total: 4,
      states: { skill: 3, clarify: 1 },
      tiers: { stage1: 4 },
      versions: { "": 4 },
      failures: { FALSE_INHERIT: 1 },
      measured: 4,
      inherited: 1,
      mean_ms: 3,
      p95_ms: 7,
      corrected: 0,
      validation_accuracy: null,
      validation_count: 0,
    });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("运行情况"));
  expect(await screen.findByText("暂无验证题")).toBeTruthy();
  expect(screen.getByText("错误继承")).toBeTruthy();
  expect(screen.getByText("7 ms")).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledWith(
    "dispatch/metrics?hours=24",
    "GET",
    undefined,
    expect.anything(),
  );
});

test("下载和点赞不能覆盖口径纠错，复核前不能修改调度", async () => {
  rs.mocked(directoryApi).mockResolvedValue({
    ...seed,
    events: [
      {
        id: "event-1",
        agent_id: "a",
        skill: "payroll",
        state: "skill",
        version: "",
        score: 0.9,
        created_at: "2026-12-17T05:48:00Z",
        signal: "conflict",
        feedback: {
          chat: "good",
          business: ["wrong"],
          actions: ["download"],
          reasons: ["metric"],
          owners: ["metrics"],
          confirmed: false,
        },
      },
    ],
  });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("待纠正问题"));
  expect(screen.getByText(/聊天评价 用户认可.*需要纠正.*下载/)).toBeTruthy();
  expect(screen.getByText(/口径不对.*指标负责人.*冲突待复核/)).toBeTruthy();
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "纠正" }).disabled,
  ).toBe(true);
});

test("从调度事件纠正为取消意图时清空技能，显式填写脱敏样本", async () => {
  rs.mocked(directoryApi).mockResolvedValue({
    ...seed,
    events: [
      {
        id: "event-1",
        agent_id: "a",
        skill: "payroll",
        state: "skill",
        version: "",
        score: 0.9,
        created_at: "2026-12-17T05:48:00Z",
      },
    ],
  });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("待纠正问题"));
  fireEvent.click(screen.getByText("纠正"));
  fireEvent.change(screen.getByLabelText("标注意图"), {
    target: { value: "cancel" },
  });
  expect(screen.queryByLabelText("目标技能")).toBeNull();
  fireEvent.change(screen.getByLabelText("样本问法"), {
    target: { value: "不要再统计工资" },
  });
  fireEvent.click(screen.getByText("保存待审样本"));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith(
      "dispatch/corrections/event-1",
      "POST",
      expect.objectContaining({
        question: "不要再统计工资",
        intent: "cancel",
        agent_id: "",
        skill: "",
      }),
    ),
  );
});

test("试问支持多轮临时上下文", async () => {
  rs.mocked(directoryApi).mockResolvedValueOnce(seed).mockResolvedValueOnce({
    state: "clarify",
    agent: "",
    skill: "",
    score: 0,
    candidates: [],
    sources: [],
  });
  render(<DispatchConsole />);
  fireEvent.change(await screen.findByLabelText("上一轮问题"), {
    target: { value: "去年工资总额\n按公司统计" },
  });
  fireEvent.change(screen.getByLabelText("试问内容"), {
    target: { value: "换成按季度" },
  });
  fireEvent.click(screen.getByText("测试调度"));
  await waitFor(() =>
    expect(directoryApi).toHaveBeenCalledWith("dispatch/preview", "POST", {
      previous_questions: ["去年工资总额", "按公司统计"],
      question: "换成按季度",
    }),
  );
});

test("版本回归分别显示控制题和追问用例，跨应用题缺失时不显示分数", async () => {
  const metrics = {
    totals: {
      golden: 3,
      quality: 0,
      errors: 0,
      dag: 0,
      followups: 2,
      controls: 1,
    },
    confusion: [],
    control_errors: 0,
    followup_errors: 1,
    golden_acc: 1,
    dag_f1: 0,
    cases_pass_rate: 0,
    regression_fix_rate: 0,
    recurrence_rate: 0,
    p95_ms: 13,
    auth_leak_count: 0,
    invalid_json_count: 0,
  };
  rs.mocked(directoryApi)
    .mockResolvedValueOnce({
      ...seed,
      settings: { ...seed.settings, router_v3: true },
      versions: [
        {
          id: "draft",
          status: "candidate",
          engine_type: "sc_router_2_5",
          summary: { size: 8, validation: { total: 0 } },
        },
      ],
    })
    .mockResolvedValueOnce({
      passed_gate: false,
      failures: ["缺少跨应用题"],
      baseline: metrics,
      candidate: metrics,
    });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("高级管理"));
  fireEvent.click(await screen.findByText("模型版本"));
  fireEvent.click(screen.getByText("运行回归评估"));
  expect(await screen.findByText(/缺少跨应用题/)).toBeTruthy();
  expect(screen.getByText(/追问与取消 2 组，失败 1 组/)).toBeTruthy();
  expect(screen.getByText(/控制意图 1 题，失败 0 题/)).toBeTruthy();
  expect(screen.getAllByText("暂无跨应用题")).toHaveLength(2);
});

test("BGE 候选同时显示盲测分母、空集和新增样本，仍需回归评估", async () => {
  rs.mocked(directoryApi).mockResolvedValue({
    ...seed,
    settings: { ...seed.settings, router_v3: true },
    versions: [
      {
        id: "bge",
        status: "candidate",
        engine_type: "sc_router_bge",
        summary: {
          size: 80,
          automatic: true,
          increment: 12,
          pair_count: 2,
          validation: { total: 0 },
          projection: {
            sizes: [30, 25, 25, 7],
            sets: {
              total: 7,
              hits: 4,
              empty: 2,
              multiple: 1,
              singleton_wrong: 1,
            },
          },
        },
      },
    ],
  });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("高级管理"));
  fireEvent.click(await screen.findByText("模型版本"));
  expect(screen.getByText(/盲测候选覆盖 4\/7/)).toBeTruthy();
  expect(screen.getByText(/新增审核问法 12/)).toBeTruthy();
  expect(screen.queryByText("启用此版本")).toBeNull();
  expect(screen.getByText("运行回归评估")).toBeTruthy();
});

test("规则命中不当作有效样本或准确率，手动上线按钮保持禁用", async () => {
  rs.mocked(directoryApi).mockResolvedValue({
    ...seed,
    versions: [
      {
        id: "sample",
        status: "shadow",
        engine_type: "sc_router_bge",
        shadow_at: "2026-01-01T01:00:00Z",
        window_complete: true,
        parent_id: "",
        summary: { size: 12, validation: { total: 0 } },
        comparison: {
          count: 20,
          changed: 0,
          invalid: 0,
          valid: 20,
          coverage: 1,
          rule_hits: 20,
          effective: 0,
          ready: false,
          applications: { hr: { effective: 0, minimum: 10 } },
          reasons: ["候选有效样本不足"],
        },
      },
    ],
  });
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("高级管理"));
  fireEvent.click(await screen.findByText("模型版本"));
  expect(screen.getByText(/候选有效样本不足/)).toBeTruthy();
  expect(screen.getByText(/旁路准确率不可估计/)).toBeTruthy();
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "确认上线" })
      .disabled,
  ).toBe(true);
});

test("旧配置默认展示候选，事件、训练和旁路都需要管理员单独开启", async () => {
  rs.mocked(directoryApi).mockResolvedValue(seed);
  render(<DispatchConsole />);
  fireEvent.click(await screen.findByText("高级管理"));
  fireEvent.click(await screen.findByText("策略设置"));
  expect(
    screen.getByRole<HTMLInputElement>("checkbox", {
      name: /聊天中确认候选技能/,
    }).checked,
  ).toBe(true);
  for (const name of [
    /记录调度反馈/,
    /训练本地 BGE 候选/,
    /通过审核后自动启动旁路/,
  ]) {
    expect(
      screen.getByRole<HTMLInputElement>("checkbox", { name }).checked,
    ).toBe(false);
  }
});
