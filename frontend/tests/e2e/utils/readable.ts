import { expect, type Locator } from "@playwright/test";

import { findRawIdentifiers } from "./raw-identifiers";

/**
 * 认定默认视图中未显示原始标识符(ID,UUID, ISO 乘数标出， cron
 * 字符串， enum/field names). ID属于"Copy jobs
 * ID "和 `data-*` 属性;"Details"后有原始错误文本。
 */
export async function expectNoRawIdentifiers(locator: Locator): Promise<void> {
  const text = await locator.innerText();
  expect(
    findRawIdentifiers(text),
    `raw identifiers in the visible text:\n${text}`,
  ).toEqual([]);
}
