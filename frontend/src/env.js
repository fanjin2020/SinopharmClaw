import { createEnv } from "@t3-oss/env-nextjs";
import { z } from "zod";

export const env = createEnv({
  /**
   * 在此指定您的服务器侧环境变量方案。 这样您可以
   * 确保应用程序不是用无效的内存 vars 构建。
   */
  server: {
    GITHUB_OAUTH_TOKEN: z.string().optional(),
    NODE_ENV: z
      .enum(["development", "test", "production"])
      .default("development"),
  },

  /**
   * 在此指定您的客户端环境变量方案。 这样您可以确保应用程序不是用
   * 无效的内存 vars 构建的。 要向客户端曝光， 请在前置中添加
   * `NEXT_PUBLIC_`.
   */
  client: {
    NEXT_PUBLIC_BACKEND_BASE_URL: z.string().optional(),
    NEXT_PUBLIC_LANGGRAPH_BASE_URL: z.string().optional(),
    NEXT_PUBLIC_STATIC_WEBSITE_ONLY: z.string().optional(),
  },

  /**
   * 你无法摧毁 `process.env` 作为常规对象在 Next.js 边缘运行时间( O)e.g.
   * 中间软件)或客户端方，所以我们需要手动去除。
   */
  runtimeEnv: {
    NODE_ENV: process.env.NODE_ENV,

    NEXT_PUBLIC_BACKEND_BASE_URL: process.env.NEXT_PUBLIC_BACKEND_BASE_URL,
    NEXT_PUBLIC_LANGGRAPH_BASE_URL: process.env.NEXT_PUBLIC_LANGGRAPH_BASE_URL,
    NEXT_PUBLIC_STATIC_WEBSITE_ONLY:
      process.env.NEXT_PUBLIC_STATIC_WEBSITE_ONLY,
    GITHUB_OAUTH_TOKEN: process.env.GITHUB_OAUTH_TOKEN,
  },
  /**
   * 运行 `build` 或减减 `dev` 与
   * `SKIP_ENV_VALIDATION` 以跳过内存验证。这对 Docker 建楼。
   */
  skipValidation: !!process.env.SKIP_ENV_VALIDATION,
  /**
   * 使得空字符串被视作未定义的字符串 `SOME_VAR: z.string()`
   * 和 `SOME_VAR=''` 会丢出一个错误。
   */
  emptyStringAsUndefined: true,
});
