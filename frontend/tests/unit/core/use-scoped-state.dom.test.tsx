import { expect, test } from "@rstest/core";
import { act, renderHook } from "@testing-library/react";

import { useScopedState } from "@/core/use-scoped-state";

test("同一会话保留手动修改，跨会话恢复新草稿和关联选择", () => {
  const { result, rerender } = renderHook(
    ({ id, initial }) => {
      const [draft, edit] = useScopedState(id, () => ({ text: initial }));
      const [selection] = useScopedState(id, draft.text);
      return { draft, edit, selection };
    },
    { initialProps: { id: "A", initial: "原稿" } },
  );
  act(() => result.current.edit({ text: "已修改" }));
  rerender({ id: "A", initial: "已刷新" });
  expect(result.current.draft.text).toBe("已修改");
  rerender({ id: "B", initial: "新稿" });
  expect(result.current.draft.text).toBe("新稿");
  expect(result.current.selection).toBe("新稿");
});

test("连续更新使用最新状态，关闭再打开时不保留上次的凭据", () => {
  const { result, rerender } = renderHook(
    (open: boolean) => useScopedState<string[]>(open, []),
    { initialProps: true },
  );
  act(() => {
    result.current[1]((items) => [...items, "a"]);
    result.current[1]((items) => [...items, "b"]);
  });
  expect(result.current[0]).toEqual(["a", "b"]);
  rerender(false);
  rerender(true);
  expect(result.current[0]).toEqual([]);
});
