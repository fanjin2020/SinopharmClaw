import type { KeyboardEvent } from "react";

type IMEKeyboardEvent = KeyboardEvent<HTMLElement>;

export function isIMEComposing(
  event: IMEKeyboardEvent,
  isComposing = false,
): boolean {
  return isComposing || event.nativeEvent.isComposing || event.keyCode === 229;
}

// Safari 发布在组成端之后确认一个组成， 其
// isComposing false 和 keyCode 13.
// React 已经冲出编组状态， 到键盘下拉运行时。
export const COMPOSITION_CONFIRM_ENTER_MS = 50;

export function isCompositionConfirmEnter(
  event: IMEKeyboardEvent,
  compositionEndedAt: number,
  now = Date.now(),
): boolean {
  if (event.key !== "Enter" || event.shiftKey || isIMEComposing(event)) {
    return false;
  }
  const elapsed = now - compositionEndedAt;
  return elapsed >= 0 && elapsed < COMPOSITION_CONFIRM_ENTER_MS;
}
