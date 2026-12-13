"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Input } from "@/components/ui/input";
import {
  directoryApi,
  type Employee,
  type Directory,
} from "@/core/organization/directory";

import { AccountApplications } from "./account-applications";

export function EmployeePicker({
  directory,
  initial,
  companyId,
}: {
  directory: Directory;
  initial?: Directory["accounts"][string];
  companyId: string;
}) {
  const [company, setCompany] = useState(
    initial?.company_id === "" ? companyId : (initial?.company_id ?? companyId),
  );
  const [scope, setScope] = useState(initial ? "keep" : "company");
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
      <label className="block">
        公司数据权限
        <select
          name="scope_action"
          className="bg-background mt-1 w-full rounded-md border p-2"
          value={scope}
          onChange={(event) => setScope(event.target.value)}
        >
          {initial && (
            <option value="keep">
              保持原授权（
              {initial.include_descendants == null
                ? "未授予本公司"
                : initial.include_descendants
                  ? "包含下级"
                  : "仅本公司"}
              ）
            </option>
          )}
          <option value="none">不授予本公司</option>
          <option value="company">仅本公司</option>
          <option value="tree">本公司及全部下级</option>
        </select>
      </label>
      {scope === "keep" && initial?.valid_until && (
        <p className="text-muted-foreground text-xs">
          原授权截止日 {initial.valid_until}，过期自动失效
        </p>
      )}
      {(scope === "company" || scope === "tree") && (
        <label className="block">
          授权截止日（含当日，留空为长期）
          <Input
            type="date"
            name="valid_until"
            defaultValue={
              initial?.company_id === company ? (initial.valid_until ?? "") : ""
            }
          />
        </label>
      )}
      {initial?.record_id && (
        <p className="text-muted-foreground text-xs">
          仅可更新同一员工的任职。跨公司调动将清除旧公司范围和直接分配的智能体，请重新确认应用、角色及公司权限。
        </p>
      )}
      <Input
        placeholder="按姓名或员工编码检索"
        aria-label="检索员工"
        value={q}
        disabled={!company}
        onChange={(event) => setQ(event.target.value)}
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
          : "仅显示前 40 条匹配结果。可按员工编码精确查找。"}
      </p>
      <AccountApplications
        key={company}
        directory={directory}
        initial={initial?.company_id === company ? initial : undefined}
      />
    </div>
  );
}
