import { z } from "zod";

// QQ 用户计划( 唯一的真理来源) @ @ info

export const userSchema = z.object({
  id: z.string(),
  // 平面字符串:后端拥有地址验证(pydantic EmailStr 在注册
  // 时， IDP for OIDC ), 并接受 Zod 的电子邮件() 拒
  // 绝表， 如 `a&b@example.com`, `a@b.c` 和
  // Unicode 地址。 在此重新检查后， 这些账户的会话变为
  // gateway_unavailable, 并且失败了管理用户列表。 空是无效的后端侧。
  email: z.string().min(1),
  // 平面字符串，与后端用户模式 RFC #4063相
  // 锁:授权中配置的自定义角色提供方可以通过管理员
  // API 指定，并逐字到达此处。 空是无效后端侧
  // min_length =1); 管理员检查比
  // 较"admin",所以其他任何值都只是非管理员。
  system_role: z.string().min(1),
  needs_setup: z.boolean().optional().default(false),
  // 账户生命周期 RFC #4063相差3:
  // true 当账户为操作员-被暂停时，可选的预加-3
  // 后端(和测试字)不作修改——缺位表示不禁用。
  disabled: z.boolean().optional(),
  oauth_provider: z.string().nullable().optional().default(null),
  // 有效路由权限 RFC #4063阶段4)可选+可作废:
  // 缺 = 前4阶段后端， null = 从未解决过这些问题的
  // 证书创建反应—— 两者都作为“允许性，未解决”,见
  // hasPermission (). /permissions.
  permissions: z.array(z.string()).nullable().optional(),
});

export type User = Omit<z.infer<typeof userSchema>, "oauth_provider"> & {
  oauth_provider?: string | null;
};

// ── SSR 校正结果( 标记的结合) QQ

export type AuthResult =
  | { tag: "authenticated"; user: User }
  | { tag: "needs_setup"; user: User }
  | { tag: "system_setup_required" }
  | { tag: "unauthenticated" }
  | { tag: "account_disabled" }
  | { tag: "gateway_unavailable" }
  | { tag: "config_error"; message: string };

export function assertNever(x: never): never {
  throw new Error(`Unexpected auth result: ${JSON.stringify(x)}`);
}

export function buildLoginUrl(returnPath: string): string {
  return `/login?next=${encodeURIComponent(returnPath)}`;
}

/**
 * 浏览器的页面，查询字符串和碎
 * 片，作为 `next` 目标。
 *
 * 每个客户端的反弹都用这个，所以他们同意:
 * 查询中载有目标(a `?task_id=` 深链接，
 * 产物查看器)的页面在登录后无法恢复， 输入后会降
 * 落在默认的工作空间上。 浏览器只使用浏览器。 服务
 * 器无法从布局中看到 URL, 并且根本不能看到碎片。
 */
export function currentReturnPath(): string {
  const { pathname, search, hash } = window.location;
  return `${pathname}${search}${hash}`;
}

/**
 * 登录页 URL,该页会显示账户失效的原因#4063相通3.
 * 已停用账户不能重新登录，因此与 buildLoginUrl
 * 不同，没有 `next` 目标可以保存。
 */
export const ACCOUNT_DISABLED_LOGIN_URL = "/login?error=account_disabled";

// 后端错误反应解析 QQ

const AUTH_ERROR_CODES = [
  "invalid_credentials",
  "token_expired",
  "token_invalid",
  "user_not_found",
  "account_disabled",
  "email_already_exists",
  "provider_not_found",
  "not_authenticated",
  "system_already_initialized",
] as const;

export type AuthErrorCode = (typeof AUTH_ERROR_CODES)[number];

export interface AuthErrorResponse {
  code: AuthErrorCode;
  message: string;
}

const AuthErrorSchema = z.object({
  code: z.enum(AUTH_ERROR_CODES),
  message: z.string(),
});

const ErrorDetailSchema = z.object({
  msg: z.string(),
  type: z.enum(["value_error"]),
  loc: z.array(z.string()),
});

export function parseAuthError(data: unknown): AuthErrorResponse {
  // 尝试顶级 {code, message} 第一位
  const parsed = AuthErrorSchema.safeParse(data);
  if (parsed.success) return parsed.data;

  // 取消行 FastAPI {详细内容: {code, messages}\ 信封
  if (typeof data === "object" && data !== null && "detail" in data) {
    const detail = (data as Record<string, unknown>).detail;
    const nested = AuthErrorSchema.safeParse(detail);
    if (nested.success) return nested.data;
    // 遗留字符串-细节响应
    if (typeof detail === "string") {
      return { code: "invalid_credentials", message: detail };
    } else if (Array.isArray(detail)) {
      // 处理错误细节列表 e.g. from Pydantic 验证。
      const firstDetail = detail[0];
      if (typeof firstDetail === "object" && firstDetail !== null) {
        const errorDetail = ErrorDetailSchema.safeParse(firstDetail);
        if (errorDetail.success) {
          return { code: "invalid_credentials", message: errorDetail.data.msg };
        }
      }
    } else if (typeof detail === "object" && detail !== null) {
      const errorDetail = ErrorDetailSchema.safeParse(detail);
      if (errorDetail.success) {
        return { code: "invalid_credentials", message: errorDetail.data.msg };
      }
    }
  }

  return { code: "invalid_credentials", message: "Authentication failed" };
}
