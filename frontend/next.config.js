import { fileURLToPath } from "node:url";

/**
 * 运行 `build` 或减减 `dev` 与
 * `SKIP_ENV_VALIDATION` 以跳过内存验证。这对 Docker 建楼。
 */
import "./src/env.js";
import { getAllowedDevOrigins } from "./src/dev-origins.js";

function getInternalServiceURL(envKey, fallbackURL) {
  const configured = process.env[envKey]?.trim();
  return configured && configured.length > 0
    ? configured.replace(/\/+$/, "")
    : fallbackURL;
}
import nextra from "nextra";

const withNextra = nextra({});

/** @type {import("next").NextConfig} */
const config = {
  outputFileTracingIncludes: {
    "/workspace/handbook/**": ["./src/handbook/*.md"],
  },
  output:
    process.env.NEXT_CONFIG_BUILD_OUTPUT === "standalone"
      ? "standalone"
      : undefined,
  i18n: {
    locales: ["en", "zh"],
    defaultLocale: "en",
  },
  turbopack: {
    root: fileURLToPath(new URL(".", import.meta.url)),
  },
  devIndicators: false,
  allowedDevOrigins: getAllowedDevOrigins(),
  async rewrites() {
    const rewrites = [];
    const gatewayURL = getInternalServiceURL(
      "SINOPHARM_INTERNAL_GATEWAY_BASE_URL",
      "http://127.0.0.1:8001",
    );

    if (!process.env.NEXT_PUBLIC_LANGGRAPH_BASE_URL) {
      rewrites.push({
        source: "/api/langgraph",
        destination: `${gatewayURL}/api`,
      });
      rewrites.push({
        source: "/api/langgraph/:path*",
        destination: `${gatewayURL}/api/:path*`,
      });
    }

    if (!process.env.NEXT_PUBLIC_BACKEND_BASE_URL) {
      rewrites.push({
        source: "/api/agents",
        destination: `${gatewayURL}/api/agents`,
      });
      rewrites.push({
        source: "/api/agents/:path*",
        destination: `${gatewayURL}/api/agents/:path*`,
      });
      rewrites.push({
        source: "/api/skills",
        destination: `${gatewayURL}/api/skills`,
      });
      rewrites.push({
        source: "/api/skills/:path*",
        destination: `${gatewayURL}/api/skills/:path*`,
      });

      // 接通所剩网关 API 路线(型号，会话),记忆,mcp,
      // 产物，上传，建议，跑道等) 其没有自有
      // NEXT_PUBLIC_ * env var toggle.
      //
      // NOTE: 一定要来 AFTER 编号 /api/langgraph
      // 重写上面，这样 LangGraph- 兼容的路线保持
      // 其公开前缀，同时网关接收其原生的 /api/* 路径。
      rewrites.push({
        source: "/api/:path*",
        destination: `${gatewayURL}/api/:path*`,
      });
    }

    return rewrites;
  },
};

export default withNextra(config);
