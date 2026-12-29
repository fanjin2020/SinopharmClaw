import { describe, expect, test } from "@rstest/core";

import { buildReportSubscription } from "@/components/workspace/skill-studio/subscribe-dialog";

describe("定时业务报表", () => {
  const skill = {
    id: "fin-sales",
    app_id: "finance",
    agent_id: "agent-fin",
    revision: 3,
  };

  test("固定版本、必须上月和同比是独立字段", () => {
    expect(
      buildReportSubscription(skill, "last_month", "同比", "fixed", {
        scope_mode: "fixed",
        companies: ["A", "B"],
      }),
    ).toEqual({
      application_id: "finance",
      agent_id: "agent-fin",
      skill_id: "fin-sales",
      revision: 3,
      period_mode: "last_month",
      comparison: "同比",
      scope_mode: "fixed",
      companies: ["A", "B"],
    });
  });

  test("跟随最新发布版不会固定为创建时的版本", () => {
    expect(
      buildReportSubscription(skill, "latest_closed", "", "latest", {
        scope_mode: "dynamic",
      }),
    ).toMatchObject({
      revision: null,
      period_mode: "latest_closed",
      comparison: "",
      scope_mode: "dynamic",
    });
  });

  test("空的固定公司列表不能作为动态范围发送", () => {
    expect(() =>
      buildReportSubscription(skill, "latest_closed", "", "fixed", {
        scope_mode: "fixed",
        companies: [],
      }),
    ).toThrow("固定范围至少需要一家公司");
  });
});
