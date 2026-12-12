import type { Agent } from "./types";

// 普通智能体未限定清单时，沿用使用者自己的目录。数据库智能体始终需要显式绑定。
export function agentSkillScope(agent: Agent | null | undefined) {
  if (!agent) return { names: [], assigned: [] };
  const database = Boolean(agent.database_source_ids?.length);
  if (
    database &&
    (agent.database_capabilities?.skill_guidance === false ||
      agent.database_capabilities?.data_query === false)
  ) {
    return { names: [], assigned: [] };
  }
  if (
    agent.is_assigned &&
    (database || agent.skills != null || agent.assigned_skills !== undefined)
  ) {
    // 缺少共享摘要时保持空列表，不使用接收者的同名个人技能替代。
    const assigned = agent.assigned_skills ?? [];
    return { names: assigned.map((skill) => skill.name), assigned };
  }
  return { names: agent.skills ?? (database ? [] : null), assigned: undefined };
}
