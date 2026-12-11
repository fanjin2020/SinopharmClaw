"""Exclusive-create helper for small secret files shared by concurrent processes.

Gateway processes that share a runtime home -- uvicorn workers of one host, or
replicas on a shared volume -- cold-start together and may all find a secret
file missing. A read-then-truncating write lets each keep a different value,
so ``read_or_create_secret_file`` publishes exclusively instead: exactly one
creator wins and every other process reads the winner's value back.

A creator writes and syncs the whole value into a private temporary file first
and then hard-links it to the final name, which fails if the name exists. The
name therefore never appears empty or half-written, however long a creator
stalls, and a creator that fails only ever removes its own temporary file.
Filesystems without hard links (SMB shares) publish through the replacement
claim described below instead.

An empty or incomplete file can still come from an older release (which
created the name before writing it) or from external tampering. The helper
re-reads it for a bounded settle window; a non-empty file that never validates
is refused and left untouched, because it may be the only copy of a key that
protects stored data. An empty one is abandoned -- nothing can have been
signed or encrypted with an empty secret -- and is replaced. A rename is
last-writer-wins, so replacement is single-winner: the process that exclusively
creates ``<name>.replacing`` re-checks the name under that claim, writes the
new value into the claim and renames it over the name, which publishes the
value and releases the claim in one step; every other process waits for that
value, for a bounded time.
"""

from __future__ import annotations

import errno
import logging
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from deerflow.utils.atomic_write import cleanup_failed_atomic_write

logger = logging.getLogger(__name__)

_POLL_INTERVAL_SECONDS = 0.05
# 等待一个同伴的替代索赔需要多久才能宣布放弃。
_CLAIM_WAIT_SECONDS = 10.0
# os.link () 错误，指文件系统完全无法硬链接。
_NO_HARD_LINK_ERRNOS = frozenset({errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS})


class InvalidSecretFileError(ValueError):
    """The secret file holds content that never validated; its content is never included."""


def read_or_create_secret_file(
    path: Path,
    generate: Callable[[], str],
    *,
    validate: Callable[[str], object] | None = None,
    settle_seconds: float = 1.0,
) -> str:
    """Return the secret stored at ``path``, creating it exclusively (mode ``0600``) when absent.

    ``generate`` is called only when this process attempts the create, and its
    value is returned only when this process wins; otherwise the value another
    process published is returned. ``validate`` raises ``ValueError`` for an
    incomplete or malformed value (whitespace is stripped before both checks).
    ``OSError`` from the filesystem propagates.
    """
    path = Path(path)
    deadline: float | None = None
    claim_deadline: float | None = None
    while True:
        value = _read(path)
        if value is None:
            if _create_exclusive(path, generate):
                # 读回我们发表的， 或者什么同行发表。
                continue
        elif value and _is_valid(value, validate):
            return value
        else:
            if deadline is None:
                deadline = time.monotonic() + settle_seconds
            if time.monotonic() < deadline:
                time.sleep(_POLL_INTERVAL_SECONDS)
                continue
            if value:
                raise InvalidSecretFileError(f"{path} does not hold a valid secret; restore it from a backup or remove it")
            if _publish_under_claim(path, generate, replace_empty=True):
                continue
        # 换取者持有替换请求:等待其价值， 以一个在中位
        # 请求中坠毁的替换者为界， 无法永久地阻挡启动。
        if claim_deadline is None:
            claim_deadline = time.monotonic() + max(_CLAIM_WAIT_SECONDS, settle_seconds)
        if time.monotonic() >= claim_deadline:
            raise InvalidSecretFileError(f"{path} is missing or empty and {_claim_path(path)} was left by an interrupted creation; remove both so a new secret can be generated")
        time.sleep(_POLL_INTERVAL_SECONDS)


def _read(path: Path) -> str | None:
    try:
        # utf-8-sig:一个在Windows上被恢复或编辑的秘密可能携带 BOM.
        # 它不是白空间，所以下面的条保存它，然后验证拒
        # 绝这个值，并且一个凭据密钥文件砖会每一个存储的
        # 秘密。 A BOM 从不属于一个合法的秘密。
        return path.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return None


def _is_valid(value: str, validate: Callable[[str], object] | None) -> bool:
    if validate is None:
        return True
    try:
        validate(value)
    except ValueError:
        return False
    return True


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]
    os.fsync(fd)


def _create_exclusive(path: Path, generate: Callable[[], str]) -> bool:
    """Publish a generated value at the missing ``path`` without ever exposing it partially written.

    Returns ``False`` only when the filesystem cannot hard-link and a peer holds
    the replacement claim; otherwise the caller re-reads ``path``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        try:
            _write_all(fd, generate().encode("utf-8"))
        finally:
            os.close(fd)
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass  # 同行先出品。
        except OSError as exc:
            if exc.errno not in _NO_HARD_LINK_ERRNOS:
                raise
            logger.debug("%s cannot hard-link (%s); publishing through the replacement claim", path.parent, exc)
            return _publish_under_claim(path, generate, replace_empty=False)
        return True
    finally:
        # 移除我们自己的临时名称是每个退出路径上的最佳办
        # 法——无论硬链接公布了数值，同级赢得了名称，
        # 通过替换索赔发布的没有硬链接的文件系统，还是早
        # 先的一步已经失败了——并且决不能掩盖这一结果。
        cleanup_failed_atomic_write(Path(temporary))


def _claim_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.replacing")


def _publish_under_claim(path: Path, generate: Callable[[], str], *, replace_empty: bool) -> bool:
    """Publish a generated value at ``path`` while holding the exclusive ``<name>.replacing`` claim.

    ``replace_empty`` replaces an abandoned empty file; otherwise only a missing
    name is filled (creation on filesystems without hard links). Returns
    ``False`` only when a peer holds the claim. Holding it excludes every other
    claimant until our rename publishes the value (and removes the claim), and
    ``path`` is re-read under the claim, so a process that decided before a
    peer's value landed backs off instead of overwriting a value peers may
    already have returned. A failure removes only the claim we created.
    """
    claim = _claim_path(path)
    try:
        fd = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        return False
    published = False
    try:
        try:
            if _read(path) != ("" if replace_empty else None):
                # 相亲的值在我们索赔之前就已经落地(或名称已更改)了。
                return True
            if replace_empty:
                logger.warning("Replacing the empty secret file %s left by an interrupted creation", path)
            _write_all(fd, generate().encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(claim, path)
        published = True
        return True
    finally:
        if not published:
            # 放弃我们未公布的主张是最佳的:这
            # 里的失败不能取代中止出版的错误。
            cleanup_failed_atomic_write(claim)
