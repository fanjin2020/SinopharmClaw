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
  departmentRequired,
}: {
  directory: Directory;
  initial?: Directory["accounts"][string];
  companyId: string;
  departmentRequired: boolean;
}) {
  const [company, setCompany] = useState(initial?.company_id ?? companyId);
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
  // 清除任职后仍可维护账号权限。改到另一部门时重新确认已绑定账号的授权。
  const moved =
    !!company && initial?.record_id != null && company !== initial.company_id;
  const unbinding = initial?.record_id != null && !employee;
  const changed =
    initial?.record_id != null &&
    selected &&
    selected.record_id !== initial.record_id;
  const rows = query.data ?? [];
  const list =
    selected && !rows.some((x) => x.record_id === selected.record_id)
      ? [selected, ...rows]
      : rows;
  return (
    <div className="space-y-3 text-sm">
      <label className="block">
        所属部门
        <select
          required={departmentRequired}
          name="company_id"
          value={company}
          onChange={(e) => {
            const next = e.target.value;
            setCompany(next);
            setScope(
              next && initial?.record_id != null && next !== initial.company_id
                ? ""
                : initial
                  ? "keep"
                  : "company",
            );
            setEmployee("");
            setSelected(undefined);
            setQ("");
          }}
          className="bg-background mt-1 w-full rounded-md border p-2"
        >
          <option value="">
            {departmentRequired ? "请选择部门" : "未选部门"}
          </option>
          {directory.units
            .filter((x) => x.active && x.kind === "department")
            .map((x) => (
              <option key={x.id} value={x.id}>
                {x.code} · {x.name}
              </option>
            ))}
        </select>
      </label>
      <label className="block">
        部门数据权限
        <select
          name="scope_action"
          disabled={!company}
          required={!!company}
          className="bg-background mt-1 w-full rounded-md border p-2"
          value={scope}
          onChange={(event) => setScope(event.target.value)}
        >
          {moved && <option value="">请选择新部门的数据权限</option>}
          {initial && !moved && (
            <option value="keep">
              保持原授权
              {company === initial.company_id &&
                (initial.include_descendants == null
                  ? "（未授予本部门）"
                  : initial.include_descendants
                    ? "（包含下级）"
                    : "（仅本部门）")}
            </option>
          )}
          {(!departmentRequired || !!employee) && (
            <option value="none">不授予本部门</option>
          )}
          <option value="company">仅本部门</option>
          <option value="tree">本部门及全部下级</option>
        </select>
      </label>
      {scope === "keep" && initial?.valid_until && (
        <p className="text-muted-foreground text-xs">
          原授权截止日 {initial.valid_until}，过期自动失效
        </p>
      )}
      {company && (scope === "company" || scope === "tree") && (
        <label className="block">
          授权截止日（含当日，留空为长期）
          <Input
            key={company}
            type="date"
            name="valid_until"
            defaultValue={
              initial?.company_id === company ? (initial.valid_until ?? "") : ""
            }
          />
        </label>
      )}
      <p className="text-muted-foreground text-xs">
        员工绑定可留空，后续可补绑。业务数据按账号授权范围查询。
      </p>
      {moved && (
        <p role="status" className="text-sm">
          跨部门保存将清除旧部门范围和直接分配的智能体。请重新选择应用、业务角色和部门数据权限。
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
        绑定员工（可选）
        <select
          name="record_id"
          disabled={!company}
          value={employee}
          onChange={(e) => {
            setEmployee(e.target.value);
            if (departmentRequired && !e.target.value && scope === "none") {
              setScope("company");
            }
            setSelected(
              list.find((x) => String(x.record_id) === e.target.value),
            );
          }}
          className="bg-background mt-1 w-full rounded-md border p-2"
        >
          <option value="">不绑定员工</option>
          {list.map((e) => (
            <option key={e.record_id} value={e.record_id}>
              {e.psnname} · {e.psncode} · {e.deptname}
            </option>
          ))}
        </select>
      </label>
      {company && (
        <p className="text-muted-foreground text-xs">
          {query.error
            ? "员工查询失败，请重试。"
            : query.isFetching
              ? "正在检索员工…"
              : "显示前 40 条匹配结果。可按员工编码精确查找。"}
        </p>
      )}
      {changed && (
        <p role="status" className="bg-muted rounded-md p-3">
          原员工 {initial.psnname}（{initial.psncode}），改为 {selected.psnname}
          （{selected.psncode}）。
          {!moved && "同部门默认保留账号原有授权。"}
          保存后该账号的旧登录会话将失效，其他账号不受影响。
        </p>
      )}
      {unbinding && (
        <p role="status" className="bg-muted rounded-md p-3">
          保存后将解除与 {initial.psnname}（{initial.psncode}
          ）的绑定，并使该账号的旧登录会话失效。依赖员工身份的能力需重新绑定后使用。
        </p>
      )}
      <AccountApplications
        key={moved ? company : "account"}
        directory={directory}
        initial={moved ? undefined : initial}
      />
      {moved && (
        <label className="flex items-center gap-2">
          <input key={company + "/" + employee} type="checkbox" required />
          已核对新部门的数据权限、应用和业务角色
        </label>
      )}
    </div>
  );
}
