"""Personal Access Token (PAT) credentials for programmatic API access.

Tokens are ``dfp_`` + base62(32 CSPRNG bytes), shown exactly once in the
create response and persisted only as a SHA-256 digest. Validation is a
digest-indexed lookup plus a constant-time re-comparison, with a single
generic failure surface so a 401 never reveals which check failed.

v1 scopes are exactly the route-permission strings owned by
``app.gateway.authz`` — a PAT can only narrow its owning user's
permissions, never widen them.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import re
import secrets
from typing import Any

PAT_TOKEN_PREFIX = "dfp_"
PAT_RANDOM_BYTES = 32
# 最佳效果 ``last_used_at`` 的写作每件信
# 使被节制，所以高容量自动化不会将每个请求变成数据库写作。
PAT_LAST_USED_WRITE_INTERVAL_SECONDS = 300.0

PAT_ALLOWED_SCOPES: frozenset[str] = frozenset(
    {
        "threads:read",
        "threads:write",
        "threads:delete",
        "runs:create",
        "runs:read",
        "runs:cancel",
        "projects:read",
        "projects:write",
        "projects:delete",
    }
)

# 故意的 NOT 内 PAT_ALLOWED_SCOPES: 路由权限 "
# 记忆:已读),"记忆: write,"(写作).智能体:已读),以及“智
# 能体:write"存在于authz(他们守护内存/代理路由器)中，但
# PAT只停留在线程/运行的生命周期上—— _PAT_ROUTE_RULES
# 默认识别内存/代理路由 PAT 呼叫者，无论范围，所以承认这些范围不会
# 开放给 PATs 是必须改变所有三种产品的决定:这一
# 套_PAT_ROUTE_RULES和 API 文件。

PAT_MAX_NAME_LENGTH = 128

# 默认-密度路由边界 PAT 调用者#5041 复议 P1 -1):
# AuthMiddleware 范围相接的路由仅限制可查询的路由
# ``request.state.auth.permissions``
# ``@require_permission`` 认证的变异路由，没有该
# 路由的——记忆删除，智能体创建，证书切换，通道配置——否则会接受一个
# PAT 持有一单读范围。 一条路线只有在此处明确列出时
# 才能被 PAT 到达，并且只能与线程/运行的生命周期
# 一起v1范围支配。其他一切都回答403,无论范围如何。
_PAT_ROUTE_RULES: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = (
    (frozenset({"POST"}), re.compile(r"^/api/threads$")),
    (frozenset({"POST"}), re.compile(r"^/api/threads/search$")),
    (frozenset({"GET", "PATCH", "DELETE"}), re.compile(r"^/api/threads/[^/]+$")),
    (frozenset({"GET", "PUT", "DELETE"}), re.compile(r"^/api/threads/[^/]+/goal$")),
    (frozenset({"GET", "POST"}), re.compile(r"^/api/threads/[^/]+/state$")),
    (frozenset({"POST"}), re.compile(r"^/api/threads/[^/]+/(compact|history|branches)$")),
    (frozenset({"POST"}), re.compile(r"^/api/threads/[^/]+/move$")),
    # 子树项目: 与线程/ 运行规则相同的被列举的- 不死法精确度 —
    # 只有项目路由器执行的方法被允许， 因此在明确列出之前， 未来的项目
    # 路径会被默认拒绝。 范围缩小( 项目: read- write-
    # deleate and 会话: write for moving)
    # 继续由 ``@require_permission`` 执行。
    (frozenset({"GET", "POST"}), re.compile(r"^/api/projects$")),
    # ``/config`` 是一字形的收集路线，而不是项目id
    # ——明确被钉住，所以其接纳从来不取决于下面的regex项目。
    (frozenset({"GET"}), re.compile(r"^/api/projects/config$")),
    (frozenset({"GET", "PATCH", "DELETE"}), re.compile(r"^/api/projects/[^/]+$")),
    (frozenset({"POST"}), re.compile(r"^/api/projects/[^/]+/(archive|restore)$")),
    (frozenset({"GET"}), re.compile(r"^/api/projects/[^/]+/threads$")),
    # 项目文件架(第二阶段B节):按已执行的路线
    # 列出——项目收集、内容和垃圾上的清单/上载。
    (frozenset({"GET", "POST"}), re.compile(r"^/api/projects/[^/]+/documents$")),
    (frozenset({"GET"}), re.compile(r"^/api/projects/[^/]+/documents/[^/]+/content$")),
    (frozenset({"DELETE"}), re.compile(r"^/api/projects/[^/]+/documents/[^/]+$")),
    # 促销和对话文件视图(第二阶段 C):保存 a
    # 会话文件到书架，将书架文档附加到会话，并只读
    # 成员行脚文件汇总。 范围缩小( 项目: write
    # +) 会话: 读取/写作装饰) 保留执行
    # ``@require_permission``.
    (frozenset({"POST"}), re.compile(r"^/api/projects/[^/]+/documents/from-thread$")),
    (frozenset({"POST"}), re.compile(r"^/api/projects/[^/]+/documents/[^/]+/attach-to-thread/[^/]+$")),
    (frozenset({"GET"}), re.compile(r"^/api/projects/[^/]+/thread-files$")),
    # 垃圾等级(第2阶段: D): 垃圾列表、恢复、每份文件清理
    # 和空垃圾 —— 按已执行的路径列出， 相同的不死方法精确度。
    # 缩小范围( 项目: read-write-%delete)
    # 继续由 ``@require_permission``.
    (frozenset({"GET"}), re.compile(r"^/api/trash/documents$")),
    (frozenset({"POST"}), re.compile(r"^/api/trash/documents/[^/]+/(restore|purge)$")),
    (frozenset({"POST"}), re.compile(r"^/api/trash/purge$")),
    # 运行子树: 列出每个已执行的子路由而不是一个
    # ``runs(/.*)?`` 通配符， 因此在 /runs 下添加的路
    # 径会被默认为默认， 直到明确列出为止—— 相同的不死方法 —
    # — 会话收藏规则执行的精确度。 ``{run_id}``
    # 位值必然匹配任意的片段。 POST - 只有收藏端点共享。
    # 深度(流、等、再生、编辑再生)被排除在 GET
    # 运行码规则之外，因此没有未执行的方法是事先授权的。
    (frozenset({"GET", "POST"}), re.compile(r"^/api/threads/[^/]+/runs$")),
    (
        frozenset({"POST"}),
        re.compile(r"^/api/threads/[^/]+/runs/(stream|wait|regenerate/prepare|edit-regenerate/prepare)$"),
    ),
    (
        frozenset({"GET"}),
        re.compile(r"^/api/threads/[^/]+/runs/(?!stream$|wait$|regenerate$|edit-regenerate$)[^/]+$"),
    ),
    (frozenset({"POST"}), re.compile(r"^/api/threads/[^/]+/runs/[^/]+/cancel$")),
    (
        frozenset({"GET"}),
        re.compile(r"^/api/threads/[^/]+/runs/[^/]+/(join|messages|events|workspace-changes)$"),
    ),
    (frozenset({"GET", "POST"}), re.compile(r"^/api/threads/[^/]+/runs/[^/]+/artifacts/archive$")),
    (frozenset({"GET", "POST"}), re.compile(r"^/api/threads/[^/]+/runs/[^/]+/stream$")),
    (frozenset({"POST"}), re.compile(r"^/api/runs/(stream|wait)$")),
    (frozenset({"GET"}), re.compile(r"^/api/runs/[^/]+/(messages|feedback)$")),
)

_BASE62_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def is_pat_allowed_route(method: str, path: str) -> bool:
    """Return whether the PAT route policy admits *method* + *path*.

    Trailing slashes are normalized away so the mounted route and its
    redirect-style twin resolve identically.
    """
    normalized = path.rstrip("/") or "/"
    return any(method in methods and pattern.match(normalized) for methods, pattern in _PAT_ROUTE_RULES)


@functools.cache
def _base62_width(byte_length: int) -> int:
    """Digits sufficient for any *byte_length*-byte value (exact integer math)."""
    width = 1
    limit = 1 << (8 * byte_length)
    while 62**width < limit:
        width += 1
    return width


def _base62(data: bytes) -> str:
    """Fixed-width big-endian base62 of *data*, ``0``-padded on the left.

    ``int.from_bytes`` discards leading zero bytes, so an unpadded encoding
    would be variable-length (and empty for all-zero input) — any draw below
    62**39 would have produced a shorter-than-expected token. The fixed width
    keeps every token body exactly ``_base62_width(len(data))`` characters
    and makes the format test deterministic.
    """
    value = int.from_bytes(data, "big")
    digits: list[str] = []
    while value:
        value, remainder = divmod(value, 62)
        digits.append(_BASE62_ALPHABET[remainder])
    body = "".join(reversed(digits))
    return body.rjust(_base62_width(len(data)), "0")


def generate_pat_token() -> str:
    """Generate a show-once raw token: ``dfp_`` + base62(CSPRNG bytes)."""
    return PAT_TOKEN_PREFIX + _base62(secrets.token_bytes(PAT_RANDOM_BYTES))


def pat_token_digest(token: str) -> str:
    """Return the hex SHA-256 digest persisted for *token*."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def digest_matches(stored_digest: str | None, token: str) -> bool:
    """Constant-time comparison of *token* against a stored digest."""
    if not isinstance(stored_digest, str) or not stored_digest:
        return False
    return hmac.compare_digest(stored_digest, pat_token_digest(token))


