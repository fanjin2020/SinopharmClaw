"""Local-filesystem implementation of ``SkillStorage``."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import shutil
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from deerflow.config.runtime_paths import resolve_path
from deerflow.constants import DEFAULT_SKILLS_CONTAINER_PATH
from deerflow.skills.permissions import make_skill_written_path_sandbox_readable
from deerflow.skills.storage.skill_storage import SKILL_MD_FILE, SkillStorage, walk_skill_directories
from deerflow.skills.types import SkillCategory
from deerflow.utils.atomic_write import cleanup_failed_atomic_write

logger = logging.getLogger(__name__)

# 以最佳临时目录清理为约束， 因此一个被停滞的文件系
# 统 e.g. NFS 不能阻止安装结果传播到最后块。
_INSTALL_TMP_CLEANUP_TIMEOUT_SECONDS = 5.0


class LocalSkillStorage(SkillStorage):
    """Skill storage backed by the local filesystem.

    Layout::

        <root>/public/<name>/SKILL.md
        <root>/custom/<name>/SKILL.md
        <root>/custom/.history/<name>.jsonl
    """

    def __init__(
        self,
        host_path: str | None = None,
        container_path: str = DEFAULT_SKILLS_CONTAINER_PATH,
        app_config=None,
    ) -> None:
        super().__init__(container_path=container_path)
        if host_path is None:
            from deerflow.config import get_app_config

            config = app_config or get_app_config()
            self._app_config = config
            self._host_root: Path = config.skills.get_skills_path()
        else:
            # 保留 app_config as- is( 可能是 ) (可能是 ) None。
            # 这个。 host_path 用于测试和无用户范围存储。急切呼叫 get_app_config
            # () 这里将打破无配置环境( )e.g. CI). The
            # skill_scan. 启用的杀机开关在扫描时懒散地解析 skill_scan_enabled
            # (),它也取出热重装的配置，所以 None 这儿是荣耀，而不是被忽略。
            self._app_config = app_config
            self._host_root = resolve_path(host_path)

    # ------------------------------------------------------------------
    # 抽象操作实施
    # ------------------------------------------------------------------

    def get_skills_root_path(self) -> Path:
        return self._host_root

    def custom_skill_exists(self, name: str) -> bool:
        return self.get_custom_skill_file(name).exists()

    def public_skill_exists(self, name: str) -> bool:
        normalized_name = self.validate_skill_name(name)
        return (self._host_root / SkillCategory.PUBLIC.value / normalized_name / SKILL_MD_FILE).exists()

    def _iter_skill_files(self) -> Iterable[tuple[SkillCategory, Path, Path]]:
        if not self._host_root.exists():
            return
        for category in SkillCategory:
            category_path = self._host_root / category.value
            if not category_path.exists() or not category_path.is_dir():
                continue
            for current_root, dir_names, file_names in walk_skill_directories(category_path):
                dir_names[:] = sorted(name for name in dir_names if not name.startswith("."))
                if SKILL_MD_FILE not in file_names:
                    continue
                # 包含 SKILL.md 的目录是一个包边界。 任何
                # 嵌入 SKILL.md 文件都属于该包的辅助资源(
                # 例如 eval 测试夹具), 而不是属于运行时技能
                # 注册。 NANSSACT 目录没有 SKILL.md,
                # 仍然会重现， 保留公共/ 团队/ 帮助等布局。
                dir_names.clear()
                yield category, category_path, Path(current_root) / SKILL_MD_FILE

    def read_custom_skill(self, name: str) -> str:
        from deerflow.skills.mutations.guard import managed_read

        with managed_read(self):
            if not self.custom_skill_exists(name):
                raise FileNotFoundError(f"Custom skill '{name}' not found.")
            # 读取 BOM - 宽容地读取， 因此由 Windows 编辑器保
            # 存的 SKILL.md 无法返回 BOM 作为内容的第一个字符，
            # 手握 API。 前题路径可以容忍 BOM, 而不是
            # ``_FRONTMATTER_RE``, 它只覆盖前题， 而不是阅读整个文件。
            return (self.get_custom_skill_dir(name) / SKILL_MD_FILE).read_text(encoding="utf-8-sig")

    def write_custom_skill(self, name: str, relative_path: str, content: str) -> None:
        with self._skill_projection_mutation(names=(name,)):
            target = self.validate_relative_path(relative_path, self.get_custom_skill_dir(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = None
            try:
                # 新行=""发布呼叫者字节:默认文本写出 LF 后转成
                # os.linesep,所以Windows上所写的
                # SKILL.md 用 CRLF 到达磁盘，使 API 从未返回。
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", delete=False, dir=str(target.parent)) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    tmp_file.write(content)
                tmp_path.replace(target)
                make_skill_written_path_sandbox_readable(self.get_custom_skill_dir(name), target)
            finally:
                if tmp_path is not None:
                    cleanup_failed_atomic_write(tmp_path)

    def remove_custom_skill_file(self, name: str, relative_path: str) -> str | None:
        removal = ((SkillCategory.CUSTOM, Path(name)),)
        with self._skill_projection_mutation(remove=removal, names=(name,)):
            return super().remove_custom_skill_file(name, relative_path)

    async def ainstall_skill_from_archive(self, archive_path: str | Path) -> dict:
        from deerflow.skills.installer import _scan_skill_archive_contents_or_raise

        logger.info("Installing skill from %s", archive_path)
        path = Path(archive_path)
        custom_dir = self._host_root / "custom"

        # 每个文件的安全扫描是Async LLM 的呼叫，必须停留
        # 在事件循环上。它周围的每个文件系统相相位运行在工人线程中。
        tmp = await asyncio.to_thread(tempfile.mkdtemp)
        try:
            skill_dir, skill_name, target = await asyncio.to_thread(self._prepare_skill_archive, path, Path(tmp), custom_dir, archive_path)

            await _scan_skill_archive_contents_or_raise(skill_dir, skill_name, app_config=self._app_config)

            await asyncio.to_thread(self._commit_skill_install, skill_dir, skill_name, custom_dir, target)
            logger.info("Skill %r installed to %s", skill_name, target)
        finally:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._cleanup_install_tmp, tmp),
                    timeout=_INSTALL_TMP_CLEANUP_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning("Timed out cleaning up skill install temp dir %s", tmp)

        return {
            "success": True,
            "skill_name": skill_name,
            "message": f"Skill '{skill_name}' installed successfully",
        }

    @staticmethod
    def _cleanup_install_tmp(tmp: str) -> None:
        """Best-effort removal that never masks the install outcome, but leaves a trace."""
        try:
            shutil.rmtree(tmp)
        except OSError:
            logger.warning("Failed to clean up skill install temp dir %s", tmp, exc_info=True)

    def _prepare_skill_archive(self, path: Path, tmp_path: Path, custom_dir: Path, archive_path: str | Path) -> tuple[Path, str, Path]:
        """Extract and validate the archive (blocking; runs off the event loop)."""
        import zipfile

        from deerflow.skills.installer import (
            SkillAlreadyExistsError,
            resolve_skill_dir_from_archive,
            safe_extract_skill_archive,
            scan_archive_preflight_or_raise,
        )
        from deerflow.skills.validation import _validate_skill_frontmatter

        if not path.is_file():
            if not path.exists():
                raise FileNotFoundError(f"Skill file not found: {archive_path}")
            raise ValueError(f"Path is not a file: {archive_path}")
        if path.suffix != ".skill":
            raise ValueError("File must have .skill extension")

        custom_dir.mkdir(parents=True, exist_ok=True)

        try:
            zf = zipfile.ZipFile(path, "r")
        except FileNotFoundError:
            raise FileNotFoundError(f"Skill file not found: {archive_path}") from None
        except (zipfile.BadZipFile, IsADirectoryError):
            raise ValueError("File is not a valid ZIP archive") from None

        with zf:
            scan_archive_preflight_or_raise(path, app_config=self._app_config)
            safe_extract_skill_archive(zf, tmp_path)

        skill_dir = resolve_skill_dir_from_archive(tmp_path)

        is_valid, message, skill_name = _validate_skill_frontmatter(skill_dir)
        if not is_valid:
            raise ValueError(f"Invalid skill: {message}")
        if not skill_name or "/" in skill_name or "\\" in skill_name or ".." in skill_name:
            raise ValueError(f"Invalid skill name: {skill_name}")

        target = custom_dir / skill_name
        if target.exists():
            raise SkillAlreadyExistsError(f"Skill '{skill_name}' already exists")

        return skill_dir, skill_name, target

    def _commit_skill_install(self, skill_dir: Path, skill_name: str, custom_dir: Path, target: Path) -> None:
        """Stage and move the validated skill into place (blocking; runs off the event loop)."""
        from deerflow.skills.installer import SkillAlreadyExistsError, _move_staged_skill_into_reserved_target

        with self._skill_projection_mutation(names=(skill_name,)):
            if getattr(self, "user_id", None):
                from deerflow.skills.storage.vault import vault_file

                if vault_file(self, skill_name).exists():
                    raise SkillAlreadyExistsError("同名技能已加密，请先解密恢复")
            with tempfile.TemporaryDirectory(prefix=f".installing-{skill_name}-", dir=custom_dir) as staging_root:
                staging_target = Path(staging_root) / skill_name
                shutil.copytree(skill_dir, staging_target)
                _move_staged_skill_into_reserved_target(staging_target, target)
            make_skill_written_path_sandbox_readable(custom_dir, target)

    def delete_custom_skill(self, name: str, *, history_meta: dict | None = None) -> None:
        self.validate_skill_name(name)
        self.ensure_custom_skill_is_editable(name)
        target = self.get_custom_skill_dir(name)
        if history_meta is not None:
            prev_content = self.read_custom_skill(name)
            try:
                self.append_history(name, {**history_meta, "prev_content": prev_content})
            except OSError as e:
                if not isinstance(e, PermissionError) and e.errno not in {errno.EACCES, errno.EPERM, errno.EROFS}:
                    raise
                logger.warning(
                    "Skipping delete history write for custom skill %s due to readonly/permission failure; continuing with skill directory removal: %s",
                    name,
                    e,
                )
        removal = ((SkillCategory.CUSTOM, Path(name)),)
        with self._skill_projection_mutation(remove=removal, names=(name,)):
            if target.is_symlink():
                # 一个操作员链接的软件包(参见
                # ``_is_external_skill_directory_symlink``:
                # 技能是链接，外部树不是要删除的。
                # ``shutil.rmtree`` 拒绝同音，所以取而代之的是去解相通。
                target.unlink()
            elif target.exists():
                shutil.rmtree(target)

    def _skill_projection_mutation(
        self,
        *,
        remove: tuple[tuple[SkillCategory, Path], ...] = (),
        remove_names: tuple[str, ...] = (),
        names: tuple[str, ...] = (),
    ):
        if getattr(self, "user_id", None) is None:
            from deerflow.skills.projection import _projection_lock

            return _projection_lock(self.get_skills_root_path() / "custom")
        from deerflow.skills.projection import skill_projection_mutation

        return skill_projection_mutation(self, "user", remove=remove, remove_names=remove_names, mutation_names=names)

    def append_history(self, name: str, record: dict) -> None:
        self.validate_skill_name(name)
        payload = {"ts": datetime.now(UTC).isoformat(), **record}
        history_path = self.get_skill_history_file(name)
        history_path.parent.mkdir(parents=True, exist_ok=True)
        # JSONL 记录是 LF - 限定在每个主机上:
        # 一个已译出的记录边界 read_history,
        # 任何生字节读取器都描述对同条目的不同修改。
        with history_path.open("a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(payload, ensure_ascii=False))
            f.write("\n")

    def read_history(self, name: str) -> list[dict]:
        self.validate_skill_name(name)
        history_path = self.get_skill_history_file(name)
        if not history_path.exists():
            return []
        records: list[dict] = []
        # JSONL 边界是新线，不是Unicode分隔符 JSON 字符串内部。
        for line in history_path.read_text(encoding="utf-8").split("\n"):
            if not line.strip():
                continue
            records.append(json.loads(line))
        return records
