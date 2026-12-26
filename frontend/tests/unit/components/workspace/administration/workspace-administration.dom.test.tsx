import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type * as Navigation from "next/navigation";
import {
  ReadonlyURLSearchParams,
  usePathname,
  useRouter,
  useSearchParams,
} from "next/navigation";

import { WorkspaceSurface } from "@/app/workspace/workspace-surface";
import { AccountProfile } from "@/components/workspace/account/account-profile";
import { AdministrationLayout } from "@/components/workspace/administration/administration-layout";
import { ApplicationSteps } from "@/components/workspace/administration/applications/application-steps";
import { TreeLayout } from "@/components/workspace/administration/tree-layout";
import { getSettingsDialogSnapshot } from "@/components/workspace/settings/settings-dialog-store";
import { WorkspaceSettingsDeepLink } from "@/components/workspace/workspace-settings-deep-link";
import { useAuth } from "@/core/auth/AuthProvider";
import {
  ADMIN_PAGES,
  WORKSPACE_ACCOUNT,
} from "@/core/auth/workspace-administration";
import { enUS } from "@/core/i18n/locales/en-US";

rs.mock("next/navigation", () => ({
  ReadonlyURLSearchParams:
    rs.requireActual<typeof Navigation>("next/navigation")
      .ReadonlyURLSearchParams,
  useRouter: rs.fn(),
  usePathname: rs.fn(),
  useSearchParams: rs.fn(),
}));
rs.mock("@/core/auth/AuthProvider", () => ({ useAuth: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/components/workspace/workspace-section-frame", () => ({
  WorkspaceSectionFrame: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
}));
rs.mock("next/dynamic", () => ({
  default: () =>
    function DeferredWorkspaceTool() {
      return <div data-testid="workspace-tool" />;
    },
}));
rs.mock("@/components/ui/sidebar", () => ({
  SidebarProvider: ({
    children,
    open,
    onOpenChange,
  }: {
    children: React.ReactNode;
    open: boolean;
    onOpenChange: (next: boolean) => void;
  }) => (
    <div data-testid="workbench">
      <button aria-expanded={open} onClick={() => onOpenChange(!open)}>
        切换侧栏
      </button>
      {children}
    </div>
  ),
  SidebarInset: ({ children }: { children: React.ReactNode }) => children,
}));

const account = (role: string): ReturnType<typeof useAuth> => ({
  user: {
    id: "viewer",
    email: "viewer@example.com",
    system_role: role,
    needs_setup: false,
  },
  isLoading: false,
  isAuthenticated: true,
  logout: rs.fn<() => Promise<void>>().mockResolvedValue(undefined),
  refreshUser: rs.fn<() => Promise<void>>().mockResolvedValue(undefined),
  applyUser: rs.fn(),
});

beforeEach(() => {
  rs.mocked(usePathname).mockReturnValue(ADMIN_PAGES.companies);
  rs.mocked(useSearchParams).mockReturnValue(new ReadonlyURLSearchParams());
  rs.mocked(useAuth).mockReturnValue(account("admin"));
});

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  rs.resetAllMocks();
});

const nav = enUS.administration.navigation;

test("系统管理员看到五组横向导航，只显示当前模块的二级页签", () => {
  render(<AdministrationLayout>Administration content</AdministrationLayout>);
  for (const [label, route] of [
    [nav.organization, ADMIN_PAGES.companies],
    [nav.applications, ADMIN_PAGES.applications],
    [nav.agents, ADMIN_PAGES.agents],
    [nav.studio, ADMIN_PAGES.studio],
    [nav.operations, ADMIN_PAGES.tokens],
    [enUS.administration.organization.title, ADMIN_PAGES.organization],
    [enUS.administration.directory.companies, ADMIN_PAGES.companies],
    [enUS.administration.directory.departments, ADMIN_PAGES.departments],
    [enUS.administration.employees.title, ADMIN_PAGES.employees],
    [nav.roles, ADMIN_PAGES.roles],
  ] as const) {
    expect(screen.getByRole("link", { name: label }).getAttribute("href")).toBe(
      route,
    );
  }
  expect(
    screen
      .getByRole("link", { name: enUS.administration.directory.companies })
      .getAttribute("aria-current"),
  ).toBe("page");
  expect(screen.queryByRole("link", { name: nav.audit })).toBeNull();
  expect(screen.getByText("Administration content")).toBeTruthy();
});

