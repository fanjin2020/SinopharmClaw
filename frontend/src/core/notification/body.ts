/** 最长的通知机构，以代码点计算。 */
export const MAX_NOTIFICATION_BODY_CODE_POINTS = 200;

/** 椭圆形附在缩短的通知机构后。 */
const ELLIPSIS = "...";

/**
 * 身体为"在背景中完成"通知。
 *
 * 文本以代码点为界，而不是 UTF - 16 个代码单位:
 * a `String.prototype.length` /
 * `substring` 剪接可以降落在星形字符(emoji)
 * 的两半之间，留下一个单独的代位，通知将其编为U+
 * FFFD. 符合预算的概要即使包含星形字符，也会被完整地返回。
 */
export function notificationBody(
  text: string | null | undefined,
  fallback = "Conversation finished",
): string {
  if (!text) {
    return fallback;
  }
  const characters = Array.from(text);
  return characters.length > MAX_NOTIFICATION_BODY_CODE_POINTS
    ? `${characters.slice(0, MAX_NOTIFICATION_BODY_CODE_POINTS).join("")}${ELLIPSIS}`
    : text;
}
