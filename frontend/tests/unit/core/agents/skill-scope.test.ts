import { expect, it } from "@rstest/core";

import { agentSkillScope } from "@/core/agents/skill-scope";
import { type Agent, defaultDatabaseCapabilities } from "@/core/agents/types";

const agent: Agent = {
  name: "hr",
  skills: null,
  model: null,
  description: "",
  tool_groups: null,
};
const database = { ...agent, database_source_ids: ["source"] };
const assigned = {
  ...database,
  is_assigned: true,
  skills: ["personal", "payroll-report"],
};
const skill = {
  name: "payroll-report",
  category: "public",
  description: "薪酬报告",
  enabled: true,
  license: "",
  editable: false,
};
it("数据库未绑定、未授权或读取失败时不使用个人目录兜底", () => {
  expect(agentSkillScope(agent)).toEqual({ names: null, assigned: undefined });
  expect(agentSkillScope({ ...agent, is_assigned: true }).names).toBeNull();
  expect(agentSkillScope(database).names).toEqual([]);
  expect(agentSkillScope(assigned).assigned).toEqual([]);
  expect(agentSkillScope(null).assigned).toEqual([]);
});
it("共享只使用授权摘要，停用数据查询或技能指引时不显示技能", () => {
  const visible = { ...assigned, assigned_skills: [skill] };
  expect(agentSkillScope(visible)).toEqual({
    names: ["payroll-report"],
    assigned: [skill],
  });
  for (const key of ["skill_guidance", "data_query"]) {
    expect(
      agentSkillScope({
        ...visible,
        database_capabilities: { ...defaultDatabaseCapabilities, [key]: false },
      }),
    ).toEqual({ names: [], assigned: [] });
  }
});
