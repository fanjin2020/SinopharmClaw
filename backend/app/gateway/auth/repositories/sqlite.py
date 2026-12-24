"""SQLAlchemy-backed UserRepository implementation.

Uses the shared async session factory from
``sinopharm.persistence.engine`` — the ``users`` table lives in the
same database as ``threads_meta``, ``runs``, ``run_events``, and
``feedback``.

Constructor takes the session factory directly (same pattern as the
other four repositories in ``sinopharm.persistence.*``). Callers
construct this after ``init_engine_from_config()`` has run.
"""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from datetime import UTC
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import LastActiveAdminError, LastAdminRemainsError, UserNotFoundError, UserRepository
from sinopharm.persistence.user.model import OAUTH_IDENTITY_INDEX_NAME, UserRow

# ``email`` 是 ``mapped_column(unique=True, index=True)``,
# SQLAlchemy(和0001_碱)实现为单 UNIQUE INDEX
# ——而不是一个命名 UNIQUE 的制约——所以一个Postgres重复了这里的索引名称。
_EMAIL_UNIQUE_INDEX_NAME = "ix_users_email"


def _driver_constraint_name(exc: IntegrityError) -> str | None:
    """The violated constraint's name from the driver exception, or ``None``
    when the driver does not expose one.

    ``exc.orig`` is NOT the raw driver error. SQLAlchemy's asyncpg dialect
    re-raises a plain ``AsyncAdapt_asyncpg_dbapi.IntegrityError`` built from a
    rendered string and carrying only ``pgcode``/``sqlstate``
    (``sqlalchemy/dialects/postgresql/asyncpg.py::_handle_exception``); the
    real ``asyncpg.UniqueViolationError`` — the one with ``constraint_name`` —
    survives as ``exc.orig.__cause__`` (``raise translated_error from error``).
    aiosqlite exposes no constraint name at all. Check the wrapper, then its
    cause.
    """
    for obj in (exc.orig, getattr(exc.orig, "__cause__", None)):
        name = getattr(obj, "constraint_name", None)
        if name:
            return str(name)
    return None


def _is_oauth_identity_violation(exc: IntegrityError) -> bool:
    """Distinguish the ``idx_users_oauth_identity`` (oauth_provider, oauth_id)
    unique-index violation from any OTHER ``IntegrityError`` reaching this
    commit (a duplicate primary key, or a duplicate-email race that slipped
    past the pre-check above).

    Never uses the SQLAlchemy wrapper's ``str(exc)``: it embeds the full
    failed INSERT statement, whose column list names
    ``oauth_provider``/``oauth_id`` on every call regardless of which
    constraint fired, so a substring check on it misclassifies every
    commit-time ``IntegrityError`` on this table as an OAuth conflict
    (reproduced on SQLite: a duplicate ``id`` raised "OAuth account already
    linked: None/None").

    Postgres: match :data:`OAUTH_IDENTITY_INDEX_NAME` against the driver
    constraint name (see :func:`_driver_constraint_name`). SQLite: no
    structured name, only a message naming the columns (``"UNIQUE constraint
    failed: users.oauth_provider, users.oauth_id"``) — require BOTH oauth
    column names, not a bare "oauth" substring.
    """
    name = _driver_constraint_name(exc)
    if name is not None:
        return name == OAUTH_IDENTITY_INDEX_NAME
    message = str(exc.orig).lower()
    return "oauth_provider" in message and "oauth_id" in message


def _is_email_violation(exc: IntegrityError) -> bool:
    """True when ``exc`` is the ``ix_users_email`` uniqueness violation, using
    the same driver-exception inspection as
    :func:`_is_oauth_identity_violation` (never ``str(exc)``, whose INSERT text
    names every column)."""
    name = _driver_constraint_name(exc)
    if name is not None:
        return name == _EMAIL_UNIQUE_INDEX_NAME
    return "users.email" in str(exc.orig).lower()


