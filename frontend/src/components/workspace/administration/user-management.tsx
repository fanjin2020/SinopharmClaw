"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { GatewayApiError } from "@/core/api/errors";
import {
  loadAdminUsers,
  updateUserAccount,
  type AdminUser,
} from "@/core/auth/admin-users";
import { useAuth } from "@/core/auth/AuthProvider";
import { canManageWorkspace } from "@/core/auth/workspace-administration";
import { useI18n } from "@/core/i18n/hooks";
import {
  useDirectory,
  refreshDirectory,
  directoryApi,
} from "@/core/organization/directory";

import { CompanyPermissionsDialog } from "../capabilities/company-permissions-dialog";

import { AdministrationHeading } from "./administration-heading";
import { AuditPanel } from "./audit-panel";
import { CompanyTree } from "./company-tree";
import { CreateUserDialog } from "./create-user-dialog";
import { EffectiveAccess } from "./effective-access";

export function UserManagement() {
  const { user } = useAuth();
  const { t } = useI18n();
  if (!user || !canManageWorkspace(user)) return null;
  const text = t.administration.users;

  return (
    <>
      <AdministrationHeading
        title={text.title}
        description={text.description}
      />
      <UserAccountList viewerId={user.id} />
    </>
  );
}

function UserAccountList({ viewerId }: { viewerId: string }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const text = t.administration.users;
  const client = useQueryClient();
  const [company, setCompany] = useState("");
  const [offset, page] = useState(0);
  const params =
    "?" +
    new URLSearchParams({
      company,
      offset: String(offset),
      limit: "51",
    }).toString();
  const users = useQuery({
    queryKey: ["admin-users", viewerId, params],
    queryFn: ({ signal }) => loadAdminUsers(signal, params),
  });
  const [pending, setPending] = useState(false);
  const directory = useDirectory(viewerId, params);
  const [target, setTarget] = useState<AdminUser>();
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function remove(row: AdminUser) {
    if (
      !window.confirm(
        "确认删除已禁用账号 " + row.email + "？员工及薪酬记录将保留。",
      )
    )
      return;
    setPending(true);
    setError(null);
    try {
      await directoryApi("users/" + row.id, "DELETE");
      await refreshDirectory(client, viewerId);
      toast.success("已删除账号");
    } catch (e) {
      setError(e instanceof Error ? e.message : "无法删除该账号");
    } finally {
      setPending(false);
    }
  }
  async function toggleDisabled(target: AdminUser) {
    setPending(true);
    setError(null);
    try {
      await updateUserAccount(target.id, { disabled: !target.disabled });
      await refreshDirectory(client, viewerId);
    } catch (err) {
      setError(
        err instanceof GatewayApiError && err.message
          ? err.message
          : text.updateFailed,
      );
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="grid min-w-0 items-start gap-4 xl:grid-cols-[minmax(230px,30%)_1fr]">
      <div>
        {directory.isError ? (
          <p role="alert">无法加载组织，请刷新重试</p>
        ) : (
          <CompanyTree
            units={directory.data?.units ?? []}
            selected={company}
            onSelect={(key) => {
              setCompany(key);
              page(0);
            }}
          />
        )}
      </div>
      <div className="min-w-0 space-y-4">
        {company && (
          <h3 className="font-semibold">
            {directory.data?.units.find((x) => x.id === company)?.name}
          </h3>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            onClick={() => {
              setTarget(undefined);
              setCreating(true);
            }}
          >
            {text.add}
          </Button>
          {user?.system_role === "admin" && (
            <>
              <CompanyPermissionsDialog />
              <AuditPanel viewer={viewerId} />
            </>
          )}
          <Button
            variant="outline"
            disabled={users.isFetching}
            onClick={() => {
              void users.refetch();
              void directory.refetch();
            }}
          >
            {t.administration.reload}
          </Button>
        </div>
        {users.isLoading && <p role="status">{text.loading}</p>}
        {(users.error ?? error) && (
          <div role="alert" className="text-sm text-red-500">
            <p>{users.error ? text.failed : error}</p>
          </div>
        )}
        {users.data?.length === 0 && <p>{text.empty}</p>}
        <ul className="space-y-3">
          {users.data
            ?.slice(0, 50)
            .filter(
              (row) =>
                !company ||
                directory.data?.accounts[row.id]?.company_id === company,
            )
            .map((row) => {
              const account = directory.data?.accounts[row.id];
              return (
                <li
                  key={row.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-4"
                >
                  <div>
                    <p className="font-medium">{row.email}</p>
                    <p className="text-muted-foreground text-sm">
                      {text.role} ·{" "}
                      {row.system_role === "admin"
                        ? "系统管理员"
                        : row.system_role === "regional_admin"
                          ? "分级管理员"
                          : row.system_role === "user"
                            ? "普通用户"
                            : row.system_role}{" "}
                      · {row.disabled ? text.disabled : text.active}
                    </p>
                    {account ? (
                      <div className="mt-2 text-sm">
                        <p>
                          {account.record_id
                            ? [
                                account.psnname,
                                account.psncode,
                                account.deptname,
                              ].join(" · ")
                            : row.oauth_provider
                              ? "单点登录待核验，请绑定员工"
                              : "待绑定员工"}
                        </p>
                        <p>
                          {
                            directory.data?.units.find(
                              (unit) => unit.id === account.company_id,
                            )?.name
                          }{" "}
                          ·{" "}
                          {account.include_descendants == null
                            ? "未授予本公司权限"
                            : account.include_descendants
                              ? "包含下级"
                              : "仅本公司"}
                          {account.valid_until && (
                            <> · 截止 {account.valid_until}</>
                          )}
                        </p>
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {directory.data?.applications
                            ?.filter(
                              (app) =>
                                account.app_ids?.includes(app.id) ||
                                account.inherited_app_ids?.includes(app.id),
                            )
                            .map((app) => (
                              <span
                                key={app.id}
                                className="bg-muted rounded-md px-2 py-1 text-xs"
                              >
                                <b>{app.name}</b> ·{" "}
                                {directory.data?.roles
                                  .filter(
                                    (r) =>
                                      r.app_id === app.id &&
                                      account.role_ids.includes(r.id),
                                  )
                                  .map((r) => r.name)
                                  .join("、") || "未分配业务角色"}
                              </span>
                            ))}
                          {!account.app_ids?.length &&
                            !account.inherited_app_ids?.length && (
                              <span className="text-muted-foreground text-xs">
                                未直接分配应用
                              </span>
                            )}
                        </div>
                      </div>
                    ) : (
                      <span className="text-muted-foreground text-xs">
                        待绑定员工
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <EffectiveAccess
                      uid={row.id}
                      account={row.email}
                      viewer={viewerId}
                    />
                    <Button
                      variant="outline"
                      disabled={pending || !directory.data}
                      onClick={() => {
                        setTarget(row);
                        setCreating(true);
                      }}
                    >
                      修改
                    </Button>
                    <Button
                      variant="outline"
                      disabled={pending}
                      onClick={() => void toggleDisabled(row)}
                    >
                      {row.disabled ? text.enable : text.disable}
                    </Button>
                    {row.id !== viewerId &&
                      row.system_role !== "admin" &&
                      !row.oauth_provider && (
                        <Button
                          className="text-destructive"
                          variant="ghost"
                          title={row.disabled ? "删除账号" : "请先禁用账号"}
                          disabled={pending || !row.disabled}
                          onClick={() => void remove(row)}
                        >
                          删除
                        </Button>
                      )}
                  </div>
                </li>
              );
            })}
        </ul>
        {(offset > 0 || (users.data?.length ?? 0) > 50) && (
          <nav className="flex items-center justify-between gap-2">
            <Button
              disabled={!offset}
              onClick={() => page(Math.max(0, offset - 50))}
            >
              上一页
            </Button>
            <span className="text-sm">第 {offset / 50 + 1} 页</span>
            <Button
              disabled={(users.data?.length ?? 0) <= 50}
              onClick={() => page(offset + 50)}
            >
              下一页
            </Button>
          </nav>
        )}
        {company &&
          !users.data?.some(
            (row) => directory.data?.accounts[row.id]?.company_id === company,
          ) && (
            <p className="text-muted-foreground text-sm">该公司还没有账号。</p>
          )}
        {creating && directory.data && (
          <CreateUserDialog
            target={target}
            directory={directory.data}
            companyId={company}
            onClose={() => setCreating(false)}
            onCreated={() => {
              setCreating(false);
              void refreshDirectory(client, viewerId);
              toast.success(target ? "已修改账号" : text.created);
            }}
          />
        )}
      </div>
    </div>
  );
}
