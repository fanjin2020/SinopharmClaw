"""User Pydantic models for authentication."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, EmailStr, Field


def _utc_now() -> datetime:
    """Return current UTC time (timezone-aware)."""
    return datetime.now(UTC)


class User(BaseModel):
    """Internal user representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID = Field(default_factory=uuid4, description="Primary key")
    email: EmailStr = Field(..., description="Unique email address")
    password_hash: str | None = Field(None, description="bcrypt hash, nullable for OAuth users")
    # 目的的平面字符串: DB 列是字符串( 16) 和 RBAC
    # 提供方接受任意配置的角色名( Y)RFC #4063
    # 空白2 — 自定义角色必须指定给认证的用户。 “
    # admin” / “ user” 仍然是内置的。 管理角色任务
    # API 校验与该值相对应的任何其他值提供方已配置角色。
    system_role: str = Field(default="user", min_length=1)
    created_at: datetime = Field(default_factory=_utc_now)

    # OAuth 链接(可选)
    oauth_provider: str | None = Field(None, description="e.g. 'github', 'google'")
    oauth_id: str | None = Field(None, description="User ID from OAuth provider")

    # 授权生命周期
    needs_setup: bool = Field(default=False, description="True when a reset account must complete setup")
    token_version: int = Field(default=0, description="Incremented on password change to invalidate old JWTs")
    # 账户生命周期 RFC #4063/#3462相隔
    # 3:每个认证面都拒绝一个已停用账户。保留行凭据，角色
    # OAuth 链接，这样重新启用恢复被暂停的内容。
    disabled: bool = Field(default=False)


class UserResponse(BaseModel):
    """Response model for user info endpoint."""

    id: str
    email: str
    system_role: str = Field(..., min_length=1)
    disabled: bool = False
    needs_setup: bool = False
    oauth_provider: str | None = Field(None, description="OAuth/SSO provider ID if the user logged in via SSO (e.g. 'keycloak')")
    permissions: list[str] | None = Field(
        None,
        description=("Effective route permissions granted to this credential (RFC #4063 Phase 4). Only GET /api/v1/auth/me resolves them; credential-creation responses leave it None."),
    )
