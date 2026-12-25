import { z } from "zod";

// 前端用户会话模型（单一类型真源）

export const userSchema = z.object({
  id: z.string(),
  // 使用非空字符串而非 Zod `.email()`：邮箱合法性统一由后端（注册时的 Pydantic EmailStr 或企业 OIDC IdP）校验，
  // 避免前端因特殊字符或内网域名后缀误拒合法企业账号并触发 gateway_unavailable。
  email: z.string().min(1),
  // 系统级角色标识（如 "admin"、"user" 或自定义角色提供方下发的角色名）：非空字符串，仅精确匹配 "admin" 时视为系统管理员。
  system_role: z.string().min(1),
  needs_setup: z.boolean().optional().default(false),
  // 账号停用状态：为 true 表示已被管理员冻结；缺省兼容旧接口与测试桩，视为未停用。
  disabled: z.boolean().optional(),
  oauth_provider: z.string().nullable().optional().default(null),
  // 当前生效的功能权限列表：缺省或 null 表示未启用细粒度路由权限裁剪（按兼容放行处理，详见 hasPermission()）。
  permissions: z.array(z.string()).nullable().optional(),
});

export type User = Omit<z.infer<typeof userSchema>, "oauth_provider"> & {
  oauth_provider?: string | null;
};

// ── SSR 校正结果( 标记的结合)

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
 * 读取浏览器当前完整路径（含查询参数与锚点片段），用于登录成功后的 `next` 回跳目标，
 * 确保带 `?task_id=` 或页内锚点的深链接在重新认证后不会丢失上下文。
 */
export function currentReturnPath(): string {
  const { pathname, search, hash } = window.location;
  return `${pathname}${search}${hash}`;
}

/**
 * 账号已被停用时的登录页提示地址（已停用账号不可重新登录，因此不保留 `next` 回跳目标）。
 */
export const ACCOUNT_DISABLED_LOGIN_URL = "/login?error=account_disabled";

// 后端错误反应解析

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
