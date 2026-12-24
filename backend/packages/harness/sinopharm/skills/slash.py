from __future__ import annotations

import re
from dataclasses import dataclass

from sinopharm.constants import DEFAULT_SKILLS_CONTAINER_PATH
from sinopharm.skills.types import Skill

#: 可能拥有领先斜线并不得被作曲者控制名:当命令
# 语法匹配时，作为 ``/skill`` 活化处理。
#:这些值加上:data: `_SLASH_SKILL_RE` 由前端解析器在:
# ``frontend/src/core/skills/slash.ts`` 中镜像。两侧被被被粘贴在共享: 测试夹
# 具 at ``contracts/slash_skill_contract.json`` 通过合
# 同测试: ``tests/test_slash_skill_contract.py`` 这里
# ``slash-contract.test.ts`` 上:前端),所以只保留命令或语法更改一种语言。
#: 失败 CI.
RESERVED_SLASH_SKILL_NAMES = frozenset({"agent", "bootstrap", "context", "goal", "help", "memory", "model", "models", "new", "status"})
_SLASH_SKILL_RE = re.compile(r"^/([a-z0-9]+(?:-[a-z0-9]+)*)(?:\s+|$)")
_CONTEXT_COMPACT_ARGUMENT = "compact"


@dataclass(frozen=True, slots=True)
class SlashSkillReference:
    """Parsed slash-skill command with the skill name and remaining task text."""

    name: str
    remaining_text: str


@dataclass(frozen=True, slots=True)
class ResolvedSlashSkill:
    """Slash-skill activation resolved against enabled runtime-visible skills."""

    skill: Skill
    remaining_text: str
    container_file_path: str


def parse_slash_skill_reference(text: str) -> SlashSkillReference | None:
    """Parse strict `/skill-name task` syntax, ignoring reserved control commands."""
    match = _SLASH_SKILL_RE.match(text)
    if not match:
        return None
    name = match.group(1)
    remaining_text = text[match.end() :].lstrip()
    if name in RESERVED_SLASH_SKILL_NAMES and not (name == "context" and remaining_text.strip().casefold() != _CONTEXT_COMPACT_ARGUMENT):
        return None
    return SlashSkillReference(
        name=name,
        remaining_text=remaining_text,
    )


def resolve_slash_skill(
    text: str,
    skills: list[Skill],
    *,
    available_skills: set[str] | None = None,
    container_base_path: str = DEFAULT_SKILLS_CONTAINER_PATH,
) -> ResolvedSlashSkill | None:
    """Resolve text into an enabled, whitelisted skill activation if possible."""
    reference = parse_slash_skill_reference(text)
    if reference is None:
        return None
    if available_skills is not None and reference.name not in available_skills:
        return None

    skill = next((candidate for candidate in skills if candidate.name == reference.name and candidate.enabled), None)
    if skill is None:
        return None

    return ResolvedSlashSkill(
        skill=skill,
        remaining_text=reference.remaining_text,
        container_file_path=skill.get_container_file_path(container_base_path),
    )
