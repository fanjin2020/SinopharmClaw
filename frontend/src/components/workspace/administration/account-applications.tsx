"use client";

import { useState } from "react";

import type { Directory } from "@/core/organization/directory";

export function AccountApplications({
  directory,
  initial,
}: {
  directory: Directory;
  initial?: Directory["accounts"][string];
}) {
  const [direct, setDirect] = useState(initial?.app_ids ?? []);
  const [selected, setSelected] = useState(initial?.role_ids ?? []);
  const inherited = initial?.inherited_app_ids ?? [];
  // 只提交当前勾选的应用。公司继承单独展示，不转为个人长期授权。
  function toggle(id: string, checked: boolean) {
    setDirect(checked ? [...direct, id] : direct.filter((x) => x !== id));
    if (!checked && !inherited.includes(id)) {
      const affected = directory.roles
        .filter((r) => r.app_id === id)
        .map((r) => r.id);
      setSelected(selected.filter((key) => !affected.includes(key)));
    }
  }
  return (
    <section className="space-y-3 border-t pt-4">
      <div>
        <h3 className="font-semibold">应用与业务角色</h3>
        <p className="text-muted-foreground mt-1 text-xs">
          勾选应用后分配业务角色。取消直接授权会移除该应用角色，仍由公司继承的应用除外。
        </p>
      </div>
      {directory.applications?.map((app) => {
        const fromCompany = inherited.includes(app.id);
        const checked = direct.includes(app.id);
        const locked =
          !!directory.grantable_apps &&
          !directory.grantable_apps.includes(app.id);
        const roles = directory.roles.filter((r) => r.app_id === app.id);
        return (
          <div key={app.id} className="overflow-hidden rounded-lg border">
            <div className="bg-muted/40 flex flex-wrap items-center gap-2 px-3 py-2.5">
              <label className="flex cursor-pointer items-center gap-2 font-medium">
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={locked || (!app.enabled && !checked)}
                  onChange={(e) => toggle(app.id, e.target.checked)}
                />
                {app.name}
              </label>
              {checked && <input type="hidden" name="app_ids" value={app.id} />}
              {fromCompany && (
                <span className="text-xs text-teal-700 dark:text-teal-300">
                  公司继承
                </span>
              )}
              {!app.enabled && (
                <span className="text-muted-foreground text-xs">已停用</span>
              )}
            </div>
            {(checked || fromCompany) && (
              <div className="flex flex-wrap gap-4 p-3">
                {roles.map((r) => {
                  const chosen = selected.includes(r.id);
                  const disabled =
                    locked ||
                    (!!directory.grantable_roles &&
                      !directory.grantable_roles.includes(r.id));
                  return (
                    <label key={r.id} className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={chosen}
                        disabled={disabled || (!app.enabled && !chosen)}
                        onChange={(e) =>
                          setSelected(
                            e.target.checked
                              ? [...selected, r.id]
                              : selected.filter((k) => k !== r.id),
                          )
                        }
                      />
                      {chosen && (
                        <input type="hidden" name="role_ids" value={r.id} />
                      )}
                      {r.name}
                    </label>
                  );
                })}
                {!roles.length && (
                  <span className="text-muted-foreground text-xs">
                    暂无可分配角色，请先到角色管理中创建。
                  </span>
                )}
              </div>
            )}
          </div>
        );
      })}
      {!directory.applications?.length && (
        <p className="text-muted-foreground">暂无可分配应用</p>
      )}
    </section>
  );
}
