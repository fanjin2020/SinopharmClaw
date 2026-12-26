"""国药云智登录会话与签名配置。"""

import logging
import os
import secrets

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_SECRET_FILE = ".jwt_secret"


class AuthConfig(BaseModel):
    """JWT and auth-related configuration. Parsed once at startup.

    Note: the ``users`` table now lives in the shared persistence
    database managed by ``sinopharm.persistence.engine``. The old
    ``users_db_path`` config key has been removed — user storage is
    configured through ``config.database`` like every other table.
    """

    jwt_secret: str = Field(
        ...,
        description="Secret key for JWT signing. MUST be set via AUTH_JWT_SECRET.",
    )
    token_expiry_days: int = Field(default=7, ge=1, le=30)
    oauth_github_client_id: str | None = Field(default=None)
    oauth_github_client_secret: str | None = Field(default=None)


_auth_config: AuthConfig | None = None


def _load_or_create_secret() -> str:
    """Load persisted JWT secret from ``{base_dir}/.jwt_secret``, or generate and persist a new one.

    The file is created exclusively and read back, so processes that share the
    runtime home and cold-start together (uvicorn workers, replicas on a shared
    volume) converge on one secret instead of each keeping its own.
    """
    from sinopharm.config.paths import get_paths
    from sinopharm.config.secret_file import read_or_create_secret_file

    paths = get_paths()
    secret_file = paths.base_dir / _SECRET_FILE

    try:
        return read_or_create_secret_file(secret_file, lambda: secrets.token_urlsafe(32))
    except OSError as exc:
        raise RuntimeError(f"Failed to read or persist the JWT secret at {secret_file}. Set AUTH_JWT_SECRET explicitly or fix SINOPHARM_HOME/base directory permissions so SinopharmClaw can keep a stable auth secret.") from exc


def validate_shared_key() -> None:
    """已在进程内初始化的配置也要一致，避免扩容时继续使用本机签名密钥。"""
    value = os.environ.get("AUTH_JWT_SECRET")
    if not value or not value.strip() or (_auth_config is not None and _auth_config.jwt_secret != value):
        raise ValueError("多实例共享的 AUTH_JWT_SECRET 未配置或与当前进程配置不一致")


def get_auth_config() -> AuthConfig:
    """Get the global AuthConfig instance. Parses from env on first call."""
    global _auth_config
    if _auth_config is None:
        from dotenv import load_dotenv

        from sinopharm.env import load_selected_env_file

        if not load_selected_env_file():
            load_dotenv()
        jwt_secret = os.environ.get("AUTH_JWT_SECRET")
        if not jwt_secret or not jwt_secret.strip():
            from app.production_policy import violations

            if errors := violations(os.environ):
                raise ValueError("、".join(errors))
            # 本机持久化密钥只用于单实例，不回填环境变量冒充显式共享配置。
            jwt_secret = _load_or_create_secret()
            logger.warning(
                "⚠ AUTH_JWT_SECRET is not set — using an auto-generated secret "
                "persisted to .jwt_secret. Sessions will survive restarts. "
                "For production, add AUTH_JWT_SECRET to your dotenv file "
                "(the SINOPHARM_ENV_FILE target, or .env by default): "
                'python -c "import secrets; print(secrets.token_urlsafe(32))"'
            )
        _auth_config = AuthConfig(jwt_secret=jwt_secret)
    return _auth_config


def set_auth_config(config: AuthConfig) -> None:
    """Set the global AuthConfig instance (for testing)."""
    global _auth_config
    _auth_config = config
