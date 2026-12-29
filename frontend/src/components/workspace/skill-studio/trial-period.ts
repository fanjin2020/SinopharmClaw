import type { Trial } from "./api";

function monthIndex(ym: string) {
  return /^(19|20)\d{2}-(0[1-9]|1[0-2])$/.test(ym)
    ? Number(ym.slice(0, 4)) * 12 + Number(ym.slice(5)) - 1
    : NaN;
}

export function shiftMonth(ym: string, delta: number): string {
  const index = monthIndex(ym) + delta;
  if (!Number.isFinite(index)) return "";
  return `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, "0")}`;
}

export function monthCount(ym: string, end = ""): number {
  const length = monthIndex(end || ym) - monthIndex(ym) + 1;
  return length >= 1 && length <= 12 ? length : 0;
}

export function periodLabel(month: string, end?: string) {
  return end && end !== month ? month + " 至 " + end : month;
}

// 区间环比按紧邻的同等月数逐月对齐，与服务端执行口径一致。
export function comparisonPeriod({
  month,
  end_month,
  comparison,
}: Pick<Trial, "month" | "end_month" | "comparison">): string {
  const count = monthCount(month, end_month);
  if (!comparison || !count || month.startsWith("1900")) return "";
  const delta = comparison === "同比" ? -12 : -count;
  return periodLabel(
    shiftMonth(month, delta),
    shiftMonth(month, delta + count - 1),
  );
}
