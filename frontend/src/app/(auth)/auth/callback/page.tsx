"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { gatewayRawFetch } from "@/core/api/gateway-request";
import { resolveAuthNextPath } from "@/core/auth/next-path";

export default function AuthCallbackPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [status, setStatus] = useState<"loading" | "success" | "error">(
    "loading",
  );
  const next = resolveAuthNextPath(searchParams.get("next"));
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = (ok: boolean) => {
      if (controller.signal.aborted) return;
      setStatus(ok ? "success" : "error");
      timer = setTimeout(
        () => router.replace(ok ? next : "/login?error=sso_failed"),
        ok ? 300 : 1500,
      );
    };
    void gatewayRawFetch("", "/api/v1/auth/me", {
      credentials: "include",
      signal: controller.signal,
    }).then(
      (res) => finish(res.ok),
      () => finish(false),
    );
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [next, router]);

  return (
    <div className="bg-background relative flex min-h-screen items-center justify-center">
      <div className="text-center">
        {status === "loading" && (
          <>
            <div className="mx-auto mb-4 h-8 w-8 animate-spin rounded-full border-2 border-current border-t-transparent" />
            <p className="text-muted-foreground">Signing you in...</p>
          </>
        )}
        {status === "success" && (
          <p className="text-muted-foreground">Redirecting...</p>
        )}
        {status === "error" && (
          <p className="text-muted-foreground">
            Authentication failed. Redirecting to login...
          </p>
        )}
      </div>
    </div>
  );
}
