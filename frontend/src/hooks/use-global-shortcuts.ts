"use client";

import { useEffect } from "react";

type ShortcutAction = () => void;

interface Shortcut {
  key: string;
  meta: boolean;
  shift?: boolean;
  action: ShortcutAction;
}

/**
 * 在窗口上注册全局键盘快捷键。
 * 当焦点位于输入、文本区或 contentEditable
 * 元素内时，快捷键会被压制——但总是起火的Cmd+K除外。
 */
export function useGlobalShortcuts(shortcuts: Shortcut[]) {
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (typeof event.key !== "string" || event.key.length === 0) {
        return;
      }

      const meta = event.metaKey || event.ctrlKey;
      const eventKey = event.key.toLowerCase();

      for (const shortcut of shortcuts) {
        const shortcutKey = shortcut.key.toLowerCase();
        if (
          eventKey === shortcutKey &&
          meta === shortcut.meta &&
          (shortcut.shift ?? false) === event.shiftKey
        ) {
          // 允许 Cmd+K 甚至在输入中( 标准命令调色板行为)
          if (shortcutKey !== "k") {
            const target = event.target as HTMLElement;
            const tag = target.tagName;
            if (
              tag === "INPUT" ||
              tag === "TEXTAREA" ||
              target.isContentEditable
            ) {
              continue;
            }
          }

          event.preventDefault();
          shortcut.action();
          return;
        }
      }
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [shortcuts]);
}
