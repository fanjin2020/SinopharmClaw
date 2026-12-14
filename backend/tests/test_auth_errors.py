"""Tests for auth error types and typed decode_token."""

from datetime import UTC, datetime, timedelta

import jwt as pyjwt

from app.gateway.auth.config import AuthConfig, set_auth_config
from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse, TokenError
from app.gateway.auth.jwt import create_access_token, decode_token
from app.gateway.auth.oidc_state import OIDCStatePayload, _sign_state_payload, _state_key, _verify_state_signed


def test_auth_error_code_values():
    assert AuthErrorCode.INVALID_CREDENTIALS == "invalid_credentials"
    assert AuthErrorCode.TOKEN_EXPIRED == "token_expired"
    assert AuthErrorCode.NOT_AUTHENTICATED == "not_authenticated"


def test_token_error_values():
    assert TokenError.EXPIRED == "expired"
    assert TokenError.INVALID_SIGNATURE == "invalid_signature"
    assert TokenError.MALFORMED == "malformed"


def test_auth_error_response_serialization():
    err = AuthErrorResponse(
        code=AuthErrorCode.TOKEN_EXPIRED,
        message="Token has expired",
    )
    d = err.model_dump()
    assert d == {"code": "token_expired", "message": "Token has expired"}


def test_auth_error_response_from_dict():
    d = {"code": "invalid_credentials", "message": "Wrong password"}
    err = AuthErrorResponse(**d)
    assert err.code == AuthErrorCode.INVALID_CREDENTIALS


# ++ decode_token 输入故障测试 ++

_TEST_SECRET = "test-secret-for-jwt-decode-token-tests"


def _setup_config():
    set_auth_config(AuthConfig(jwt_secret=_TEST_SECRET))


def test_decode_token_returns_token_error_on_expired():
    _setup_config()
    expired_payload = {"sub": "user-1", "exp": datetime.now(UTC) - timedelta(hours=1), "iat": datetime.now(UTC)}
    token = pyjwt.encode(expired_payload, _TEST_SECRET, algorithm="HS256")
    result = decode_token(token)
    assert result == TokenError.EXPIRED


def test_decode_token_returns_token_error_on_bad_signature():
    _setup_config()
    payload = {"sub": "user-1", "exp": datetime.now(UTC) + timedelta(hours=1), "iat": datetime.now(UTC)}
    token = pyjwt.encode(payload, "wrong-secret", algorithm="HS256")
    result = decode_token(token)
    assert result == TokenError.INVALID_SIGNATURE


def test_decode_token_returns_token_error_on_malformed():
    _setup_config()
    result = decode_token("not-a-jwt")
    assert result == TokenError.MALFORMED


def test_decode_token_returns_payload_on_valid():
    _setup_config()
    token = create_access_token("user-123")
    result = decode_token(token)
    assert not isinstance(result, TokenError)
    assert result.sub == "user-123"


def test_decode_token_returns_token_error_on_signed_token_with_wrong_claims():
    _setup_config()
    # 国产饼干 OIDC 是用同一种秘密签名，但没有子/出品。
    state_payload = {"provider": "google", "state": "abc", "issued_at": 1}
    token = pyjwt.encode(state_payload, _TEST_SECRET, algorithm="HS256")

    assert decode_token(token) == TokenError.MALFORMED


def test_decode_token_prefers_expired_over_malformed():
    _setup_config()
    # jwt.decode 在 TokenPayload (**请求数据)跑出之前 ExpiredSignatureError
    # 加高(98730),所以一个既已过期又已失踪的道具 `sub` 必须不断上报 EXPIRED.
    expired_without_sub = {"provider": "x", "exp": datetime.now(UTC) - timedelta(hours=1)}
    token = pyjwt.encode(expired_without_sub, _TEST_SECRET, algorithm="HS256")
    assert decode_token(token) == TokenError.EXPIRED


def test_verify_state_signed_rejects_signed_payload_with_bad_claims():
    _setup_config()
    # 一张与我们秘密签约的饼干失踪了就要求用它来提出 ValidationError
    # 退出公共召回终点。它必须像其他任何无法使用状态一样对待。
    signed = pyjwt.encode({"not_provider": "x"}, _state_key(), algorithm="HS256")
    assert _verify_state_signed(signed) is None


def test_verify_state_signed_accepts_a_valid_state():
    _setup_config()
    now = datetime.now(UTC).timestamp()
    # 验证回调专用签名，同时确保会话签名不能替代回调签名。
    state = OIDCStatePayload(provider="google", state="abc", issued_at=now)
    assert _verify_state_signed(pyjwt.encode(state.model_dump(), _TEST_SECRET, algorithm="HS256")) is None
    signed = _sign_state_payload(state)
    payload = _verify_state_signed(signed)
    assert payload is not None
    assert payload.provider == "google"
