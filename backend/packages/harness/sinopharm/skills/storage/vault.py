"""个人技能封存。密钥只在本次操作内存中存在，密文不进入技能挂载目录。"""

import hashlib
import os
import tempfile
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore
from zipfile import ZIP_STORED, ZipFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from sinopharm.config.paths import get_paths
from sinopharm.skills.types import SkillCategory

_MAX_SIZE = 32 * 1024 * 1024
_HEADER = b"SCV1"
# 限制并行密钥派生，避免内存随请求数增长。
_slots = BoundedSemaphore(2)


def _root(storage) -> Path:
    owner = getattr(storage, "user_id", None)
    if not owner:
        raise ValueError("需要独立的用户空间")
    return get_paths().base_dir / "skill-vault" / hashlib.sha256(owner.encode()).hexdigest()


def vault_file(storage, name: str) -> Path:
    return _root(storage) / (storage.validate_skill_name(name) + ".sc")


def locked_names(storage) -> list[str]:
    return sorted(p.stem for p in _root(storage).glob("*.sc") if p.is_file() and not p.is_symlink())


def _cipher(password: str, salt: bytes) -> AESGCM:
    if not 10 <= len(password) <= 256 or len(password.strip()) < 10:
        raise ValueError("请输入 10 至 256 个字符的独立口令")
    with _slots:
        key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password.encode())
    return AESGCM(key)


def _aad(storage, name: str) -> bytes:
    # 同一口令的密文也不能在账号或技能之间互换。
    return _HEADER + storage.user_id.encode() + b"\0" + name.encode()


def _check_file(path: Path) -> int:
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("技能包包含链接或特殊文件，请先移除")
    return path.stat().st_size


def read_document(storage, name: str, category: str) -> str:
    storage.validate_skill_name(name)
    for skill in storage.load_skills(enabled_only=False):
        if skill.name != name or skill.category != category:
            continue
        # 只读取清单中匹配的入口文件，不接受客户端传入文件路径。
        root = storage.get_custom_skill_dir(name) if category == "custom" else storage.get_skills_root_path() / "public"
        doc = skill.skill_file
        if root.is_symlink() or not doc.resolve().is_relative_to(root.resolve()) or _check_file(doc) > _MAX_SIZE:
            raise ValueError("文档路径或大小不符合要求")
        return doc.read_text(encoding="utf-8-sig")
    raise FileNotFoundError(name)


def _pack(folder: Path, history: Path) -> bytes:
    if folder.is_symlink() or history.parent.is_symlink() or history.is_symlink():
        raise ValueError("不支持对链接目录进行加密")
    if not (folder / "SKILL.md").is_file():
        raise FileNotFoundError(folder.name)
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
        for i, path in enumerate(folder.rglob("*")):
            if path.is_symlink() or i >= 2048:
                raise ValueError("技能包含链接或文件过多")
            if path.is_dir():
                archive.write(path, "package/" + path.relative_to(folder).as_posix())
                continue
            if stream.tell() + _check_file(path) > _MAX_SIZE:
                raise ValueError("技能包及历史最多 32 MiB")
            archive.write(path, "package/" + path.relative_to(folder).as_posix())
        if history.exists():
            if stream.tell() + _check_file(history) > _MAX_SIZE:
                raise ValueError("技能包及历史最多 32 MiB")
            archive.write(history, "history")
    return stream.getvalue()


def lock_skill(storage, name: str, password: str) -> None:
    target = vault_file(storage, name)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder, history = storage.get_custom_skill_dir(name), storage.get_skill_history_file(name)
    removal = ((SkillCategory.CUSTOM, Path(name)),)
    with storage._skill_projection_mutation(remove=removal, names=(name,)):
        if target.exists():
            raise ValueError("该技能已加密")
        data = _pack(folder, history)
        salt, nonce = os.urandom(16), os.urandom(12)
        aes, aad = _cipher(password, salt), _aad(storage, name)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            staged = Path(tmp) / "sealed"
            with staged.open("xb") as out:
                out.write(_HEADER + salt + nonce + aes.encrypt(nonce, data, aad))
                out.flush()
                os.fsync(out.fileno())
            staged.chmod(0o600)
            if aes.decrypt(nonce, staged.read_bytes()[32:], aad) != data:
                raise ValueError("加密校验失败，原文件已保留")
            # 密文先落盘，再移出运行目录。历史移动失败时恢复原目录。
            staged.replace(target)
            try:
                folder.rename(Path(tmp) / "package")
                if history.exists():
                    history.rename(Path(tmp) / "history")
            except OSError:
                if (Path(tmp) / "package").exists():
                    (Path(tmp) / "package").rename(folder)
                target.unlink()
                raise


def unlock_skill(storage, name: str, password: str, *, view_only: bool = False) -> str:
    target = vault_file(storage, name)
    if not target.is_file() or target.is_symlink():
        raise FileNotFoundError(name)
    data = target.read_bytes()
    if not data.startswith(_HEADER) or len(data) < 48:
        raise ValueError("密文格式异常")
    try:
        plain = _cipher(password, data[4:20]).decrypt(data[20:32], data[32:], _aad(storage, name))
    except InvalidTag as exc:
        raise ValueError("口令错误或密文校验失败") from exc
    with ZipFile(BytesIO(plain)) as archive:
        if view_only:
            return archive.read("package/SKILL.md").decode("utf-8-sig").replace("\r\n", "\n")
        folder, history = storage.get_custom_skill_dir(name), storage.get_skill_history_file(name)
        with storage._skill_projection_mutation(names=(name,)), tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            if folder.exists() or folder.is_symlink() or history.exists() or history.is_symlink() or history.parent.is_symlink():
                raise ValueError("同名技能或历史已存在，不能覆盖")
            # 只还原经过身份认证的本程序归档，解密查看不产生临时文件。
            for item in archive.infolist():
                path = Path(tmp) / item.filename
                if not path.resolve().is_relative_to(Path(tmp).resolve()):
                    raise ValueError("归档路径异常")
                if item.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(archive.read(item))
                    path.chmod(0o755 if (item.external_attr >> 16) & 0o111 else 0o644)
            folder.parent.mkdir(parents=True, exist_ok=True)
            (Path(tmp) / "package").rename(folder)
            try:
                if (Path(tmp) / "history").exists():
                    history.parent.mkdir(parents=True, exist_ok=True)
                    (Path(tmp) / "history").rename(history)
                target.unlink()
            except OSError:
                if history.exists():
                    history.rename(Path(tmp) / "history")
                folder.rename(Path(tmp) / "package")
                raise
    return ""