def _is_uniqueness_violation(exc: IntegrityError) -> bool:
    """True for a unique-index / primary-key violation specifically, as
    opposed to a NOT NULL / CHECK / foreign-key ``IntegrityError`` on the same
    INSERT -- only the former means "a user like this already exists"."""
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate is not None:
        return sqlstate == "23505"  # unique_violation
    message = str(exc.orig).lower()
    return "unique constraint failed" in message or "primary key constraint failed" in message


def _violated_constraint(exc: IntegrityError) -> str | None:
    """Best-effort name of the constraint behind ``exc``, for a diagnostic that
    does not pin an unattributed violation on a specific column. Uses the
    driver constraint name where available, else the column(s) SQLite names in
    its message (``"UNIQUE constraint failed: users.id"``)."""
    name = _driver_constraint_name(exc)
    if name:
        return name
    marker = "constraint failed: "
    message = str(exc.orig)
    if marker in message:
        return message.split(marker, 1)[1].splitlines()[0].strip() or None
    return None


def _normalize_email(email: str) -> str:
    """Canonicalise an email address for storage and lookup.

    An email identifies exactly one account regardless of the case the client
    sends. The two write paths would otherwise disagree: local registration
    normalises through ``EmailStr``, which lowercases only the *domain* and
    keeps the local-part case (``Victim@X.COM`` -> ``Victim@x.com``), while OIDC
    provisioning lowercases the whole address (``-> victim@x.com``). Combined
    with the previous case-sensitive lookup, ``Victim@x.com`` and
    ``victim@x.com`` resolved to two separate rows, defeating the invariant
    that a local account blocks an SSO login on the same email.

    Canonicalising to lowercase at every write site and matching
    case-insensitively on read closes that gap for new accounts while letting
    existing mixed-case rows keep resolving, without a destructive bulk rewrite.
    """
    return email.lower()


