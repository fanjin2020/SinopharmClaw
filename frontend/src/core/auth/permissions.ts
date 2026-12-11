import type { User } from "./types";

/**
 * 路由权限由 `GET /api/v1/auth/me` RFC #4063)4阶段浮出水面。
 * 与 `Permissions` 相锁入 `backend/app/gateway/authz.py`.
 */
export const PERMISSIONS = {
  THREADS_DELETE: "threads:delete",
  RUNS_CANCEL: "runs:cancel",
  RUNS_CREATE: "runs:create",
} as const;

/**
 * 当前用户是否可以执行一个路由许可动作。
 *
 * 许可列表为咨询状态 UI,而非执行:缺失列表(前4阶段
 * 后端，或从未解决权限的证书——序列为 `null` )或
 * 未装入的用户被视作允许，因此混合的旧后端/新前端部署永
 * 远不会隐藏呼叫者仍然能执行的行动。 网关's
 * `@require_permission` 路由守卫仍然保留着。
 * 单执行点。
 */
export function hasPermission(
  user: Pick<User, "permissions"> | null | undefined,
  permission: string,
): boolean {
  if (user?.permissions == null) {
    return true;
  }
  return user.permissions.includes(permission);
}
