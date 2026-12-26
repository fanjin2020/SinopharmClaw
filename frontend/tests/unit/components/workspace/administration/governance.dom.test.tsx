import { afterEach, expect, test, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";

import TokenUsage from "@/app/workspace/admin/tokens/page";
import { RoleOptions } from "@/components/workspace/administration/applications/role-options";
import { AuditPanel } from "@/components/workspace/administration/audit-panel";
import { EffectiveAccess } from "@/components/workspace/administration/effective-access";
import { OperationsPanel } from "@/components/workspace/administration/operations-panel";
import { useAuth } from "@/core/auth/AuthProvider";
import { enUS } from "@/core/i18n/locales/en-US";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/auth/AuthProvider", () => ({ useAuth: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("字段使用方式独立选择，勾选汇总不会赋予导出", () => {
  const change = rs.fn();
  const resource = { source_id: "src", table_key: "people" };
  render(
    <RoleOptions
      resources={[
        {
          ...resource,
          name: "人员视图",
          app_id: "hr",
          columns: { job: { label: "岗位", sensitive: false } },
        },
      ]}
      role={{
        name: "统计",
        app_id: "hr",
        id: "one",
        resources: [{ ...resource, permissions: {} }],
        people_access: false,
        payroll_access: false,
      }}
      onChange={change}
    />,
  );
  fireEvent.click(screen.getByLabelText("汇总"));
  expect(change).toHaveBeenCalledWith(
    expect.objectContaining({
      resources: [{ ...resource, permissions: { job: ["aggregate"] } }],
    }),
  );
});

test("打开有效权限才读取本账号授权，关闭的账号没有公司数据", async () => {
  rs.mocked(directoryApi).mockResolvedValueOnce({
    active: false,
    partial: true,
    companies: [],
    applications: [],
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <EffectiveAccess viewer="viewer" uid="employee" account="test" />
    </QueryClientProvider>,
  );
  expect(directoryApi).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("有效权限"));
  expect(await screen.findByText("账号已停用或任职已失效")).toBeTruthy();
});

test("权限诊断只提交所选计划，结果变化后清除旧的授权判断", async () => {
  const options = {
    applications: [],
    agents: [],
    metrics: [],
    joints: [],
    skills: [],
  };
  rs.mocked(directoryApi).mockImplementation(async (...[path, method]) => {
    if (method === "POST") {
      return { executable: true, outcome: "plan_ready", export_allowed: false };
    }
    if (path.includes("?")) {
      return {
        ...options,
        agents: [{ id: "agent", name: "经营分析" }],
        metrics: [{ source: "ledger", label: "总账", name: "收入" }],
      };
    }
    if (path.endsWith("-options")) {
      return { ...options, applications: [{ id: "sales", name: "营销" }] };
    }
    return { active: true, partial: false, companies: [], applications: [] };
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <EffectiveAccess viewer="viewer" uid="employee" account="test" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText("有效权限"));
  await screen.findByRole("option", { name: "营销" });
  fireEvent.change(screen.getByLabelText("应用"), {
    target: { value: "sales" },
  });
  await screen.findByRole("option", { name: "经营分析" });
  fireEvent.change(screen.getByLabelText("智能体"), {
    target: { value: "agent" },
  });
  const metric = await screen.findByRole<HTMLOptionElement>("option", {
    name: "总账 / 收入",
  });
  fireEvent.change(screen.getByLabelText("已发布指标或技能"), {
    target: { value: metric.value },
  });
  fireEvent.click(screen.getByRole("button", { name: "检查计划权限" }));
  expect(await screen.findByText("计划可执行")).toBeTruthy();
  expect(screen.getByText(/可披露结果\s+未评估/)).toBeTruthy();
  expect(screen.getByText(/导出用途\s+未授权/)).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledWith(
    "effective/employee/diagnosis",
    "POST",
    expect.objectContaining({
      kind: "metric",
      app: "sales",
      agent: "agent",
      source: "ledger",
    }),
  );
  fireEvent.change(screen.getByLabelText("公司编码（可选）"), {
    target: { value: "61003" },
  });
  expect(screen.queryByText("计划可执行")).toBeNull();
}, 20000);

test("审计页可按记录展开差异", async () => {
  rs.mocked(directoryApi).mockResolvedValueOnce([
    {
      id: "e1",
      created_at: "2026-12-13T00:00:00Z",
      actor: "one",
      action: "公司范围变更",
      target: "two",
      changes: { 撤销公司: "61003", app_ids: ["hr", "finance"] },
    },
  ]);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AuditPanel viewer="viewer" />
    </QueryClientProvider>,
  );
  expect(await screen.findByText("公司范围变更")).toBeTruthy();
  expect(screen.getByText(/61003/)).toBeTruthy();
  expect(screen.getByText(/涉及应用/)).toBeTruthy();
  expect(screen.queryByText(/app_ids/)).toBeNull();
});