test("兼容旧联合分析地址，并在应用区提供企业术语库", () => {
  rs.mocked(usePathname).mockReturnValue(ADMIN_PAGES.applications);
  rs.mocked(useSearchParams).mockReturnValue(
    new ReadonlyURLSearchParams(
      "app=hr&view=joint&source=warehouse&metric=people",
    ),
  );
  render(<AdministrationLayout>Joint analysis</AdministrationLayout>);
  const active = screen.getByRole("link", { name: nav.applicationOverview });
  expect(
    screen.getByRole("link", { name: nav.glossary }).getAttribute("href"),
  ).toBe(ADMIN_PAGES.glossary);
  expect(active.getAttribute("aria-current")).toBe("page");
  expect(screen.queryByRole("link", { name: nav.metricsAndJoint })).toBeNull();
  expect(active.getAttribute("href")).toBe(
    ADMIN_PAGES.applications + "?app=hr",
  );
  expect(
    screen.getByRole("link", { name: nav.studio }).getAttribute("href"),
  ).toBe(ADMIN_PAGES.studio + "?app=hr");
});

test("四个步骤始终可直接维护，未保存应用只允许配置基础信息", () => {
  const select = rs.fn();
  const app = {
    id: "hr",
    name: "人力资源",
    description: "",
    keywords: [],
    revision: 2,
    enabled: true,
    agents: {},
    user_ids: [],
    company_ids: [],
    sources: [],
  };
  const page = render(
    <ApplicationSteps
      app={app}
      active="knowledge"
      busy={false}
      select={select}
    />,
  );
  const step = screen.getByRole("navigation", { name: "应用配置步骤" });
  expect(step.querySelectorAll("button")).toHaveLength(4);
  expect(
    screen
      .getByRole("button", { name: /字段与指标/ })
      .getAttribute("aria-current"),
  ).toBe("step");
  fireEvent.click(screen.getByRole("button", { name: /质量验收/ }));
  expect(select).toHaveBeenCalledWith("quality");
  page.rerender(
    <ApplicationSteps
      app={{ ...app, id: "" }}
      active="overview"
      busy={false}
      select={select}
    />,
  );
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: /数据连接与选表/ })
      .disabled,
  ).toBe(true);
});
test("切入后台不挂载工作台组件，返回时还原会话路径与侧栏偏好", () => {
  const path = "/workspace/agents/hr/chats/conversation-7";
  rs.mocked(usePathname).mockReturnValue(path);
  const view = render(<WorkspaceSurface>原会话</WorkspaceSurface>);
  expect(screen.getAllByTestId("workspace-tool")).toHaveLength(2);
  fireEvent.click(screen.getByText("切换侧栏"));
  rs.mocked(usePathname).mockReturnValue(ADMIN_PAGES.users);
  view.rerender(
    <WorkspaceSurface>
      <AdministrationLayout>账号列表</AdministrationLayout>
    </WorkspaceSurface>,
  );
  expect(screen.queryByTestId("workbench")).toBeNull();
  expect(screen.queryByTestId("workspace-tool")).toBeNull();
  expect(
    screen.getByRole("link", { name: nav.back }).getAttribute("href"),
  ).toBe(path);
  expect(screen.queryByRole("link", { name: nav.audit })).toBeNull();
  expect(
    screen.getByRole("link", { name: nav.operations }).getAttribute("href"),
  ).toBe(ADMIN_PAGES.tokens);
  rs.mocked(usePathname).mockReturnValue(path);
  view.rerender(<WorkspaceSurface>原会话</WorkspaceSurface>);
  expect(screen.getByText("切换侧栏").getAttribute("aria-expanded")).toBe(
    "false",
  );
});

