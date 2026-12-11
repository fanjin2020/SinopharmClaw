import { expect } from "@rstest/core";

import { findRawIdentifiers } from "../../e2e/utils/raw-identifiers";

/**
 * DOM - test two of `tests/e2e/utils/readable.ts`: 断
 * 言提供文本没有显示原始标识符(IDs, UUIDs, ISO 乘以印章， cron字符串， enum/
 * field names)。 传递一个元素( 它 `textContent` 被选中) 或文本。
 */
export function expectNoRawIdentifiers(target: Element | string): void {
  const text = typeof target === "string" ? target : (target.textContent ?? "");
  expect(findRawIdentifiers(text)).toEqual([]);
}
