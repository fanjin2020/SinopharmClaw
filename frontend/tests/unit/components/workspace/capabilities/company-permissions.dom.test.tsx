import { expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import { CompanyPermissionsDialog } from "@/components/workspace/capabilities/company-permissions-dialog";
import type { AdminUser } from "@/core/auth/admin-users";
import {
  loadCompanyGrants,
  loadGrantCompanies,
  saveCompanyGrants,
} from "@/core/data-sources/api";
import { zhCN } from "@/core/i18n/locales/zh-CN";
import { directoryApi } from "@/core/organization/directory";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "admin" } }),
}));
rs.mock("@/core/organization/directory", () => ({ directoryApi: rs.fn() }));
rs.mock("@/core/data-sources/api", () => ({
  loadCompanyGrants: rs.fn(),
  loadGrantCompanies: rs.fn(),
  saveCompanyGrants: rs.fn(),
}));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));
rs.mock("sonner", () => ({ toast: { success: rs.fn() } }));

test("管理员按部门授权并保留原有截止日和修订号", async () => {
  const user: AdminUser = {
    id: "branch",
    email: "branch@example.com",
    system_role: "user",
    needs_setup: false,
  };
  rs.mocked(directoryApi).mockResolvedValue({ items: [user] });
  rs.mocked(loadGrantCompanies).mockResolvedValue([
    { id: "a", code: "61001", name: "甲公司", active: true },
    { id: "b", code: "61003", name: "乙公司", parent_id: "a", active: true },
  ]);
  rs.mocked(loadCompanyGrants).mockResolvedValue({
    revision: 7,
    grants: [
      {
        company_unit_id: "b",
        include_descendants: false,
        valid_until: "2028-03-01",
      },
    ],
  });
  rs.mocked(saveCompanyGrants).mockImplementation(async (_user, next) => ({
    revision: 8,
    grants: next,
  }));

  render(
    <QueryClientProvider client={new QueryClient()}>
      <CompanyPermissionsDialog />
    </QueryClientProvider>,
  );
  fireEvent.click(
    screen.getByRole("button", { name: zhCN.dataSources.accountPermissions }),
  );
  const dialog = within(await screen.findByRole("dialog"));
  await dialog.findByRole("option", { name: user.email });
  fireEvent.change(dialog.getByRole("combobox"), {
    target: { value: user.id },
  });
  const company = await dialog.findByRole("checkbox", {
    name: /61003.*乙公司/,
  });
  await waitFor(() => expect(company).toHaveProperty("checked", true));
  expect(
    dialog.getByRole("checkbox", { name: /61001.*甲公司/ }),
  ).toHaveProperty("checked", false);
  fireEvent.click(
    dialog.getByRole("checkbox", { name: zhCN.dataSources.includeDescendants }),
  );
  fireEvent.click(dialog.getByRole("button", { name: zhCN.common.save }));
  await waitFor(() =>
    expect(saveCompanyGrants).toHaveBeenCalledWith(
      user.id,
      [
        {
          company_unit_id: "b",
          include_descendants: true,
          valid_until: "2028-03-01",
        },
      ],
      7,
    ),
  );
  cleanup();
});

test("授权刷新失败时禁用旧缓存，重试成功后才可编辑", async () => {
  const cache = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const account = {
    id: "target",
    email: "target@example.com",
    system_role: "user",
    needs_setup: false,
  } satisfies AdminUser;
  cache.setQueryData(["hr-company-grants", "admin", account.id], {
    revision: 3,
    grants: [],
  });
  rs.mocked(directoryApi).mockResolvedValue({ items: [account] });
  rs.mocked(loadGrantCompanies).mockResolvedValue([
    { id: "a", code: "61001", name: "甲公司", active: true },
  ]);
  rs.mocked(loadCompanyGrants)
    .mockRejectedValueOnce(new Error("读取失败"))
    .mockResolvedValueOnce({
      revision: 4,
      grants: [{ company_unit_id: "a", include_descendants: false }],
    });
  render(
    <QueryClientProvider client={cache}>
      <CompanyPermissionsDialog />
    </QueryClientProvider>,
  );
  fireEvent.click(
    screen.getByRole("button", { name: zhCN.dataSources.accountPermissions }),
  );
  const dialog = within(await screen.findByRole("dialog"));
  await dialog.findByRole("option", { name: account.email });
  fireEvent.change(dialog.getByRole("combobox"), {
    target: { value: account.id },
  });
  const retry = await dialog.findByRole("button", {
    name: zhCN.administration.reload,
  });
  const company = dialog.getByRole("checkbox", { name: /61001.*甲公司/ });
  expect(company).toHaveProperty("disabled", true);
  fireEvent.click(retry);
  await waitFor(() => expect(company).toHaveProperty("disabled", false));
  expect(company).toHaveProperty("checked", true);
  cleanup();
});
