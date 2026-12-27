import { z } from "zod";

import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayPath } from "@/core/api/gateway-path";
import { gatewayFetchRelative } from "@/core/api/gateway-relative";
import type { Assignment } from "@/core/organization/directory";

import { type User, userSchema } from "./types";

/** 复用登录响应的校验规则，异常账号数据不得进入授权选择器。 */
export type AdminUser = User;

const adminUserArraySchema = z.array(userSchema);

/** PATCH 仅提交实际修改的系统身份或启停状态。 */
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
  target: string,
  method: "GET" | "POST" | "PATCH",
  body?: NewUserAccount | UserAccountUpdate,
  signal?: AbortSignal,
): Promise<unknown> {
  const path =
    method === "PATCH"
      ? gatewayPath("/api/v1/admin/users/{user_id}", { user_id: target })
      : gatewayPath("/api/v1/admin/users", undefined, target);
  const response = await gatewayFetchRelative(path, {
    method,
    signal,
    ...(body
      ? {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {}),
  });
  if (!response.ok)
    await throwGatewayApiError(response, "Admin user request failed");
  return response.json();
}

export async function loadAdminUsers(
  signal?: AbortSignal,
  params = "",
): Promise<AdminUser[]> {
  // 无参数调用也只读第一页，下一页由用户明确请求。
  return adminUserArraySchema.parse(
    await request(params, "GET", undefined, signal),
  );
}

export const createUserAccount = (
  account: NewUserAccount,
): Promise<AdminUser> =>
  request("", "POST", account).then((data) => userSchema.parse(data));

export const updateUserAccount = (
  userId: string,
  update: UserAccountUpdate,
): Promise<AdminUser> =>
  request(userId, "PATCH", update).then((data) => userSchema.parse(data));
