import { env } from "@/env";

// 满足要求后立即部署凭据，永远不要在提前交付建造时部署。
// 明确获取到以下的重验证数据仍为缓存 GitHub,持续1小时。
export const revalidate = 0;

/**
 * 只用服务器的运行时 GitHub 令牌返回公星计数。
 * 无输入。 缺少凭据， 上游失败， 或无效的计数产生 204, 所
 * 以信头隐藏计数器。 停留在 nginx /api 网关代理值之外。
 */
export async function GET() {
  const token = env.GITHUB_OAUTH_TOKEN;
  const headers = { "Cache-Control": "no-store" };
  if (!token) return new Response(null, { status: 204, headers });

  try {
    const response = await fetch(
      "https://api.github.com/repos/bytedance/deer-flow",
      {
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
        },
        next: { revalidate: 3600 },
      },
    );
    if (response.ok) {
      const data = (await response.json()) as { stargazers_count?: unknown };
      if (
        typeof data.stargazers_count === "number" &&
        Number.isSafeInteger(data.stargazers_count) &&
        data.stargazers_count >= 0
      ) {
        return Response.json({ stars: data.stargazers_count }, { headers });
      }
    }
  } catch {
    // 计数器是可选的。不要回上游错误或凭据。
  }
  return new Response(null, { status: 204, headers });
}
