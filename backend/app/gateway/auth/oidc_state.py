"""OIDC state management via signed HttpOnly cookies.

Stores OIDC state, nonce, and PKCE verifier in a short-lived signed cookie
instead of server-side storage. This keeps the implementation stateless and
compatible with multi-worker deployments without Redis.
"""

from __future__ import annotations

import hmac
import secrets
import time

import jwt
from fastapi import Request, Response
from pydantic import BaseModel, Field, ValidationError

from app.gateway.auth.config import get_auth_config
from app.gateway.csrf_middleware import secure_cookie_required

OIDC_STATE_COOKIE_PREFIX = "sc_oidc_state_"
# 兼容旧 Cookie 名称。签名上下文变更前已发起的登录需重新发起。
_LEGACY_STATE_COOKIE_PREFIX = "df_oidc_state_"
OIDC_STATE_MAX_AGE = 300  # 单点登录回调有效期为五分钟。
OIDC_STATE_BYTES = 32
OIDC_NONCE_BYTES = 16
OIDC_CODE_VERIFIER_BYTES = 32


class OIDCStatePayload(BaseModel):
    """Payload stored inside the signed OIDC state cookie."""

    provider: str = Field(description="OIDC provider ID (must match the state cookie)")  # noqa: E501
    state: str = Field(description="Cryptographically random state value — compared in constant time with the query param")  # noqa: E501
    nonce: str | None = Field(default=None, description="OIDC nonce, verified against the ID token nonce claim")
    code_verifier: str | None = Field(default=None, description="PKCE code verifier, sent during token exchange")
    next_path: str = Field(default="/workspace", description="Redirect target after successful auth")
    remember_me: bool = Field(default=True, description="Whether the resulting SinopharmClaw session should be persistent")
    issued_at: float = Field(default_factory=time.time, description="Unix timestamp of cookie creation")


def _state_key() -> bytes:
    """按用途派生回调专用签名密钥。轮换主密钥时，旧回调和登录会话同时失效。"""
    root = get_auth_config().jwt_secret.encode("utf-8")
    return hmac.digest(root, b"SinopharmClaw/oidc-state/v1", "sha256")


def _sign_state_payload(payload: OIDCStatePayload) -> str:
    """状态只用于本次登录回调，与会话令牌使用不同的签名密钥。"""
    secret = _state_key()
    return jwt.encode(payload.model_dump(), secret, algorithm="HS256")


def _verify_state_signed(signed: str, max_age: int = OIDC_STATE_MAX_AGE) -> OIDCStatePayload | None:
    """Verify a signed state payload and return it, or None if invalid/expired."""
    secret = _state_key()
    try:
        decoded = jwt.decode(signed, secret, algorithms=["HS256"])
        payload = OIDCStatePayload(**decoded)
        # 允许不同实例的时钟有少量偏差，拒绝异常的未来时间或非有限时间。
        if not -30 <= time.time() - payload.issued_at <= max_age:
            return None
        return payload
    except (jwt.PyJWTError, ValidationError):
        # 无法核实来源或结构时交由登录回调拒绝本次请求。
        return None


def generate_oidc_state() -> str:
    """Generate a cryptographically random state string."""
    return secrets.token_urlsafe(OIDC_STATE_BYTES)


def generate_nonce() -> str:
    """Generate a cryptographically random nonce for ID token validation."""
    return secrets.token_urlsafe(OIDC_NONCE_BYTES)


def generate_code_verifier() -> str:
    """Generate a PKCE code verifier (plain random string)."""
    return secrets.token_urlsafe(OIDC_CODE_VERIFIER_BYTES)


def compute_code_challenge(verifier: str) -> str:
    """Compute the S256 PKCE code challenge from a verifier."""
    import hashlib

    return _base64url_encode(hashlib.sha256(verifier.encode("ascii")).digest())


def _base64url_encode(data: bytes) -> str:
    """Base64url-encode without padding, as required by RFC 7636 and OIDC."""
    import base64

    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _cookie_name(provider: str) -> str:
    return f"{OIDC_STATE_COOKIE_PREFIX}{provider}"


def set_state_cookie(response: Response, request: Request, payload: OIDCStatePayload) -> None:
    """Set the signed OIDC state cookie on the response."""
    signed = _sign_state_payload(payload)
    is_https = secure_cookie_required(request)
    response.set_cookie(
        key=_cookie_name(payload.provider),
        value=signed,
        httponly=True,
        secure=is_https,
        samesite="lax",
        max_age=OIDC_STATE_MAX_AGE,
        path=f"/api/v1/auth/callback/{payload.provider}",
    )


def get_state_cookie(request: Request, provider: str) -> OIDCStatePayload | None:
    """Read and verify the signed OIDC state cookie for the given provider."""
    signed = request.cookies.get(_cookie_name(provider), request.cookies.get(_LEGACY_STATE_COOKIE_PREFIX + provider))
    if not signed:
        return None
    return _verify_state_signed(signed)


def delete_state_cookie(response: Response, request: Request, provider: str) -> None:
    """Delete the OIDC state cookie."""
    is_https = secure_cookie_required(request)
    names = [_cookie_name(provider)]
    legacy = _LEGACY_STATE_COOKIE_PREFIX + provider
    if legacy in request.cookies:
        names.append(legacy)
    for name in names:
        response.delete_cookie(key=name, secure=is_https, httponly=True, samesite="lax", path=f"/api/v1/auth/callback/{provider}")
