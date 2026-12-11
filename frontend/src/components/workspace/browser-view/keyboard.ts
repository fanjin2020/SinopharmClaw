import type { BrowserInputEvent } from "./use-browser-stream";

// 将我们转发到远程页面的密钥命名为密钥按键(
// 其它所有可打印字符都以文本形式转发 )。 选
// 择覆盖编辑和导航， 而不泄露浏览器级快捷键。
export const FORWARDED_NAMED_KEYS = [
  "Enter",
  "Backspace",
  "Tab",
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "Escape",
  "Delete",
] as const;

export interface BrowserKeyContext {
  /** 面板为Live(交互式)模式。 */
  live: boolean;
  /** 焦点是可编辑元素 URL 栏等——保持其本地化。 */
  editableTarget: boolean;
  /** 活性成分为 IME -键弦属于作曲家。 */
  composing: boolean;
  key: string;
  metaKey: boolean;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
}

function keyChord(ctx: BrowserKeyContext): string {
  const modifiers = [
    ctx.ctrlKey ? "Control" : null,
    ctx.metaKey ? "Meta" : null,
    ctx.altKey ? "Alt" : null,
    ctx.shiftKey ? "Shift" : null,
  ].filter((modifier): modifier is string => modifier !== null);
  return [...modifiers, ctx.key].join("+");
}

/**
 * 决定如何将一个按键下图映射到远程浏览器输入，或者 ``null`` 忽略它。
 *
 * 纯此转发政策(包括 IME- 组合守护器必须吞
 * 下编组器 Enter)可以不经单元测试 DOM.
 */
export function decideBrowserKeyInput(
  ctx: BrowserKeyContext,
): BrowserInputEvent | null {
  if (!ctx.live || ctx.editableTarget || ctx.composing) {
    return null;
  }
  if ((ctx.ctrlKey || ctx.metaKey) && ctx.key.length === 1) {
    return {
      type: "key",
      key: keyChord({ ...ctx, key: ctx.key.toUpperCase() }),
    };
  }
  if (ctx.key.length === 1 && !ctx.metaKey && !ctx.ctrlKey) {
    return { type: "text", text: ctx.key };
  }
  if ((FORWARDED_NAMED_KEYS as readonly string[]).includes(ctx.key)) {
    return { type: "key", key: keyChord(ctx) };
  }
  return null;
}
