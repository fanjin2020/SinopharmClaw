import { afterEach, describe, expect, it, rs } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { GatewayOfflineBanner } from "@/components/workspace/gateway-offline-banner";
import { AuthProvider, useAuth } from "@/core/auth/AuthProvider";
import type { User } from "@/core/auth/types";

// AuthProvider 从下/航海取出 useRouter / usePathname
// 拉出。 把它交给一个不开放的路由器，这样就登录 `router.push("/")`
// 在幸福地盘下保持惰性，而不是尝试驾驶一个真实地 Next.js 路由器。
rs.mock("next/navigation", () => ({
  useRouter: () => ({ push: rs.fn(), replace: rs.fn(), refresh: rs.fn() }),
  usePathname: () => "/workspace",
}));

// 强制 SPA (非静态)分支 AuthProvider.logout
// — — 也就是实际履行 POST 问题#
// 3001的分支。 静态分支会短路入 `router.push("/")`,
// 永远不会触摸网络，掩盖我们需要锁定的倒退。
rs.mock("@/core/static-mode", () => ({
  isStaticWebsiteOnly: () => false,
}));

// 保留横幅的i18n取景地——真实翻译在这里不
// 相关，我们只需要一个稳定的可访问名来取用按钮。
rs.mock("@/core/i18n/hooks", () => ({
  useI18n: () => ({
    locale: "en-US",
    t: {
      workspace: {
        logout: "Log out",
        gatewayUnavailable: "Gateway unavailable.",
        gatewayUnavailableRetrying: "Retrying…",
      },
    },
    changeLocale: rs.fn(),
  }),
}));

afterEach(() => {
  rs.restoreAllMocks();
  cleanup();
});

/**
 * 安装一个取出双倍， 保留网关旗下探测器
 * `/auth/me` 的“ 无法获取 ” (所以保留挂起
 * 的旗子， 恢复按钮仍可操作), 同时记录每通呼叫，
 * 这样可以检查登出请求。 返回抓取的断言呼叫。
 */
function installFetch(): Array<{ url: string; method: string }> {
  const calls: Array<{ url: string; method: string }> = [];
  rs.spyOn(globalThis, "fetch").mockImplementation(
    (input: RequestInfo | URL, init?: RequestInit) => {
      // `input` 可能是请求对象，其默认的转为字符串会使"[对
      // 象请求]"产生——无论是哪种方式，都使 URL 字符串正常化。
      const url =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.toString()
            : input.url;
      const method = (init?.method ?? "GET").toUpperCase();
      calls.push({ url, method });
      if (url.includes("/auth/logout")) {
        return Promise.resolve(
          new Response(JSON.stringify({ message: "Successfully logged out" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      // `/auth/me` 探针——还原一瞬间故障，这样
      // `classifyProbe` 会产生"瞬间",并横幅会不断显示出登出按钮。
      return Promise.resolve(
        new Response("service unavailable", { status: 503 }),
      );
    },
  );
  return calls;
}

function renderBanner() {
  return render(
    <AuthProvider initialUser={null}>
      <GatewayOfflineBanner gatewayUnavailable />
    </AuthProvider>,
  );
}

describe("GatewayOfflineBanner logout recovery (#3001)", () => {
  it("renders a <button> (not a GET-style link) as the logout affordance", async () => {
    installFetch();
    renderBanner();

    // 回收控制必须是 " 按钮 ",而不是 " a " / " Link
    // ",其浏览器导航将变为 " GET ",而仅用于 " POST "。
    // /auth/logout endpoint — the exact 405 reported in #3001.
    const logout = await screen.findByRole("button", { name: /log out/i });
    expect(logout.tagName).toBe("BUTTON");
    expect(logout.hasAttribute("href")).toBe(false);
  });

  it("issues a POST (never a GET) to /api/v1/auth/logout when clicked", async () => {
    const calls = installFetch();
    renderBanner();

    fireEvent.click(await screen.findByRole("button", { name: /log out/i }));

    const logoutCall = await waitFor(() => {
      const logoutCalls = calls.filter((c) => c.url.includes("/auth/logout"));
      expect(logoutCalls).toHaveLength(1);
      const call = logoutCalls[0];
      if (!call) {
        throw new Error("expected exactly one /auth/logout call");
      }
      return call;
    });

    expect(logoutCall.url).toBe("/api/v1/auth/logout");
    expect(logoutCall.method).toBe("POST");
    // 锁定#3001中记录的回归: a GET 与此相对抗
    // POST - 只有端点返回 405, 并且无法清除会话。
    expect(logoutCall.method).not.toBe("GET");
  });
});

it.each(["switch account", "logout", "unmount"] as const)(
  "ignores a probe body that finishes after %s",
  async (action) => {
    const userA: User = {
      id: "account-a",
      email: "a@example.com",
      system_role: "user",
      needs_setup: false,
    };
    const userB = { ...userA, id: "account-b" };
    let auth!: ReturnType<typeof useAuth>;
    let resolve!: (user: User) => void;
    const body = new Promise<User>((done) => (resolve = done));
    const response = Response.json(userA);
    const json = rs.fn(() => body);
    response.json = json;
    rs.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
      input === "/api/v1/auth/logout"
        ? new Response(null, { status: 204 })
        : response,
    );
    function AuthProbe() {
      auth = useAuth();
      return <output>{auth.user?.id ?? "no user"}</output>;
    }
    function Recovery({ showBanner = true }: { showBanner?: boolean }) {
      return (
        <AuthProvider initialUser={null} initialAuthUnknown>
          <AuthProbe />
          {showBanner && <GatewayOfflineBanner gatewayUnavailable />}
        </AuthProvider>
      );
    }
    const view = render(<Recovery />);
    await waitFor(() => expect(json).toHaveBeenCalledOnce());
    await act(async () => {
      if (action === "switch account") auth.applyUser(userB);
      else if (action === "logout") await auth.logout();
      else view.rerender(<Recovery showBanner={false} />);
    });
    await act(async () => resolve(userA));

    expect(auth.user).toEqual(action === "switch account" ? userB : null);
    expect(screen.queryByText(userA.id)).toBeNull();
  },
);

it("applies the active recovery probe without a second auth request", async () => {
  const user: User = {
    id: "recovered-account",
    email: "recovered@example.com",
    system_role: "user",
    needs_setup: false,
  };
  const fetch = rs
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(Response.json(user));
  function AuthProbe() {
    return <output>{useAuth().user?.id}</output>;
  }
  render(
    <AuthProvider initialUser={null} initialAuthUnknown>
      <AuthProbe />
      <GatewayOfflineBanner gatewayUnavailable />
    </AuthProvider>,
  );

  expect(await screen.findByText(user.id)).toBeTruthy();
  expect(fetch).toHaveBeenCalledOnce();
});