test.each([
  "https://example.org",
  "/workspace/admin/users",
  "/workspace/../login",
  "/workspace/chats/new?settings=users",
])("忽略不合规返回路径 %s", (path) => {
  sessionStorage.setItem("sc:workspace-return:viewer", path);
  render(<AdministrationLayout>Page</AdministrationLayout>);
  expect(
    screen.getByRole("link", { name: nav.back }).getAttribute("href"),
  ).toBe("/workspace/chats/new");
});

test("分级管理员只挂载用户、智能体和用量页面，不能通过直达链接加载审计", () => {
  rs.mocked(useAuth).mockReturnValue(account("regional_admin"));
  rs.mocked(usePathname).mockReturnValue(ADMIN_PAGES.audit);
  const view = render(<AdministrationLayout>Audit data</AdministrationLayout>);
  expect(screen.queryByText("Audit data")).toBeNull();
  rs.mocked(usePathname).mockReturnValue(ADMIN_PAGES.employees);
  view.rerender(<AdministrationLayout>Employee data</AdministrationLayout>);
  expect(screen.queryByText("Employee data")).toBeNull();
  rs.mocked(usePathname).mockReturnValue(ADMIN_PAGES.glossary);
  view.rerender(<AdministrationLayout>Glossary data</AdministrationLayout>);
  expect(screen.queryByText("Glossary data")).toBeNull();
  expect(
    screen.queryByRole("link", {
      name: enUS.administration.organization.title,
    }),
  ).toBeNull();
  expect(screen.queryByRole("link", { name: nav.studio })).toBeNull();
  expect(screen.queryByRole("link", { name: nav.applications })).toBeNull();
  for (const path of [
    ADMIN_PAGES.users,
    ADMIN_PAGES.agents,
    ADMIN_PAGES.tokens,
    ADMIN_PAGES.runtime,
  ]) {
    rs.mocked(usePathname).mockReturnValue(path);
    view.rerender(<AdministrationLayout>{path}</AdministrationLayout>);
    expect(screen.getByText(path)).toBeTruthy();
    expect(screen.queryByRole("link", { name: nav.audit })).toBeNull();
  }
});

test("收起和展开组织树保留搜索内容，右侧筛选结果不卸载", () => {
  render(
    <TreeLayout tree={() => <input aria-label="公司" />}>当前结果</TreeLayout>,
  );
  const field = screen.getByRole<HTMLInputElement>("textbox");
  fireEvent.change(field, { target: { value: "东区" } });
  fireEvent.click(screen.getByRole("button", { name: nav.collapse }));
  expect(field.closest("[hidden]")).toBeTruthy();
  expect(screen.getByText("当前结果")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: nav.expand }));
  expect(screen.getByRole("textbox")).toBe(field);
  expect(field.value).toBe("东区");
});

test("ordinary users do not mount admin pages and can use their own account page", () => {
  rs.mocked(useAuth).mockReturnValue(account("user"));
  render(
    <>
      <AdministrationLayout>Private directory</AdministrationLayout>
      <AccountProfile />
    </>,
  );
  expect(screen.getByText(enUS.administration.denied)).toBeTruthy();
  expect(screen.queryByText("Private directory")).toBeNull();
  expect(screen.getByText("viewer@example.com")).toBeTruthy();
  expect(screen.getByLabelText(enUS.account.currentPassword)).toBeTruthy();
});

test.each([
  ["users", ADMIN_PAGES.users],
  ["account", WORKSPACE_ACCOUNT],
])(
  "legacy settings link %s goes to its dedicated page",
  async (name, destination) => {
    const replace = rs.fn();
    rs.mocked(useRouter).mockReturnValue({
      replace,
      back: rs.fn(),
      forward: rs.fn(),
      push: rs.fn(),
      refresh: rs.fn(),
      prefetch: rs.fn(),
      bfcacheId: "test",
    });
    rs.mocked(useSearchParams).mockReturnValue(
      new ReadonlyURLSearchParams({ settings: name }),
    );
    render(<WorkspaceSettingsDeepLink />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith(destination));
    expect(getSettingsDialogSnapshot().open).toBe(false);
  },
);
