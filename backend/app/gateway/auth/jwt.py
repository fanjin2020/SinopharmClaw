"""JWT token creation and verification."""

from datetime import UTC, datetime, timedelta

import jwt
from pydantic import BaseModel, ValidationError

from app.gateway.auth.config import get_auth_config
from app.gateway.auth.errors import TokenError


class TokenPayload(BaseModel):
    """JWT token payload."""

    sub: str  # user_id
    exp: datetime
    iat: datetime | None = None
    login_ip: str | None = None
    ver: int = 0  # token_version ——必须相配 User.token_version.


def create_access_token(user_id: str, expires_delta: timedelta | None = None, token_version: int = 0, *, login_ip: str | None = None) -> str:
    """Create a JWT access token.

    Args:
        user_id: The user's UUID as string
        expires_delta: Optional custom expiry, defaults to 7 days
        token_version: User's current token_version for invalidation

    Returns:
        Encoded JWT string
    """
    config = get_auth_config()
    expiry = expires_delta or timedelta(days=config.token_expiry_days)

    now = datetime.now(UTC)
    payload = {"sub": user_id, "exp": now + expiry, "iat": now, "ver": token_version}
    if login_ip:
        from ipaddress import ip_address

        try:
            payload["login_ip"] = str(ip_address(login_ip))
        except ValueError:
            pass
    return jwt.encode(payload, config.jwt_secret, algorithm="HS256")


def decode_token(token: str) -> TokenPayload | TokenError:
    """Decode and validate a JWT token.

    Returns:
        TokenPayload if valid, or a specific TokenError variant.
    """
    config = get_auth_config()
    try:
        payload = jwt.decode(token, config.jwt_secret, algorithms=["HS256"])
        return TokenPayload(**payload)
    except jwt.ExpiredSignatureError:
        return TokenError.EXPIRED
    except jwt.InvalidSignatureError:
        return TokenError.INVALID_SIGNATURE
    except (jwt.PyJWTError, ValidationError):
        # 一个与错误的主张 e.g 正确签名的代号。
        # OIDC 状态饼干，它共享 jwt_secret
        # 但没有子/exp)是错的，而不是服务器错误。
        return TokenError.MALFORMED
