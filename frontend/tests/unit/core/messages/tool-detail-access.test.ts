import { expect, test } from "@rstest/core";

import { canInspectToolDetails } from "@/core/messages/usage-model";

test("只有系统管理员明确选择调试模式且服务端允许时才显示工具详情", () => {
  for (const role of [undefined, "user", "regional_admin"]) {
    expect(canInspectToolDetails(role, true, "step_debug")).toBe(false);
  }
  expect(canInspectToolDetails("admin", false, "step_debug")).toBe(false);
  expect(canInspectToolDetails("admin", true, "per_turn")).toBe(false);
  expect(canInspectToolDetails("admin", true, "off")).toBe(false);
  expect(canInspectToolDetails("admin", true, "step_debug")).toBe(true);
});
