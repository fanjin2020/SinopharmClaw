import { cookies } from "next/headers";

import { gatewayRawFetch } from "@/core/api/gateway-request";

import { isStaticWebsiteOnly } from "../static-mode";

import { AUTH_DISABLED_USER, isAuthDisabledMode } from "./auth-disabled-user";
import { AUTH_REQUEST_TIMEOUT_MS } from "./constants";
import { getGatewayConfig } from "./gateway-config";
import { STATIC_WEBSITE_USER } from "./static-user";
import { type AuthResult, parseAuthError, userSchema } from "./types";

/**
 * 使用请求的 cookie 从网关中获取认证用户。
 * 返回一个标记 AuthResult ——呼叫者使用详尽的开关，不尝试/捕获。
 */
export async function getServerSideUser(): Promise<AuthResult> {
  if (isStaticWebsiteOnly()) {
    return {
      tag: "authenticated",
      user: STATIC_WEBSITE_USER,
    };
  }

  if (isAuthDisabledMode()) {
    return {
      tag: "authenticated",
      user: AUTH_DISABLED_USER,
    };
  }

  const cookieStore = await cookies();
  const sessionCookie = cookieStore.get("access_token");

  let internalGatewayUrl: string;
  try {
    internalGatewayUrl = getGatewayConfig().internalGatewayUrl;
  } catch (err) {
    return { tag: "config_error", message: String(err) };
  }

  if (!sessionCookie) {
    // 没有会话——检查系统是否已经关闭。
    const setupController = new AbortController();
    const setupTimeout = setTimeout(
      () => setupController.abort(),
      AUTH_REQUEST_TIMEOUT_MS,
    );
    try {
      const setupRes = await gatewayRawFetch(
        internalGatewayUrl,
        "/api/v1/auth/setup-status",
        {
          cache: "no-store",
          signal: setupController.signal,
        },
      );
      clearTimeout(setupTimeout);
      if (setupRes.ok) {
        const setupData = (await setupRes.json()) as { needs_setup?: boolean };
        if (setupData.needs_setup) {
          return { tag: "system_setup_required" };
        }
      }
    } catch {
      clearTimeout(setupTimeout);
      // 如果设置状态无法到达/ 时间已过期， 则会被关闭到无法验证的状态。
    }
    return { tag: "unauthenticated" };
  }

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), AUTH_REQUEST_TIMEOUT_MS);

  try {
    const res = await gatewayRawFetch(internalGatewayUrl, "/api/v1/auth/me", {
      headers: { Cookie: `access_token=${sessionCookie.value}` },
      cache: "no-store",
      signal: controller.signal,
    });
    clearTimeout(timeout); // 立即清除——涵盖所有反应分支

    if (res.ok) {
      const parsed = userSchema.safeParse(await res.json());
      if (!parsed.success) {
        console.error("[SSR auth] Malformed /auth/me response:", parsed.error);
        return { tag: "gateway_unavailable" };
      }
      if (parsed.data.needs_setup) {
        return { tag: "needs_setup", user: parsed.data };
      }
      return { tag: "authenticated", user: parsed.data };
    }
    if (res.status === 401 || res.status === 403) {
      // 一个已禁用账户获得一个不同的代码，所以登录重定向可以
      // 说明为什么#4063空格3;其他每个被否决会话(过
      // 期，无效，被撤销)都会保持一个平坦的未经认证的回弹。
      const code = await res
        .json()
        .then((data) => parseAuthError(data).code)
        .catch(() => null);
      if (code === "account_disabled") {
        return { tag: "account_disabled" };
      }
      return { tag: "unauthenticated" };
    }
    console.error(`[SSR auth] /api/v1/auth/me responded ${res.status}`);
    return { tag: "gateway_unavailable" };
  } catch (err) {
    clearTimeout(timeout);
    console.error("[SSR auth] Failed to reach gateway:", err);
    return { tag: "gateway_unavailable" };
  }
}
