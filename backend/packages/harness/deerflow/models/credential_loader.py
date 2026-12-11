"""Auto-load credentials from Claude Code CLI and Codex CLI.

Implements two credential strategies:
  1. Claude Code OAuth token from explicit env vars or an exported credentials file
     - Uses Authorization: Bearer header (NOT x-api-key)
     - Requires anthropic-beta: oauth-2025-04-20,claude-code-20250219
     - Supports $CLAUDE_CODE_OAUTH_TOKEN, $CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR, and $ANTHROPIC_AUTH_TOKEN
     - Override path with $CLAUDE_CODE_CREDENTIALS_PATH
  2. Codex CLI token from ~/.codex/auth.json
     - Uses chatgpt.com/backend-api/codex/responses endpoint
     - Supports both legacy top-level tokens and current nested tokens shape
     - Override path with $CODEX_AUTH_PATH
"""

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 需要的β 信头，编码 Claude 代号 OAuth
OAUTH_ANTHROPIC_BETAS = "oauth-2025-04-20,claude-code-20250219,interleaved-thinking-2025-05-14"

# 描述符的接发只能排出一次: 管道回取 EOF 和文件保留其高级的
# 抵消。 Every ClaudeChatModel incent
# loads 凭据， 所以从描述符读取的秘密会保留到过程的寿命。
#
# 密钥是描述符号码，而不是其身份: 当进程开始时，
# 交接符是固定的， 所以数字表示进程寿命的一
# 个秘密。 这样在描述符关闭后， 符号仍然可用，
# 但不会读取一个在回收后的数字上放置的秘密。
# 任何移交进程内新秘密的， 都必须清除此缓存。
_fd_secret_cache: dict[tuple[str, int], str] = {}
_fd_secret_lock = threading.Lock()


def is_oauth_token(token: str) -> bool:
    """Check if a token is a Claude Code OAuth token (not a standard API key)."""
    return isinstance(token, str) and "sk-ant-oat" in token


@dataclass
class ClaudeCodeCredential:
    """Claude Code CLI OAuth credential."""

    access_token: str
    refresh_token: str = ""
    expires_at: int = 0
    source: str = ""

    @property
    def is_expired(self) -> bool:
        if self.expires_at <= 0:
            return False
        return time.time() * 1000 > self.expires_at - 60_000  # 1分缓冲


@dataclass
class CodexCliCredential:
    """Codex CLI credential."""

    access_token: str
    account_id: str = ""
    source: str = ""


def _resolve_credential_path(env_var: str, default_relative_path: str) -> Path:
    configured_path = os.getenv(env_var)
    if configured_path:
        return Path(configured_path).expanduser()
    return _home_dir() / default_relative_path


def _home_dir() -> Path:
    home = os.getenv("HOME")
    if home:
        return Path(home).expanduser()
    return Path.home()


def _load_json_file(path: Path, label: str) -> dict[str, Any] | None:
    if not path.exists():
        logger.debug(f"{label} not found: {path}")
        return None
    if path.is_dir():
        logger.warning(f"{label} path is a directory, expected a file: {path}")
        return None

    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError, UnicodeError) as e:
        logger.warning(f"Failed to read {label}: {e}")
        return None


def _read_secret_from_file_descriptor(env_var: str) -> str | None:
    fd_value = os.getenv(env_var)
    if not fd_value:
        return None

    try:
        fd = int(fd_value)
    except ValueError:
        logger.warning(f"{env_var} must be an integer file descriptor, got: {fd_value}")
        return None

    # 锁在读数上，所以同时进行的第一个负载不能比赛 EOF.
    with _fd_secret_lock:
        cached = _fd_secret_cache.get((env_var, fd))
        if cached is not None:
            return cached

        try:
            secret = os.read(fd, 1024 * 1024).decode().strip()
        except (OSError, UnicodeError) as e:
            logger.warning(f"Failed to read {env_var}: {e}")
            return None

        if not secret:
            return None
        _fd_secret_cache[(env_var, fd)] = secret
        return secret


def _credential_from_direct_token(access_token: str, source: str) -> ClaudeCodeCredential | None:
    token = access_token.strip()
    if not token:
        return None
    return ClaudeCodeCredential(access_token=token, source=source)


def _iter_claude_code_credential_paths() -> list[Path]:
    paths: list[Path] = []
    override_path = os.getenv("CLAUDE_CODE_CREDENTIALS_PATH")
    if override_path:
        paths.append(Path(override_path).expanduser())

    default_path = _home_dir() / ".claude/.credentials.json"
    if not paths or paths[-1] != default_path:
        paths.append(default_path)

    return paths


