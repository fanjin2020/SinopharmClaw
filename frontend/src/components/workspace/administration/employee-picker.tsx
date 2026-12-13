"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Input } from "@/components/ui/input";
import {
  directoryApi,
  type Employee,
  type Directory,
} from "@/core/organization/directory";

export function EmployeePicker({
  directory,
  initial,
  companyId,
}: {
  directory: Directory;
  initial?: Directory["accounts"][string];
  companyId: string;
}) {
  const [company, setCompany] = useState(initial?.company_id ?? companyId);
  const [q, setQ] = useState("");
  const [employee, setEmployee] = useState(
    initial?.record_id?.toString() ?? "",
  );
  const query = useQuery({
    queryKey: ["employee-search", company, q],
    enabled: !!company,
    queryFn: ({ signal }) =>
      directoryApi<Employee[]>(
        "directory/employees?" +
          new URLSearchParams({ company_id: company, q }).toString(),
        "GET",
        undefined,
        signal,
      ),
  });
  const [selected, setSelected] = useState<Employee | undefined>(
    initial?.record_id ? initial : undefined,
  );
  const rows = query.data ?? [];
  const list =
    selected && !rows.some((x) => x.record_id === selected.record_id)
      ? [selected, ...rows]
      : rows;
  return (
    <div className="space-y-3 text-sm">
      <label className="block">
        所属公司
        <select
          required
          name="company_id"
          value={company}
          onChange={(e) => {
            setCompany(e.target.value);
            setEmployee("");
            setSelected(undefined);
            setQ("");
          }}
          className="bg-background mt-1 w-full rounded-md border p-2"
        >
          <option value="">请选择公司</option>
          {directory.units
            .filter((x) => x.active && x.kind === "company")
            .map((x) => (
              <option key={x.id} value={x.id}>
                {x.code} · {x.name}
              </option>
            ))}
        </select>
      </label>
      <label className="flex items-center gap-2">
        <input
          type="checkbox"
          name="include_descendants"
          defaultChecked={!!initial?.include_descendants}
        />
        包含下级公司数据
      </label>
      <Input
        aria-label="检索员工"
        placeholder="输入姓名或人员编码检索"
        value={q}
        disabled={!company}
        onChange={(e) => setQ(e.target.value)}
      />
      <label className="block">
        绑定员工
        <select
          name="record_id"
          required
          value={employee}
          onChange={(e) => {
            setEmployee(e.target.value);
            setSelected(
              list.find((x) => String(x.record_id) === e.target.value),
            );
          }}
          className="bg-background mt-1 w-full rounded-md border p-2"
        >
          <option value="">
            {query.isFetching ? "正在检索…" : "请选择有效主职员工"}
          </option>
          {list.map((e) => (
            <option key={e.record_id} value={e.record_id}>
              {e.psnname} · {e.psncode} · {e.deptname}
            </option>
          ))}
        </select>
      </label>
      <p className="text-muted-foreground text-xs">
        {query.error
          ? "员工查询失败，请重试。"
          : "仅显示前 40 条匹配结果。更换员工会重置原账号的公司范围。"}
      </p>
      <fieldset className="flex flex-wrap gap-3">
        <legend className="mb-1">业务角色（必选，可多选）</legend>
        {directory.roles
          .filter(
            (role) =>
              !directory.grantable_roles ||
              directory.grantable_roles.includes(role.id) ||
              initial?.role_ids.includes(role.id),
          )
          .map((r) => (
            <label key={r.id} className="flex items-center gap-1">
              <input
                type="checkbox"
                name="role_ids"
                value={r.id}
                defaultChecked={initial?.role_ids.includes(r.id) ?? false}
              />
              {r.name}
            </label>
          ))}
      </fieldset>
    </div>
  );
}
