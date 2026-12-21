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

const { saveBinding } = rs.hoisted(() => ({ saveBinding: rs.fn() }));

rs.mock("@/core/organization/directory", () => ({
  useDirectory: () => ({
    data: {
      units: [
        {
          id: "c1",
          name: "华北部门",
          code: "61001",
          kind: "department",
          active: true,
        },
        {
          id: "c2",
          name: "华南部门",
          code: "61002",
          kind: "department",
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
      accounts: {
        "u-admin": { company_id: "c1", record_id: null, role_ids: [] },
        "u-user": {
          company_id: "c1",
          record_id: 9,
          psncode: "P009",
          psnname: "李华",
          deptname: "财务部",
          app_ids: ["hr"],
          role_ids: ["hr"],
          include_descendants: false,
          revision: 3,
        },
        "u-legacy": {
          record_id: null,
          company_id: "",
          include_descendants: null,
          role_ids: [],
          app_ids: [],
        },
      },
    },
  }),
  directoryApi: async (path: string, method?: string, body?: unknown) =>
    method === "PUT"
      ? saveBinding(path, body)
      : [
          {
            record_id: 8,
            psncode: "P008",
            psnname: "王明",
            deptname: "人力部",
          },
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
// 旧版接口省略 disabled 时，账号仍按启用状态显示。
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
  const row = screen.getByText(email).closest("tr");
  expect(row).not.toBeNull();
  return row as HTMLElement;
}

beforeEach(() => {
  rs.mocked(useAuth).mockReturnValue(auth("admin"));
  // 每个用例重新设置静态演示模式，避免沿用前一个用例的模拟状态。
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
  // 静态演示使用管理员身份，但不应请求真实账号。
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

  const labels = enUS.administration.users;
  expect(
    screen.getByRole("columnheader", { name: labels.authority }),
  ).toBeTruthy();
  for (const [email, identity, state] of [
    ["admin@example.com", labels.system, labels.active],
    ["user@example.com", labels.employee, labels.disabled],
    ["legacy@example.com", labels.employee, labels.active],
  ] as const) {
    const row = within(rowFor(email));
    expect(row.getByText(identity)).toBeTruthy();
    expect(row.getByText(state)).toBeTruthy();
  }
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
  fireEvent.change(dialog.getByLabelText(/所属部门/), {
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
  fireEvent.change(dialog.getByLabelText(/所属部门/), {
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

test("多部门授权的待绑定账号以服务端部门筛选结果为准", async () => {
  mount();
  await screen.findByText(admin.email);
  rs.mocked(loadAdminUsers).mockResolvedValueOnce([legacyRow]);
  fireEvent.click(screen.getByRole("button", { name: /华北部门/ }));
  await waitFor(() => {
    expect(loadAdminUsers).toHaveBeenLastCalledWith(
      expect.anything(),
      expect.stringContaining("company=c1"),
    );
    expect(screen.queryByText(admin.email)).toBeNull();
    expect(screen.getByText(legacyRow.email)).toBeTruthy();
  });
  expect(
    within(rowFor(legacyRow.email)).getByText(
      enUS.administration.users.unbound,
    ),
  ).toBeTruthy();
  expect(screen.queryByText("该部门还没有账号。")).toBeNull();
});

test("部门账号查询失败时不能显示空账号提示", async () => {
  mount();
  await screen.findByText(admin.email);
  rs.mocked(loadAdminUsers).mockRejectedValueOnce(new Error("查询失败"));
  fireEvent.click(screen.getByRole("button", { name: /华北部门/ }));
  await screen.findByText(enUS.administration.users.failed);
  expect(screen.queryByText("该部门还没有账号。")).toBeNull();
});

test("同部门更正绑定保留账号授权并提交所选任职及原版本", async () => {
  mount();
  await screen.findByText(suspended.email);
  fireEvent.click(within(rowFor(suspended.email)).getByText("修改"));
  const dialog = within(screen.getByRole("dialog"));
  await dialog.findByRole("option", { name: /王明/ });
  fireEvent.change(dialog.getByLabelText(/绑定员工/), {
    target: { value: "8" },
  });
  expect(dialog.getByText(/同部门默认保留账号原有授权/)).toBeTruthy();
  fireEvent.click(dialog.getByText("保存修改"));
  await waitFor(() =>
    expect(saveBinding).toHaveBeenCalledWith(
      "directory/accounts/u-user",
      expect.objectContaining({
        record_id: 8,
        revision: 3,
        company_id: "c1",
        app_ids: ["hr"],
        role_ids: ["hr"],
        scope_action: "keep",
      }),
    ),
  );
});

test("跨部门换绑要求重选数据范围、核对权限，不沿用原应用和角色", async () => {
  mount();
  await screen.findByText(suspended.email);
  fireEvent.click(within(rowFor(suspended.email)).getByText("修改"));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText(/所属部门/), {
    target: { value: "c2" },
  });
  await dialog.findByRole("option", { name: /王明/ });
  fireEvent.change(dialog.getByLabelText(/绑定员工/), {
    target: { value: "8" },
  });
  const scope = dialog.getByLabelText(/^部门数据权限/);
  expect(dialog.queryByRole("option", { name: /保持原授权/ })).toBeNull();
  expect((scope as HTMLSelectElement).value).toBe("");
  expect(dialog.getByLabelText<HTMLInputElement>("人力资源系统").checked).toBe(
    false,
  );
  expect(dialog.queryByLabelText("人事")).toBeNull();
  fireEvent.change(scope, { target: { value: "company" } });
  fireEvent.click(dialog.getByLabelText(/已核对新部门/));
  fireEvent.click(dialog.getByText("保存修改"));
  await waitFor(() =>
    expect(saveBinding).toHaveBeenCalledWith(
      "directory/accounts/u-user",
      expect.objectContaining({
        company_id: "c2",
        record_id: 8,
        scope_action: "company",
        app_ids: [],
        role_ids: [],
      }),
    ),
  );
});

test.each(["", "c1"])(
  "系统管理员可创建未绑定员工的账号，部门选择为 %s",
  async (company) => {
    const created = { ...legacyRow, id: "u-new", email: "new@example.com" };
    rs.mocked(createUserAccount).mockResolvedValue(created);
    mount();
    const text = enUS.administration.users;
    fireEvent.click(await screen.findByRole("button", { name: text.add }));
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.change(dialog.getByLabelText(enUS.account.email), {
      target: { value: created.email },
    });
    fireEvent.change(dialog.getByLabelText(text.initialPassword), {
      target: { value: "Cedar-Maple-10" },
    });
    if (company) {
      fireEvent.change(dialog.getByLabelText(/所属部门/), {
        target: { value: company },
      });
    }
    expect(dialog.getByLabelText<HTMLSelectElement>(/绑定员工/).value).toBe("");
    fireEvent.click(dialog.getByRole("button", { name: text.add }));
    await waitFor(() =>
      expect(createUserAccount).toHaveBeenCalledWith(
        expect.objectContaining({
          email: created.email,
          assignment: expect.objectContaining({
            company_id: company || null,
            record_id: null,
            scope_action: company ? "company" : "none",
            role_ids: [],
            app_ids: [],
          }),
        }),
      ),
    );
  },
);

test("解除员工绑定后仍提交原应用、角色和部门范围", async () => {
  mount();
  await screen.findByText(suspended.email);
  fireEvent.click(within(rowFor(suspended.email)).getByText("修改"));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText(/绑定员工/), {
    target: { value: "" },
  });
  expect(dialog.getByText(/解除与 李华/)).toBeTruthy();
  fireEvent.click(dialog.getByText("保存修改"));
  await waitFor(() =>
    expect(saveBinding).toHaveBeenCalledWith(
      "directory/accounts/u-user",
      expect.objectContaining({
        company_id: "c1",
        record_id: null,
        scope_action: "keep",
        app_ids: ["hr"],
        role_ids: ["hr"],
        revision: 3,
      }),
    ),
  );
});
