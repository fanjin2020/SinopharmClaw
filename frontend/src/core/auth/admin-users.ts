import { z } from "zod";

import { throwGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";
import type { Assignment } from "@/core/organization/directory";

import { type User, userSchema } from "./types";

/**
 * 管理用户-管理表面 RFC #4063相通3.
 *
 * 网关列表/更新终点回回与 ``/auth/me`` 相同的形状 UserResponse
 * (id, email, system_role, needs_setup,
 * oauth_provider, 已禁用),因此 ``userSchema``
 * 是再用逐字记录——两个有效载荷都解析，一个畸形的机体(被丢弃的id,非
 * boolene disacted)拒绝进入呼叫者的错误路径，而不是制造出幻行。
 * ``disabled`` 在"计划"中是可选的
 * ——缺位表示不禁用——这里的每一个写作者都明确
 * 发送，因此这个模块刷新后所刷新的行总是会携带。
 */
export type AdminUser = User;

const adminUserArraySchema = z.array(userSchema);

/** 部分账户更新被 PATCH 接受 /api/v1/admin/users/ {id}. */
export interface UserAccountUpdate {
  system_role?: string;
  disabled?: boolean;
}

export interface NewUserAccount {
  email: string;
  password: string;
  assignment?: Assignment;
}

async function request(
  suffix: string,
  method: "GET" | "POST" | "PATCH",
  body?: NewUserAccount | UserAccountUpdate,
  signal?: AbortSignal,
): Promise<unknown> {
  const response = await fetch(
    `${getBackendBaseURL()}/api/v1/admin/users${suffix}`,
    {
      method,
      signal,
      ...(body
        ? {
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          }
        : {}),
    },
  );
  if (!response.ok)
    await throwGatewayApiError(response, "Admin user request failed");
  return response.json();
}

export const loadAdminUsers = (
  signal?: AbortSignal,
  params = "",
): Promise<AdminUser[]> =>
  request(params, "GET", undefined, signal).then((data) =>
    adminUserArraySchema.parse(data),
  );

export const createUserAccount = (
  account: NewUserAccount,
): Promise<AdminUser> =>
  request("", "POST", account).then((data) => userSchema.parse(data));

export const updateUserAccount = (
  userId: string,
  update: UserAccountUpdate,
): Promise<AdminUser> =>
  request(`/${encodeURIComponent(userId)}`, "PATCH", update).then((data) =>
    userSchema.parse(data),
  );
