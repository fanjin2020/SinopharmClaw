/**
 * 格式化显示的上下文使用百分比。
 *
 * 当百分比未知时返回 `null`,因此，呼叫
 * 者可以选择完全隐藏该指标，而不是使一个占位符。
 *
 * 整数百分比在不小数点的情况下实现。否
 * 则显示一个小数点的位数，以高分辨率读取
 * (e.g. ``35.4%``).
 */
export function formatContextUsagePercentage(
  percentage: number | null | undefined,
): string | null {
  if (typeof percentage !== "number" || !Number.isFinite(percentage)) {
    return null;
  }
  const clamped = Math.max(0, percentage);
  return Number.isInteger(clamped) ? `${clamped}` : clamped.toFixed(1);
}
