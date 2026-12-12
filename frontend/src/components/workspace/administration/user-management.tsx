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

import { AdministrationHeading } from "./administration-heading";
import { CreateUserDialog } from "./create-user-dialog";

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
  const { t } = useI18n();
  const text = t.administration.users;
  const client = useQueryClient();
  const users = useQuery({
    queryKey: ["admin-users", viewerId],
    queryFn: ({ signal }) => loadAdminUsers(signal),
  });
  const [pending, setPending] = useState(false);
  const [creating, setCreating] = useState(false);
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
    <div className="space-y-4">
      <div className="flex gap-2">
        <Button onClick={() => setCreating(true)}>{text.add}</Button>
        <Button
          variant="outline"
          disabled={users.isFetching}
          onClick={() => void users.refetch()}
        >
          {t.administration.reload}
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
      {creating && (
        <CreateUserDialog
          onClose={() => setCreating(false)}
          onCreated={() => {
            setCreating(false);
            void client.invalidateQueries({
              queryKey: ["admin-users", viewerId],
            });
            toast.success(text.created);
          }}
        />
      )}
    </div>
  );
}
