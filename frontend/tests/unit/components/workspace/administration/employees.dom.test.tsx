import { afterEach, beforeEach, expect, rs, test } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";

import EmployeesPage from "@/app/workspace/admin/employees/page";
import { fetch } from "@/core/api/fetcher";
import { useAuth } from "@/core/auth/AuthProvider";
import { zhCN } from "@/core/i18n/locales/zh-CN";

rs.mock("@/core/auth/AuthProvider", () => ({ useAuth: rs.fn() }));
rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));

const department = {
  id: "d1",
  kind: "department",
  name: "研发部",
  code: "001",
  active: true,
  parent_id: null,
  set_id: null,
  company_id: "c1",
  company_name: "科技公司",
  company_code: "010",
  company_active: true,
};
const fields = {
  employee_no: "0007",
  name: "林小云",
  department_id: "d1",
  company_id: "c1",
  mobile: "13800138000",
  email: "employee@example.com",
  position: "工程师",
};
const employee = {
  ...fields,
  id: "e1",
  revision: 1,
  department_name: department.name,
  department_code: department.code,
  company_name: department.company_name,
  company_code: department.company_code,
};
const api = rs.mocked(fetch);
let departments = [department];
let rows: (typeof employee)[] = [];
let writes: { method: string; path: string; body: unknown }[] = [];

function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <EmployeesPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  rs.mocked(useAuth).mockReturnValue({
    user: { id: "viewer", system_role: "admin" },
  } as ReturnType<typeof useAuth>);
  rows = [];
  departments = [
    department,
    { ...department, id: "d2", name: "停用部门", active: false },
  ];
  writes = [];
  api.mockImplementation(async (url, init) => {
    if (typeof url !== "string") throw new Error("预期使用相对路径");
    const target = new URL(url, "http://test");
    const path = target.pathname + target.search;
    const method = init?.method ?? "GET";
    if (method !== "GET") {
      const body: unknown =
        typeof init?.body === "string" ? JSON.parse(init.body) : null;
      writes.push({ method, path, body });
      if (method === "DELETE") {
        rows = [];
        return new Response(null, { status: 204 });
      }
      rows = [
        {
          ...employee,
          ...(body as object),
          revision: method === "PUT" ? 2 : 1,
        },
      ];
      return Response.json(rows[0]);
    }
    if (target.pathname.endsWith("/employee-departments"))
      return Response.json(departments);
    if (target.pathname.endsWith("/employees/e1"))
      return Response.json(rows[0]);
    if (target.pathname.endsWith("/employees"))
      return Response.json({ items: rows, next_offset: null });
    throw new Error(path);
  });
});
afterEach(() => {
  cleanup();
  rs.resetAllMocks();
});

const click = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));
const fill = (label: string, value: string) =>
  fireEvent.change(
    within(screen.getByRole("dialog")).getByLabelText(new RegExp("^" + label)),
    {
      target: { value },
    },
  );

test("从空表建档，按部门带出公司，支持查看、修改、取消删除和确认删除", async () => {
  mount();
  await screen.findByText("暂无员工档案");
  click("新增员工");
  fill("工号", fields.employee_no);
  fill("姓名", fields.name);
  fill("所属部门", department.id);
  expect(screen.queryByRole("option", { name: /停用部门/ })).toBeNull();
  expect(
    within(screen.getByRole("dialog")).getByText(/科技公司/, {
      selector: "output",
    }),
  ).toBeTruthy();
  fill("岗位", fields.position);
  fill("手机号", fields.mobile);
  fill("邮箱", fields.email);
  click("保存");
  await screen.findByText(fields.name);
  expect(writes).toEqual([
    {
      method: "POST",
      path: "/api/v1/admin/organization/employees",
      body: fields,
    },
  ]);
  click("查看");
  const detail = within(await screen.findByRole("dialog"));
  expect(await detail.findByText(fields.email)).toBeTruthy();
  expect(detail.getByText("c1")).toBeTruthy();
  expect(detail.getByText("d1")).toBeTruthy();
  click("关闭");
  click("修改");
  await screen.findByDisplayValue(fields.name);
  fill("岗位", "设计师");
  click("保存");
  await screen.findByText("设计师");
  expect(writes[1]).toEqual({
    method: "PUT",
    path: "/api/v1/admin/organization/employees/e1",
    body: { ...fields, position: "设计师", revision: 1 },
  });
  click("删除");
  click("取消");
  expect(writes).toHaveLength(2);
  click("删除");
  click("确认删除");
  await screen.findByText("暂无员工档案");
  expect(writes[2]).toEqual({
    method: "DELETE",
    path: "/api/v1/admin/organization/employees/e1?revision=2",
    body: null,
  });
  expect(
    api.mock.calls.every(
      ([path]) =>
        typeof path === "string" && path.includes("/admin/organization/"),
    ),
  ).toBe(true);
});

test("部门筛选只查当前节点，查询提交前不发出搜索请求", async () => {
  mount();
  await screen.findByRole("button", { name: "研发部" });
  click("研发部");
  await waitFor(() =>
    expect(api.mock.calls.at(-1)?.[0]).toContain("department_id=d1"),
  );
  const calls = api.mock.calls.length;
  fireEvent.change(screen.getByRole("searchbox", { name: /工号、姓名/ }), {
    target: { value: " 0007 " },
  });
  expect(api).toHaveBeenCalledTimes(calls);
  click("查询");
  await waitFor(() => expect(api.mock.calls.at(-1)?.[0]).toContain("q=0007"));
  expect(api.mock.calls.at(-1)?.[0]).toContain("department_id=d1");
});

test("没有有效组织时提示先维护公司和部门", async () => {
  departments = [];
  mount();
  await screen.findByText(/请先在公司管理和部门管理/);
  expect(
    screen.getByRole<HTMLButtonElement>("button", { name: "新增员工" })
      .disabled,
  ).toBe(true);
});

test("普通账号和分级管理员直接进入页面不会加载员工数据", () => {
  for (const role of ["user", "regional_admin"]) {
    rs.mocked(useAuth).mockReturnValue({
      user: { id: "viewer", system_role: role },
    } as ReturnType<typeof useAuth>);
    mount();
    expect(api).not.toHaveBeenCalled();
    cleanup();
  }
});

test("同名部门按法人区分，搜索后只提交当前选择的公司和部门", async () => {
  departments = [
    department,
    ...Array.from({ length: 12 }, (_, i) => ({
      ...department,
      id: "dept" + String(i),
      company_id: "corp" + String(i),
      company_name: "分公司" + String(i),
      company_code: "C" + String(i),
    })),
  ];
  mount();
  await screen.findByRole("button", { name: /研发部 · 科技公司/ });
  click("新增员工");
  fill("工号", fields.employee_no);
  fill("姓名", fields.name);
  fill("筛选公司", "分公司11");
  fill("所属部门", "dept11");
  fill("手机号", "123");
  click("保存");
  expect(await screen.findByRole("alert")).toBeTruthy();
  expect(writes).toHaveLength(0);
  fill("手机号", "");
  expect(screen.queryByRole("alert")).toBeNull();
  click("保存");
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]?.body).toEqual({
    ...fields,
    department_id: "dept11",
    company_id: "corp11",
    email: null,
    position: null,
    mobile: null,
  });
});
