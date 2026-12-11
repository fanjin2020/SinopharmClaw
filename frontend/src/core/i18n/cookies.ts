/**
 * 用于本地端管理的
 * Cookie 工具
 */

const LOCALE_COOKIE_NAME = "locale";

/**
 * 从 cookie (客户端) 获取本地地址
 */
export function getLocaleFromCookie(): string | null {
  if (typeof document === "undefined") {
    return null;
  }

  const cookies = document.cookie.split(";");
  for (const cookie of cookies) {
    // 仅在第一个"="上分出:一个饼干值可能包含"="本身。
    const separator = cookie.indexOf("=");
    if (separator < 0) {
      continue;
    }
    if (cookie.slice(0, separator).trim() !== LOCALE_COOKIE_NAME) {
      continue;
    }
    const value = cookie.slice(separator + 1).trim();
    try {
      return decodeURIComponent(value);
    } catch {
      // 错误的值不能崩溃本地语区。 将原始值交给
      // normalizeLocale, 它会回到默认的本地语区。
      return value;
    }
  }
  return null;
}

/**
 * 将地方设置为 cookie( 客户端)
 */
export function setLocaleInCookie(locale: string): void {
  if (typeof document === "undefined") {
    return;
  }

  // 设置一年到期的饼干
  const maxAge = 365 * 24 * 60 * 60; // 1年一秒，时间
  document.cookie = `${LOCALE_COOKIE_NAME}=${encodeURIComponent(locale)}; max-age=${maxAge}; path=/; SameSite=Lax`;
}

/**
 * 从 cookie( 服务器侧) 获取本地地址。
 * 在服务器组件或 API 路由中使用此功能
 */
export async function getLocaleFromCookieServer(): Promise<string | null> {
  try {
    const { cookies } = await import("next/headers");
    const cookieStore = await cookies();
    return cookieStore.get(LOCALE_COOKIE_NAME)?.value ?? null;
  } catch {
    // 回退如果饼干( ) 无法提供 e.g., 在中间软件中)
    return null;
  }
}
