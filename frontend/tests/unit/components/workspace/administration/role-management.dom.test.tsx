import { afterEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { RoleManagement } from "@/components/workspace/administration/role-management";
import { fetch } from "@/core/api/fetcher";

rs.mock("@/core/auth/AuthProvider", () => ({
  useAuth: () => ({ user: { id: "admin", system_role: "admin" } }),
}));
rs.mock("@/core/config", () => ({ getBackendBaseURL: () => "" }));
rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));

const role = {
  id: "payroll",
  app_id: "hr",
  name: "薪资",
  revision: 4,
  people_access: false,
  payroll_access: true,
};

function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <RoleManagement />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

test("只读取角色计数，打开角色才加载对应授权和应用可选项", async () => {
  const request = rs.mocked(fetch);
  request.mockResolvedValueOnce(
    Response.json({
      applications: [{ id: "hr", name: "人力", enabled: true }],
      roles: [{ ...role, account_count: 12, resource_count: 1 }],
    }),
  );
  mount();
  await screen.findByText("12 个账号");
  expect(request).toHaveBeenCalledTimes(1);
  expect(request.mock.calls[0]?.[0]).toBe("/api/v1/admin/directory/roles");
  expect(
    screen.getByRole("button", { name: "删除" }).hasAttribute("disabled"),
  ).toBe(true);
  request.mockResolvedValueOnce(
    Response.json({ ...role, resources: [{ source_id: "s", table_key: "" }] }),
  );
  request.mockResolvedValueOnce(
    Response.json([
      { app_id: "hr", source_id: "s", table_key: "", name: "薪资接口" },
    ]),
  );
  fireEvent.click(screen.getByRole("button", { name: "修改" }));
  await screen.findByText("薪资接口");
  expect(request.mock.calls[1]?.[0]).toBe(
    "/api/v1/admin/directory/roles/payroll",
  );
  expect(request.mock.calls[2]?.[0]).toBe(
    "/api/v1/admin/directory/role-resources?app_id=hr",
  );
  expect(screen.getByLabelText<HTMLInputElement>("薪资接口").checked).toBe(
    true,
  );
  request.mockResolvedValueOnce(Response.json({ success: true }));
  request.mockResolvedValueOnce(Response.json({ roles: [], applications: [] }));
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const body = request.mock.calls[3]?.[1]?.body;
  if (typeof body !== "string") throw new Error("缺少角色保存请求正文");
  const sent = JSON.parse(body) as Record<string, unknown>;
  expect(sent.revision).toBe(4);
  expect(sent.resources).toEqual([{ source_id: "s", table_key: "" }]);
  expect(sent).not.toHaveProperty("account_count");
  expect(sent).not.toHaveProperty("resource_count");
});

test("切换应用清空原选择，资源加载失败时禁止保存并可重试", async () => {
  const request = rs.mocked(fetch);
  request.mockResolvedValueOnce(
    Response.json({
      applications: [
        { id: "hr", name: "人力", enabled: true },
        { id: "fin", name: "财务", enabled: true },
      ],
      roles: [],
    }),
  );
  mount();
  await screen.findByText("此应用还没有业务角色");
  request.mockResolvedValueOnce(Response.json([]));
  fireEvent.click(screen.getByRole("button", { name: "新增角色" }));
  fireEvent.change(screen.getByLabelText("角色名称"), {
    target: { value: "新角色" },
  });
  fireEvent.click(await screen.findByLabelText("人员明细与人员统计"));
  request.mockRejectedValueOnce(new Error("暂时无法读取资源"));
  fireEvent.change(screen.getByLabelText("所属应用"), {
    target: { value: "fin" },
  });
  const retry = await screen.findByRole("button", { name: "重试" });
  const save = screen.getByRole<HTMLButtonElement>("button", { name: "保存" });
  expect(save.disabled).toBe(true);
  expect(screen.queryByLabelText("人员明细与人员统计")).toBeNull();
  request.mockResolvedValueOnce(
    Response.json([
      { app_id: "fin", source_id: "receipts", table_key: "", name: "应收账款" },
    ]),
  );
  fireEvent.click(retry);
  await screen.findByText("应收账款");
  expect(save.disabled).toBe(false);
  expect(request.mock.calls[3]?.[0]).toBe(
    "/api/v1/admin/directory/role-resources?app_id=fin",
  );
});
