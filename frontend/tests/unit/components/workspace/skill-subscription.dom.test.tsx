import { afterEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";

import {
  api,
  type Published,
  type Trial,
} from "@/components/workspace/skill-studio/api";
import { Studio } from "@/components/workspace/skill-studio/studio";
import { SubscribeSkillDialog } from "@/components/workspace/skill-studio/subscribe-dialog";
import { I18nProvider } from "@/core/i18n/context";
import type { ScheduledTaskPayload } from "@/core/scheduled-tasks/api";

const { createTask } = rs.hoisted(() => ({
  createTask: rs.fn(async (_payload: ScheduledTaskPayload) => ({ id: "task" })),
}));
rs.mock("@/components/workspace/skill-studio/api", () => ({
  api: rs.fn(),
  download: rs.fn(),
}));
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "viewer", email: "viewer@example.test" } }),
}));
rs.mock("@/core/scheduled-tasks/api", () => ({
  createScheduledTask: createTask,
}));
rs.mock("@/components/workspace/scheduled-tasks/notification-group", () => ({
  NotificationGroupSelect: ({
    onChange,
  }: {
    onChange: (id: string) => void;
  }) => (
    <button type="button" onClick={() => onChange("private-group-id")}>
      选择通知群
    </button>
  ),
  NotificationGroupSummary: ({ connectionId }: { connectionId: string }) =>
    connectionId === "private-group-id" ? <span>财务月报群</span> : null,
}));
rs.mock("sonner", () => ({ toast: { success: rs.fn() } }));

const companies = [
  { code: "A1", name: "甲公司" },
  { code: "B2", name: "乙公司" },
  { code: "C3", name: "丙公司" },
];
const skill: Published = {
  id: "finance",
  app_id: "ops",
  reference: "assistant",
  skill: "studio-finance",
  title: "经营月报",
  purpose: "试算",
  agent_name: "财务",
  agent_id: "fin",
  revision: 3,
  automatic: true,
  charts: [],
};
const trial: Trial = {
  mode: "live",
  perspective: "self",
  month: "2026-01",
  companies: ["A1", "B2"],
  comparison: "环比",
};
function dialog(current: Trial | undefined, open = true) {
  return (
    <I18nProvider initialLocale="zh-CN">
      <SubscribeSkillDialog
        open={open}
        skill={skill}
        trial={current}
        companies={companies}
        onOpenChange={rs.fn()}
      />
    </I18nProvider>
  );
}
const preview = () =>
  within(screen.getByRole("table", { name: "本次与订阅对比" }));
const submit = () => screen.getByRole("button", { name: "确认订阅定时推送" });
const select = (name: string, value: string) =>
  fireEvent.change(screen.getByRole("combobox", { name }), {
    target: { value },
  });
const acknowledge = () =>
  screen.getByRole("checkbox", { name: /确认.*动态全部授权/ });
afterEach(() => {
  cleanup();
  createTask.mockClear();
  rs.mocked(api).mockReset();
});

test("订阅保留手选的甲乙两家、环比、固定版本，预览和请求一致", async () => {
  render(dialog(trial));
  expect(preview().getByText("本次条件")).toBeTruthy();
  expect(preview().getByText("下次订阅")).toBeTruthy();
  expect(preview().getByText("2026-01")).toBeTruthy();
  expect(preview().getByText(/环比.*2025-12/)).toBeTruthy();
  expect(preview().getByText(/固定 2 家/)).toBeTruthy();
  expect(preview().getAllByText(/甲公司.*乙公司/)).toHaveLength(2);
  expect(preview().queryByText(/丙公司/)).toBeNull();
  expect(screen.getByText(/新增授权公司不会自动加入/)).toBeTruthy();
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(submit());
  expect(await screen.findByText(/定时订阅创建成功/)).toBeTruthy();
  expect(createTask.mock.calls[0]?.[0]).toMatchObject({
    assistant_id: "assistant",
    notification_group_connection_id: null,
    schedule_spec: {
      cron: "0 9 5 * *",
      report_subscription: {
        application_id: "ops",
        agent_id: "fin",
        skill_id: "finance",
        revision: 3,
        period_mode: "latest_closed",
        comparison: "环比",
        scope_mode: "fixed",
        companies: ["A1", "B2"],
      },
    },
  });
  expect(createTask.mock.calls[0]?.[0].prompt).not.toMatch(
    /甲公司|A1|当前授权的数据范围/,
  );
});

