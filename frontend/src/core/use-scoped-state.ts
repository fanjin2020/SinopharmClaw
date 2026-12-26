"use client";

import { useState } from "react";

// 切换会话、文件等作用域时，在子组件拿到旧值前重置本地编辑状态。
// 同一作用域内的新属性不会覆盖用户正在编辑的内容。初始化函数必须无副作用。
export function useScopedState<T>(
  scope: string | number | boolean | null | undefined,
  initial: T | (() => T),
) {
  const [previous, setPrevious] = useState(scope);
  const [value, setValue] = useState(initial);
  if (!Object.is(previous, scope)) {
    setPrevious(scope);
    const next =
      typeof initial === "function" ? (initial as () => T)() : initial;
    setValue(() => next);
    return [next, setValue] as const;
  }
  return [value, setValue] as const;
}
