"use client";

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { GatewayApiError } from "@/core/api/errors";
import { createUserAccount } from "@/core/auth/admin-users";
import type { AdminUser } from "@/core/auth/admin-users";
import { useAuth } from "@/core/auth/AuthProvider";
import { useI18n } from "@/core/i18n/hooks";
import { directoryApi, type Directory } from "@/core/organization/directory";

import { EmployeePicker } from "./employee-picker";

export function CreateUserDialog({
  onClose,
  onCreated,
  target,
  directory,
  companyId,
}: {
  target?: AdminUser;
  directory: Directory;
  companyId: string;
  onClose: () => void;
  onCreated: () => void;
}) {
  const { t } = useI18n();
  const text = t.administration.users;
  const { user } = useAuth();
  const emailId = useId();
  const passwordId = useId();
  // 锁定打开弹框时的授权与版本，后台刷新不能替用户确认并发修改。
  const [initial] = useState(() =>
    target ? directory.accounts[target.id] : undefined,
  );
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = new FormData(event.currentTarget);
    const email = form.get("email");
    const password = target ? "" : form.get("password");
    if (typeof email !== "string" || typeof password !== "string") {
      setError(text.invalidAccount);
      return;
    }
    setError("");
    setPending(true);
    try {
      const company = form.get("company_id");
      const department =
        typeof company === "string" && company ? company : null;
      const role = form.get("system_role");
      const validUntil = form.get("valid_until");
      const employee = department ? form.get("record_id") : null;
      const scope = department
        ? (form.get("scope_action") ?? "keep")
        : target
          ? "keep"
          : "none";
      const assignment = {
        ...(typeof role === "string" ? { system_role: role } : {}),
        company_id: department,
        record_id:
          typeof employee === "string" && employee ? Number(employee) : null,
        include_descendants: scope === "tree",
        scope_action: scope,
        ...(typeof validUntil === "string" && validUntil
          ? { valid_until: validUntil }
          : {}),
        revision: initial?.revision ?? 0,
        app_ids: form
          .getAll("app_ids")
          .filter((item): item is string => typeof item === "string"),
        role_ids: form
          .getAll("role_ids")
          .filter((item): item is string => typeof item === "string"),
      };
      if (target)
        await directoryApi(`directory/accounts/${target.id}`, "PUT", {
          email: email.trim(),
          ...assignment,
        });
      else
        await createUserAccount({ email: email.trim(), password, assignment });
      onCreated();
    } catch (failure) {
      if (
        failure instanceof GatewayApiError &&
        failure.code === "email_already_exists"
      ) {
        setError(text.emailExists);
      } else if (failure instanceof GatewayApiError) {
        setError(failure.message || text.invalidAccount);
      } else {
        setError(text.createFailed);
      }
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <DialogContent
        className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl"
        showCloseButton={!pending}
      >
        <DialogHeader>
          <DialogTitle>{target ? "修改账号" : text.add}</DialogTitle>
          <DialogDescription>
            {target
              ? "可补绑、更换或解除员工绑定。应用、业务角色和部门数据权限单独配置。"
              : user?.system_role === "regional_admin"
                ? "选择部门并填写邮箱和初始密码。员工绑定可留空。"
                : "填写邮箱和初始密码即可开户。可按需绑定员工，并配置应用、角色和部门数据权限。"}
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-4" onSubmit={submit}>
          <fieldset className="space-y-4" disabled={pending}>
            <div className="space-y-1.5">
              <label htmlFor={emailId} className="text-sm font-medium">
                {t.account.email}
              </label>
              <Input
                id={emailId}
                name="email"
                defaultValue={target?.email}
                readOnly={!!target?.oauth_provider}
                type="email"
                autoComplete="off"
                required
              />
            </div>
            {!target && (
              <div className="space-y-1.5">
                <label htmlFor={passwordId} className="text-sm font-medium">
                  {text.initialPassword}
                </label>
                <Input
                  id={passwordId}
                  name="password"
                  type="password"
                  autoComplete="new-password"
                  aria-describedby={`${passwordId}-hint`}
                  required
                  minLength={8}
                />
                <p
                  id={`${passwordId}-hint`}
                  className="text-muted-foreground text-sm"
                >
                  {text.passwordHint}
                </p>
              </div>
            )}
            {user?.system_role === "admin" && (
              <label className="block text-sm font-medium">
                {text.authority}
                <select
                  name="system_role"
                  defaultValue={target?.system_role ?? "user"}
                  className="bg-background mt-1 w-full rounded-md border p-2"
                >
                  <option value="user">{text.employee}</option>
                  <option value="regional_admin">{text.regional}</option>
                  <option value="admin">{text.system}</option>
                  {target &&
                    !["user", "regional_admin", "admin"].includes(
                      target.system_role,
                    ) && (
                      <option value={target.system_role}>
                        {target.system_role}
                      </option>
                    )}
                </select>
                <span className="text-muted-foreground mt-2 block text-xs font-normal">
                  分级管理员按本人任职部门及已授予的下级范围管理普通账号。
                </span>
              </label>
            )}
            <EmployeePicker
              directory={directory}
              initial={initial}
              companyId={companyId}
              departmentRequired={
                !target && user?.system_role === "regional_admin"
              }
            />
          </fieldset>
          {error && (
            <p role="alert" className="text-destructive text-sm">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={onClose}
              disabled={pending}
            >
              {t.common.cancel}
            </Button>
            <Button type="submit" disabled={pending}>
              {pending ? t.common.loading : target ? "保存修改" : text.add}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
