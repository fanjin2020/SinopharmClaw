"""User-scoped SkillStorage that isolates custom skills per user.

Custom skills are stored under ``{base_dir}/users/{user_id}/skills/custom/``
instead of the global ``{base_dir}/skills/custom/``. Public skills are still
read from the global ``{base_dir}/skills/public/`` (read-only).

Layout::

    <host_root>/public/<name>/SKILL.md                   ← global, read-only
    <user_custom_root>/<name>/SKILL.md                   ← per-user, read-write
    <integrations_root>/<provider>/<name>/SKILL.md       ← global, read-only
    <user_custom_root>/.history/<name>.jsonl             ← per-user history
    <user_skills_root>/_skill_states.json                ← per-user enabled state
    <global_custom_root>/<name>/SKILL.md                 ← legacy fallback, read-only

Fallback: when a user has no custom skills yet, global ``skills/custom/``
skills are yielded as ``SkillCategory.LEGACY`` (read-only) so they are
visible but cannot be edited/deleted by the user. This preserves backward
compatibility during migration without leaking mutable access to legacy
skills. Legacy skills are mounted at ``/mnt/skills/legacy/<name>/`` in
the sandbox so their supporting files (references, templates, scripts,
assets) are accessible to the agent.

Enabled/disabled state for CUSTOM and LEGACY skills is stored per-user in
``_skill_states.json`` (keyed by skill name). PUBLIC skill state remains
global in ``extensions_config.json``. This prevents cross-user bleed when
two users own same-named custom skills.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from deerflow.constants import DEFAULT_SKILLS_CONTAINER_PATH
from deerflow.skills.diagnostics import SkillLoadDiagnostic
from deerflow.skills.parser import parse_skill_file
from deerflow.skills.permissions import make_skill_written_path_sandbox_readable
from deerflow.skills.storage.local_skill_storage import LocalSkillStorage
from deerflow.skills.storage.skill_storage import SKILL_MD_FILE, walk_skill_directories
from deerflow.skills.types import SkillCategory
from deerflow.utils.atomic_write import cleanup_failed_atomic_write

logger = logging.getLogger(__name__)


class UserScopedSkillStorage(LocalSkillStorage):
    """Skill storage with per-user isolation for custom skills.

    Inherits all public-skill behaviour from :class:`LocalSkillStorage`
    (reading from ``_host_root/public/``). Custom-skill paths are
    redirected to ``_user_custom_root`` so each user's custom skills
    live in their own directory tree.

    Fallback: when the user's custom directory is empty and the global
    ``skills/custom/`` has content, those legacy skills are loaded as
    ``SkillCategory.LEGACY`` — they appear in listings but are treated
    as read-only (cannot be edited/deleted). This preserves backward
    compatibility during migration without giving users mutable access
    to other users' legacy skills.

    **Design note**: once a user creates their first custom skill, the
    per-user directory exists and the global custom fallback no longer
    applies — LEGACY skills disappear from that user's listing. This is
    intentional (shadow-mount semantics: the user's own directory
    shadows the global one).
    """

    def __init__(
        self,
        user_id: str,
        host_path: str | None = None,
        container_path: str = DEFAULT_SKILLS_CONTAINER_PATH,
        app_config=None,
    ) -> None:
        super().__init__(host_path=host_path, container_path=container_path, app_config=app_config)

        from deerflow.config.paths import _validate_user_id, get_paths

        self._user_id = _validate_user_id(user_id)
        paths = get_paths()
        self._paths = paths
        self._user_custom_root: Path = paths.user_custom_skills_dir(self._user_id)
        self._integrations_root: Path = paths.integration_skills_dir()
        self._user_skills_root: Path = paths.user_skills_dir(self._user_id)
        self._global_custom_root: Path = self._host_root / SkillCategory.CUSTOM.value
        self._skill_states_file: Path = self._user_skills_root / "_skill_states.json"

    # ------------------------------------------------------------------
    # 用户技能启用状态 CUSTOM /(仅 LEGACY
    # ------------------------------------------------------------------

    def _read_skill_states(self) -> dict[str, dict[str, bool]]:
        """Read per-user skill enabled states from ``_skill_states.json``.

        Returns a dict keyed by skill name, each value being
        ``{"enabled": True/False}``.  Returns an empty dict if the file
        does not exist or is unreadable.
        """
        if not self._skill_states_file.exists():
            return {}
        try:
            with open(self._skill_states_file, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            logger.warning("Failed to read skill states file %s", self._skill_states_file)
        return {}

    def _write_skill_states(self, states: dict[str, dict[str, bool]]) -> None:
        """Persist per-user skill enabled states to ``_skill_states.json``.

        Atomic write via a temp file in the same directory followed by
        ``Path.replace`` (POSIX-atomic on the same filesystem). Without this,
        a crash/SIGTERM/disk-full mid-write would leave the file truncated
        or empty; ``_read_skill_states`` would then return ``{}`` and
        ``get_skill_enabled_state`` would silently re-enable every skill
        the user had disabled. Mirrors the pattern used by
        ``LocalSkillStorage.write_custom_skill`` in this same module.
        """
        self._user_skills_root.mkdir(parents=True, exist_ok=True)
        fd, tmp_path_str = tempfile.mkstemp(
            dir=str(self._user_skills_root),
            prefix=".skill_states_",
            suffix=".json.tmp",
        )
        tmp_path = Path(tmp_path_str)
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8", newline="")
            fd = None  # 文件对象现在拥有描述符。
            with handle:
                json.dump(states, handle, indent=2)
            tmp_path.replace(self._skill_states_file)
        except BaseException:
            cleanup_failed_atomic_write(tmp_path, fd)
            raise

    def get_skill_enabled_state(self, skill_name: str) -> bool:
        """Return the enabled state for a custom/legacy skill.

        Default is ``True`` (newly created skills are enabled by default).
        """
        states = self._read_skill_states()
        entry = states.get(skill_name)
        if entry is None:
            return True
        return entry.get("enabled", True)

    def set_skill_enabled_state(self, skill_name: str, enabled: bool) -> None:
        """Set the enabled state for a custom/legacy skill and persist."""
        removal_names = (skill_name,) if not enabled else ()
        with self._skill_projection_mutation(remove_names=removal_names, names=(skill_name,)):
            states = self._read_skill_states()
            states[skill_name] = {"enabled": enabled}
            self._write_skill_states(states)

    # ------------------------------------------------------------------
    # 路径帮助器 — 将自定义技能路径重定向到用户目录
    # ------------------------------------------------------------------

    def get_custom_skill_dir(self, name: str) -> Path:
        """Per-user custom skill directory: ``<user_custom_root>/<name>/``."""
        normalized_name = self.validate_skill_name(name)
        return self._user_custom_root / normalized_name

    def get_custom_skill_file(self, name: str) -> Path:
        """Per-user custom SKILL.md path."""
        return self.get_custom_skill_dir(name) / SKILL_MD_FILE

    def get_skill_history_file(self, name: str) -> Path:
        """Per-user custom skill history: ``<user_custom_root>/.history/<name>.jsonl``."""
        normalized_name = self.validate_skill_name(name)
        return self._user_custom_root / ".history" / f"{normalized_name}.jsonl"

    # ------------------------------------------------------------------
    # 启用状态—— 用于自定义/ 遗留的用户状态的覆盖
    # ------------------------------------------------------------------

    def load_skills(self, *, enabled_only: bool = False) -> list:
        from deerflow.skills.mutations.guard import managed_read

        with managed_read(self):
            return self._load_skills_unlocked(enabled_only=enabled_only)

    def _load_skills_unlocked(self, *, enabled_only: bool = False) -> list:
        """Discover all skills and merge enabled state per isolation scope.

        Delegates skill discovery and PUBLIC enabled-state to
        :meth:`LocalSkillStorage.load_skills` (which reads from the
        overridden ``_iter_skill_files``).  Then overrides CUSTOM/LEGACY
        enabled state with per-user ``_skill_states.json`` so that two
        users each owning a same-named custom skill can toggle independently.

        Calling ``super().load_skills()`` preserves the full template-method
        flow (discover → global enabled-state merge → filter → sort) so
        that patching ``LocalSkillStorage.load_skills`` in tests still
        intercepts the call.
        """
        # 让父程序进行完全发现 + 全局启用状态合并。
        # 覆写的 _iter_skill_files() 将自定义读取交给
        # _user_custom_root，并通过 _global_custom_root 读取旧版内容。
        skills = super().load_skills(enabled_only=False)

        # 覆盖每个用户状态的启用状态 CUSTOM /
        # LEGACY,并带有全局默认状态 extensions_config。
        # 这保留了共享自定义/遗留技能的升级前全局
        # 禁用，使其无法被一个没有的每个用户输入默默地重新激活，
        # 同时仍然允许每个用户状态在两者同时推翻全局默认状态
        # 。 PUBLIC 技能状态仍然完全由
        # extensions_config 来管理(由
        # ``super().load_skills`` 处理)。从磁盘中重新读取，
        # 因此，在重建用户投影时，不能掩盖另一个工人的更新。
        from deerflow.config.extensions_config import ExtensionsConfig

        extensions_config = ExtensionsConfig.from_file()
        skills = [
            dataclasses.replace(s, enabled=self.get_skill_enabled_state(s.name) and extensions_config.is_skill_enabled(s.name, s.category.value if hasattr(s.category, "value") else s.category))
            if dataclasses.is_dataclass(s) and not isinstance(s, type) and (s.category.value if hasattr(s.category, "value") else s.category) != SkillCategory.PUBLIC.value
            else s
            for s in skills
        ]

        if enabled_only:
            skills = [s for s in skills if s.enabled]

        return skills

    # ------------------------------------------------------------------
    # 技能迭代——从全球公开，从用户 dir + 回退定制
    # ------------------------------------------------------------------

    def public_skill_exists(self, name: str) -> bool:
        """Check if a skill exists as public **or** as a global-custom fallback.

        The global ``skills/custom/`` directory contains legacy skills that
        are presented as ``SkillCategory.LEGACY`` to users who have no
        per-user custom skills yet. This override ensures those skills are
        recognised as "read-only" so ``ensure_custom_skill_is_editable``
        can give a helpful error message instead of ``FileNotFoundError``.
        """
        normalized_name = self.validate_skill_name(name)
        # 标准公开检查
        if (self._host_root / SkillCategory.PUBLIC.value / normalized_name / SKILL_MD_FILE).exists():
            return True
        # 全球定制回退检查(所有用户都能看到遗产技能)
        if (self._global_custom_root / normalized_name / SKILL_MD_FILE).exists():
            return True
        return False

    def ensure_custom_skill_is_editable(self, name: str) -> None:
        """Override to handle global-custom fallback skills gracefully.

        When a user tries to edit/delete a legacy global-custom skill (one
        that appears as ``SkillCategory.LEGACY`` due to fallback), we tell
        them to create their own version rather than raising a confusing
        ``FileNotFoundError``.
        """
        if self.custom_skill_exists(name):
            return
        # 检查公共和全球海关回退
        normalized_name = self.validate_skill_name(name)
        is_global_public = (self._host_root / SkillCategory.PUBLIC.value / normalized_name / SKILL_MD_FILE).exists()
        is_global_custom_fallback = (self._global_custom_root / normalized_name / SKILL_MD_FILE).exists()
        if is_global_public:
            raise ValueError(f"'{name}' is a built-in skill. Use the skill_manage tool to create your own version — it will shadow the built-in one.")
        is_integration = any((candidate / SKILL_MD_FILE).exists() for candidate in self._integrations_root.glob(f"*/{normalized_name}") if candidate.is_dir())
        if is_global_custom_fallback:
            raise ValueError(f"'{name}' is a legacy shared skill (not editable). To customise it, create your own version with the same name — it will shadow the shared one.")
        if is_integration:
            raise ValueError(f"'{name}' is a managed integration skill and cannot be edited. Create a custom skill with another name if you need a modified workflow.")
        raise FileNotFoundError(f"Custom skill '{name}' not found.")

    def load_custom_skill_diagnostics(self) -> list[SkillLoadDiagnostic]:
        """Scan only owned packages; legacy/shared and external links are excluded.

        Unlike runtime discovery's external-package compatibility, management
        diagnostics cannot establish ownership outside the caller's custom root.
        Root ancestors must not redirect into another user's storage either.
        """
        from deerflow.skills.mutations.guard import managed_read

        with managed_read(self):
            root = self._user_custom_root
            expected = self._paths.base_dir.resolve() / "users" / self._user_id / "skills" / "custom"
            if root.resolve() != expected or not root.is_dir():
                return []
            diagnostics: list[SkillLoadDiagnostic] = []
            for current, dirs, files in walk_skill_directories(root):
                package_dir = Path(current)
                if not package_dir.resolve().is_relative_to(expected):
                    dirs.clear()
                    continue
                dirs[:] = sorted(name for name in dirs if not name.startswith("."))
                if SKILL_MD_FILE not in files:
                    continue
                dirs.clear()
                try:
                    skill_file = (package_dir / SKILL_MD_FILE).resolve(strict=True)
                    if not skill_file.is_relative_to(expected):
                        continue
                    # 保留自有内部链接的逻辑名称 SKILL.md.
                    parse_skill_file(package_dir / SKILL_MD_FILE, SkillCategory.CUSTOM, package_dir.relative_to(root), diagnostics=diagnostics)
                except (OSError, RuntimeError):
                    # 同步被移除/重新瞄准的软件包不是一个 YAML 错误。
                    continue
            return diagnostics

    def _iter_skill_files(self) -> Iterable[tuple[SkillCategory, Path, Path]]:
        # 1. 公共技能:永远来自全球
        public_path = self._host_root / SkillCategory.PUBLIC.value
        if public_path.exists() and public_path.is_dir():
            for current_root, dir_names, file_names in walk_skill_directories(public_path):
                dir_names[:] = sorted(name for name in dir_names if not name.startswith("."))
                if SKILL_MD_FILE not in file_names:
                    continue
                dir_names.clear()
                yield SkillCategory.PUBLIC, public_path, Path(current_root) / SKILL_MD_FILE

        # 2. 管理整合技能: 全球安装， 只读。 他们的启用状态仍然
        # 与这个用户的_skill_states.json合并。
        integration_path = self._integrations_root
        if integration_path.exists() and integration_path.is_dir():
            for current_root, dir_names, file_names in walk_skill_directories(integration_path):
                dir_names[:] = sorted(name for name in dir_names if not name.startswith("."))
                if SKILL_MD_FILE not in file_names:
                    continue
                dir_names.clear()
                yield SkillCategory.INTEGRATION, integration_path, Path(current_root) / SKILL_MD_FILE

        # 3. 自定义技能: 更喜欢用户级目录
        user_custom_exists = False
        user_custom_path = self._user_custom_root
        if user_custom_path.exists() and user_custom_path.is_dir():
            for current_root, dir_names, file_names in walk_skill_directories(user_custom_path):
                dir_names[:] = sorted(name for name in dir_names if not name.startswith(".") and name != ".history")
                if SKILL_MD_FILE not in file_names:
                    continue
                dir_names.clear()
                user_custom_exists = True
                yield SkillCategory.CUSTOM, user_custom_path, Path(current_root) / SKILL_MD_FILE

        # 4. 回退:如果用户没有自定义技能，则从全球自定义的负
        #    载为 LEGACY 只读，所以遗留技能是可见的，
        #    但用户无法编辑/删除。 LEGACY 技能安装在
        #    /mnt/skills/legacy/<name>/ in the sandbox so their supporting
        #    文件(参考、模板、脚本、资产)可以访问。
        if not user_custom_exists:
            global_custom_path = self._global_custom_root
            if global_custom_path.exists() and global_custom_path.is_dir():
                for current_root, dir_names, file_names in walk_skill_directories(global_custom_path):
                    dir_names[:] = sorted(name for name in dir_names if not name.startswith(".") and name != ".history")
                    if SKILL_MD_FILE not in file_names:
                        continue
                    dir_names.clear()
                    yield SkillCategory.LEGACY, global_custom_path, Path(current_root) / SKILL_MD_FILE

    # ------------------------------------------------------------------
    # 安装- 重定向 custom_dir 到用户目录
    # ------------------------------------------------------------------

    async def ainstall_skill_from_archive(self, archive_path: str | Path) -> dict:
        from deerflow.skills.installer import _scan_skill_archive_contents_or_raise

        logger.info("Installing skill from %s for user %s", archive_path, self._user_id)
        path = Path(archive_path)
        custom_dir = self._user_custom_root

        # 确保用户自定义目录的存在。 这也是文件系统的工作，
        # 因此它通过与下面各个阶段相同的工人行脚纪律 —— 安装
        # 路径在网关事件循环上等待着这个 coroutine。
        await asyncio.to_thread(custom_dir.mkdir, parents=True, exist_ok=True)

        # 每个文件的安全扫描是Async LLM 的呼叫，必须停留
        # 在事件循环上。它周围的每个文件系统相相位运行在工人线程中。
        tmp = await asyncio.to_thread(tempfile.mkdtemp)
        try:
            skill_dir, skill_name, target = await asyncio.to_thread(self._prepare_skill_archive, path, Path(tmp), custom_dir, archive_path)

            await _scan_skill_archive_contents_or_raise(skill_dir, skill_name, app_config=self._app_config)

            await asyncio.to_thread(self._commit_skill_install, skill_dir, skill_name, custom_dir, target)
            logger.info("Skill %r installed to %s for user %s", skill_name, target, self._user_id)
        finally:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._cleanup_install_tmp, tmp),
                    timeout=5.0,
                )
            except TimeoutError:
                logger.warning("Timed out cleaning up skill install temp dir %s", tmp)

        return {
            "success": True,
            "skill_name": skill_name,
            "message": f"Skill '{skill_name}' installed successfully for user '{self._user_id}'",
        }

    # ------------------------------------------------------------------
    # 写入 – 确保用户自定义目录在写入前存在
    # ------------------------------------------------------------------

    def write_custom_skill(self, name: str, relative_path: str, content: str) -> None:
        with self._skill_projection_mutation(names=(name,)):
            target = self.validate_relative_path(relative_path, self.get_custom_skill_dir(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", delete=False, dir=str(target.parent)) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    tmp_file.write(content)
                tmp_path.replace(target)
                make_skill_written_path_sandbox_readable(self.get_custom_skill_dir(name), target)
            finally:
                if tmp_path is not None:
                    cleanup_failed_atomic_write(tmp_path)

    # ------------------------------------------------------------------
    # 公共援助人员
    # ------------------------------------------------------------------

    @property
    def user_id(self) -> str:
        """The user ID this storage is scoped to."""
        return self._user_id

    def get_user_custom_root(self) -> Path:
        """Host path to this user's custom skills root directory."""
        return self._user_custom_root

    def get_integrations_root(self) -> Path:
        """Host path to the global managed integration skills root directory."""
        return self._integrations_root

    def get_user_integrations_root(self) -> Path:
        """Compatibility alias for :meth:`get_integrations_root`."""
        return self.get_integrations_root()

    # ------------------------------------------------------------------
    # 路径验证——接受公共，每个用户的自定义，并接受集成根。
    # ------------------------------------------------------------------

    def validate_skill_file_path(self, skill_file: Path) -> Path:
        """Accept files under the public, per-user custom, or integration root.

        Custom and managed integration skills live outside ``_host_root``, so
        the default implementation's single-root check would reject them.
        One-level package-directory symlinks under either configured custom-skill
        category root retain the operator-managed external-skill compatibility
        of the base storage.
        """
        if skill_file.is_symlink():
            raise ValueError(f"Resolved skill file {skill_file} must stay within the configured skill roots and cannot be a symlink.")
        resolved_file = skill_file.resolve()
        allowed_roots = (
            self._host_root.resolve(),
            self._user_custom_root.resolve(),
            self._integrations_root.resolve(),
        )
        for allowed_root in allowed_roots:
            try:
                resolved_file.relative_to(allowed_root)
                return resolved_file
            except ValueError:
                continue
        if any(self._is_external_skill_directory_symlink(skill_file, custom_root) for custom_root in (self._user_custom_root, self._global_custom_root)):
            return resolved_file
        raise ValueError(
            f"Resolved skill file {resolved_file} must stay within the global skills root "
            f"({self._host_root.resolve()}), the per-user custom root "
            f"({self._user_custom_root.resolve()}), or the managed integration skills root "
            f"({self._integrations_root.resolve()})."
        )
