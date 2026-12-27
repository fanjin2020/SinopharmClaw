"use client";

import { Building2, UsersRound } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import { type Audience, useAccountSearch } from "@/core/organization/audience";

import { BatchRoles } from "./batch-roles";
import { CompanyTree } from "./company-tree";

export type { Audience } from "@/core/organization/audience";

export function AudienceEditor({
  value,
  onChange,
  exclude,
  searchLabel = "按邮箱、姓名或人员编码搜索",
  batch = false,
}: {
  value: Audience;
  onChange: (v: Audience) => void;
  exclude?: string;
  searchLabel?: string;
  batch?: boolean;
}) {
  const { user } = useAuth();
  const [company, setCompany] = useState("");
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(0);
  const [assigned, setAssigned] = useState(false);
  const [binding, setBinding] = useState("any");
  const [app, setApp] = useState("");
  const [role, setRole] = useState("");
  const [kind, setKind] = useState("employment");
  const [descendants, setDescendants] = useState(false);
  const accounts = useAccountSearch(user?.id, {
    q: filter.trim(),
    offset: page * 50,
    department_id: company || undefined,
    department_kind: kind,
    descendants,
    app_id: app,
    role_id: role,
    binding,
    selected: assigned ? value.user_ids : undefined,
  });
  const people = new Set(value.user_ids),
    companies = new Set(value.company_ids ?? []);
  const selected = accounts.data?.units.find((u) => u.id === company);
  const visible = (accounts.data?.items ?? []).filter(
    (row) => row.id !== exclude && row.email !== exclude,
  );
  // 批量操作只改变当前筛选到的账号，不重置其他部门的分配，也不修改账号角色。
  function change(ids: string[], add: boolean) {
    // 事件处理只修改新集合，当前渲染使用的选中状态在下一次提交前始终保持一致。
    const next = new Set(people);
    ids.forEach((id) => (add ? next.add(id) : next.delete(id)));
    onChange({ ...value, user_ids: [...next] });
  }
  function toggleCompany(id: string) {
    const next = new Set(companies);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    onChange({ ...value, company_ids: [...next] });
  }
  const admins = visible.filter(
    (r) =>
      !r.disabled &&
      (r.system_role === "admin" || r.system_role === "regional_admin"),
  );
  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="bg-muted flex items-center gap-2 rounded-md px-3 py-2">
          <UsersRound size={15} />
          单独账号 {people.size}
        </span>
        {!batch && (
          <>
            <span className="bg-muted flex items-center gap-2 rounded-md px-3 py-2">
              <Building2 size={15} />
              动态部门 {companies.size}
            </span>
            <span className="text-muted-foreground text-xs">
              任一方式命中即可。授权部门只决定使用资格，不会扩大或缩小数据范围。
            </span>
          </>
        )}
      </div>
      <div className="grid min-w-0 gap-3 md:grid-cols-[minmax(185px,32%)_1fr]">
        <div className="max-h-80 overflow-y-auto">
          <CompanyTree
            units={accounts.data?.units ?? []}
            selected={company}
            onSelect={(id) => {
              setCompany(id);
              setPage(0);
            }}
          />
        </div>
        <div className="min-w-0 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="部门筛选方式"
              className="bg-background rounded-md border p-1"
              value={kind}
              onChange={(event) => {
                setKind(event.target.value);
                setPage(0);
              }}
            >
              <option value="employment">任职部门</option>
              <option value="grant">获授权部门</option>
            </select>
            <label className="flex items-center gap-1">
              <input
                type="checkbox"
                checked={descendants}
                onChange={(event) => {
                  setDescendants(event.target.checked);
                  setPage(0);
                }}
              />
              查看下级（仅筛选）
            </label>
          </div>
          {selected && !batch && (
            <label className="bg-muted flex items-center gap-2 rounded-md p-2 text-xs">
              <input
                type="checkbox"
                checked={companies.has(company)}
                disabled={!selected.active && !companies.has(company)}
                onChange={() => toggleCompany(company)}
              />
              动态授权给有 {selected.name} 权限的账号
            </label>
          )}
          <Input
            maxLength={100}
            type="search"
            aria-label={searchLabel}
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value);
              setPage(0);
            }}
            placeholder="搜索邮箱、姓名或工号"
          />
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="绑定状态"
              className="bg-background rounded-md border p-1"
              value={binding}
              onChange={(event) => {
                setBinding(event.target.value);
                setPage(0);
              }}
            >
              <option value="any">全部账号</option>
              <option value="bound">已绑定员工</option>
              <option value="unbound">未绑定员工</option>
            </select>
            <select
              aria-label="按应用筛选"
              className="bg-background max-w-full rounded-md border p-1"
              value={app}
              onChange={(event) => {
                setApp(event.target.value);
                setRole("");
                setPage(0);
              }}
            >
              <option value="">全部应用</option>
              {accounts.data?.applications.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
            <select
              aria-label="按业务角色筛选"
              className="bg-background max-w-full rounded-md border p-1"
              value={role}
              onChange={(event) => {
                setRole(event.target.value);
                setPage(0);
              }}
            >
              <option value="">全部业务角色</option>
              {accounts.data?.roles
                .filter((item) => !app || item.app_id === app)
                .map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
            </select>
          </div>
          <div className="flex flex-wrap items-center gap-1">
            {!batch && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!admins.length}
                onClick={() =>
                  change(
                    admins.map((a) => a.id),
                    true,
                  )
                }
              >
                批量选管理员（{admins.length}）
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() =>
                change(
                  visible
                    .filter(
                      (a) =>
                        !a.disabled && (!batch || a.system_role === "user"),
                    )
                    .map((a) => a.id),
                  true,
                )
              }
            >
              全选本页
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() =>
                change(
                  visible.map((a) => a.id),
                  false,
                )
              }
            >
              取消本页
            </Button>
            <label className="flex items-center gap-1 text-xs">
              <input
                type="checkbox"
                checked={assigned}
                onChange={(e) => {
                  setAssigned(e.target.checked);
                  setPage(0);
                }}
              />
              仅看已选
            </label>
          </div>
          <div className="max-h-60 overflow-y-auto rounded-lg border">
            {accounts.isError ? (
              <p role="alert" className="p-3">
                账号加载失败，请刷新
              </p>
            ) : accounts.isLoading ? (
              <p className="p-3">读取账号中…</p>
            ) : visible.length === 0 ? (
              <p className="text-muted-foreground p-4">暂无匹配账号</p>
            ) : (
              visible.map((row) => {
                return (
                  <label
                    key={row.id}
                    className="hover:bg-muted flex cursor-pointer items-center gap-3 border-b p-2.5 last:border-0"
                  >
                    <input
                      type="checkbox"
                      aria-label={row.email}
                      checked={people.has(row.id)}
                      disabled={
                        (row.disabled === true ||
                          (batch && row.system_role !== "user")) &&
                        !people.has(row.id)
                      }
                      onChange={(e) => change([row.id], e.target.checked)}
                    />
                    <span className="min-w-0 flex-1 break-all">
                      {row.psncode && (
                        <strong className="mr-2 font-medium">
                          {row.psnname} · {row.psncode}
                        </strong>
                      )}
                      {row.email}
                    </span>
                    <span className="text-muted-foreground shrink-0 text-xs">
                      {row.disabled
                        ? "已停用"
                        : row.system_role === "admin"
                          ? "系统管理员"
                          : row.system_role === "regional_admin"
                            ? "分级管理员"
                            : "普通用户"}
                    </span>
                  </label>
                );
              })
            )}
          </div>
          {(page > 0 || accounts.data?.has_more) && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!page}
                onClick={() => setPage(page - 1)}
              >
                上一页
              </Button>
              <span>
                第 {page + 1} 页，本页 {visible.length} 个账号
              </span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!accounts.data?.has_more}
                onClick={() => setPage(page + 1)}
              >
                下一页
              </Button>
            </div>
          )}
        </div>
      </div>
      {batch && <BatchRoles ids={value.user_ids} options={accounts.data} />}
      {companies.size > 0 && (
        <div className="flex max-h-24 flex-wrap gap-1 overflow-auto">
          {[...companies].map((id) => (
            <button
              type="button"
              className="bg-primary/10 text-primary rounded-md px-2 py-1 text-xs"
              title="取消部门授权"
              key={id}
              onClick={() => toggleCompany(id)}
            >
              {accounts.data?.units.find((u) => u.id === id)?.name ??
                "待核对部门"}{" "}
              ×
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