def extract_bearer_token(authorization: str | None) -> str | None:
    """Return the Bearer credential from an Authorization header value.

    ``None`` means the request carries no Authorization header at all, so the
    caller should fall through to the session-cookie path. Any other unusable
    value (non-Bearer scheme, empty credential) returns ``""`` so callers
    treat it as an invalid credential rather than an absent one.
    """
    if authorization is None:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


async def authenticate_pat(app: Any, authorization: str | None) -> tuple[Any, frozenset[str]]:
    """Validate the Bearer credential and resolve its owning user.

    Returns ``(user, scopes)``. Every token-verdict failure mode — malformed
    token, unknown/revoked/expired token, PAT store not configured, missing
    owning user — raises the same generic 401 so responses cannot serve as an
    oracle on which check failed. Infrastructure errors (store I/O failures)
    propagate and fail closed; they are not part of the token verdict.
    """
    from fastapi import HTTPException

    token = extract_bearer_token(authorization)
    if not token or not token.startswith(PAT_TOKEN_PREFIX):
        raise HTTPException(status_code=401, detail="Invalid token")
    pat_repo = getattr(app.state, "pat_repo", None)
    if pat_repo is None:
        raise HTTPException(status_code=401, detail="Invalid token")
    record = await pat_repo.get_active_by_digest(pat_token_digest(token))
    if record is None or not digest_matches(record.get("token_digest"), token):
        raise HTTPException(status_code=401, detail="Invalid token")
    from app.gateway.deps import get_local_provider

    user = await get_local_provider().get_user(str(record["user_id"]))
    if user is None:
        # 拥有的用户被删除或变得无法解决。即使其
        # 行存续(删除用户取消其PAT,而不需
        # 要一个 FK 级联),该指使还是死了。
        raise HTTPException(status_code=401, detail="Invalid token")
    if getattr(user, "disabled", False):
        # 运算器-残疾账户#3462相差3:在账户被
        # 暂停时，该符号在磁盘上仍然有效但解决不了任何
        # 问题。同名通称401使判断不能充当甲骨文。
        raise HTTPException(status_code=401, detail="Invalid token")
    await pat_repo.touch_last_used(str(record["id"]))
    return user, frozenset(record.get("scopes") or ())


def validate_scopes(scopes: list[str]) -> list[str]:
    """Validate a creation-time scope list; returns the deduplicated order."""
    unknown = sorted(set(scopes) - PAT_ALLOWED_SCOPES)
    if unknown:
        raise ValueError(f"Unknown PAT scopes: {', '.join(unknown)}")
    deduplicated = sorted(set(scopes))
    if not deduplicated:
        raise ValueError("A PAT must request at least one scope")
    return deduplicated
