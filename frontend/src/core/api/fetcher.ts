import {
  ACCOUNT_DISABLED_LOGIN_URL,
  buildLoginUrl,
  currentReturnPath,
  parseAuthError,
} from "@/core/auth/types";
import { isStaticWebsiteOnly } from "@/core/static-mode";

import { UnauthorizedError } from "./errors";
import { staticApiResponse } from "./static-response";

/** HTTP 方法为网关CSRFMiddleware的检查。 */
export type StateChangingMethod = "POST" | "PUT" | "DELETE" | "PATCH";

export const STATE_CHANGING_METHODS: ReadonlySet<StateChangingMethod> = new Set(
  ["POST", "PUT", "DELETE", "PATCH"],
);

/** 明镜网关's ``should_check_csrf``. */
export function isStateChangingMethod(method: string): boolean {
  return (STATE_CHANGING_METHODS as ReadonlySet<string>).has(
    method.toUpperCase(),
  );
}

const CSRF_COOKIE_PREFIX = "csrf_token=";

/**
 * 登录时读取由网关所设置的 ``csrf_token`` cookie.
 *
 * SSR - safe: return ``null`` 当 ``document``
 * 是未定义时，这样就可以从服务器组件中导入同样的帮助器而无需守护。
 *
 * 使用 `String.split` 而不是正则克来代替 ESLint
 * 的 `prefer-regexp-exec` 规则和 cookie 值的
 * 可靠 `; ` 分隔符(由网关设置),而不是浏览器，所以格式是稳定的。
 */
export function readCsrfCookie(): string | null {
  if (typeof document === "undefined") return null;
  for (const pair of document.cookie.split("; ")) {
    if (pair.startsWith(CSRF_COOKIE_PREFIX)) {
      const value = pair.slice(CSRF_COOKIE_PREFIX.length);
      try {
        return decodeURIComponent(value);
      } catch {
        // 饼干由同一主机上的每个应用程序共享。 设定值或被切入到
        // 网关外的(或被误入 `%` 出逃)仍然是一串，而在这
        // 里扔来会打破 API 的每一个呼叫——回到原始值上，就
        // 像 `getLocaleFromCookie` 一样。
        return value;
      }
    }
  }
  return null;
}

/**
 * 以凭据和自动 CSRF 获取保护。
 *
 * 两次集中合同 API 的呼叫需求:
 *
 * 1. ``credentials: "include"`` 所以 HttpOnly
 *    access_token 饼干伴有出自相通的 SSR -有序请求。
 * 2. ``X-CSRF-Token`` 关于改变状态方法的 POST /
 *    PUT / DELETE / PATCH )头条，由
 *    ``csrf_token`` 饼干回放。 网关的CSRFMiddleware执
 *    行"双提交Cookie比较",如果头条缺失则返回403——默地打破
 *    了使用生 ``fetch()`` 而不是这个包装的每一个呼叫站点。
 *
 * 401. 调用器提供头部保存自动重定向到
 * ``/login``,当它还没有出现时，只保留了帮助器
 * ADDS 和 CSRF 头部，所以明显的覆盖了取胜。
 */
export async function fetch(
  input: RequestInfo | string,
  init?: RequestInit,
): Promise<Response> {
  const request = typeof input === "string" ? undefined : input;
  const url = typeof input === "string" ? input : input.url;
  const method = init?.method ?? request?.method ?? "GET";
  let headers = init?.headers ?? request?.headers;

  // 静态演示没有网关。 解析 REST 之前的凭据， CSRF,
  // 或再定向。 演示资产和明确模拟路线仍然使用 HTTP.
  if (isStaticWebsiteOnly()) {
    const response = await staticApiResponse(url, {
      ...init,
      method,
      headers,
      signal: init?.signal === undefined ? request?.signal : init.signal,
    });
    if (response) return response;
  }

  // 注射 CSRF 用于改变状态的方法。 GET/HEAD/OPTIONS/TRACE
  // 跳过它来反射网关's ``should_check_csrf`` 逻辑上是的
  if (isStateChangingMethod(method)) {
    const token = readCsrfCookie();
    if (token) {
      // 新鲜的头条实例所以我们不会改变调用器提供的物品
      const merged = new Headers(headers);
      if (!merged.has("X-CSRF-Token")) {
        merged.set("X-CSRF-Token", token);
      }
      headers = merged;
    }
  }

  const res = await globalThis.fetch(input, {
    ...init,
    headers,
    credentials: "include",
  });

  if (res.status === 401) {
    // 一个操作员-残疾账户#4063漏洞3在会话表面获
    // 得一个不同的代码。它不能在其中签名，所以跳过
    // `next` 回路和在登录页上登陆，该页会说明原因。
    // 体消耗合同:为代码所消耗的 JSON 体，决不
    // 能再在本行下读到——每个分出处都用抛出
    // UnauthorizedError 来取出，所以未来的
    // 倒地 e.g.遥测 `res` 绝不能再再读取。
    const code = await res
      .json()
      .then((data) => parseAuthError(data).code)
      .catch(() => null);
    if (code === "account_disabled") {
      window.location.href = ACCOUNT_DISABLED_LOGIN_URL;
      throw new UnauthorizedError();
    }
    window.location.href = buildLoginUrl(currentReturnPath());
    throw new UnauthorizedError();
  }

  return res;
}

/**
 * 构建 CSRF -被保护请求的页眉。
 *
 * ** 首发: `fetchWithAuth` ** 对于新代码——
 * 它自动地在改变状态的方法上注入了头部，这个帮助器存在于需要手动
 * Compose 的后继呼叫站点 e.g. 内部 `next/server`
 * 路由处理器，它们会构建自己的 ``Headers`` 对象。
 *
 * per RFC - 001: 双提交 Cookie 模式。
 */
export function getCsrfHeaders(): HeadersInit {
  const token = readCsrfCookie();
  return token ? { "X-CSRF-Token": token } : {};
}
