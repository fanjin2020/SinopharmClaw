"use client";

import Image from "next/image";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useContext, useState } from "react";

import { RememberSessionOption } from "@/components/auth/remember-session-option";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { gatewayPath } from "@/core/api/gateway-path";
import { gatewayRawFetch } from "@/core/api/gateway-request";
import { AuthDisabledContext, useAuth } from "@/core/auth/AuthProvider";
import { isValidEmail } from "@/core/auth/email";
import { resolveAuthNextPath } from "@/core/auth/next-path";
import {
  loadRememberLoginPreference,
  saveRememberLoginPreference,
} from "@/core/auth/remember-login";
import {
  canCreateRegularAccount,
  fetchSetupStatus,
  type SetupStatusResponse,
} from "@/core/auth/setup";
import { parseAuthError } from "@/core/auth/types";
import { useI18n } from "@/core/i18n/hooks";
import { useHydrated } from "@/core/use-committed-value";
import { useScopedState } from "@/core/use-scoped-state";

export default function LoginPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { isAuthenticated } = useAuth();
  const { t } = useI18n();

  const hydrated = useHydrated();
  const [preference] = useScopedState(hydrated, () =>
    hydrated ? loadRememberLoginPreference() : { rememberMe: true, email: "" },
  );
  const [emailInput, setEmail] = useState<string>();
  const email = emailInput ?? preference.email ?? "";
  const [password, setPassword] = useState("");
  const [rememberOverride, setRememberMe] = useState<boolean>();
  const rememberMe = rememberOverride ?? preference.rememberMe;
  const [isLogin, setIsLogin] = useState(true);
  const [ssoProviders, setSsoProviders] = useState<
    { id: string; display_name: string; type: string }[]
  >([]);
  const [setupStatus, setSetupStatus] = useState<SetupStatusResponse | null>(
    null,
  );
  const [setupStatusPhase, setSetupStatusPhase] = useState<
    "checking" | "ready" | "unavailable"
  >("checking");
  const [setupStatusAttempt, setSetupStatusAttempt] = useState(0);

  // 解析查询参数 e.g 出错?,? error= sso_failed )
  const errorParam = searchParams.get("error");
  // 直接的认证页条目带有被暂停的会话: 布局将 SSR
  // account_disabled 判断通过上下文下移—
  // —唯一一个在(故意通用)登录尝试前已知的原因的地方。
  const ssrDisabled = useContext(AuthDisabledContext);
  const [error, setError] = useState(
    errorParam
      ? (t.login.errors[errorParam as keyof typeof t.login.errors] ??
          t.login.authFailed)
      : ssrDisabled
        ? t.login.errors.account_disabled
        : "",
  );
  // 在 SSO 配置失败的登录后显示的软提示: a SSO
  // - 只有账户没有本地密码，因此后端返回一个通用"
  // 不正确的电子邮件或密码"(故意地，避免账户的点出).
  // 引导用户向 SSO 按钮方向移动，而不确认账户的存在。
  const [showSsoHint, setShowSsoHint] = useState(false);
  const [loading, setLoading] = useState(false);

  // 获取下一个参数用于验证重定向
  const nextParam = searchParams.get("next");
  const redirectPath = resolveAuthNextPath(nextParam);
  const regularSignupAllowed = canCreateRegularAccount({
    // 失败的探测器在系统设置状态未知时，
    // 不得暴露注册。 现有用户仍可正常签名。
    checked: setupStatusPhase === "ready",
    status: setupStatus,
  });
  const systemNeedsAdminSetup = setupStatus?.needs_setup === true;
  const showSetupStatusUnavailable =
    setupStatusPhase === "unavailable" ||
    (setupStatusAttempt > 0 && setupStatusPhase === "checking");

  // 如果已经认证， 重新定向。 替换， 因
  // 此后退不会返回到立即重新定向的登录页面。
  useEffect(() => {
    if (isAuthenticated) {
      router.replace(redirectPath);
    }
  }, [isAuthenticated, redirectPath, router]);

  // 设置探测仅在初次加载和主动重试时执行，重试按钮负责切回检查状态。
  useEffect(() => {
    let cancelled = false;

    void fetchSetupStatus()
      .then((data) => {
        if (cancelled) return;
        setSetupStatus(data);
        setSetupStatusPhase("ready");
        if (data.needs_setup) {
          setIsLogin(true);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setSetupStatus(null);
          setSetupStatusPhase("unavailable");
        }
      });

    return () => {
      cancelled = true;
    };
  }, [setupStatusAttempt]);

  // SSO 提供方是页面寿命的静
  // 态，不应与设置状态回溯相配合。
  useEffect(() => {
    let cancelled = false;

    void gatewayRawFetch("", "/api/v1/auth/providers", undefined)
      .then((r) => r.json())
      .then(
        (data: {
          providers: { id: string; display_name: string; type: string }[];
        }) => {
          if (!cancelled) {
            setSsoProviders(data.providers ?? []);
          }
        },
      )
      .catch(() => {
        // 忽略错误。 否 SSO 提供方显示
      });

    return () => {
      cancelled = true;
    };
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setShowSsoHint(false);

    if (!isLogin && !regularSignupAllowed) {
      setError(t.login.adminSetupRequiredDescription);
      return;
    }

    // 形式为 `noValidate`,因此浏览器不再拒绝处理其
    // `type="email"` 规则所不喜欢的 e.g. a no- ASCII
    // 本地部分，后端接受——#7488. 应用允许的 JS 检查代替。
    const address = email.trim();
    if (!isValidEmail(address)) {
      setError(t.login.errors.invalid_email);
      return;
    }

    if (password.length < (isLogin ? 6 : 8)) {
      setError(
        isLogin
          ? t.login.errors.password_too_short
          : t.login.errors.registration_password_too_short,
      );
      return;
    }

    setLoading(true);
    try {
      const endpoint = isLogin
        ? "/api/v1/auth/login/local"
        : "/api/v1/auth/register";
      const body = isLogin
        ? new URLSearchParams({
            password,
            remember_me: String(rememberMe),
            username: address,
          })
        : JSON.stringify({ email: address, password, remember_me: rememberMe });

      const headers: HeadersInit = isLogin
        ? { "Content-Type": "application/x-www-form-urlencoded" }
        : { "Content-Type": "application/json" };

      const res = await gatewayRawFetch("", endpoint, {
        method: "POST",
        headers,
        body,
        credentials: "include", // 重要:包括 HttpOnly 饼干
      });

      if (!res.ok) {
        const data = await res.json();
        const authError = parseAuthError(data);
        // account_disabled 是一个有用户创建副本的代码
        // (#4063 空白 3 : 后端消息不是本地化的。 只登录 :
        // 注册后保留后端消息的逐字， 因此无法通过寄存
        // 器表面对一个被中止的账户的电子邮件进行检测。
        setError(
          isLogin && authError.code === "account_disabled"
            ? t.login.errors.account_disabled
            : authError.message,
        );
        // 在配置了 SSO 的失败登录上，会显示指向 SSO 按钮的提
        // 示——"错误密码"可能真的意味着"这是一个 SSO 账户".
        if (isLogin && ssoProviders.length > 0) {
          setShowSsoHint(true);
        }
        return;
      }

      saveRememberLoginPreference({ email: address, rememberMe });

      // 登录和注册都设置了 cookie —— 重定向到工作空间
      router.push(redirectPath);
    } catch {
      setError(t.login.networkError);
    } finally {
      setLoading(false);
    }
  };

  // 签到的会话已经行到 `redirectPath`
  // (见上文效果),所以它从不看到签到的形式。
  if (isAuthenticated) {
    return (
      <div className="bg-background flex min-h-screen items-center justify-center">
        <p className="text-muted-foreground text-sm">{t.login.pleaseWait}</p>
      </div>
    );
  }

  return (
    <div className="bg-background grid min-h-dvh lg:grid-cols-[1.08fr_1fr]">
      <section className="relative isolate hidden flex-col items-center justify-center overflow-hidden bg-[#08192d] p-12 text-center text-white lg:flex">
        <Link
          href="/"
          className="absolute top-10 left-12 flex items-center gap-3 font-semibold"
        >
          <span className="grid size-9 place-items-center rounded-xl bg-teal-300 text-sm font-bold text-slate-950">
            SC
          </span>
          SinopharmClaw
        </Link>
        <div
          aria-hidden
          className="absolute inset-0 -z-10 bg-[radial-gradient(circle_at_50%_45%,#126e75,transparent_62%)]"
        />
        <div className="relative my-8 grid aspect-square w-[min(35vw,48vh,440px)] place-items-center rounded-full border border-teal-200/20">
          <div
            aria-hidden
            className="absolute inset-[10%] rounded-full bg-linear-to-br from-teal-100 to-cyan-500"
          />
          <Image
            src="/images/gorilla.svg"
            unoptimized
            priority
            width={420}
            height={420}
            alt="国药云智"
            className="relative w-[90%] -rotate-6 drop-shadow-2xl"
          />
        </div>
        <div className="text-4xl font-bold tracking-wider">国药云智</div>
        <p className="mt-5 text-base tracking-widest text-teal-100">
          智能问答 · 数据分析 · 报告生成
        </p>
      </section>
      <div className="flex items-center justify-center px-6 py-12 sm:px-12">
        <div className="w-full max-w-sm space-y-6">
          <div>
            <Image
              src="/images/gorilla.svg"
              unoptimized
              alt=""
              width={128}
              height={128}
              className="mb-5 lg:hidden"
            />
            <div className="mb-3 text-sm font-semibold tracking-[0.15em] text-teal-700 dark:text-teal-300">
              国药云智
            </div>
            <h1 className="text-foreground text-3xl font-bold">
              {isLogin ? "欢迎回来" : "创建账号"}
            </h1>
            <p className="text-muted-foreground mt-3 text-sm">
              {isLogin ? "登录后进入智能工作台" : t.login.createAccountTitle}
            </p>
          </div>

          {showSetupStatusUnavailable && (
            <div
              role="status"
              aria-live="polite"
              className="border-l-2 border-amber-500 ps-3 text-sm"
            >
              <p className="font-medium">{t.login.serviceUnavailableTitle}</p>
              <p className="text-muted-foreground mt-1">
                {t.login.serviceUnavailableDescription}
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="mt-3"
                disabled={setupStatusPhase === "checking"}
                onClick={() => {
                  setSetupStatusPhase("checking");
                  setSetupStatusAttempt((attempt) => attempt + 1);
                }}
              >
                {setupStatusPhase === "checking"
                  ? t.login.pleaseWait
                  : t.login.retry}
              </Button>
            </div>
          )}

          {systemNeedsAdminSetup && (
            <div className="border-l-2 border-blue-500 ps-3 text-sm">
              <p className="font-medium">{t.login.adminSetupRequiredTitle}</p>
              <p className="text-muted-foreground mt-1">
                {t.login.adminSetupRequiredDescription}
              </p>
              <Link
                href="/setup"
                className="mt-2 inline-block font-medium text-blue-500 hover:underline"
              >
                {t.login.createAdminAccount}
              </Link>
            </div>
          )}

          <form onSubmit={handleSubmit} noValidate className="space-y-2">
            <div className="flex flex-col space-y-1">
              <label htmlFor="email" className="text-sm font-medium">
                {t.login.email}
              </label>
              <Input
                id="email"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder={t.login.emailPlaceholder}
                required
              />
            </div>
            <div className="flex flex-col space-y-1">
              <label htmlFor="password" className="text-sm font-medium">
                {t.login.password}
              </label>
              <Input
                id="password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={t.login.passwordPlaceholder}
                required
                minLength={isLogin ? 6 : 8}
              />
            </div>

            <RememberSessionOption
              checked={rememberMe}
              onCheckedChange={setRememberMe}
            />

            {error && <p className="text-sm text-red-500">{error}</p>}

            <Button type="submit" className="w-full" disabled={loading}>
              {loading
                ? t.login.pleaseWait
                : isLogin
                  ? t.login.signIn
                  : t.login.createAccount}
            </Button>
          </form>

          {ssoProviders.length > 0 && (
            <div className="space-y-2">
              {isLogin && (
                <div className="relative my-4">
                  <div className="absolute inset-0 flex items-center">
                    <span className="w-full border-t" />
                  </div>
                  <div className="relative flex justify-center text-xs uppercase">
                    <span className="bg-background text-muted-foreground px-2">
                      {t.login.orContinueWith}
                    </span>
                  </div>
                </div>
              )}
              {showSsoHint && (
                <p className="text-muted-foreground text-center text-sm">
                  {t.login.ssoHint}
                </p>
              )}
              {ssoProviders.map((provider) => (
                <Button
                  key={provider.id}
                  type="button"
                  variant="outline"
                  className="w-full"
                  disabled={loading}
                  onClick={() => {
                    window.location.href = gatewayPath(
                      "/api/v1/auth/oauth/{provider}",
                      { provider: provider.id },
                      new URLSearchParams({
                        next: redirectPath,
                        remember_me: String(rememberMe),
                      }),
                    );
                  }}
                >
                  {t.login.continueWith(provider.display_name)}
                </Button>
              ))}
            </div>
          )}

          {regularSignupAllowed && (
            <div className="text-center text-sm">
              <button
                type="button"
                onClick={() => {
                  setIsLogin(!isLogin);
                  setError("");
                  setShowSsoHint(false);
                }}
                className="text-blue-500 hover:underline"
              >
                {isLogin ? t.login.noAccountSignUp : t.login.haveAccountSignIn}
              </button>
            </div>
          )}

          <div className="text-muted-foreground text-center text-xs">
            <Link href="/" className="hover:underline">
              {t.login.backToHome}
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