test("工坊中将甲乙缩为仅甲后，订阅只带最后一次选择的甲公司和环比", async () => {
  const original = window.location.href;
  window.history.replaceState({}, "", "?app=ops&agent=fin&skill=finance");
  try {
    rs.mocked(api)
      .mockResolvedValueOnce({
        apps: [{ id: "ops", name: "运营" }],
        admin: false,
      })
      .mockResolvedValueOnce({
        actions: [],
        assets: [],
        companies,
        agents: [],
        drafts: [],
        published: [skill],
        reviews: [],
        documents: [],
        events: [],
      });
    render(
      <I18nProvider initialLocale="zh-CN">
        <Studio />
      </I18nProvider>,
    );
    fireEvent.change(await screen.findByLabelText("统计月份"), {
      target: { value: "2026-01" },
    });
    select("比较方式", "环比");
    fireEvent.click(screen.getByText("全部授权公司", { selector: "summary" }));
    fireEvent.click(screen.getByLabelText(/甲公司/));
    fireEvent.click(screen.getByLabelText(/乙公司/));
    expect(screen.getByText("已选 2 家公司")).toBeTruthy();
    fireEvent.click(screen.getByLabelText(/乙公司/));
    fireEvent.click(screen.getByRole("button", { name: "定时订阅推送" }));
    expect(preview().getByText("固定 1 家")).toBeTruthy();
    expect(preview().queryByText(/乙公司/)).toBeNull();
    expect(preview().getByText(/环比.*2025-12/)).toBeTruthy();
    fireEvent.click(submit());
    expect(await screen.findByText(/定时订阅创建成功/)).toBeTruthy();
    expect(
      createTask.mock.calls[0]?.[0].schedule_spec.report_subscription,
    ).toMatchObject({
      companies: ["A1"],
      comparison: "环比",
      scope_mode: "fixed",
    });
  } finally {
    window.history.replaceState({}, "", original);
  }
});

test("扩大为动态全部授权需另行确认，范围切回、重开或修改本次条件均撤销确认", async () => {
  const view = render(dialog(trial));
  select("订阅公司范围", "dynamic");
  expect(preview().getByText(/丙公司/)).toBeTruthy();
  expect(screen.getByText(/新增 1 家/)).toBeTruthy();
  fireEvent.click(submit());
  expect(createTask).not.toHaveBeenCalled();
  fireEvent.click(acknowledge());
  expect(submit().hasAttribute("disabled")).toBe(false);
  select("订阅公司范围", "fixed");
  select("订阅公司范围", "dynamic");
  expect(submit().hasAttribute("disabled")).toBe(true);
  fireEvent.click(acknowledge());
  view.rerender(dialog(trial, false));
  view.rerender(dialog(trial));
  expect(screen.queryByRole("checkbox")).toBeNull();
  select("订阅公司范围", "dynamic");
  expect(submit().hasAttribute("disabled")).toBe(true);
  fireEvent.click(acknowledge());
  view.rerender(dialog({ ...trial, companies: ["A1"] }));
  expect(preview().getByText(/固定 1 家/)).toBeTruthy();
  select("订阅公司范围", "dynamic");
  expect(submit().hasAttribute("disabled")).toBe(true);
  select("统计期间策略", "last_month");
  select("技能版本", "latest");
  select("对比方式", "同比");
  fireEvent.click(screen.getByRole("button", { name: "选择通知群" }));
  expect(preview().getByText(/必须是上月/)).toBeTruthy();
  expect(preview().getByText(/跟随最新已发布版本/)).toBeTruthy();
  expect(preview().getByText(/同比.*上年同期/)).toBeTruthy();
  expect(preview().getByText(/财务月报群/)).toBeTruthy();
  expect(screen.queryByText(/private-group-id/)).toBeNull();
  fireEvent.click(acknowledge());
  fireEvent.click(submit());
  expect(await screen.findByText(/定时订阅创建成功/)).toBeTruthy();
  const payload = createTask.mock.calls[0]?.[0];
  expect(payload?.notification_group_connection_id).toBe("private-group-id");
  expect(payload?.schedule_spec.report_subscription).toEqual({
    application_id: "ops",
    agent_id: "fin",
    skill_id: "finance",
    revision: null,
    comparison: "同比",
    period_mode: "last_month",
    scope_mode: "dynamic",
  });
});

