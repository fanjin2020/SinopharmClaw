import type { Skill } from "./type";

/**
 * 可能拥有主斜线的编译器控制名。 其命令语法不能显示为技能活化。 这些值加
 * QQlink SLASH_SKILL_RE} 镜像后端的门英寸
 * `sinopharm/skills/slash.py`双方被钉在了共享的上测试夹具时间
 * `contracts/slash_skill_contract.json` 合同测试
 * (`tests/unit/core/skills/slash-contract.test.ts` here,
 * 后端的 `tests/test_slash_skill_contract.py`
 * ),因此添加了保留命令或只用一种语言更改名称语法失败 CI.
 */
export const RESERVED_SLASH_SKILL_NAMES = new Set([
  "agent",
  "bootstrap",
  "context",
  "goal",
  "help",
  "memory",
  "model",
  "models",
  "new",
  "status",
]);

export const SLASH_SKILL_RE = /^\/([a-z0-9]+(?:-[a-z0-9]+)*)(?:\s+|$)/;
const CONTEXT_COMPACT_ARGUMENT = "compact";

export type SlashSkillReference = {
  name: string;
  remainingText: string;
};

/**
 * 解析严格的 `/skill-name task` 语法，忽略了保留控制命令。
 * 镜像后端 `parse_slash_skill_reference`;
 * 当文本不是斜线-技能活化时返回 null。
 */
export function parseSlashSkillReference(
  text: string,
): SlashSkillReference | null {
  const match = SLASH_SKILL_RE.exec(text);
  if (!match) {
    return null;
  }
  const name = match[1];
  const remainingText = text.slice(match[0].length).replace(/^\s+/, "");
  const isContextSkillTask =
    name === "context" &&
    remainingText.trim().toLowerCase() !== CONTEXT_COMPACT_ARGUMENT;
  if (!name || (RESERVED_SLASH_SKILL_NAMES.has(name) && !isContextSkillTask)) {
    return null;
  }
  return {
    name,
    remainingText,
  };
}

/**
 * 对照启用的技巧目录解析 slash-skill 引用，匹配后端
 * `resolve_slash_skill` 闸口: 只有已安
 * 装的 + 启用的技巧激活。 当文本不是 slash 命令或技能未
 * 知/ 已失效时返回 null, 所以调用者会返回到纯文本渲染。
 */
export function resolveSlashSkillDisplay(
  text: string,
  skills: Skill[],
): SlashSkillReference | null {
  const reference = parseSlashSkillReference(text);
  if (!reference) {
    return null;
  }
  const enabled = skills.some(
    (skill) => skill.enabled && skill.name === reference.name,
  );
  return enabled ? reference : null;
}
