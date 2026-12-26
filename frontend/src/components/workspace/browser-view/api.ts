import { throwGatewayApiError } from "@/core/api/errors";
import { gatewayFetch } from "@/core/api/gateway-request";
import { getBackendBaseURL } from "@/core/config";

export interface BrowserNavigateResult {
  screenshot: string | null;
  url: string;
  title: string;
}

export async function navigateBrowser(
  threadId: string,
  url: string,
): Promise<BrowserNavigateResult> {
  const response = await gatewayFetch(
    "/api/threads/{thread_id}/browser/navigate",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    },
    { thread_id: threadId },
  );
  if (!response.ok) {
    await throwGatewayApiError(
      response,
      `Failed to navigate browser: ${response.statusText}`,
    );
  }
  return response.json();
}

/**
 * 为活浏览器流构建 WebSocket URL.
 *
 * 使用配置后端基数 URL 当存在时(
 * split-generation dev/prod),否则会倒
 * 回当前同源主机(nginx代表统一部署中的升级).
 *
 * 当提供 ``seedUrl`` 时，当当前页面为空白或不同
 * URL 的点数时，服务器会将活页与它相配合——因此重新连接到用
 * 户期望的页面上一个被打乱的会话会话会降落在:blank屏幕或
 * 剩余页上，而不是白相间，种子是 SSRF -被屏蔽的服务器侧。
 */
export function browserStreamURL(threadId: string, seedUrl?: string): string {
  const base = getBackendBaseURL();
  const origin =
    base && base.length > 0
      ? base
      : typeof window !== "undefined"
        ? window.location.origin
        : "";
  const wsOrigin = origin.replace(/^http/i, "ws");
  const query = new URLSearchParams();
  query.set("frame_format", "binary");
  if (seedUrl) query.set("seed", seedUrl);
  return `${wsOrigin}/api/threads/${encodeURIComponent(threadId)}/browser/stream?${query.toString()}`;
}
