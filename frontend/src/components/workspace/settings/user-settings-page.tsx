"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { GatewayApiError } from "@/core/api/errors";
import {
  loadAdminUsers,
  updateUserAccount,
  type AdminUser,
} from "@/core/auth/admin-users";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { isStaticWebsiteOnly } from "@/core/static-mode";

import { SettingsSection } from "./settings-section";

/**
 * 仅管理用户管理( E)RFC #4063 空格 3
 * : 列出每个账户并暂停/ 重存它。 角色显示只读
 * ——角色分配仍为经营者/.API 关注这个片段。
 */
export function UserSettingsPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const text = t.settings.users;
  const client = useQueryClient();
  // 静态-website演示用户名义上是一个管理员，后面
  // 是网关，因此演示显示只管理注释而不是一个被注定的查询。
  const canManage = user?.system_role === "admin" && !isStaticWebsiteOnly();
  const users = useQuery({
    queryKey: ["admin-users", user?.id],
    queryFn: ({ signal }) => loadAdminUsers(signal),
    enabled: canManage,
  });
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function toggleDisabled(target: AdminUser) {
    setPending(true);
    setError(null);
    try {
      await updateUserAccount(target.id, { disabled: !target.disabled });
      await client.invalidateQueries({ queryKey: ["admin-users"] });
    } catch (err) {
      // 网关自己详细文本(尤其是最后的活出-admin
      // 409)是最可操作的信息。其他任何信息(网络故
      // 障，一个畸形的200个机构失败了schema)则
      // 会倒回本地化副本而不再是一个生来例外的blob.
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
    <SettingsSection title={text.title} description={text.description}>
      {!canManage ? (
        <p>{text.adminOnly}</p>
      ) : (
        <div className="space-y-4">
          <div className="flex gap-2">
            <Button
              variant="outline"
              disabled={users.isFetching}
              onClick={() => void users.refetch()}
            >
              {text.reload}
            </Button>
          </div>
          {users.isLoading && <p role="status">{text.loading}</p>}
          {(users.error ?? error) && (
            // 一个区域，一个判定:一个失败的列表加载比一个 stale
            // togging 错误要高。在一次成功的回放上反应
            // -平分 `users.error`,因此横幅无法堆叠。
            <div role="alert" className="text-sm text-red-500">
              <p>{users.error ? text.failed : error}</p>
            </div>
          )}
          {users.data?.length === 0 && <p>{text.empty}</p>}
          <ul className="space-y-3">
            {users.data?.map((row) => (
              <li
                key={row.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-4"
              >
                <div>
                  <p className="font-medium">{row.email}</p>
                  <p className="text-muted-foreground text-sm">
                    {text.role}: {row.system_role} ·{" "}
                    {row.disabled ? text.disabled : text.active}
                  </p>
                </div>
                <Button
                  variant="outline"
                  disabled={pending}
                  onClick={() => void toggleDisabled(row)}
                >
                  {row.disabled ? text.enable : text.disable}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </SettingsSection>
  );
}
