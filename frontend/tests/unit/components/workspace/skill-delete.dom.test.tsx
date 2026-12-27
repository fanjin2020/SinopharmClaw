import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import {
  canDeleteSkill,
  SkillDeleteDialog,
} from "@/components/workspace/capabilities/skill-delete-dialog";
import { SkillGallery } from "@/components/workspace/capabilities/skill-gallery";
import { zhCN } from "@/core/i18n/locales/zh-CN";

const api = rs.hoisted(() => ({
  fetch: rs.fn(),
  error: rs.fn(),
  success: rs.fn(),
}));
rs.mock("@/env", () => ({ env: { NEXT_PUBLIC_STATIC_WEBSITE_ONLY: "false" } }));
rs.mock("next/navigation", () => ({ useRouter: () => ({ push: rs.fn() }) }));
rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "admin", system_role: "admin" } }),
}));
rs.mock("@/components/workspace/settings/runtime-preferences", () => ({
  RuntimePreferencesDialog: () => <button>Skill 上下文</button>,
}));
rs.mock("@/core/i18n/hooks", () => ({
  useI18n: () => ({ t: zhCN, locale: "zh-CN" }),
}));
rs.mock("@/core/api/fetcher", () => ({ fetch: api.fetch }));
rs.mock("@/core/config", () => ({ getBackendBaseURL: () => "" }));
rs.mock("sonner", () => ({
  toast: { error: api.error, success: api.success },
}));
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

test("仅管理员在可写环境能删除可编辑的自定义技能", () => {
  const skill = { category: "custom", editable: true };
  expect(canDeleteSkill(skill, true, false)).toBe(true);
  expect(canDeleteSkill(skill, false, false)).toBe(false);
  expect(canDeleteSkill(skill, true, true)).toBe(false);
  expect(canDeleteSkill({ ...skill, editable: false }, true, false)).toBe(
    false,
  );
  expect(canDeleteSkill({ ...skill, category: "public" }, true, false)).toBe(
    false,
  );
});
function setup() {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  });
  const invalidate = rs.spyOn(client, "invalidateQueries");
  const close = rs.fn();
  render(
    <QueryClientProvider client={client}>
      <SkillDeleteDialog userId="admin" name="test-hr" onClose={close} />
    </QueryClientProvider>,
  );
  return { invalidate, close };
}
test("取消删除不会请求接口", async () => {
  const { close } = setup();
  expect(await screen.findByText(/test-hr/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(close).toHaveBeenCalledTimes(1);
  expect(api.fetch).not.toHaveBeenCalled();
});
test("确认删除后刷新列表和诊断信息", async () => {
  api.fetch.mockResolvedValue(Response.json({ success: true }));
  const { invalidate, close } = setup();
  fireEvent.click(await screen.findByRole("button", { name: "确认删除" }));
  await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
  expect(api.fetch).toHaveBeenCalledWith("/api/skills/custom/test-hr", {
    method: "DELETE",
  });
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["skills"] });
  expect(invalidate).toHaveBeenCalledWith({
    queryKey: ["skill-diagnostics", "admin"],
  });
  expect(api.success).toHaveBeenCalledTimes(1);
});
test("权限撤销时保留确认框并提示失败", async () => {
  api.fetch.mockResolvedValue(
    Response.json({ detail: "denied" }, { status: 403 }),
  );
  const { close } = setup();
  fireEvent.click(await screen.findByRole("button", { name: "确认删除" }));
  await waitFor(() => expect(api.error).toHaveBeenCalledTimes(1));
  expect(close).not.toHaveBeenCalled();
  expect(api.success).not.toHaveBeenCalled();
});

test("技能已由其他窗口删除时关闭对话框并重新加载", async () => {
  api.fetch.mockResolvedValue(
    Response.json({ detail: "missing" }, { status: 404 }),
  );
  const { invalidate, close } = setup();
  fireEvent.click(await screen.findByRole("button", { name: "确认删除" }));
  await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
  expect(api.error).toHaveBeenCalledWith(zhCN.settings.skills.deleteMissing);
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["agents"] });
  expect(invalidate).toHaveBeenCalledWith({
    queryKey: ["capabilities", "installations", "skills"],
  });
});

