"use client";
import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/core/auth/AuthProvider";
import { ADMIN_PAGES } from "@/core/auth/workspace-administration";
import {
  scrollToLineageTarget,
  withAdminScope,
} from "@/core/organization/admin-links";
import {
  useRoleSummary,
  useRoleResources,
  type RoleSummary,
  directoryApi,
  refreshDirectory,
  type Role,
} from "@/core/organization/directory";

import { RoleActions } from "../skill-studio/role-actions";

import { AdministrationHeading } from "./administration-heading";
import { RoleOptions } from "./applications/role-options";

export function RoleManagement() {
  const { user } = useAuth();
  const viewer = user?.id ?? "";
  const { data, error, isLoading } = useRoleSummary(viewer);
  const client = useQueryClient();
  const location = useSearchParams();
  const requestedApp = location?.get("app") ?? "";
  const requestedSource = location?.get("source") ?? "";
  const [selection, setFilter] = useState<string>();
  const filter = selection ?? requestedApp;
  const knownApp =
    !filter || !!data?.applications.some((app) => app.id === filter);
  const [savedApp, setSavedApp] = useState("");
  const [role, setRole] = useState<Role | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const options = useRoleResources(viewer, role?.app_id ?? "");
  const ready = options.isSuccess && !options.isFetching;

  async function edit(id: string) {
    setBusy(true);
    setFailure("");
    try {
      // 汇总没有字段授权。必须读到完整的角色版本与授权后才允许编辑。
      setRole(
        await directoryApi<Role>(`directory/roles/${encodeURIComponent(id)}`),
      );
    } catch (e) {
      setFailure(e instanceof Error ? e.message : "角色详情加载失败");
    } finally {
      setBusy(false);
    }
  }

  async function persist(
    change:
      | { action: "save"; role: Role }
      | { action: "delete"; role: RoleSummary },
  ) {
    const { role: r } = change;
    const remove = change.action === "delete";
    if (!remove && !ready) return;
    if (busy) return;
    if (remove && !window.confirm("确认删除业务角色“" + r.name + "”？")) return;
    setBusy(true);
    setFailure("");
    try {
      const { id, ...body } = r;
      if (remove && id)
        await directoryApi(
          `directory/roles/${encodeURIComponent(id)}?revision=${r.revision ?? 0}`,
          "DELETE",
        );
      else if (!remove && id)
        await directoryApi(
          `directory/roles/${encodeURIComponent(id)}`,
          "PUT",
          body,
        );
      else if (!remove) await directoryApi("directory/roles", "POST", body);
      else throw new Error("缺少要删除的角色编号");
      await refreshDirectory(client, viewer);
      setRole(null);
      setSavedApp(remove ? "" : r.app_id);
    } catch (e) {
      setFailure(e instanceof Error ? e.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <AdministrationHeading
        title="角色管理"
        description="业务角色决定可查的数据类型。部门授权决定范围，多角色取并集。业务角色不能授予系统管理权限。"
        actions={
          <Button
            disabled={busy || !knownApp || !data?.applications.length}
            onClick={() => {
              setFailure("");
              setRole({
                id: "",
                app_id: filter || (data?.applications[0]?.id ?? ""),
                resources: [],
                name: "",
                people_access: false,
                payroll_access: false,
              });
            }}
          >
            新增角色
          </Button>
        }
      />
      {savedApp && (!filter || filter === savedApp) && (
        <div
          role="status"
          className="flex flex-wrap items-center gap-3 rounded-lg border p-3 text-sm"
        >
          业务角色已保存
          <Button size="sm" variant="outline" asChild>
            <Link href={withAdminScope(ADMIN_PAGES.users, { app: savedApp })}>
              前往用户管理分配账号
            </Link>
          </Button>
        </div>
      )}
      {data && !knownApp && (
        <p role="alert">链接指定的应用不可用，请重新选择。</p>
      )}
      {knownApp && filter && filter === requestedApp && requestedSource && (
        <p role="status" className="rounded-lg border p-3 text-sm">
          已发布口径仍需角色授权。选择要复核的角色，字段页将定位发布来源。
        </p>
      )}
      {error && <p role="alert">角色加载失败</p>}
      {isLoading && <p>正在加载…</p>}
      {!role && failure && (
        <p role="alert" className="text-destructive">
          {failure}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2 rounded-lg border p-2">
        <Button
          variant={!filter ? "secondary" : "ghost"}
          size="sm"
          onClick={() => setFilter("")}
        >
          全部应用
        </Button>
        {data?.applications.map((app) => (
          <Button
            key={app.id}
            variant={app.id === filter ? "secondary" : "ghost"}
            size="sm"
            onClick={() => setFilter(app.id)}
          >
            {app.name}
          </Button>
        ))}
      </div>
      {data && !data.roles.some((r) => !filter || r.app_id === filter) && (
        <p className="text-muted-foreground p-5 text-center text-sm">
          此应用还没有业务角色
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        {data?.roles
          .filter((r) => !filter || r.app_id === filter)
          .map((r) => {
            const count = r.account_count;
            return (
              <section
                className="space-y-4 rounded-xl border p-5"
                key={r.id}
                id={"lineage-role-" + r.id}
                ref={scrollToLineageTarget}
              >
                <div className="flex justify-between">
                  <div>
                    <p className="mb-1 text-xs font-medium text-teal-700 dark:text-teal-300">
                      {data.applications.find((a) => a.id === r.app_id)?.name}
                    </p>
                    <strong>{r.name}</strong>
                  </div>
                  <span className="text-muted-foreground text-sm">
                    {count} 个账号
                  </span>
                </div>
                <p className="text-muted-foreground text-sm">
                  {[
                    r.people_access && "人员查询",
                    r.payroll_access && "薪资汇总",
                    r.resource_count > 0 && r.resource_count + " 项业务数据",
                  ]
                    .filter(Boolean)
                    .join(" · ") || "未授予业务数据权限"}
                </p>
                <div className="flex gap-2">
                  <Button
                    variant="outline"
                    disabled={busy}
                    onClick={() => void edit(r.id)}
                  >
                    修改
                  </Button>
                  <Button
                    disabled={busy || count > 0}
                    title={count ? "请先移除账号绑定" : "删除角色"}
                    onClick={() => void persist({ action: "delete", role: r })}
                    variant="ghost"
                    className="text-destructive"
                  >
                    删除
                  </Button>
                </div>
              </section>
            );
          })}
      </div>
      {role && (
        <Dialog
          open
          onOpenChange={(v) => {
            if (!v && !busy) setRole(null);
          }}
        >
          <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
            <DialogHeader>
              <DialogTitle>{role.id ? "修改角色" : "新增角色"}</DialogTitle>
              <DialogDescription>
                保存后，所有关联账号下一次查询使用新的权限。
              </DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                void persist({ action: "save", role });
              }}
            >
              <Input
                aria-label="角色名称"
                placeholder="角色名称"
                required
                maxLength={60}
                value={role.name}
                onChange={(e) => setRole({ ...role, name: e.target.value })}
              />
              <label className="block text-sm font-medium">
                所属应用
                <select
                  aria-label="所属应用"
                  className="bg-background mt-2 w-full rounded-md border p-2"
                  required
                  disabled={!!role.id}
                  value={role.app_id}
                  onChange={(e) =>
                    setRole({
                      ...role,
                      app_id: e.target.value,
                      resources: [],
                      people_access: false,
                      payroll_access: false,
                    })
                  }
                >
                  <option value="">请选择应用</option>
                  {data?.applications.map((app) => (
                    <option key={app.id} value={app.id}>
                      {app.name}
                    </option>
                  ))}
                </select>
              </label>
              {user?.system_role === "admin" && role.id && role.app_id && (
                <RoleActions key={role.id} role={role.id} app={role.app_id} />
              )}
              {role.app_id &&
                (options.isError ? (
                  <div role="alert">
                    资源加载失败，暂时无法保存。
                    <Button
                      type="button"
                      variant="outline"
                      onClick={() => void options.refetch()}
                    >
                      重试
                    </Button>
                  </div>
                ) : options.data ? (
                  <RoleOptions
                    key={role.id + "/" + role.app_id}
                    focusSource={
                      role.app_id === requestedApp && filter === requestedApp
                        ? requestedSource
                        : undefined
                    }
                    resources={options.data}
                    role={role}
                    onChange={setRole}
                  />
                ) : (
                  <p role="status">正在加载可用资源…</p>
                ))}
              {failure && (
                <p role="alert" className="text-destructive">
                  {failure}
                </p>
              )}
              <Button
                type="submit"
                disabled={busy || !ready || !role.name.trim() || !role.app_id}
              >
                保存
              </Button>
            </form>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
