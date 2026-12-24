from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from sinopharm.constants import DEFAULT_SKILLS_CONTAINER_PATH

SKILL_MD_FILE = "SKILL.md"


class SkillCategory(StrEnum):
    """Source category for a skill.

    - ``PUBLIC``: built-in skill bundled with the platform, read-only.
    - ``CUSTOM``: user-authored skill that can be edited or deleted.
    - ``INTEGRATION``: managed third-party integration skill, read-only.
    - ``LEGACY``: global custom skill from before user-isolation migration,
      presented as read-only (visible but not editable/deletable). These
      skills are mounted at ``/mnt/skills/legacy/<name>/`` in the sandbox.
    """

    PUBLIC = "public"
    CUSTOM = "custom"
    INTEGRATION = "integrations"
    LEGACY = "legacy"


@dataclass(frozen=True)
class SecretRequirement:
    """A request-scoped secret a skill declares it needs (issue #3861).

    ``name`` is both the key looked up in the request's ``context.secrets`` and
    the environment variable name injected into the skill's sandbox subprocess
    when the skill is activated.
    """

    name: str
    optional: bool = False


@dataclass(frozen=True)
class Skill:
    """Represents a skill with its metadata and file path"""

    name: str
    description: str
    license: str | None
    skill_dir: Path
    skill_file: Path
    relative_path: Path  # 从类根到技能目录的相对路径
    category: SkillCategory  # “公共”或“海关”
    allowed_tools: tuple[str, ...] | None = None
    enabled: bool = False  # 是否启用了此技能
    required_secrets: tuple[SecretRequirement, ...] = field(default_factory=tuple)
    # 当技能通过自主模型载荷 skill_context 内含时，是否可以约束所
    # 宣称的秘密，或者仅在明确 /slash 活化时才约束。 Frontmatter:
    # ``secrets-autonomous`` (默认 true.
    secrets_autonomous: bool = True

    @property
    def skill_path(self) -> str:
        """Returns the relative path from the category root (skills/{category}) to this skill's directory"""
        path = self.relative_path.as_posix()
        return "" if path == "." else path

    def get_container_path(self, container_base_path: str = DEFAULT_SKILLS_CONTAINER_PATH) -> str:
        """
        Get the full path to this skill in the container.

        Args:
            container_base_path: Base path where skills are mounted in the container

        Returns:
            Full container path to the skill directory
        """
        category_base = f"{container_base_path}/{self.category}"
        skill_path = self.skill_path
        if skill_path:
            return f"{category_base}/{skill_path}"
        return category_base

    def get_container_file_path(self, container_base_path: str = DEFAULT_SKILLS_CONTAINER_PATH) -> str:
        """
        Get the full path to this skill's main file (SKILL.md) in the container.

        Args:
            container_base_path: Base path where skills are mounted in the container

        Returns:
            Full container path to the skill's SKILL.md file
        """
        return f"{self.get_container_path(container_base_path)}/SKILL.md"

    def __repr__(self) -> str:
        return f"Skill(name={self.name!r}, description={self.description!r}, category={self.category!r})"
