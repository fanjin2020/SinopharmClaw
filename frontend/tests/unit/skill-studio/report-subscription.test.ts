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
      buildReportSubscription(skill, "last_month", "同比", "fixed"),
    ).toEqual({
      application_id: "finance",
      agent_id: "agent-fin",
      skill_id: "fin-sales",
      revision: 3,
      period_mode: "last_month",
      comparison: "同比",
    });
  });

  test("跟随最新发布版不会固定为创建时的版本", () => {
    expect(
      buildReportSubscription(skill, "latest_closed", "", "latest"),
    ).toMatchObject({
      revision: null,
      period_mode: "latest_closed",
      comparison: "",
    });
  });
});
