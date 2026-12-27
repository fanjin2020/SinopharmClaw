"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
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

import { AccountTable } from "./account-table";
import { AdministrationHeading } from "./administration-heading";
import { AudienceEditor, type Audience } from "./audience-editor";
import { CompanyTree } from "./company-tree";
import { CreateUserDialog } from "./create-user-dialog";
import { EffectiveAccess } from "./effective-access";
import { TreeLayout } from "./tree-layout";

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
  const focusApp = useSearchParams()?.get("app") ?? "";
  const selectedApp = directory.data?.applications?.find(
    (app) => app.id === focusApp,
  );
  const [target, setTarget] = useState<AdminUser>();
  const [creating, setCreating] = useState(false);
  const [batch, setBatch] = useState<Audience>();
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
      await directoryApi(`users/${encodeURIComponent(row.id)}`, "DELETE");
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
    <TreeLayout
      tree={(close) =>
        directory.isError ? (
          <p role="alert">无法加载组织，请刷新重试</p>
        ) : (
          <CompanyTree
            units={directory.data?.units ?? []}
            selected={company}
            onSelect={(key) => {
              setCompany(key);
              page(0);
              close();
            }}
          />
        )
      }
    >
      <div className="min-w-0 space-y-4">
        {selectedApp && (
          <p role="status" className="rounded-lg border p-3 text-sm">
            为「{selectedApp.name}」选择账号，在「应用与业务角色」中核对并授权。
          </p>
        )}
        {company && (
          <h3 className="font-semibold">
            {directory.data?.units.find((x) => x.id === company)?.name}
          </h3>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            disabled={!directory.data || directory.isError}
            onClick={() => {
              setTarget(undefined);
              setCreating(true);
            }}
          >
            {text.add}
          </Button>
          {user?.system_role === "admin" && <CompanyPermissionsDialog />}
          <Button
            variant="outline"
            aria-expanded={!!batch}
            onClick={() => setBatch(batch ? undefined : { user_ids: [] })}
          >
            {batch ? "收起批量授权" : "批量增减业务角色"}
          </Button>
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
        {batch && (
          <AudienceEditor
            key={viewerId}
            batch
            value={batch}
            onChange={setBatch}
          />
        )}
        {users.isLoading && <p role="status">{text.loading}</p>}
        {(users.error ?? error) && (
          <div role="alert" className="text-sm text-red-500">
            <p>{users.error ? text.failed : error}</p>
          </div>
        )}
        {!users.isFetching && !users.error && users.data?.length === 0 && (
          <p className="text-muted-foreground text-sm">
            {offset > 0
              ? "本页已无账号，请返回上一页。"
              : company
                ? "该部门还没有账号。"
                : text.empty}
          </p>
        )}
        {/* 账号与目录共用服务端筛选和分页结果，额外的一条只用来判断是否还有下一页。 */}
        <AccountTable
          rows={users.data?.slice(0, 50) ?? []}
          directory={directory.data}
          loading={directory.isLoading}
          actions={(row) => (
            <>
              <EffectiveAccess
                uid={row.id}
                account={row.email}
                viewer={viewerId}
              />
              <Button
                size="sm"
                variant="outline"
                disabled={
                  pending ||
                  !directory.data?.accounts[row.id] ||
                  directory.isError
                }
                onClick={() => {
                  setTarget(row);
                  setCreating(true);
                }}
              >
                修改
              </Button>
              <Button
                size="sm"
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
                    size="sm"
                    className="text-destructive"
                    variant="ghost"
                    title={row.disabled ? "删除账号" : "请先禁用账号"}
                    disabled={pending || !row.disabled}
                    onClick={() => void remove(row)}
                  >
                    删除
                  </Button>
                )}
            </>
          )}
        />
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
    </TreeLayout>
  );
}
