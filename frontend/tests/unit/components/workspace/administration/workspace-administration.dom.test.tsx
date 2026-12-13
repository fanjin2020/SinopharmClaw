import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import type * as Navigation from "next/navigation";
import {
  ReadonlyURLSearchParams,
  usePathname,
  useRouter,
  useSearchParams,
} from "next/navigation";

import { AccountProfile } from "@/components/workspace/account/account-profile";
import { AdministrationLayout } from "@/components/workspace/administration/administration-layout";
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
  rs.mocked(useAuth).mockReturnValue(account("admin"));
});

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

test("administration exposes four individual pages and marks the current one", () => {
  render(<AdministrationLayout>Administration content</AdministrationLayout>);
  for (const title of [
    "系统组织管理",
    "应用管理",
    "智能体管理",
    "用户权限管理",
    "用量统计",
  ])
    expect(screen.getByRole("heading", { name: title })).toBeTruthy();
  for (const [label, route] of [
    [enUS.administration.organization.title, ADMIN_PAGES.organization],
    [enUS.administration.directory.companies, ADMIN_PAGES.companies],
    [enUS.administration.directory.departments, ADMIN_PAGES.departments],
    [enUS.administration.users.title, ADMIN_PAGES.users],
  ]) {
    expect(screen.getByRole("link", { name: label }).getAttribute("href")).toBe(
      route,
    );
  }
  expect(
    screen
      .getByRole("link", { name: enUS.administration.directory.companies })
      .getAttribute("aria-current"),
  ).toBe("page");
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
