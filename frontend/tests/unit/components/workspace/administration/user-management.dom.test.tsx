import { afterEach, beforeEach, expect, test, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import { UserManagement } from "@/components/workspace/administration/user-management";
import { GatewayApiError } from "@/core/api/errors";
import type * as AdminUsers from "@/core/auth/admin-users";
import {
  createUserAccount,
  loadAdminUsers,
  updateUserAccount,
  type AdminUser,
} from "@/core/auth/admin-users";
import { useAuth } from "@/core/auth/AuthProvider";
import { enUS } from "@/core/i18n/locales/en-US";
import { isStaticWebsiteOnly } from "@/core/static-mode";

rs.mock("@/core/organization/directory", () => ({
  useDirectory: () => ({
    data: {
      units: [
        {
          id: "c1",
          name: "华北公司",
          code: "61001",
          kind: "company",
          active: true,
        },
      ],
      applications: [
        { id: "hr", name: "人力资源系统", enabled: true },
        { id: "fin", name: "财务系统", enabled: true },
      ],
      roles: [
        { id: "hr", app_id: "hr", name: "人事" },
        { id: "budget", app_id: "fin", name: "预算" },
      ],
      accounts: {},
    },
  }),
  directoryApi: async () => [
    { record_id: 8, psncode: "P008", psnname: "王明", deptname: "人力部" },
  ],
  refreshDirectory: (client: QueryClient) =>
    client.invalidateQueries({ queryKey: ["admin-users"] }),
}));
rs.mock("@/core/auth/AuthProvider", () => ({ useAuth: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: enUS }) }));
rs.mock("@/core/auth/admin-users", () => ({
  ...(rs.requireActual<typeof AdminUsers>("@/core/auth/admin-users") as object),
  createUserAccount: rs.fn(),
  loadAdminUsers: rs.fn(),
  updateUserAccount: rs.fn(),
}));
rs.mock("@/core/static-mode", () => ({ isStaticWebsiteOnly: rs.fn() }));

const admin: AdminUser = {
  id: "u-admin",
  email: "admin@example.com",
  system_role: "admin",
  needs_setup: false,
  disabled: false,
  oauth_provider: null,
};
const suspended: AdminUser = {
  id: "u-user",
  email: "user@example.com",
  system_role: "user",
  needs_setup: false,
  disabled: true,
  oauth_provider: null,
};
// 预gap-3后端完全省略 `disabled` ——缺席意味着不禁用。
const legacyRow: AdminUser = {
  id: "u-legacy",
  email: "legacy@example.com",
  system_role: "user",
  needs_setup: false,
  oauth_provider: null,
};

const auth = (role: "admin" | "user") =>
  ({ user: { id: "u-admin", system_role: role } }) as ReturnType<
    typeof useAuth
  >;

function rowFor(email: string) {
  const row = screen.getByText(email).closest("li");
  expect(row).not.toBeNull();
  return row as HTMLElement;
}

beforeEach(() => {
  rs.mocked(useAuth).mockReturnValue(auth("admin"));
  // 每次试验都播下静态-模式门，因此 `true`
  // 超接不能通过幸存模拟的执行而漏入下个病例。
  rs.mocked(isStaticWebsiteOnly).mockReturnValue(false);
  rs.mocked(loadAdminUsers).mockResolvedValue([admin, suspended, legacyRow]);
});
afterEach(() => {
  cleanup();
  rs.clearAllMocks();
});

function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <UserManagement />
    </QueryClientProvider>,
  );
  return client;
}

test("non-admin does not load the user directory", () => {
  rs.mocked(useAuth).mockReturnValue(auth("user"));
  mount();
  expect(
    screen.queryByRole("heading", { name: enUS.administration.users.title }),
  ).toBeNull();
  expect(loadAdminUsers).not.toHaveBeenCalled();
});

test("static demo does not load the user directory", () => {
  // 静态演示用户名义上是一个管理员。只有模式门停止了已注
  // 定的 /api/v1/admin/users 查询。
  rs.mocked(isStaticWebsiteOnly).mockReturnValue(true);
  mount();
  expect(
    screen.queryByRole("heading", { name: enUS.administration.users.title }),
  ).toBeNull();
  expect(loadAdminUsers).not.toHaveBeenCalled();
});

test("lists email, read-only role, and disabled state per account", async () => {
  mount();
  await screen.findByText("admin@example.com");

  const activeRow = rowFor("admin@example.com");
  expect(
    within(activeRow).getByText(
      `Role · 系统管理员 · ${enUS.administration.users.active}`,
    ),
  ).toBeTruthy();
  const disabledRow = rowFor("user@example.com");
  expect(
    within(disabledRow).getByText(
      `Role · 普通用户 · ${enUS.administration.users.disabled}`,
    ),
  ).toBeTruthy();
  const legacy = rowFor("legacy@example.com");
  expect(
    within(legacy).getByText(
      `Role · 普通用户 · ${enUS.administration.users.active}`,
    ),
  ).toBeTruthy();
});

