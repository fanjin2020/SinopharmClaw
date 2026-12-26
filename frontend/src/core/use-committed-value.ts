"use client";

import { useLayoutEffect, useRef, useSyncExternalStore } from "react";

// 异步事件只读取已经提交到页面的值。并发渲染被撤销时，回调仍引用上一次提交的状态。
export function useCommittedRef<T>(value: T) {
  const ref = useRef(value);
  useLayoutEffect(() => {
    ref.current = value;
  }, [value]);
  return ref;
}

// 水合只发生一次，无外部数据源需要解除订阅。
const subscribe = () => () => undefined;
export function useHydrated() {
  return useSyncExternalStore(
    subscribe,
    () => true,
    () => false,
  );
}