test("本次未勾选公司时固定当前授权快照，保留近六个月和不比较", async () => {
  render(
    dialog({ ...trial, companies: [], comparison: "", end_month: "2026-06" }),
  );
  expect(preview().getByText(/固定 3 家/)).toBeTruthy();
  expect(preview().getByText(/近 6 个月/)).toBeTruthy();
  fireEvent.click(submit());
  expect(await screen.findByText(/定时订阅创建成功/)).toBeTruthy();
  expect(
    createTask.mock.calls[0]?.[0].schedule_spec.report_subscription,
  ).toMatchObject({
    companies: ["A1", "B2", "C3"],
    scope_mode: "fixed",
    comparison: "",
    period_mode: "last_6_months",
  });
});

test("条件尚未就绪或授权公司缺失时禁止订阅，不能静默扩大到剩余公司", () => {
  const view = render(dialog(undefined));
  expect(submit().hasAttribute("disabled")).toBe(true);
  view.rerender(dialog({ ...trial, companies: ["A1", "missing-code"] }));
  expect(screen.getByRole("alert").textContent).toContain("授权");
  expect(screen.queryByText(/missing-code/)).toBeNull();
  expect(submit().hasAttribute("disabled")).toBe(true);
  fireEvent.click(submit());
  expect(createTask).not.toHaveBeenCalled();
});

test("三个月的环比区间明确提示订阅改为单月，选择近六个月后重新标注基期", () => {
  render(dialog({ ...trial, end_month: "2026-03" }));
  expect(preview().getByText("2026-01 至 2026-03")).toBeTruthy();
  expect(preview().getByText(/环比.*2025-10 至 2025-12/)).toBeTruthy();
  expect(screen.getByText(/本次统计 3 个月，订阅将改为单月/)).toBeTruthy();
  expect(preview().getByText(/每月 5 日 09:00/)).toBeTruthy();
  select("统计期间策略", "last_6_months");
  expect(preview().getByText(/环比.*紧邻的前 6 个月/)).toBeTruthy();
  expect(screen.getByText(/本次统计 3 个月，订阅将改为近 6 个月/)).toBeTruthy();
});

test("按固定公司和基期核验当前最新可用月，不把预检月份写入定时策略", async () => {
  rs.mocked(api).mockImplementation(
    async (...[, body]: Parameters<typeof api>) => {
      const { trial: query } = body as { trial: Trial };
      return {
        state: "pending",
        latest_closed: "2026-04",
        periods: [
          {
            month: query.month,
            baseline: false,
            state: "pending",
            metrics: [],
          },
        ],
      };
    },
  );
  render(dialog({ ...trial, comparison: "" }));
  expect(await screen.findByText(/最新可用期间为 2026-04/)).toBeTruthy();
  expect(rs.mocked(api).mock.calls[0]?.[0]).toBe("/ops/availability");
  expect(rs.mocked(api).mock.calls[0]?.[1]).toMatchObject({
    skill_id: "finance",
    agent_id: "fin",
    revision: 3,
    trial: { companies: ["A1", "B2"], mode: "live", comparison: "" },
  });
  select("订阅公司范围", "dynamic");
  expect(screen.queryByText(/最新可用期间为 2026-04/)).toBeNull();
  fireEvent.click(acknowledge());
  expect(await screen.findByText(/最新可用期间为 2026-04/)).toBeTruthy();
  expect(rs.mocked(api).mock.calls[1]?.[1]).toMatchObject({
    trial: { companies: [] },
  });
  fireEvent.click(submit());
  expect(await screen.findByText(/定时订阅创建成功/)).toBeTruthy();
  expect(
    createTask.mock.calls[0]?.[0].schedule_spec.report_subscription,
  ).toMatchObject({ period_mode: "latest_closed" });
  expect(JSON.stringify(createTask.mock.calls[0]?.[0])).not.toContain(
    "2026-04",
  );
});
