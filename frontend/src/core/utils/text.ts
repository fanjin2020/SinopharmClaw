/**
 * 特快 `value` 至最多 `maxLength` 代码点。
 *
 * `String.prototype.length` 财务报告和已审计财务
 * 报表 `slice` 数 UTF- 16个代码单位，因此一个单位的切可以
 * 将一对代用(单半成U+)切出。FFFD),并可以缩短已经符合代码点预算的
 * 数值——同接线 `briefReason` 内
 * `core/scheduled-tasks/format.ts`。一个符合的值将保持不变地返回。
 *
 * 当与 `ellipsis` 一并切入时，标记取预算的最后
 * `ellipsis.length` 代码点。没有一个
 * ——或者预算不能持有标记时，结果就是平地的代码点被切出。
 */
export function truncateToCodePoints(
  value: string,
  maxLength: number,
  ellipsis = "",
): string {
  const characters = Array.from(value);
  if (characters.length <= maxLength) {
    return value;
  }
  if (ellipsis && maxLength > ellipsis.length) {
    return characters.slice(0, maxLength - ellipsis.length).join("") + ellipsis;
  }
  return characters.slice(0, maxLength).join("");
}
