"""本地 SQLite 在线快照、分块加密和恢复演练。只创建新文件，绝不覆盖运行库。"""

import argparse
import base64
import os
import sqlite3
import struct
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"SCDB0001"
HEADER = struct.Struct(">8s32sQ")
BLOCK = 1024 * 1024


def _key():
    value = os.getenv("SC_BACKUP_KEY", "")
    try:
        key = base64.b64decode(value, altchars=b"-_", validate=True)
    except ValueError:
        key = b""
    if len(key) != 32:
        raise ValueError("请从密钥管理服务提供独立的 SC_BACKUP_KEY，采用 32 字节随机密钥的 Base64 编码")
    return key


def _cipher(key, salt):
    # 每份备份使用独立子密钥，块序号在同一份文件内不重复。
    derived = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=MAGIC).derive(key)
    return AESGCM(derived)


def _read_only(path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True))


def _check(path):
    with _read_only(path) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("数据库完整性校验失败")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("外键校验失败")


def _destination(path):
    if path.exists() or path.is_symlink():
        raise FileExistsError("目标已存在，请另选空路径")
    return TemporaryDirectory(dir=path.parent, prefix=".sc-backup-")


def _staging():
    # 明文仅在受控的本机临时区暂存。异地备份目录不需要保存明文副本。
    return TemporaryDirectory(dir=os.getenv("SC_BACKUP_STAGING") or None, prefix=".sc-snapshot-")


def backup(source: Path, target: Path):
    key = _key()
    with _destination(target) as temp, _staging() as staging:
        snapshot = Path(staging) / "snapshot.db"
        encrypted = Path(temp) / "snapshot.scb"
        with _read_only(source) as original, closing(sqlite3.connect(snapshot)) as copy:
            snapshot.chmod(0o600)
            original.backup(copy, pages=256)
        _check(snapshot)
        salt = os.urandom(32)
        # 空源库也会生成有页头的快照。拒绝发布恢复程序无法读取的零长度快照。
        size = snapshot.stat().st_size
        if not size:
            raise ValueError("SQLite 快照为空，未生成备份")
        header = HEADER.pack(MAGIC, salt, size)
        cipher = _cipher(key, salt)
        with snapshot.open("rb") as src, encrypted.open("xb") as dst:
            encrypted.chmod(0o600)
            dst.write(header)
            for index, chunk in enumerate(iter(lambda: src.read(BLOCK), b"")):
                dst.write(cipher.encrypt(index.to_bytes(12, "big"), chunk, header))
            dst.flush()
            os.fsync(dst.fileno())
        # 同盘硬链接只会创建新目标，避免并发备份相互覆盖。
        os.link(encrypted, target)


def _recover(source, temp):
    plain = Path(temp) / "verified.db"
    with source.open("rb") as src, plain.open("xb") as dst:
        plain.chmod(0o600)
        header = src.read(HEADER.size)
        if len(header) != HEADER.size:
            raise ValueError("备份头不完整")
        version, salt, size = HEADER.unpack(header)
        blocks = (size + BLOCK - 1) // BLOCK
        if version != MAGIC or not size or os.fstat(src.fileno()).st_size != HEADER.size + size + blocks * 16:
            raise ValueError("备份格式错误或内容不完整")
        cipher = _cipher(_key(), salt)
        for index in range(blocks):
            chunk = src.read(min(BLOCK, size - index * BLOCK) + 16)
            dst.write(cipher.decrypt(index.to_bytes(12, "big"), chunk, header))
        dst.flush()
        os.fsync(dst.fileno())
    _check(plain)
    return plain


def verify(source: Path):
    """完整解密并验证临时副本，退出时清理，不发布恢复文件。"""
    with _staging() as temp:
        _recover(source, temp)


def restore(source: Path, target: Path):
    with _destination(target) as temp:
        if any(Path(str(target) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise FileExistsError("目标旁存在旧的 SQLite 日志，请使用全新目录")
        os.link(_recover(source, temp), target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["backup", "restore", "verify"])
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path, nargs="?")
    args = parser.parse_args()
    if (args.action == "verify") != (args.target is None):
        parser.error("verify 只接收备份路径，backup 和 restore 需要源路径与新目标路径")
    try:
        if args.action == "verify":
            verify(args.source)
        else:
            (backup if args.action == "backup" else restore)(args.source, args.target)
    except (InvalidTag, OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"操作失败，未覆盖现有数据库。请检查密钥、文件完整性与磁盘权限（{type(exc).__name__}）。\n")
    print("操作完成，数据库完整性与外键检查通过。")
