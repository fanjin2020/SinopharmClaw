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
  const page = async (query: string) =>
    adminUserArraySchema.parse(await request(query, "GET", undefined, signal));
  const first = await page(params);
  // 用户管理自行分页。授权选择器需要完整候选，不能漏掉第二页或清空已有选择。
  if (params || first.length < 200) return first;
  const users = new Map(first.map((row) => [row.id, row]));
  for (let offset = first.length; ; offset += 200) {
    const batch = await page(`?offset=${offset}&limit=200`);
    const size = users.size;
    for (const row of batch) users.set(row.id, row);
    if (batch.length < 200) return [...users.values()];
    if (size === users.size) throw new Error("账号分页未推进，请刷新后重试");
  }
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