test("能力中心仅在自定义技能卡片和详情提供删除入口", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { staleTime: Infinity, retry: false } },
  });
  const sample = {
    description: "人力汇总",
    enabled: true,
    license: "",
    editable: true,
  };
  client.setQueryData(
    ["skills"],
    [
      { ...sample, name: "builtin", category: "public", editable: false },
      { ...sample, name: "test-hr", category: "custom" },
    ],
  );
  client.setQueryData(["skill-diagnostics", "admin"], []);
  client.setQueryData(
    ["agents"],
    [
      {
        name: "assigned-agent-abc",
        display_name: "授权顾问",
        is_assigned: true,
        assigned_skills: [
          { ...sample, name: "shared-hr", category: "custom", editable: false },
        ],
      },
    ],
  );
  render(
    <QueryClientProvider client={client}>
      <SkillGallery />
    </QueryClientProvider>,
  );
  const link = screen.getByRole("link", { name: /授权顾问/ });
  expect(link.getAttribute("href")).toBe(
    "/workspace/agents/assigned-agent-abc/chats/new",
  );
  expect(screen.getByText("shared-hr")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "删除 shared-hr" })).toBeNull();
  const actions = screen.getByTestId("skill-actions").textContent;
  expect(actions).toContain("Skill 上下文");
  expect(actions).toContain(zhCN.settings.skills.diagnosticsRefresh);
  expect(actions).toContain(zhCN.settings.skills.installFromFile);
  expect(screen.queryByRole("button", { name: "删除 builtin" })).toBeNull();
  const tab = screen.getByRole("tab", { name: zhCN.capabilities.custom });
  fireEvent.mouseDown(tab, { button: 0, ctrlKey: false });
  const remove = await screen.findByRole("button", { name: "删除 test-hr" });
  fireEvent.click(remove);
  fireEvent.click(await screen.findByRole("button", { name: "取消" }));
  fireEvent.click(
    screen.getAllByRole("button", { name: zhCN.capabilities.details })[0]!,
  );
  const dialog = await screen.findByRole("dialog");
  expect(
    dialog.querySelector('button[aria-label="删除 test-hr"]'),
  ).toBeTruthy();
  expect(api.fetch).not.toHaveBeenCalled();
  // 先由正文接口确认查看权限，再给管理员展示历史入口。
  expect(screen.queryByText("版本历史")).toBeNull();
  api.fetch.mockResolvedValueOnce(Response.json({ content: "我的正文" }));
  fireEvent.click(screen.getByText("查看 SKILL.md"));
  expect(await screen.findByText("版本历史")).toBeTruthy();
});

function galleryClient() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { staleTime: Infinity, retry: false },
      mutations: { retry: false },
    },
  });
  client.setQueryData(["skill-diagnostics", "admin"], []);
  return client;
}
const payroll = {
  name: "payroll-report",
  category: "public",
  description: "按月汇总",
  enabled: true,
  editable: false,
};
const shared = {
  name: "assigned-agent-a",
  display_name: "共享顾问",
  is_assigned: true,
  assigned_skills: [payroll],
};
test("我的技能能配置已启用的内置报告，仅追加到自己智能体的最新清单", async () => {
  const client = galleryClient();
  const agent = {
    name: "hr",
    display_name: "人力助手",
    skills: ["data-analysis"],
    database_source_ids: ["hr"],
  };
  client.setQueryData(
    ["skills"],
    [payroll, { ...payroll, name: "stopped", enabled: false }],
  );
  client.setQueryData(["agents"], [agent, shared]);
  const current = { ...agent, skills: ["data-analysis", "hr-v3"] };
  const updated = { ...agent, skills: [...current.skills, "payroll-report"] };
  api.fetch.mockImplementation(async (url: string, init?: RequestInit) =>
    Response.json(
      url === "/api/agents"
        ? { agents: [updated, shared] }
        : init?.method === "PUT"
          ? updated
          : current,
    ),
  );
  render(
    <QueryClientProvider client={client}>
      <SkillGallery />
    </QueryClientProvider>,
  );
  fireEvent.mouseDown(
    screen.getByRole("tab", { name: zhCN.capabilities.custom }),
    { button: 0, ctrlKey: false },
  );
  expect(screen.queryByText("stopped")).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: "配置权限 薪酬统计报告" }),
  );
  expect(screen.queryByRole("option", { name: "共享顾问" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "绑定技能" }));
  await waitFor(() =>
    expect(api.fetch).toHaveBeenCalledWith(
      "/api/agents/hr",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ skills: updated.skills }),
      }),
    ),
  );
  await waitFor(() => expect(api.success).toHaveBeenCalledTimes(1));
  expect(client.getQueryData(["agents", "hr"])).toEqual(updated);
});
test("个人目录读取失败也能看到获分配智能体的只读技能", async () => {
  const client = galleryClient();
  client.setQueryData(["agents"], [shared]);
  api.fetch.mockImplementation(async () =>
    Response.json({ detail: "denied" }, { status: 403 }),
  );
  render(
    <QueryClientProvider client={client}>
      <SkillGallery query="薪酬统计报告" />
    </QueryClientProvider>,
  );
  expect(await screen.findByText("薪酬统计报告")).toBeTruthy();
  expect(screen.getByRole("link", { name: /共享顾问/ })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /配置权限/ })).toBeNull();
});
