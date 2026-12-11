export const OFFLINE_BANNER_RETRY_INTERVAL_MS = 10_000;

/**
 * 在将届会视为到期并授权给 AuthProvider.refreshUser
 * (单位:千美元) /login 转机
 *
 * 阈值大于1吸收了在一网关再次准备后
 * 头几毫秒可能发生的瞬态401s,
 * 而不会无限期地掩盖真正过期的饼干。
 */
export const OFFLINE_BANNER_AUTH_FAILURE_THRESHOLD = 3;

import type { User } from "@/core/auth/types";

export function shouldShowOfflineBanner(
  user: User | null,
  gatewayUnavailable: boolean,
): boolean {
  return gatewayUnavailable && user === null;
}

/** 单相 /auth/me 探测器的分类结果。 */
export type ProbeOutcome =
  | { kind: "ok"; user: User } // 2xx 已解析
  | { kind: "unauthorized" } // 401
  | { kind: "transient" }; // 5xx,网络，流产，畸形等身体。

/** 接下来的动作，旗子效应应该在一个探测器之后。 */
export type ProbeAction =
  | { type: "apply-user"; user: User }
  | { type: "delegate-refresh"; reason: "session-expired" }
  | { type: "noop"; nextFailureCount: number };

/**
 * 纯:将一 HTTP 探测结果分级为 ProbeOutcome.
 *
 * 从横幅效果中提取，以便它可以独立进行单位测试。
 * `parsedUser` 是那个 JSON 或正在处理的 2xx 回复 null (a) 缺席/构成情况;
 * 冲出它 ProbeOutcome 让打电话者直接应用，而不是
 * 支付第二 /auth/me 往返 refreshUser().
 */
export function classifyProbe(
  res: Response | null,
  errored: boolean,
  parsedUser: User | null = null,
): ProbeOutcome {
  if (errored || res === null) return { kind: "transient" };
  if (res.ok && parsedUser !== null) return { kind: "ok", user: parsedUser };
  if (res.ok) return { kind: "transient" }; // 2xx,但身体无法使用
  if (res.status === 401) return { kind: "unauthorized" };
  return { kind: "transient" };
}

/**
 * 纯粹的状态机器用于探测器降落后做什么
 *
 * 入出:我们至今已经连续看到多少个401个+新结果。
 * 产出:要么"应用我们刚刚取取的用户体","删除到 refreshUser
 * ()为 /login 重定向",要么"什么都不做，更新计数器".
 *
 * 瞬间结果( 5xx / 网络 / 中止) 将认证失败的
 * 周期减少 1 ( 以 0 为底), 而不是重置。 这样
 * 可以防止一个网关的扇动， 替代 401 / 5xx 将一
 * 个真正过期的会话永久地掩盖: 周期仍然在门槛值上会合。
 */
export function decideProbeAction(
  consecutiveAuthFailures: number,
  outcome: ProbeOutcome,
  threshold: number = OFFLINE_BANNER_AUTH_FAILURE_THRESHOLD,
): ProbeAction {
  if (outcome.kind === "ok") {
    return { type: "apply-user", user: outcome.user };
  }
  if (outcome.kind === "unauthorized") {
    const next = consecutiveAuthFailures + 1;
    if (next >= threshold) {
      return { type: "delegate-refresh", reason: "session-expired" };
    }
    return { type: "noop", nextFailureCount: next };
  }
  // 瞬间: 减速而不是重置这样一拍网关(更改为
  // 401-QX5xx)仍然会合到会话-已过期。
  return {
    type: "noop",
    nextFailureCount: Math.max(0, consecutiveAuthFailures - 1),
  };
}
