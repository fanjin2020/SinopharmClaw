// 最后已知的 agents_api 地物地物旗的持久。
//
// /api/features is fail-open by design so an outage can never hide a working
// 特性。对称风险在于，当特性被真正禁用和
// /api/features 下降时，无法打开的特性会重新挂载智
// 能体 UI 并带回403风暴#3757。 坚持最后的
// 确定答案，让在停用期间的冷起伏在它后面，而不是打开。

const AGENTS_API_ENABLED_KEY = "deerflow.features.agents_api";

function isBrowser(): boolean {
  return typeof window !== "undefined";
}

/** 最后一个确定值从 /api/features 或未定义。 */
export function readCachedAgentsApiEnabled(): boolean | undefined {
  if (!isBrowser()) {
    return undefined;
  }
  try {
    const raw = window.localStorage.getItem(AGENTS_API_ENABLED_KEY);
    if (raw === "true") return true;
    if (raw === "false") return false;
  } catch {}
  return undefined;
}

export function writeCachedAgentsApiEnabled(value: boolean): void {
  if (!isBrowser()) {
    return;
  }
  try {
    window.localStorage.setItem(AGENTS_API_ENABLED_KEY, String(value));
  } catch {}
}

/**
 * 解析从活性查询值和最后
 * 已知缓存值中的有效旗:
 * - 活的回答总是赢的;
 * - 否则，我们就会回到我们成功观察到的最后一个值(粘着),因此，瞬态
 *   /api/features 断电不能使一个已禁用特性重新打开;
 * - 只有在我们从未有明确答案的时候，才有失败时允许访问
 *   true,所以一个真正工作的特点永远不会被出局所掩盖。
 */
export function resolveAgentsApiEnabled(
  live: boolean | undefined,
  cached: boolean | undefined,
): boolean {
  return live ?? cached ?? true;
}