# 固定的63位密钥用于 pg_advisory_xact_lock (
# bigint);范围为第一admin索赔，而不会与数据库中其他咨询锁用户相冲突。
_FIRST_ADMIN_LOCK_KEY = int.from_bytes(hashlib.sha256(b"deerflow:auth:first-admin-claim").digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF
_ROLE_MUTATION_LOCK_KEY = int.from_bytes(hashlib.sha256(b"deerflow:auth:role-mutation").digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF


class SQLiteUserRepository(UserRepository):
    """Async user repository backed by the shared SQLAlchemy engine."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """让管理接口复用仓储的数据库连接配置，事务仍由调用者统一管理。"""
        return self._sf

    # 转换器

    @staticmethod
    def _row_to_user(row: UserRow) -> User:
        return User(
            id=UUID(row.id),
            email=row.email,
            password_hash=row.password_hash,
            system_role=row.system_role,
            # SQLite 在读取时会丢失tzinfo;再接
            # 取 UTC,因此下游代码可以可靠地比较时间戳。
            created_at=row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC),
            oauth_provider=row.oauth_provider,
            oauth_id=row.oauth_id,
            needs_setup=row.needs_setup,
            token_version=row.token_version,
            disabled=row.disabled,
        )

    @staticmethod
    def _user_to_row(user: User) -> UserRow:
        return UserRow(
            id=str(user.id),
            email=user.email,
            password_hash=user.password_hash,
            system_role=user.system_role,
            created_at=user.created_at,
            oauth_provider=user.oauth_provider,
            oauth_id=user.oauth_id,
            needs_setup=user.needs_setup,
            token_version=user.token_version,
            disabled=user.disabled,
        )

    # ── CRUD ──────────────────────────────────────────────────────────

    async def create_user(self, user: User) -> User:
        """Insert a new user. Raises ``ValueError`` on any uniqueness
        violation -- duplicate email, a duplicate (provider, oauth_id) pair
        for an OAuth-linked account, or a duplicate id -- with a message
        naming the specific conflict. Other ``IntegrityError``\\ s (NOT NULL,
        CHECK, foreign key) propagate unchanged.

        The email is canonicalised to lowercase before insert so the existing
        unique constraint enforces case-insensitive uniqueness for new rows and
        the returned ``User`` reflects the stored form.
        """
        async with self._sf() as session:
            await self._insert_user(session, user)
            await session.commit()
        return user

    async def _insert_user(self, session: AsyncSession, user: User) -> User:
        """Pre-check the email and flush *user*; the caller owns the transaction.

        Shared by :meth:`create_user` and :meth:`create_first_admin` so both
        report the same uniqueness conflicts as ``ValueError``.
        """
        user.email = _normalize_email(user.email)
        row = self._user_to_row(user)
        # 唯一约束区分大小写，先检查旧账号中仅大小写不同的邮箱。
        existing = select(UserRow.id).where(func.lower(UserRow.email) == user.email).limit(1)
        if await session.scalar(existing) is not None:
            raise ValueError(f"Email already registered: {user.email}")
        session.add(row)
        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            # 并发注册仍可能触发唯一约束。按实际冲突字段区分邮箱和外部身份。
            if _is_oauth_identity_violation(exc):
                raise ValueError(f"OAuth account already linked: {user.oauth_provider}/{user.oauth_id}") from exc
            if _is_email_violation(exc):
                # 重复的地址， 已经通过预检查:
                # 同一电子邮件同时插入。 Name
                raise ValueError(f"Email already registered: {user.email}") from exc
            if _is_uniqueness_violation(exc):
                # 其他一些独特的索引/ 主键( 在实践中是重
                # 复的 id)。 “ 已经存在 ” 符合，
                # 但不要把它装扮成电子邮件冲突， 地址不是
                # registered.
                constraint = _violated_constraint(exc)
                raise ValueError(f"User already exists (constraint: {constraint})" if constraint else "User already exists") from exc
            # A NOT NULL / CHECK /外用钥匙
            # IntegrityError 不是一个"用户已经存在"的条件，也不是
            # 这种方法 ValueError 合同的一部分——让它传播。
            raise
        return user

    @staticmethod
    async def _serialize_first_admin_claim(session: AsyncSession) -> None:
        """Serialize concurrent first-admin claims before the count is read.

        SQLite takes the database write lock up front (``BEGIN IMMEDIATE``),
        the idiom the project repositories use for read-then-write
        transactions. Postgres has no row to lock — the table is empty on a
        first boot — so it takes a transaction-scoped advisory lock on a
        fixed key, the way the channel OAuth scope cap does.

        A dialect with neither strategy raises: this is the point that makes
        :meth:`create_first_admin` atomic, and falling through would leave a
        plain check-then-act that lets two first-boot requests both create an
        admin. The engine builds only these two dialects today, so the raise
        is a guard for a future backend, not a reachable path.
        """
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            await session.execute(text("BEGIN IMMEDIATE"))
        elif dialect == "postgresql":
            await session.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": _FIRST_ADMIN_LOCK_KEY})
        else:
            raise RuntimeError(f"Cannot serialize the first-admin claim: no locking strategy for SQL dialect {dialect!r}")

    async def create_first_admin(self, user: User) -> User | None:
        """Insert *user* as the first admin, or return None if one already exists.

        The admin count and the insert share one transaction and writers are
        serialized first, so two concurrent first-boot requests cannot both
        read an empty system and both create an admin. ``None`` means the
        claim was lost — the caller reports "already initialized" — and the
        uniqueness conflicts of :meth:`create_user` still raise ``ValueError``.
        """
        async with self._sf() as session:
            await self._serialize_first_admin_claim(session)
            admin_count = await session.scalar(select(func.count()).select_from(UserRow).where(UserRow.system_role == "admin"))
            if admin_count:
                return None
            await self._insert_user(session, user)
            await session.commit()
        return user

    async def get_user_by_id(self, user_id: str) -> User | None:
        async with self._sf() as session:
            row = await session.get(UserRow, user_id)
            return self._row_to_user(row) if row is not None else None

    async def get_user_by_email(self, email: str) -> User | None:
        # 大小写不敏感匹配:一个账户通过电子邮件按键，而不管调用方提供的情况(见 ``_normalize_email`` )如何 ``.first()``,定型器 ``created_at``
        # 命令解析到最老账户，而不是提出如果前缀数据库已经保留两行只因情况不同而不同，那么固定就永远不会变成遗留的重复。
        # 成对地用500. ``id`` 是次生的断接器，所以即使两
        # 行遗产共用 ``created_at``,选择仍具有决定性。
        stmt = select(UserRow).where(func.lower(UserRow.email) == _normalize_email(email)).order_by(UserRow.created_at, UserRow.id).limit(1)
        async with self._sf() as session:
            result = await session.execute(stmt)
            row = result.scalars().first()
            return self._row_to_user(row) if row is not None else None

    async def update_system_role(self, user_id: str, system_role: str) -> User:
        return await self.update_account_access(user_id, system_role=system_role, disabled=None)

    async def set_disabled(self, user_id: str, disabled: bool) -> User:
        return await self.update_account_access(user_id, system_role=None, disabled=disabled)

    async def update_account_access(self, user_id: str, *, system_role: str | None, disabled: bool | None) -> User:
        """角色、启停状态和最后一名在用管理员的校验共用一次事务。"""
        async with self._sf() as session:
            await self._serialize_account_role_mutation(session)
            row = await session.get(UserRow, user_id)
            if row is None:
                raise UserNotFoundError(f"User {user_id} no longer exists")

            demoting = system_role is not None and system_role != "admin"
            if row.system_role == "admin" and not row.disabled and (demoting or disabled):
                # 只需确认还有另一名在用管理员。已停用账号的角色变化不影响此条件。
                other_admin = select(UserRow.id).where(UserRow.id != user_id, UserRow.system_role == "admin", UserRow.disabled.is_(False))
                if not await session.scalar(select(other_admin.exists())):
                    if demoting:
                        raise LastAdminRemainsError("cannot demote the last remaining admin")
                    raise LastActiveAdminError("cannot disable the last remaining active admin")

            before = (row.system_role, row.disabled)
            if system_role is not None:
                row.system_role = system_role
            if disabled is not None:
                row.disabled = disabled
            if before != (row.system_role, row.disabled):
                from app.gateway.organization.controls import advance, audit, operator

                row.token_version += 1
                if operator.get() != "system":
                    await advance(session, "user/" + str(user_id))
                    await audit(session, "账号身份或状态变更", user_id, 原身份=before[0], 现身份=row.system_role, 停用=row.disabled)
            await session.commit()
            return self._row_to_user(row)

    @staticmethod
    async def _serialize_account_role_mutation(session: AsyncSession) -> None:
        """Serialize role mutations before the admin count is read.

        Distinct lock key from the first-admin claim: different invariant,
        so no cross-coupling — but the same dialect strategy (see
        ``_serialize_first_admin_claim``). A dialect with neither strategy
        raises rather than silently falling back to check-then-act.
        """
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            await session.execute(text("BEGIN IMMEDIATE"))
        elif dialect == "postgresql":
            await session.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": _ROLE_MUTATION_LOCK_KEY})
        else:
            raise RuntimeError(f"no role-mutation serialization strategy for dialect {dialect!r}")

    async def update_user(self, user: User) -> User:
        async with self._sf() as session:
            row = await session.get(UserRow, str(user.id))
            if row is None:
                # 无法同时删除: 调用方 reset_admin, 密码更改处理器 _ensure_admin_user 都在此呼叫之前将用户接来， 因此这里缺一行表示行在我们下面消失了。
                # 静静的成功让调用方登录“ 密码重置 ”
                # 已不存在的行。
                raise UserNotFoundError(f"User {user.id} no longer exists")
            # 将邮件在实际更改时才进行修改，将大小写不敏感地与存储
            # 值进行比较，然后将恒定值反射回返回的对象。重写一个
            # *未更改的* 遗留的混合式邮件 —— e.g。 仅更
            # 新一个前缀 ``Victim@x.com`` 行的
            # 密码， 而一个小写 ``victim@x.com``
            # 也存在行——会将它重写到另一行的独有电子邮件并加高 IntegrityError,
            # 在更改-password / 重设-admin路径上以
            # 500为一面来显示它，但不能捕捉到。 guarding to the
            # *raw * survey value ``canonical!= row.email``
            # ) 是不够的: 混合式的行的犬形仍然与其不同。
            # 拥有存储的外壳，所以它无论如何都会重写并碰撞。真正的
            # 变化仍然正常，因此独特的限制会不断强制对更新的行执行
            # 不敏感大小写的独特性。 get_user_by_email
            # 已经以不敏感的方式解决了遗留的混合大小写行。
            canonical_email = _normalize_email(user.email)
            if canonical_email != _normalize_email(row.email):
                row.email = canonical_email
            user.email = row.email
            row.password_hash = user.password_hash
            # 故意的字段范围(审查 P1:证书/被标注写作
            # 绝不会触碰角色——一个密码更改持有一个已标定
            # 的账户快照，决不能恢复一个同时被撤销的角色。
            # 角色变化经历 update_system_role,
            # 同样从未触及凭据。
            user.system_role = row.system_role
            # 已禁用是账户-生命周期状态:只有
            # set_disabled 写出(与角色列相同的字段范围)。
            user.disabled = row.disabled
            row.oauth_provider = user.oauth_provider
            row.oauth_id = user.oauth_id
            row.needs_setup = user.needs_setup
            row.token_version = user.token_version
            await session.commit()
        return user

    async def count_users(self) -> int:
        stmt = select(func.count()).select_from(UserRow)
        async with self._sf() as session:
            return await session.scalar(stmt) or 0

    async def list_user_ids(self) -> list[str]:
        stmt = select(UserRow.id).order_by(UserRow.created_at, UserRow.id)
        async with self._sf() as session:
            result = await session.scalars(stmt)
            return list(result)

    @asynccontextmanager
    async def account_transaction(self):
        """开户、管理员变更和删除按同一顺序加锁，避免检查与写入之间交叉变更。"""
        async with self._sf.begin() as session:
            await self._serialize_account_role_mutation(session)
            yield session

    async def create_with_assignment(self, user: User, assignment, manager: str | None) -> None:
        """任一绑定失败即回滚账号、员工关系、角色与审计记录。"""
        from app.gateway.organization.accounts import bind_employee
        from app.gateway.organization.management import check_assignment

        async with self.account_transaction() as session:
            await check_assignment(session, manager, assignment)
            await self._insert_user(session, user)
            from app.gateway.auth.repositories.base import AssignmentError

            try:
                await bind_employee(session, str(user.id), assignment, creating=True)
            except ValueError as exc:
                raise AssignmentError(str(exc)) from exc

    async def list_admin_page(self, manager: str | None, company: str, offset: int, limit: int) -> list[User]:
        from app.gateway.organization.accounts import page_users

        ids = page_users(manager, company, offset, limit)
        stmt = select(UserRow).where(UserRow.id.in_(ids.subquery().select())).order_by(UserRow.created_at, UserRow.id)
        async with self._sf() as session:
            return [self._row_to_user(row) for row in await session.scalars(stmt)]

    async def list_users(self) -> list[User]:
        stmt = select(UserRow).order_by(UserRow.created_at, UserRow.id)
        async with self._sf() as session:
            result = await session.scalars(stmt)
            return [self._row_to_user(row) for row in result]

    async def count_admin_users(self) -> int:
        stmt = select(func.count()).select_from(UserRow).where(UserRow.system_role == "admin")
        async with self._sf() as session:
            return await session.scalar(stmt) or 0

    async def get_user_by_oauth(self, provider: str, oauth_id: str) -> User | None:
        stmt = select(UserRow).where(UserRow.oauth_provider == provider, UserRow.oauth_id == oauth_id)
        async with self._sf() as session:
            result = await session.execute(stmt)
            row = result.scalar_one_or_none()
            return self._row_to_user(row) if row is not None else None