test("the admin creates a local account and the directory refreshes", async () => {
  const created = { ...legacyRow, id: "u-new", email: "new@example.com" };
  const password = "Cedar-Maple-10 ";
  rs.mocked(createUserAccount).mockResolvedValue(created);
  mount();
  await screen.findByText(admin.email);
  rs.mocked(loadAdminUsers).mockResolvedValueOnce([
    admin,
    suspended,
    legacyRow,
    created,
  ]);
  const text = enUS.administration.users;
  fireEvent.click(screen.getByRole("button", { name: text.add }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText(enUS.account.email), {
    target: { value: created.email },
  });
  fireEvent.change(dialog.getByLabelText(text.initialPassword), {
    target: { value: password },
  });
  fireEvent.change(dialog.getByLabelText(/所属公司/), {
    target: { value: "c1" },
  });
  await dialog.findByRole("option", { name: /王明/ });
  fireEvent.change(dialog.getByLabelText(/绑定员工/), {
    target: { value: "8" },
  });
  expect(dialog.queryByLabelText("人事")).toBeNull();
  fireEvent.click(dialog.getByLabelText("人力资源系统"));
  expect(dialog.queryByLabelText("预算")).toBeNull();
  fireEvent.click(dialog.getByLabelText("财务系统"));
  fireEvent.click(dialog.getByLabelText("预算"));
  fireEvent.click(dialog.getByLabelText("财务系统"));
  fireEvent.click(dialog.getByLabelText("人事"));
  fireEvent.click(dialog.getByRole("button", { name: text.add }));
  await screen.findByText(created.email);
  expect(createUserAccount).toHaveBeenCalledWith({
    email: created.email,
    password,
    assignment: {
      system_role: "user",
      company_id: "c1",
      record_id: 8,
      include_descendants: false,
      scope_action: "company",
      revision: 0,
      app_ids: ["hr"],
      role_ids: ["hr"],
    },
  });
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a duplicate email keeps the form open and shows the translated error", async () => {
  rs.mocked(createUserAccount).mockRejectedValueOnce(
    new GatewayApiError({
      message: "Email already registered",
      status: 409,
      code: "email_already_exists",
      params: {},
      rawMessage: "Email already registered",
    }),
  );
  mount();
  const text = enUS.administration.users;
  fireEvent.click(screen.getByRole("button", { name: text.add }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText(enUS.account.email), {
    target: { value: admin.email },
  });
  fireEvent.change(dialog.getByLabelText(text.initialPassword), {
    target: { value: "Cedar-Maple-10" },
  });
  fireEvent.change(dialog.getByLabelText(/所属公司/), {
    target: { value: "c1" },
  });
  await dialog.findByRole("option", { name: /王明/ });
  fireEvent.change(dialog.getByLabelText(/绑定员工/), {
    target: { value: "8" },
  });
  expect(dialog.queryByLabelText("人事")).toBeNull();
  fireEvent.click(dialog.getByLabelText("人力资源系统"));
  expect(dialog.queryByLabelText("预算")).toBeNull();
  fireEvent.click(dialog.getByLabelText("财务系统"));
  fireEvent.click(dialog.getByLabelText("预算"));
  fireEvent.click(dialog.getByLabelText("财务系统"));
  fireEvent.click(dialog.getByLabelText("人事"));
  fireEvent.click(dialog.getByRole("button", { name: text.add }));
  expect((await dialog.findByRole("alert")).textContent).toBe(text.emailExists);
});

test("disable toggle PATCHes only the disabled field and refreshes", async () => {
  mount();
  rs.mocked(updateUserAccount).mockResolvedValue({ ...admin, disabled: true });
  await screen.findByText("admin@example.com");

  fireEvent.click(
    within(rowFor("admin@example.com")).getByRole("button", {
      name: enUS.administration.users.disable,
    }),
  );

  await waitFor(() =>
    expect(updateUserAccount).toHaveBeenCalledWith("u-admin", {
      disabled: true,
    }),
  );
  // 无效状态重新点燃活动列表查询，
  // 所以行状态翻转时不需要手动重装。
  await waitFor(() => expect(loadAdminUsers).toHaveBeenCalledTimes(2));
});

test("enable toggle targets the suspended account", async () => {
  mount();
  rs.mocked(updateUserAccount).mockResolvedValue({
    ...suspended,
    disabled: false,
  });
  await screen.findByText("user@example.com");

  fireEvent.click(
    within(rowFor("user@example.com")).getByRole("button", {
      name: enUS.administration.users.enable,
    }),
  );

  await waitFor(() =>
    expect(updateUserAccount).toHaveBeenCalledWith("u-user", {
      disabled: false,
    }),
  );
});

test("a 409 rejection surfaces the gateway detail verbatim", async () => {
  mount();
  rs.mocked(updateUserAccount).mockRejectedValueOnce(
    new GatewayApiError({
      message: "cannot disable the last remaining active admin",
      status: 409,
      code: null,
      params: {},
      rawMessage: "",
    }),
  );
  await screen.findByText("admin@example.com");

  fireEvent.click(
    within(rowFor("admin@example.com")).getByRole("button", {
      name: enUS.administration.users.disable,
    }),
  );

  expect(
    await screen.findByText("cannot disable the last remaining active admin"),
  ).toBeTruthy();
});

test("a non-gateway failure falls back to the localized copy", async () => {
  mount();
  rs.mocked(updateUserAccount).mockRejectedValueOnce(new Error("boom"));
  await screen.findByText("admin@example.com");

  fireEvent.click(
    within(rowFor("admin@example.com")).getByRole("button", {
      name: enUS.administration.users.disable,
    }),
  );

  expect(
    await screen.findByText(enUS.administration.users.updateFailed),
  ).toBeTruthy();
  expect(screen.queryByText("boom")).toBeNull();
});

test("a failed load shows one alert with the localized copy", async () => {
  // mockRejectedValueOnce 超过了挂载查询的 beforeEach 默认值。
  rs.mocked(loadAdminUsers).mockRejectedValueOnce(new Error("gateway down"));
  mount();

  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(screen.getByText(enUS.administration.users.failed)).toBeTruthy();
  expect(screen.queryByText("gateway down")).toBeNull();
});
