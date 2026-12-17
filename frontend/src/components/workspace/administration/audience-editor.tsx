"use client";

import { useQuery } from "@tanstack/react-query";
import { Building2, UsersRound } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { loadAdminUsers } from "@/core/auth/admin-users";
import { useAuth } from "@/core/auth/AuthProvider";
import { useDirectory } from "@/core/organization/directory";

import { CompanyTree } from "./company-tree";

export type Audience = {
  user_ids: string[];
  company_ids?: string[];
  all_members?: boolean;
};

export function AudienceEditor({
  value,
  onChange,
  exclude,
  searchLabel = "按邮箱、姓名或人员编码搜索",
}: {
  value: Audience;
  onChange: (v: Audience) => void;
  exclude?: string;
  searchLabel?: string;
}) {
  const { user } = useAuth();
  const directory = useDirectory(user?.id ?? "");
  const accounts = useQuery({
    queryKey: ["admin-users", user?.id],
    queryFn: ({ signal }) => loadAdminUsers(signal),
  });
  const [company, setCompany] = useState("");
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(0);
  const [assigned, setAssigned] = useState(false);
  const people = new Set(value.user_ids),
    companies = new Set(value.company_ids ?? []);
  const selected = directory.data?.units.find((u) => u.id === company);
  const visible = (accounts.data ?? []).filter((row) => {
    const b = directory.data?.accounts[row.id];
    return (
      row.id !== exclude &&
      row.email !== exclude &&
      (!assigned || people.has(row.id)) &&
      (!company || b?.company_id === company) &&
      [
        row.email,
        b && "psnname" in b ? b.psnname : "",
        b && "psncode" in b ? b.psncode : "",
      ]
        .join(" ")
        .toLowerCase()
        .includes(filter.trim().toLowerCase())
    );
  });
  // 批量操作只改变当前筛选到的账号，不重置其他公司的分配，也不修改账号角色。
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
  const pageSize = 50;
  const lastPage = Math.max(0, Math.ceil(visible.length / pageSize) - 1);
  const current = Math.min(page, lastPage);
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
        <span className="bg-muted flex items-center gap-2 rounded-md px-3 py-2">
          <Building2 size={15} />
          动态公司 {companies.size}
        </span>
        <span className="text-muted-foreground text-xs">
          任一方式命中即可。授权公司只决定使用资格，不会扩大或缩小数据范围。
        </span>
      </div>
      <div className="grid min-w-0 gap-3 md:grid-cols-[minmax(185px,32%)_1fr]">
        <div className="max-h-80 overflow-y-auto">
          <CompanyTree
            units={directory.data?.units ?? []}
            selected={company}
            onSelect={(id) => {
              setCompany(id);
              setPage(0);
            }}
          />
        </div>
        <div className="min-w-0 space-y-2">
          {directory.isError && (
            <p role="alert">组织加载失败，请刷新后再选公司。</p>
          )}
          {selected && (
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
            type="search"
            aria-label={searchLabel}
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value);
              setPage(0);
            }}
            placeholder="搜索邮箱、姓名或工号"
          />
          <div className="flex flex-wrap items-center gap-1">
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
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() =>
                change(
                  visible.filter((a) => !a.disabled).map((a) => a.id),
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
              visible
                .slice(current * pageSize, (current + 1) * pageSize)
                .map((row) => {
                  const b = directory.data?.accounts[row.id];
                  return (
                    <label
                      key={row.id}
                      className="hover:bg-muted flex cursor-pointer items-center gap-3 border-b p-2.5 last:border-0"
                    >
                      <input
                        type="checkbox"
                        aria-label={row.email}
                        checked={people.has(row.id)}
                        disabled={row.disabled && !people.has(row.id)}
                        onChange={(e) => change([row.id], e.target.checked)}
                      />
                      <span className="min-w-0 flex-1 break-all">
                        {b && "psnname" in b && (
                          <strong className="mr-2 font-medium">
                            {b.psnname}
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
          {lastPage > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={!current}
                onClick={() => setPage(current - 1)}
              >
                上一页
              </Button>
              <span>
                第 {current + 1} / {lastPage + 1} 页，批量操作覆盖筛选的{" "}
                {visible.length} 个账号
              </span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={current === lastPage}
                onClick={() => setPage(current + 1)}
              >
                下一页
              </Button>
            </div>
          )}
        </div>
      </div>
      {companies.size > 0 && (
        <div className="flex max-h-24 flex-wrap gap-1 overflow-auto">
          {[...companies].map((id) => (
            <button
              type="button"
              className="bg-primary/10 text-primary rounded-md px-2 py-1 text-xs"
              title="取消公司授权"
              key={id}
              onClick={() => toggleCompany(id)}
            >
              {directory.data?.units.find((u) => u.id === id)?.name ??
                "待核对公司"}{" "}
              ×
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
