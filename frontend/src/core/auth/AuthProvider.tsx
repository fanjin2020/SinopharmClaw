"use client";

import { useRouter, usePathname } from "next/navigation";
import React, {
  createContext,
  useContext,
  useState,
  useCallback,
  useEffect,
  type ReactNode,
} from "react";

import { gatewayRawFetch } from "@/core/api/gateway-request";
import { useArtifactDraftOwner } from "@/core/artifacts/draft-context";

import { isStaticWebsiteOnly } from "../static-mode";

import { AuthQueryScopeContext } from "./query-scope";
import {
  ACCOUNT_DISABLED_LOGIN_URL,
  type User,
  buildLoginUrl,
  currentReturnPath,
  parseAuthError,
} from "./types";

// 消费者再出口
export type { User };

/**
 * 向消耗部件提供认证背景
 */
interface AuthContextType {
  user: User | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  applyUser: (user: User | null) => void;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

/**
 * True 当 SSR 认证对此认证页面渲染的判决
 * 是 `account_disabled`: 访客
 * 持有一个被禁用账号的活会话饼干，所以 /login
 * 立即说明已知的原因，而不是等待登录尝试后端故意
 * 用通用无效证书消息#4063 空格 3 的回答。
 */
export const AuthDisabledContext = createContext(false);

interface AuthProviderProps {
  children: ReactNode;
  initialUser: User | null;
  /** 无法确定认证的网关。 null 不是一个确认的登录。 */
  initialAuthUnknown?: boolean;
}

/**
 * AuthProvider - 应用程序的统一认证上下文
 *
 * Per RFC-001:
 * - 只持有显示信息( 用户), 绝不 JWT 或指使符
 * - initialUser 来自服务器侧式守护，避免客户端闪烁
 * - 提供登录和刷新能力
 */
export function AuthProvider({
  children,
  initialUser,
  initialAuthUnknown = false,
}: AuthProviderProps) {
  const [user, setUser] = useState<User | null>(initialUser);
  const [authKnown, setAuthKnown] = useState(!initialAuthUnknown);
  const authQueryScope = authKnown ? (user?.id ?? null) : undefined;
  useArtifactDraftOwner(authQueryScope);
  const [isLoading, setIsLoading] = useState(false);
  // 登录和外部确认的用户取代等待认证更新的用户。
  const authRequestRef = React.useRef(0);
  const authRefreshInFlightRef = React.useRef(false);
  const reconnectPendingRef = React.useRef(false);
  const router = useRouter();
  const pathname = usePathname();
  const staticMode = isStaticWebsiteOnly();

  const isAuthenticated = user !== null;

  /**
   * 应用已经取取的呼叫器 e.g.)提供的用户
   * 值。等同于 setUser,暴露在稳定的名
   * 字中，使消费者无法接触 React 内部。
   */
  const applyUser = useCallback((next: User | null) => {
    authRequestRef.current++;
    authRefreshInFlightRef.current = false;
    reconnectPendingRef.current = false;
    setUser(next);
    setAuthKnown(true);
    setIsLoading(false);
  }, []);

  /**
   * 从 FastAPI 获取当前用户，当 initialUser
   * 被搁置时使用 e.g.,在标签不活动后使用)
   */
  const refreshUser = useCallback(async () => {
    if (staticMode) return;
    const requestId = ++authRequestRef.current;
    authRefreshInFlightRef.current = true;

    try {
      setIsLoading(true);
      const res = await gatewayRawFetch("", "/api/v1/auth/me", {
        credentials: "include",
      });
      if (requestId !== authRequestRef.current) return;

      if (res.ok) {
        const data = await res.json();
        if (requestId !== authRequestRef.current) return;
        setUser(data);
        setAuthKnown(true);
      } else if (res.status === 401) {
        setUser(null);
        setAuthKnown(true);
        const code = await res
          .json()
          .then((data) => parseAuthError(data).code)
          .catch(() => null);
        if (requestId !== authRequestRef.current) return;
        if (code === "account_disabled") {
          // 管理员已禁用的账号 #4063 空格 3: 登录页说明原因。 与已过期会话不同， 没有恢复， 因此没有保留 `next`, 路径门不适用 —— 每个认证的页面同样无法访问。
          router.push(ACCOUNT_DISABLED_LOGIN_URL);
        } else if (pathname?.startsWith("/workspace")) {
          // 会话已过期或无效——在受保护的路线上方向
          router.push(buildLoginUrl(currentReturnPath()));
        }
      }
    } catch (err) {
      if (requestId !== authRequestRef.current) return;
      console.error("Failed to refresh user:", err);
      setUser(null);
      setAuthKnown(false);
    } finally {
      if (requestId === authRequestRef.current) {
        authRefreshInFlightRef.current = false;
        setIsLoading(false);
      }
    }
  }, [staticMode, pathname, router]);

  /**
   * 登录 - 呼叫 FastAPI 登录结束点和清除本地状态 Per
   * RFC - 001: 立即清除本地状态， 不要等待服务器确认
   *
   * 当网关无法到达时，获取无声地失败—— SPA router.push
   * ("/"))将使用户处于"/"上仍然持有 stale
   * React 状态并有任何在飞 SSE /取出/查询订阅。
   * 因此，我们回到了硬通航
   * window.location.href,它抛弃了所有客户端，
   * 其形式与以往的遗留形式 POST 一样。
   */
  const logout = useCallback(async () => {
    // 立即清除当地防线 UI 闪烁器
    authRequestRef.current++;
    authRefreshInFlightRef.current = false;
    reconnectPendingRef.current = false;
    setUser(null);
    setAuthKnown(true);
    setIsLoading(false);

    if (staticMode) {
      router.push("/");
      return;
    }

    let logoutFailed = false;
    try {
      const res = await gatewayRawFetch("", "/api/v1/auth/logout", {
        method: "POST",
        credentials: "include",
      });
      if (!res.ok) logoutFailed = true;
    } catch (err) {
      console.error("Logout request failed:", err);
      logoutFailed = true;
    }

    if (logoutFailed && typeof window !== "undefined") {
      // 硬通航确保每一次机上订阅都被撕下，与遗留形式相
      // 匹配—— POST 一次停机期间的登机行为网关。
      window.location.href = "/";
      return;
    }

    // 重定向到主页
    router.push("/");
  }, [staticMode, router]);

  /**
   * 重现可见标签， 包括运输失败后未知的认证。
   * 标签开关被节制到60 s; 重新连接立即唤醒未知的 auuth。
   */
  const lastCheckRef = React.useRef(0);

  useEffect(
    () => () => {
      reconnectPendingRef.current = false;
    },
    [],
  );

  useEffect(() => {
    if (staticMode) return;

    const checkUser = (reconnecting = false) => {
      if (user === null && authKnown) return;
      if (reconnecting) reconnectPendingRef.current = true;
      if (
        document.visibilityState !== "visible" ||
        authRefreshInFlightRef.current
      )
        return;
      const now = Date.now();
      if (!reconnectPendingRef.current && now - lastCheckRef.current < 60_000)
        return;
      reconnectPendingRef.current = false;
      lastCheckRef.current = now;
      void refreshUser();
    };
    const handleVisibilityChange = () => checkUser();
    const handleOnline = () => {
      if (!authKnown || authRefreshInFlightRef.current) checkUser(true);
    };

    // isLoading 当失败的请求未更改时， 重新运行此效果。
    if (reconnectPendingRef.current && !authRefreshInFlightRef.current) {
      if (authKnown) reconnectPendingRef.current = false;
      else checkUser();
    }

    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("online", handleOnline);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("online", handleOnline);
    };
  }, [staticMode, user, authKnown, isLoading, refreshUser]);

  const value: AuthContextType = {
    user,
    isAuthenticated,
    isLoading,
    logout,
    refreshUser,
    applyUser,
  };

  return (
    <AuthContext.Provider value={value}>
      <AuthQueryScopeContext.Provider value={authQueryScope}>
        {children}
      </AuthQueryScopeContext.Provider>
    </AuthContext.Provider>
  );
}

/**
 * 钩入认证上下文，如果在外部使用
 * AuthProvider - 这是有意为适当使用而设计的
 */
export function useAuth(): AuthContextType {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}

/**
 * Hook 要求认证 - 用户端检查除服
 * 务器端的守护器外是否有用户端的用户端访问
 */
export function useRequireAuth(): AuthContextType {
  const auth = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (isStaticWebsiteOnly()) return;

    // 只有在确定用户没有被认证( 不仅仅是加载) 时才进行方向调整
    if (!auth.isLoading && !auth.isAuthenticated) {
      router.push(buildLoginUrl(currentReturnPath()));
    }
  }, [auth.isAuthenticated, auth.isLoading, router, pathname]);

  return auth;
}
