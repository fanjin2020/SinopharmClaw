import { z } from "zod";

import { DIRECTORY_PAGE_SIZE, requestOrganization } from "./api";

const employee = z.object({
  id: z.string(),
  employee_no: z.string(),
  name: z.string(),
  company_id: z.string(),
  company_name: z.string(),
  company_code: z.string(),
  department_id: z.string(),
  department_name: z.string(),
  department_code: z.string(),
  position: z.string().nullable(),
  mobile: z.string().nullable(),
  email: z.string().nullable(),
  revision: z.number().int().positive(),
});

const department = z.object({
  id: z.string(),
  kind: z.literal("department"),
  name: z.string(),
  code: z.string(),
  set_id: z.string().nullable(),
  parent_id: z.string().nullable(),
  active: z.boolean(),
  company_id: z.string(),
  company_name: z.string(),
  company_code: z.string(),
  company_active: z.boolean(),
});

const page = z.object({
  items: z.array(employee),
  next_offset: z.number().int().nonnegative().nullable(),
});

export type EmployeeRecord = z.infer<typeof employee>;
export type EmployeeDepartment = z.infer<typeof department>;
export type EmployeeForm = Pick<
  EmployeeRecord,
  | "employee_no"
  | "name"
  | "company_id"
  | "department_id"
  | "position"
  | "mobile"
  | "email"
>;

export async function loadEmployeeDepartments(
  signal: AbortSignal,
  offset = 0,
  q = "",
  parent = "",
) {
  const params = new URLSearchParams({
    offset: String(offset),
    limit: "200",
    q,
  });
  if (parent) params.set("parent_id", parent);
  return z
    .array(department)
    .parse(
      await requestOrganization(`/employee-departments?${params}`, { signal }),
    );
}

export async function loadEmployees(
  q: string,
  departmentId: string,
  offset: number,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({
    q,
    offset: String(offset),
    limit: String(DIRECTORY_PAGE_SIZE),
  });
  if (departmentId) params.set("department_id", departmentId);
  return page.parse(
    await requestOrganization("/employees?" + params.toString(), { signal }),
  );
}

function path(id: string) {
  return "/employees/" + encodeURIComponent(id);
}

export async function loadEmployee(id: string, signal: AbortSignal) {
  return employee.parse(await requestOrganization(path(id), { signal }));
}

// 更新、删除只提交打开档案时的版本，避免覆盖其他管理员刚保存的内容。
export async function saveEmployee(
  form: EmployeeForm,
  current?: EmployeeRecord,
) {
  return employee.parse(
    await requestOrganization(current ? path(current.id) : "/employees", {
      method: current ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(
        current ? { ...form, revision: current.revision } : form,
      ),
    }),
  );
}

export async function deleteEmployee(current: EmployeeRecord) {
  await requestOrganization(
    path(current.id) + "?revision=" + String(current.revision),
    { method: "DELETE" },
  );
}