test("进入运行监控页签后获取汇总并显示告警", async () => {
  rs.mocked(directoryApi).mockResolvedValueOnce({
    window_seconds: 300,
    requests: 40,
    errors: 2,
    active: 1,
    samples: 40,
    p95_ms: 600,
    total_p95_ms: 920,
    matched: 3,
    decisions: 4,
    alerts: ["错误率过高"],
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <OperationsPanel viewer="admin" />
    </QueryClientProvider>,
  );
  expect(await screen.findByText("错误率过高")).toBeTruthy();
  expect(screen.getByText("600 毫秒")).toBeTruthy();
  expect(screen.getByText("920 毫秒")).toBeTruthy();
  expect(screen.getByText("75.0%")).toBeTruthy();
  expect(screen.getByText("2 次（5.0%）")).toBeTruthy();
  expect(directoryApi).toHaveBeenCalledTimes(1);
});

function openUsage(role: "admin" | "regional_admin") {
  rs.mocked(useAuth).mockReturnValue({
    user: { id: "viewer", system_role: role },
  } as ReturnType<typeof useAuth>);
  rs.mocked(directoryApi).mockResolvedValue({
    summary: {
      users: 0,
      records: 0,
      total_tokens: 0,
      total_input_tokens: 0,
      total_output_tokens: 0,
      llm_call_count: 0,
    },
    items: [],
    total: 0,
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <TokenUsage />
    </QueryClientProvider>,
  );
  return enUS.administration.navigation;
}

test("分级管理员可切换公司和账号用量，不出现全局费用和监控入口", () => {
  const nav = openUsage("regional_admin");
  for (const name of [nav.billing, nav.monitor]) {
    expect(screen.queryByRole("button", { name })).toBeNull();
  }
  fireEvent.click(screen.getByRole("button", { name: nav.userUsage }));
  const calls = rs.mocked(directoryApi).mock.calls.map(([path]) => path);
  expect(calls).toEqual([
    expect.stringContaining("group_by=company"),
    expect.stringContaining("group_by=account"),
  ]);
});

test("系统管理员打开费用页签才请求账单，返回用量页保留已提交的筛选条件", () => {
  const nav = openUsage("admin");
  const search = () => screen.getByRole("textbox", { name: "关键词" });
  fireEvent.change(search(), { target: { value: "华北公司" } });
  fireEvent.click(screen.getByRole("button", { name: "查询" }));
  expect(
    rs
      .mocked(directoryApi)
      .mock.calls.every(([path]) => path.startsWith("token-usage?")),
  ).toBe(true);
  rs.mocked(directoryApi).mockResolvedValueOnce({
    items: [],
    rates: [],
    total: "0",
    records: 0,
    closed: false,
    pending: 0,
    unassigned: 0,
  });
  fireEvent.click(screen.getByRole("button", { name: nav.billing }));
  expect(screen.getByText(/费用结算 · 模型价格/)).toBeTruthy();
  expect(rs.mocked(directoryApi).mock.calls.at(-1)?.[0]).toMatch(
    /^billing\?month=/,
  );
  fireEvent.click(screen.getByRole("button", { name: nav.companyUsage }));
  expect((search() as HTMLInputElement).value).toBe("华北公司");
});

test("批量授权先预览，确认敏感字段后仅修改指定来源的角色草稿", () => {
  const change = rs.fn();
  const focus = { source_id: "pay", table_key: "staff" };
  const other = {
    source_id: "jobs",
    table_key: "stats",
    permissions: { job: ["group"] },
  };
  const consent = rs
    .spyOn(window, "confirm")
    .mockReturnValueOnce(false)
    .mockReturnValueOnce(true);
  try {
    render(
      <RoleOptions
        focusSource="pay"
        resources={[
          {
            ...focus,
            name: "人员口径",
            app_id: "hr",
            columns: { income: { label: "收入", sensitive: true } },
          },
          { ...other, name: "岗位口径", app_id: "hr" },
          { ...focus, name: "外应用同名来源", app_id: "finance" },
        ]}
        role={{
          id: "r",
          name: "试点角色",
          app_id: "hr",
          resources: [{ ...focus, permissions: {} }, other],
          people_access: false,
          payroll_access: false,
        }}
        onChange={change}
      />,
    );
    expect(screen.queryByText("岗位口径")).toBeNull();
    expect(screen.queryByText("外应用同名来源")).toBeNull();
    fireEvent.click(screen.getByText("批量调整字段用途"));
    fireEvent.click(screen.getByLabelText(/批量选择 收入/));
    fireEvent.click(screen.getByLabelText("批量用途汇总"));
    fireEvent.click(screen.getByRole("button", { name: "预览授权差异" }));
    expect(screen.getByText("income · 无 → 汇总")).toBeTruthy();
    expect(change).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "应用到当前草稿" }));
    expect(change).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "应用到当前草稿" }));
    expect(change).toHaveBeenCalledWith(
      expect.objectContaining({
        resources: [
          { ...focus, permissions: { income: ["aggregate"] } },
          other,
        ],
      }),
    );
  } finally {
    consent.mockRestore();
  }
});
