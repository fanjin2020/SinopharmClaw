"use client";

import {
  Virtualizer,
  elementScroll,
  observeElementOffset,
  observeElementRect,
  type VirtualItem,
} from "@tanstack/react-virtual";
import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";

/**
 * 最小行会塑造虚拟化键上。列表项目只需要一个稳定 ``thread_id``
 * (侧边行， /workspace/chats 行，项目页行).
 */
type ThreadListRow = { thread_id: string };

const VIRTUALIZATION_THRESHOLD = 60;

export function calculateScrollMargin(
  rootTop: number,
  scrollParentTop: number,
  scrollTop: number,
) {
  return Math.max(0, rootTop - scrollParentTop + scrollTop);
}

// 视口只在布局提交后更新。React 读取独立快照，滚动时不会复用过期的行坐标。
function createThreadViewport(
  getScrollElement: () => HTMLElement | null,
  estimate: number,
) {
  let state: { height: number; rows: VirtualItem[] } = { height: 0, rows: [] };
  const listeners = new Set<() => void>();
  function publish(instance: Virtualizer<HTMLElement, HTMLDivElement>) {
    const height = instance.getTotalSize();
    const rows = instance.getVirtualItems();
    if (
      height === state.height &&
      rows.length === state.rows.length &&
      rows.every(
        (row, i) =>
          row.key === state.rows[i]?.key &&
          row.index === state.rows[i]?.index &&
          row.start === state.rows[i]?.start,
      )
    )
      return;
    state = { height, rows: rows.map((row) => ({ ...row })) };
    listeners.forEach((notify) => notify());
  }
  const view = new Virtualizer<HTMLElement, HTMLDivElement>({
    count: 0,
    estimateSize: () => estimate,
    getScrollElement,
    overscan: 8,
    observeElementRect,
    observeElementOffset,
    scrollToFn: elementScroll,
    onChange: publish,
  });
  return {
    mount: () => view._didMount(),
    measure: view.measureElement,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    snapshot: () => state,
    update(
      items: readonly ThreadListRow[],
      size: number,
      parent: typeof getScrollElement,
      scrollMargin: number,
    ) {
      view.setOptions({
        ...view.options,
        count: items.length,
        estimateSize: () => size,
        getItemKey: (index) => items[index]?.thread_id ?? index,
        getScrollElement: parent,
        scrollMargin,
      });
      view._willUpdate();
      publish(view);
    },
  };
}

export function VirtualThreadList<T extends ThreadListRow>({
  estimateSize,
  gap = 0,
  items,
  renderItem,
  scrollParentSelector,
}: {
  estimateSize: number;
  gap?: number;
  items: readonly T[];
  renderItem: (item: T, index: number) => ReactNode;
  scrollParentSelector: string;
}) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const getScrollElement = useCallback(
    () => rootRef.current?.closest<HTMLElement>(scrollParentSelector) ?? null,
    [scrollParentSelector],
  );
  const [scrollMargin, setScrollMargin] = useState(0);
  useLayoutEffect(() => {
    const root = rootRef.current;
    const scrollParent = getScrollElement();
    if (!root || !scrollParent) return;
    const measure = () => {
      setScrollMargin(
        calculateScrollMargin(
          root.getBoundingClientRect().top,
          scrollParent.getBoundingClientRect().top,
          scrollParent.scrollTop,
        ),
      );
    };
    measure();
    // 列表上方的侧栏部分(项目组，存档部分)不作更改地调
    // 整了大小 items.length,移动列表的相抵。
    // 观察滚动父子及其子女，因此，每当其中
    // 任何一个改变大小时，边距都会被重算出。
    const observer = new ResizeObserver(measure);
    observer.observe(scrollParent);
    for (const child of scrollParent.children) {
      observer.observe(child);
    }
    return () => observer.disconnect();
  }, [getScrollElement, items.length]);
  const [viewport] = useState(() =>
    createThreadViewport(() => null, estimateSize),
  );
  const snapshot = useSyncExternalStore(
    viewport.subscribe,
    viewport.snapshot,
    viewport.snapshot,
  );
  useLayoutEffect(() => viewport.mount(), [viewport]);
  useLayoutEffect(() => {
    viewport.update(items, estimateSize, getScrollElement, scrollMargin);
  }, [viewport, items, estimateSize, getScrollElement, scrollMargin]);

  if (items.length < VIRTUALIZATION_THRESHOLD) {
    return (
      <div
        ref={rootRef}
        className="flex w-full flex-col"
        style={{ gap: `${gap}px` }}
      >
        {items.map(renderItem)}
      </div>
    );
  }

  // 首次跨过虚拟化阈值时，布局测量尚未完成。预留新增行高度，避免浏览器重置滚动位置。
  const height = snapshot.height || items.length * estimateSize;
  return (
    <div ref={rootRef} className="relative w-full" style={{ height }}>
      {snapshot.rows.map((virtualRow) => {
        const thread = items[virtualRow.index];
        if (!thread) return null;
        return (
          <div
            key={virtualRow.key}
            ref={viewport.measure}
            data-index={virtualRow.index}
            className="absolute top-0 left-0 w-full"
            style={{
              paddingBottom: `${gap}px`,
              transform: `translateY(${virtualRow.start - scrollMargin}px)`,
            }}
          >
            {renderItem(thread, virtualRow.index)}
          </div>
        );
      })}
    </div>
  );
}
