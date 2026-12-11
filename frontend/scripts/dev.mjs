#!/usr/bin/env node

import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

/**
 * @param {string} _platform
 * @param {Record<string, string | undefined>} env
 */
export function getDevBundler(_platform = process.platform, env = process.env) {
  const override = env.DEER_FLOW_DEV_BUNDLER?.trim();
  if (override) {
    if (override !== "turbo" && override !== "webpack") {
      throw new Error(
        'DEER_FLOW_DEV_BUNDLER must be either "turbo" or "webpack"',
      );
    }
    return override;
  }
  // 保留 Webpack 作为跨平台默认值，而#5132的
  // Turbopack PostCSS工人的出行漏出仍被固定
  // Next.js 放行中未被固定。 保留平台参数，这样在上游固
  // 定值稳定并验证 macOS /Linux上保持了小的改变。
  return "webpack";
}

/**
 * @param {string[]} nextArgs
 */
function hasHostnameOverride(nextArgs) {
  return nextArgs.some(
    (arg) =>
      arg === "-H" || arg === "--hostname" || arg.startsWith("--hostname="),
  );
}

/**
 * @param {string} platform
 * @param {string[]} extraArgs
 * @param {Record<string, string | undefined>} env
 */
export function getNextDevArgs(
  platform = process.platform,
  extraArgs = [],
  env = process.env,
) {
  const nextArgs = extraArgs[0] === "--" ? extraArgs.slice(1) : extraArgs;
  const args = ["dev", `--${getDevBundler(platform, env)}`, ...nextArgs];
  // Windows 保留动态 TCP 端口范围(Hyper-V / WSL2
  // / winnat)),它可以让 Next 默认的 0.0.0.0
  // 绑定以 EACCES 失败而同一端口的回回扣成功。 默认情况下被套回。
  // 一个明确的 --hostname/-H 传通仍然选择进入更宽的界面。
  if (platform === "win32" && !hasHostnameOverride(nextArgs)) {
    args.push("--hostname", "127.0.0.1");
  }
  return args;
}

function startDevServer() {
  const frontendDir = fileURLToPath(new URL("..", import.meta.url));
  const nextBin = fileURLToPath(
    new URL("../node_modules/next/dist/bin/next", import.meta.url),
  );
  const child = spawn(
    process.execPath,
    [nextBin, ...getNextDevArgs(process.platform, process.argv.slice(2))],
    {
      cwd: frontendDir,
      env: process.env,
      stdio: "inherit",
    },
  );

  child.on("error", (error) => {
    console.error(`Failed to start Next.js: ${error.message}`);
    process.exitCode = 1;
  });
  child.on("exit", (code, signal) => {
    if (signal) {
      process.kill(process.pid, signal);
      return;
    }
    process.exitCode = code ?? 1;
  });
}

if (
  process.argv[1] &&
  path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
) {
  startDevServer();
}