def _extract_claude_code_credential(data: dict[str, Any], source: str) -> ClaudeCodeCredential | None:
    if not isinstance(data, dict):
        logger.debug("Claude Code credentials source %s is not a JSON object; skipping", source)
        return None
    oauth = data.get("claudeAiOauth")
    if not isinstance(oauth, dict):
        logger.debug("Claude Code credentials source %s has a non-object claudeAiOauth container; skipping", source)
        return None
    access_token = oauth.get("accessToken", "")
    if isinstance(access_token, str):
        # 刻字和描述的接发条在测试符号之前，
        # 所以空白或加值也不得在这里成为证书。
        access_token = access_token.strip()
    else:
        access_token = ""
    if not access_token:
        logger.debug("Claude Code credentials container exists but no string accessToken found")
        return None

    expires_at = oauth.get("expiresAt", 0)
    if not isinstance(expires_at, (int, float)):
        logger.debug("Claude Code credentials source %s has a non-numeric expiresAt; skipping", source)
        return None

    refresh_token = oauth.get("refreshToken", "")
    if not isinstance(refresh_token, str):
        logger.debug("Claude Code credentials source %s has a non-string refreshToken; using no refresh token", source)
        refresh_token = ""

    cred = ClaudeCodeCredential(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        source=source,
    )

    if cred.is_expired:
        logger.warning("Claude Code OAuth token is expired. Run 'claude' to refresh.")
        return None

    return cred


def load_claude_code_credential() -> ClaudeCodeCredential | None:
    """Load OAuth credential from explicit Claude Code handoff sources.

    Lookup order:
      1. $CLAUDE_CODE_OAUTH_TOKEN or $ANTHROPIC_AUTH_TOKEN
      2. $CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR
      3. $CLAUDE_CODE_CREDENTIALS_PATH
      4. ~/.claude/.credentials.json

    Exported credentials files contain:
    {
      "claudeAiOauth": {
        "accessToken": "sk-ant-oat01-...",
        "refreshToken": "sk-ant-ort01-...",
        "expiresAt": 1773430695128,
        "scopes": ["user:inference", ...],
        ...
      }
    }
    """
    # 现时但空白的符号( unset CI 密件， 或被转换为 "
    # " ) 或一条出错的新行) 不是一个证书。 从这里返回
    # ``None`` 将会在描述符和文件来源之前结束搜索， 而空
    # 字符串已经通过， 因为它很虚弱。 只有可用的符号结束搜索，
    # 空白的第一个变量不能隐藏可用的第二个变量: 测试每个来源。
    # 而不是让 ``or`` 选择第一个真实值。
    for env_var in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"):
        env_token = os.getenv(env_var)
        if env_token is None:
            continue
        cred = _credential_from_direct_token(env_token, "claude-cli-env")
        if cred:
            logger.info("Loaded Claude Code OAuth credential from environment")
            return cred
        logger.debug(f"Ignoring blank {env_var}; trying the next credential source")

    fd_token = _read_secret_from_file_descriptor("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR")
    if fd_token:
        cred = _credential_from_direct_token(fd_token, "claude-cli-fd")
        if cred:
            logger.info("Loaded Claude Code OAuth credential from file descriptor")
        return cred

    override_path = os.getenv("CLAUDE_CODE_CREDENTIALS_PATH")
    override_path_obj = Path(override_path).expanduser() if override_path else None
    for cred_path in _iter_claude_code_credential_paths():
        data = _load_json_file(cred_path, "Claude Code credentials")
        if data is None:
            continue
        cred = _extract_claude_code_credential(data, "claude-cli-file")
        if cred:
            source_label = "override path" if override_path_obj is not None and cred_path == override_path_obj else "plaintext file"
            logger.info(f"Loaded Claude Code OAuth credential from {source_label} (expires_at={cred.expires_at})")
            return cred

    return None


def load_codex_cli_credential() -> CodexCliCredential | None:
    """Load credential from Codex CLI (~/.codex/auth.json)."""
    cred_path = _resolve_credential_path("CODEX_AUTH_PATH", ".codex/auth.json")
    data = _load_json_file(cred_path, "Codex CLI credentials")
    if not isinstance(data, dict):
        logger.debug("Codex CLI credentials file is not a JSON object; skipping")
        return None
    tokens = data.get("tokens", {})
    if not isinstance(tokens, dict):
        tokens = {}

    # doctor.py 验证此文件覆盖所有三种支持的符号布局，
    # 并带有任意_has_non_empty_token(. )
    # ; 早期布局中的空白或非字符串值不能隐藏在后期的可使用符，
    # 所以选择第一个实际持有非空字符串而不是第一个真键的布局。
    access_token = ""
    for candidate in (data.get("access_token"), data.get("token"), tokens.get("access_token")):
        if isinstance(candidate, str) and candidate.strip():
            access_token = candidate.strip()
            break
    account_id = data.get("account_id") or tokens.get("account_id", "")
    if not isinstance(account_id, str):
        logger.debug("Codex CLI credentials file has a non-string account_id; using no account")
        account_id = ""
    if not access_token:
        logger.debug("Codex CLI credentials file exists but no string token found")
        return None

    logger.info("Loaded Codex CLI credential")
    return CodexCliCredential(
        access_token=access_token,
        account_id=account_id,
        source="codex-cli",
    )
