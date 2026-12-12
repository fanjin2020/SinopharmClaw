"use client";
import { useQueryClient } from "@tanstack/react-query";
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
import {
  useDirectory,
  directoryApi,
  refreshDirectory,
  type Role,
} from "@/core/organization/directory";

import { AdministrationHeading } from "./administration-heading";

export function RoleManagement() {
  const { user } = useAuth();
  const viewer = user?.id ?? "";
  const { data, error, isLoading } = useDirectory(viewer);
  const client = useQueryClient();
  const [role, setRole] = useState<Role | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  async function save(r: Role, remove = false) {
    if (busy) return;
    if (remove && !window.confirm("确认删除业务角色“" + r.name + "”？")) return;
    setBusy(true);
    setFailure("");
    try {
      const { id, ...body } = r;
      await directoryApi(
        "directory/roles" + (id ? "/" + encodeURIComponent(id) : ""),
        remove ? "DELETE" : id ? "PUT" : "POST",
        remove ? undefined : body,
      );
      await refreshDirectory(client, viewer);
      setRole(null);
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
        description="业务角色决定可查的数据类型。公司授权决定范围，多角色取并集。业务角色不能授予系统管理权限。"
        actions={
          <Button
            onClick={() => {
              setFailure("");
              setRole({
                id: "",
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
      {error && <p role="alert">角色加载失败</p>}
      {isLoading && <p>正在加载…</p>}
      {!role && failure && (
        <p role="alert" className="text-destructive">
          {failure}
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        {data?.roles.map((r) => {
          const count = Object.values(data.accounts).filter((x) =>
            x.role_ids.includes(r.id),
          ).length;
          return (
            <section className="space-y-4 rounded-xl border p-5" key={r.id}>
              <div className="flex justify-between">
                <strong>{r.name}</strong>
                <span className="text-muted-foreground text-sm">
                  {count} 个账号
                </span>
              </div>
              <p className="text-muted-foreground text-sm">
                {[r.people_access && "人员查询", r.payroll_access && "薪资汇总"]
                  .filter(Boolean)
                  .join(" · ") || "暂无人员或薪资查询权限"}
              </p>
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  onClick={() => {
                    setFailure("");
                    setRole(r);
                  }}
                >
                  修改
                </Button>
                <Button
                  disabled={busy || count > 0}
                  title={count ? "请先移除账号绑定" : "删除角色"}
                  onClick={() => void save(r, true)}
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
          <DialogContent>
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
                void save(role);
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
              <label className="flex gap-2">
                <input
                  type="checkbox"
                  checked={role.people_access}
                  onChange={(e) =>
                    setRole({ ...role, people_access: e.target.checked })
                  }
                />
                人员明细与人员统计
              </label>
              <label className="flex gap-2">
                <input
                  type="checkbox"
                  checked={role.payroll_access}
                  onChange={(e) =>
                    setRole({ ...role, payroll_access: e.target.checked })
                  }
                />
                薪资汇总与分析
              </label>
              {failure && (
                <p role="alert" className="text-destructive">
                  {failure}
                </p>
              )}
              <Button type="submit" disabled={busy || !role.name.trim()}>
                保存
              </Button>
            </form>
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}
