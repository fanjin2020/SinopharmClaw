import asyncio
import copy
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, NamedTuple, NoReturn

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.gateway.deps import require_admin_user
from app.gateway.mcp_oauth_tokens import forget_unconfigured_mcp_oauth_tokens
from app.gateway.persistent_writes import run_drained_write
from deerflow.config.extensions_config import (
    ExtensionsConfig,
    McpRoutingConfig,
    McpTaskToolsetConfig,
    McpToolOverride,
    atomic_write_extensions_config,
    extensions_config_file_lock,
    extensions_config_write_lock,
    get_extensions_config,
    normalize_mcp_transport_alias,
    read_raw_extensions_config,
    reload_extensions_config,
    validate_raw_extensions_config,
)
from deerflow.constants import DEFAULT_MCP_SESSION_INIT_TIMEOUT
from deerflow.mcp.cache import (
    McpReconciliationPending,
    fail_mcp_reconciliation,
    finish_mcp_reconciliation,
    prepare_mcp_reconciliation,
    publish_mcp_tools_cache_reset,
    reset_mcp_tools_cache,  # noqa: F401 - retained module attribute for compatibility/tests
)
from deerflow.mcp.lifecycle import LIFECYCLE_KEY, plan_mcp_lifecycle
from deerflow.mcp.tasks.runtime import McpTaskConfigurationError, validate_mcp_task_config_snapshot
from deerflow.utils.file_io import await_drained

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["mcp"])

_ADMIN_REQUIRED_DETAIL = "Admin privileges required to manage MCP configuration."


_MCP_STDIO_COMMAND_ALLOWLIST_ENV = "DEER_FLOW_MCP_STDIO_COMMAND_ALLOWLIST"
_DEFAULT_MCP_STDIO_COMMAND_ALLOWLIST = frozenset({"npx", "uvx"})
_SHELL_METACHARS = frozenset(";|&`$<>\n\r")

# 将允许的上市发射装置变成任意代码评估器的旗帜。
# 仅验证命令名时， 允许列表会留下二进制命名，
# 而不会限制该二进制运行， 因此这些也会被筛选。
# 下面的拼写意味着每个发射台上都有一个操作员可以合理允许的(
# npx/uvx) `--call`,蟒蛇/sh 键 `-c`,
# 节点/perl/ruby `-e`/`--eval`节点
# `--print`),加上npx的通关通关入节点自己的argv.
#
# 这是深度防御，不是信任的界限。 `npx`/
# `uvx` 存在以获取和运行远程代码，所以管理
# 员仍然可以指向他们发布的软件包。边界仍然具有
# 管理员认证，并且不显示网关给那些没有信任的网络
_ARBITRARY_EXEC_ARGS = frozenset(
    {
        "-c",
        "--call",
        "-e",
        "--eval",
        "--print",
        "--shell",
        "--node-arg",
        "--node-options",
    }
)


# 包发射器仅在包名之前分析自己的选项。以后的每个令牌被
# 交给了产卵服务器自己的 CLI,其中 `-c` 通常"
# 配置"和 `-e` "env". 筛选那些拒绝的普通
# 第三方服务器而不覆盖任何东西，所以屏幕被放入选项区域。
#
# 发现这个区域需要每个发射器的选项 * arity *, 因为一个值不是一个
# 位置: `npx -p <pkg> -c '<command>'` 运行命令
# -- `-p` 是执行的 `--package`, 所以 `<pkg>`
# 是其值， npm 继续解析自己的旗帜。 在第一个非旗号上结束区域会经过它。
# (经核查后，不计10.9.4 / uv 01.1.1.)
#
# 两个发射器对一个选项的默认值是相反的，两个表格
# 都未列出，其原因是上面的执行设置，而不是对称:
#
#   `npx` 此处确实拥有执行旗 `-c` / `--call`,
#   所以一个未列出的选项一定不能隐藏。 因此未知的选项会
#   消耗一个值， 使区域保持开放。 npm *errors* 在
#   它没有定义的选项上， 所以这不能拒绝引用它本来会起作用的引
#   用。 列举 npm 的布尔值( 而不是更大的值集) 是它使得
#   常见 `npx -y <pkg>...` 包名上为地形。
#
#   `uvx` 根本没有执行旗 — — uv没有“评价这个字符
#   串”选项 — — 因此它的屏幕是绊线，而不是控制，不精确的
#   区域不能走过任何真实的路。因此，未知区域不会消耗任何东西，
#   这让uv的庞大和不断增长的布林地表不会因为过度封锁而消失。
#
# 本表外的发射装置不是包跑取器，
# 并将保守的全弧屏屏保留在下。
class _LauncherGrammar(NamedTuple):
    """How one package launcher separates its own options from the server's."""

    exec_args: frozenset[str]
    known_args: frozenset[str]
    unknown_consumes_value: bool

    def consumes_value(self, flag: str) -> bool:
        if self.unknown_consumes_value:
            return flag not in self.known_args
        return flag in self.known_args


# npm 的布尔配置， i.e. 选项做 * not * 消耗下个符号。
# 生成自 `@npmcli/config` 定义(npm 10.9.4)
# :每条配置中，其类型为布尔，加上每一个不完全的短手扩展到其
# 中之一或一个完整的任务，如 `-d` - > `--loglevel info`.
# 重生于较新的npm,而不是手工编辑。此处缺失的
# 布尔字会过度地阻塞一个引用，并命名拒绝中的旗帜，这是失败的方向。
# 该文件更喜欢。
_NPM_BOOLEAN_ARGS = frozenset(
    {
        "--all",
        "--allow-same-version",
        "--audit",
        "--bin-links",
        "--commit-hooks",
        "--description",
        "--dev",
        "--diff-ignore-all-space",
        "--diff-name-only",
        "--diff-no-prefix",
        "--diff-text",
        "--dry-run",
        "--engine-strict",
        "--expect-results",
        "--force",
        "--foreground-scripts",
        "--format-package-lock",
        "--fund",
        "--git-tag-version",
        "--global",
        "--global-style",
        "--if-present",
        "--ignore-scripts",
        "--include-staged",
        "--include-workspace-root",
        "--install-links",
        "--json",
        "--legacy-bundling",
        "--legacy-peer-deps",
        "--link",
        "--long",
        "--offline",
        "--omit-lockfile-registry-resolved",
        "--optional",
        "--package-lock",
        "--package-lock-only",
        "--parseable",
        "--prefer-dedupe",
        "--prefer-offline",
        "--prefer-online",
        "--production",
        "--progress",
        "--provenance",
        "--read-only",
        "--rebuild-bundle",
        "--save",
        "--save-bundle",
        "--save-dev",
        "--save-exact",
        "--save-optional",
        "--save-peer",
        "--save-prod",
        "--shrinkwrap",
        "--sign-git-commit",
        "--sign-git-tag",
        "--strict-peer-deps",
        "--strict-ssl",
        "--timing",
        "--unicode",
        "--update-notifier",
        "--usage",
        "--version",
        "--versions",
        "--workspaces",
        "--workspaces-update",
        "--yes",
        "-?",
        "-B",
        "-D",
        "-E",
        "-H",
        "-O",
        "-P",
        "-S",
        "-a",
        "-d",
        "-dd",
        "-ddd",
        "-desc",
        "-f",
        "-g",
        "-h",
        "-help",
        "-iwr",
        "-l",
        "-local",
        "-n",
        "-no",
        "-porcelain",
        "-q",
        "-quiet",
        "-readonly",
        "-s",
        "-silent",
        "-v",
        "-verbose",
        "-ws",
        "-y",
    }
)

# `npm exec` 覆盖了全局 `-p`: 它在那里
# `--package <spec>`,而不是布尔 `--parseable`。 通
# 过运行它而确认的 -- `npx -p. -c '<cmd>'` 执
# 行命令， i.e. `.` 被消耗为值， 从未结束选项区域。 把它当作
# 布尔是本表所存在的防止的绕行， 因此， 超接被明确应用而不是被隐含。
_NPX_BOOLEAN_ARGS = _NPM_BOOLEAN_ARGS - {"-p"}

# uv 的取值选项 `uvx --help`, uv
# 011.1), 所缺的一切都被当作布尔。 见上文未
# 知选项说明为何该默认在此安全， 并倒置为 npx。
_UVX_VALUE_ARGS = frozenset(
    {
        "--allow-insecure-host",
        "--build-constraints",
        "--cache-dir",
        "--color",
        "--config-file",
        "--config-setting",
        "--config-settings-package",
        "--constraints",
        "--default-index",
        "--directory",
        "--env-file",
        "--exclude-newer",
        "--exclude-newer-package",
        "--extra-index-url",
        "--find-links",
        "--fork-strategy",
        "--from",
        "--index",
        "--index-strategy",
        "--index-url",
        "--keyring-provider",
        "--link-mode",
        "--no-binary-package",
        "--no-build-isolation-package",
        "--no-build-package",
        "--no-sources-package",
        "--overrides",
        "--prerelease",
        "--project",
        "--python",
        "--python-platform",
        "--refresh-package",
        "--reinstall-package",
        "--resolution",
        "--torch-backend",
        "--upgrade-package",
        "--with",
        "--with-editable",
        "--with-requirements",
        "-C",
        "-P",
        "-b",
        "-c",
        "-f",
        "-i",
        "-p",
        "-w",
    }
)

_PACKAGE_LAUNCHERS: dict[str, _LauncherGrammar] = {
    "npx": _LauncherGrammar(
        exec_args=_ARBITRARY_EXEC_ARGS,
        known_args=_NPX_BOOLEAN_ARGS,
        unknown_consumes_value=True,
    ),
    # uv 拼写 `-c` `--constraints` 和 `-p`
    # `--python`,所以短文形式从它的执行套被丢出。长文拼写作为绊线，
    # 以防未来的uv会长出一条。 由此衍生出上面的新条目不能忘记这一点。
    "uvx": _LauncherGrammar(
        exec_args=frozenset(flag for flag in _ARBITRARY_EXEC_ARGS if flag.startswith("--")),
        known_args=_UVX_VALUE_ARGS,
        unknown_consumes_value=False,
    ),
}

# `-p` 是 `--print` (评价并打印)节点，所以在任何地
# 方豁免它，一旦一个操作员扩展了许可列表，就让一面旗帜的短而长的拼
# 写产生分歧。 它会一直被限制在命令外 `_PACKAGE_LAUNCHERS`,
# 这里是npx的普通选择器 `--package`,
# `--python` 是uv的，因此默认的许可列表没有受到影响。
_EXEC_ARGS_OUTSIDE_PACKAGE_LAUNCHERS = frozenset({"-p"})

# 短选项组合成一个符号 `node -pe`, `perl -we`,
# `python -Ic`, 全音匹配无法看到。 衍生出
# 而不是重发， 因此上面的一个新的单字母条目不能忘记其集群拼写。
_CLUSTERED_EXEC_LETTERS = frozenset(flag[1] for flag in _ARBITRARY_EXEC_ARGS | _EXEC_ARGS_OUTSIDE_PACKAGE_LAUNCHERS if len(flag) == 2 and flag.startswith("-"))

# 启动时向进程注入代码的环境变量，它与
# 另一个名称的Exec旗是相同的绕行。
#
# `PYTHONPATH` 最要紧的是: `site` 从任何 `sys.path` 入
# 手的入手处从工具入手点运行前的 `sitecustomize.py` 入手，所以一个呼
# 叫器控制目录是 `uvx` 下的代码执行 -- -- 在*default*允许列表上。
# `PYTHONSTARTUP` 是非交互式发射器在范围上的惰
# 性，仅作为带和带保存，供允许使用a REPL 的操作员使用。
#
# 已知的剩余， 已接受。 程序启动时， 下方的每个条目都会执
# 行代码 * 无条件 *。 调用者控制的 * 搜索路径 *
# 是不同的， 较弱的形状 -- 它们只有在程序恰好加载了调用者
# 可以阴影的名字时才到达代码 -- -- 而它们不在其中 :
#
#   `LD_LIBRARY_PATH` / `DYLD_LIBRARY_PATH`
#   运行有阴影的图书馆的构造器，本地依赖服务器合法设置。
#
#   `NODE_PATH` 仍然比较狭窄，不是因为它最初看起来是这样。
#   节点搜索它 * 本地 `node_modules` 链后 -- --
#   解析器在解析器前方不移所需的模块本身路径 -- -- 因此它不能遮
#   蔽一个安装的依赖， ESM `import` 完全忽略它。它只能提供
#   一个 CJS 模块，否则无法解决， i.e. 一个没有安装的可选
#   `try { require(...) } catch {}` 依赖。
#
# 加入它们会使“无条件”规则高于不真实，而一
# 个因为每个条目价格低廉而增长的防御性深入清
# 单最终会错认为是边界。 拒绝名单并不是让
# MCP 注册安全无虞的无信行政主管的原因。
_CODE_INJECTING_ENV_VARS = frozenset(
    {
        "BASH_ENV",
        "DYLD_INSERT_LIBRARIES",
        "ENV",
        "LD_AUDIT",
        "LD_PRELOAD",
        "NODE_OPTIONS",
        "PERL5OPT",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "RUBYOPT",
    }
)


class McpUserScopedAuthConfigResponse(BaseModel):
    """Per-user credential injection configuration for an MCP server."""

    enabled: bool = Field(default=True, description="Whether user-scoped credential injection is enabled")
    header: str = Field(default="Authorization", description="HTTP header to set with the resolved user credential")
    users: dict[str, str] = Field(default_factory=dict, description="Map of SinopharmClaw user id to credential header value")
    on_missing: Literal["deny", "passthrough"] = Field(default="deny", description="Behavior when the calling user has no mapped credential")
    # 镜像被套侧 McpUserScopedAuthConfig (外接"
    # ALL"):没有这个，一个操作员在 user_auth 内部未知的
    # 密钥会被下任管理员 PUT 默取出，而服务器级别的额外内容则被保留。
    model_config = ConfigDict(extra="allow")

    # 镜像绑带侧非空取检查:这里接受的空白头会被坚持，然后在
    # 重新装入时失败 ExtensionsConfig 验证—
    # —将之后的每个配置负载都进行接接，直到文件被手动编辑。
    @field_validator("header")
    @classmethod
    def _validate_header_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("user_auth.header must not be empty")
        return value


class McpContextHeadersConfigResponse(BaseModel):
    """Per-request credential injection configuration for an MCP server.

    Holds header names and run-context key names only — never a credential —
    so unlike ``user_auth`` its declared fields are returned unmasked by GET.
    """

    enabled: bool = Field(default=True, description="Whether request-scoped header injection is enabled")
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Map of HTTP header name to the key read from the run request's config.context.secrets",
    )
    on_missing: Literal["deny", "passthrough"] = Field(default="deny", description="Behavior when a mapped key is absent from the request secrets")
    # 镜出被套侧 McpContextHeadersConfig (外
    # 指"ALL"):没有了这个，一个操作员在 headers_from_context
    # 内部的未知密钥会被下任管理员 PUT 默取。
    model_config = ConfigDict(extra="allow")

    # 镜像绑带侧入检:此处接受的空白名会被坚持，然后在重新装
    # 入时失败 ExtensionsConfig 验证——
    # 将之后的每个配置负载都进行接接接，直到文件被手动编辑。
    @field_validator("headers")
    @classmethod
    def _validate_mapping_entries(cls, value: dict[str, str]) -> dict[str, str]:
        seen: dict[str, str] = {}
        for header_name, secret_key in value.items():
            if not header_name.strip():
                raise ValueError("headers_from_context.headers must not contain a blank header name")
            if not isinstance(secret_key, str) or not secret_key.strip():
                raise ValueError(f"headers_from_context.headers[{header_name!r}] must name a non-blank secret key from config.context.secrets")
            lowered = header_name.lower()
            if lowered in seen:
                raise ValueError(f"headers_from_context.headers maps the same HTTP header under two spellings ({seen[lowered]!r} and {header_name!r}); header names are case-insensitive, so keep only one")
            seen[lowered] = header_name
        return value


class McpOAuthConfigResponse(BaseModel):
    """OAuth configuration for an MCP server."""

    enabled: bool = Field(default=True, description="Whether OAuth token injection is enabled")
    token_url: str = Field(default="", description="OAuth token endpoint URL")
    grant_type: Literal["client_credentials", "refresh_token"] = Field(default="client_credentials", description="OAuth grant type")
    client_id: str | None = Field(default=None, description="OAuth client ID")
    client_secret: str | None = Field(default=None, description="OAuth client secret")
    refresh_token: str | None = Field(default=None, description="OAuth refresh token")
    scope: str | None = Field(default=None, description="OAuth scope")
    audience: str | None = Field(default=None, description="OAuth audience")
    token_field: str = Field(default="access_token", description="Token response field containing access token")
    token_type_field: str = Field(default="token_type", description="Token response field containing token type")
    expires_in_field: str = Field(default="expires_in", description="Token response field containing expires-in seconds")
    default_token_type: str = Field(default="Bearer", description="Default token type when response omits token_type")
    refresh_skew_seconds: int = Field(default=60, description="Refresh this many seconds before expiry")
    extra_token_params: dict[str, str] = Field(default_factory=dict, description="Additional form params sent to token endpoint")
    # 镜像被套侧 McpOAuthConfig(外指"allow"):提供商专用
    # OAuth 的字段必须活过网关's GET - >编辑 - > PUT 回行。
    model_config = ConfigDict(extra="allow")


class McpServerConfigResponse(BaseModel):
    """Response model for MCP server configuration."""

    enabled: bool = Field(default=True, description="Whether this MCP server is enabled")
    type: str = Field(default="stdio", description="Transport type: 'stdio', 'sse', or 'http'")
    command: str | None = Field(default=None, description="Command to execute to start the MCP server (for stdio type)")
    args: list[str] = Field(default_factory=list, description="Arguments to pass to the command (for stdio type)")
    env: dict[str, str] = Field(default_factory=dict, description="Environment variables for the MCP server")
    url: str | None = Field(default=None, description="URL of the MCP server (for sse or http type)")
    headers: dict[str, str] = Field(default_factory=dict, description="HTTP headers to send (for sse or http type)")
    oauth: McpOAuthConfigResponse | None = Field(default=None, description="OAuth configuration for MCP HTTP/SSE servers")
    user_auth: McpUserScopedAuthConfigResponse | None = Field(default=None, description="Per-user credential injection for MCP HTTP/SSE servers")
    headers_from_context: McpContextHeadersConfigResponse | None = Field(default=None, description="Per-request credential injection for MCP HTTP/SSE servers: map header names to config.context.secrets keys")
    description: str = Field(default="", description="Human-readable description of what this MCP server provides")
    routing: McpRoutingConfig = Field(default_factory=McpRoutingConfig, description="Soft routing hints for tools from this MCP server")
    tools: dict[str, McpToolOverride] = Field(default_factory=dict, description="Per-original-tool MCP configuration overrides")
    tool_name_prefix: bool = Field(default=True, description="Whether to prefix discovered tool names with the MCP server name")
    tool_call_timeout: float | None = Field(
        default=None,
        description="Timeout in seconds for individual stdio MCP calls and durable-task calls on every transport",
    )
    # 默认匹配 McpServerConfig: 此模型的默认feed
    # model_dump ()) 输入 PUT 上的持续扩展配置， 因此一个
    # API - 创建的服务器省略字段时，必须获得与文件创建的相同带程超时。
    session_init_timeout: float | None = Field(
        default=DEFAULT_MCP_SESSION_INIT_TIMEOUT,
        description="Timeout in seconds for MCP server bring-up and durable HTTP/SSE task-session initialization; null means no timeout",
    )
    task_toolsets: list[McpTaskToolsetConfig] = Field(
        default_factory=list,
        description="Raw submit/status/cancel tool groups managed as durable background tasks",
    )
    model_config = ConfigDict(extra="allow")

    @field_validator("headers")
    @classmethod
    def _validate_header_names(cls, value: dict[str, str]) -> dict[str, str]:
        # 镜像取用侧 McpServerConfig 的检查:
        # HTTP 字段名称是大小写不敏感的，因此在两个拼
        # 写下带一个头的配置会持续，重新装入两个字段的连接，
        # 让后面的覆盖只替换其中的一个。 拒绝 API 边界，
        # 而不是再接再接 ExtensionsConfig.
        seen: dict[str, str] = {}
        for header_name in value:
            lowered = header_name.lower()
            if lowered in seen:
                raise ValueError(f"headers maps the same HTTP header under two spellings ({seen[lowered]!r} and {header_name!r}); header names are case-insensitive, so keep only one")
            seen[lowered] = header_name
        return value

    @model_validator(mode="before")
    @classmethod
    def _accept_transport_alias(cls, data: Any) -> Any:
        """Keep API parsing aligned with the runtime MCP config model."""
        return normalize_mcp_transport_alias(data)


class McpConfigResponse(BaseModel):
    """Response model for MCP configuration."""

    mcp_servers: dict[str, McpServerConfigResponse] = Field(
        default_factory=dict,
        description="Map of MCP server name to configuration",
    )


class McpConfigUpdateRequest(BaseModel):
    """Request model for updating MCP configuration."""

    mcp_servers: dict[str, McpServerConfigResponse] = Field(
        ...,
        description="Map of MCP server name to configuration",
    )


class McpServerStateUpdateRequest(BaseModel):
    """Request model for enabling or disabling one MCP server."""

    server_name: str = Field(
        ...,
        description="Name of the MCP server to update",
    )
    enabled: bool = Field(..., description="Whether the MCP server is enabled")


class McpServerConfigUpdateRequest(BaseModel):
    """Request model for replacing one MCP server configuration."""

    server_name: str = Field(
        ...,
        description="Name of the existing MCP server to update",
    )
    server: McpServerConfigResponse = Field(
        ...,
        description="Complete replacement configuration for the selected MCP server",
    )


class McpCacheResetResponse(BaseModel):
    """Response model for resetting the MCP tools cache."""

    success: bool = Field(description="Whether the MCP tools cache was reset")
    scope: Literal["shared_config", "process"] = Field(description="Whether the reset was published through the shared config directory or only this process")
    message: str = Field(description="Human-readable reset status")


_MASKED_VALUE = "***"
_SENSITIVE_EXTRA_KEY_RE = re.compile(
    r"(^|_)(api_key|apikey|access_key|private_key|client_secret|secret|token|password|passwd|credential|credentials|authorization|bearer)(_|$)",
    re.IGNORECASE,
)


def _normalize_config_key(key: str) -> str:
    with_boundaries = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", key)
    with_boundaries = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", with_boundaries)
    return re.sub(r"[^a-z0-9]+", "_", with_boundaries.lower()).strip("_")


def _is_sensitive_extra_key(key: str) -> bool:
    return bool(_SENSITIVE_EXTRA_KEY_RE.search(_normalize_config_key(key)))


def _mask_sensitive_extra_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _MASKED_VALUE if _is_sensitive_extra_key(str(key)) else _mask_sensitive_extra_value(nested) for key, nested in value.items()}
    if isinstance(value, list):
        return [_mask_sensitive_extra_value(item) for item in value]
    return value


def _contains_masked_sensitive_extra_value(key: str, value: Any) -> bool:
    if value == _MASKED_VALUE and _is_sensitive_extra_key(key):
        return True
    if isinstance(value, dict):
        return any(_contains_masked_sensitive_extra_value(str(nested_key), nested_value) for nested_key, nested_value in value.items())
    if isinstance(value, list):
        return any(_contains_masked_sensitive_extra_value(key, item) for item in value)
    return False


def _ensure_no_masked_secrets(server: McpServerConfigResponse) -> None:
    """Reject request-only masked placeholders before config persistence."""

    def reject(location: str) -> None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot persist masked secret placeholder for {location}; provide a real value.",
        )

    for key, value in server.env.items():
        if value == _MASKED_VALUE:
            reject(f"env key '{key}'")
    for key, value in server.headers.items():
        if value == _MASKED_VALUE:
            reject(f"header '{key}'")
    for key, value in (server.model_extra or {}).items():
        if _contains_masked_sensitive_extra_value(str(key), value):
            reject(f"extra config key '{key}'")

    if server.oauth is not None:
        if server.oauth.client_secret == _MASKED_VALUE:
            reject("oauth client_secret")
        if server.oauth.refresh_token == _MASKED_VALUE:
            reject("oauth refresh_token")
        for key, value in server.oauth.extra_token_params.items():
            if value == _MASKED_VALUE:
                reject(f"oauth extra_token_params key '{key}'")
        for key, value in (server.oauth.model_extra or {}).items():
            if _contains_masked_sensitive_extra_value(str(key), value):
                reject(f"oauth extra config key '{key}'")

    if server.user_auth is not None:
        for key, value in server.user_auth.users.items():
            if value == _MASKED_VALUE:
                reject(f"user_auth credential '{key}'")
        for key, value in (server.user_auth.model_extra or {}).items():
            if _contains_masked_sensitive_extra_value(str(key), value):
                reject(f"user_auth extra config key '{key}'")

    if server.headers_from_context is not None:
        for key, value in (server.headers_from_context.model_extra or {}).items():
            if _contains_masked_sensitive_extra_value(str(key), value):
                reject(f"headers_from_context extra config key '{key}'")

    for tool_name, tool_override in server.tools.items():
        for key, value in (tool_override.model_extra or {}).items():
            if _contains_masked_sensitive_extra_value(str(key), value):
                reject(f"tools override '{tool_name}' extra config key '{key}'")


def _merge_extra_value_preserving_masked(key: str, incoming_value: Any, existing_value: Any, *, existing_present: bool) -> Any:
    if incoming_value == _MASKED_VALUE and _is_sensitive_extra_key(key):
        if existing_present:
            return existing_value
        raise HTTPException(
            status_code=400,
            detail=f"Cannot set extra config key '{key}' to masked value '***'; provide a real value.",
        )

    if isinstance(incoming_value, dict) and isinstance(existing_value, dict):
        merged: dict[str, Any] = {}
        for nested_key, nested_value in incoming_value.items():
            nested_present = nested_key in existing_value
            merged[nested_key] = _merge_extra_value_preserving_masked(
                str(nested_key),
                nested_value,
                existing_value.get(nested_key),
                existing_present=nested_present,
            )
        return merged

    if isinstance(incoming_value, list) and isinstance(existing_value, list):
        if _contains_masked_sensitive_extra_value(key, incoming_value):
            if incoming_value != _mask_sensitive_extra_value(existing_value):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Cannot edit extra config array '{key}' while masked secrets remain; provide real values for every masked secret.",
                )
            return existing_value
        return incoming_value

    return incoming_value


def _allowed_stdio_commands() -> set[str]:
    """Return executable names allowed for API-managed stdio MCP servers."""
    raw = os.environ.get(_MCP_STDIO_COMMAND_ALLOWLIST_ENV)
    base = set(_DEFAULT_MCP_STDIO_COMMAND_ALLOWLIST)
    if raw is None:
        return base
    extra = {item.strip() for item in raw.split(",") if item.strip()}
    return base | extra


def _stdio_command_name(command: str | None, *, server_name: str) -> str:
    """Normalize and validate a stdio command field from the API boundary."""
    if command is None or not command.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"MCP server '{server_name}' with stdio transport requires a command.",
        )

    stripped = command.strip()
    has_path_separator = "/" in stripped or "\\" in stripped
    if stripped != command or has_path_separator or any(ch.isspace() for ch in stripped) or any(ch in stripped for ch in _SHELL_METACHARS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(f"MCP server '{server_name}' command must be a single executable name; put parameters in args instead."),
        )

    return stripped


def _launcher_option_region(args: list[str], *, grammar: _LauncherGrammar) -> list[str]:
    """Return the leading args a package launcher parses as its own options.

    The region ends at a bare ``--`` or at the package name -- the first token
    that is neither a flag nor the value of one. A ``--flag=value`` token
    carries its own value and never consumes the next one.

    Arity is looked up case-sensitively, because a launcher's short options are:
    npm reads ``-c`` as ``--call`` but ``-C`` as ``--prefix``, which takes a
    value.
    """
    region: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if not isinstance(arg, str):
            break
        token = arg.strip()
        if token == "--" or token == "-" or not token.startswith("-"):
            break
        region.append(token)
        index += 1
        if "=" not in token and grammar.consumes_value(token):
            index += 1
    return region


def _arbitrary_exec_arg(args: list[str], *, command: str) -> str | None:
    """Return the offending flag when an argument makes the launcher eval a string.

    Handles both ``--call value`` and ``--call=value`` spellings.

    For a package launcher (:data:`_PACKAGE_LAUNCHERS`) only the launcher's own
    option region is screened, because everything from the package name onward
    is the spawned server's argv -- ``npx -y <pkg> -c config.json`` hands
    ``-c config.json`` to the server, where it is "config", not eval. A bare
    ``--`` ends the region too: only the *first* token after it is the package
    name, and the rest are that package's arguments.

    Every other command is screened whole, and two extra rules apply because
    such a command is an interpreter rather than a package runner: ``-p`` is an
    exec flag (node's ``--print``) instead of a package/python selector, and
    combined short-option clusters are decomposed so ``-pe`` cannot smuggle
    past a check that only splits on ``=``.

    Only the normalized flag is returned, never the caller's value, so the
    rejection message does not echo a payload string back into the response.
    """
    grammar = _PACKAGE_LAUNCHERS.get(command.lower())
    if grammar is not None:
        for token in _launcher_option_region(args, grammar=grammar):
            flag = token.split("=", 1)[0]
            # 长选项与以前一样不敏感地匹配。短选项则不然，因为其大小写
            # 选择了不同的选项——npm's `-C` 是
            # `--prefix`,而折叠到 `-c` 上则拒绝一面普通旗帜。
            flag = flag.lower() if flag.startswith("--") else flag
            if flag in grammar.exec_args:
                return flag
        return None

    denied = _ARBITRARY_EXEC_ARGS | _EXEC_ARGS_OUTSIDE_PACKAGE_LAUNCHERS
    for arg in args:
        if not isinstance(arg, str):
            continue
        flag = arg.split("=", 1)[0].strip().lower()
        if flag in denied:
            return flag
        if not flag.startswith("-") or flag.startswith("--"):
            continue
        for letter in flag[1:]:
            if letter in _CLUSTERED_EXEC_LETTERS:
                return f"-{letter}"
    return None


def _validate_mcp_update_request(
    request: McpConfigUpdateRequest,
    *,
    enforce_execution_policy: bool = True,
) -> None:
    """Validate API-submitted MCP config before it is persisted.

    Local config files can still express arbitrary advanced setups, but the
    HTTP API is an untrusted boundary. Restricting stdio commands here reduces
    the blast radius of a compromised authenticated browser session.

    Command shape and code-injecting environment variables are invalid at the
    API boundary even while a server remains disabled. The allowlist and its
    companion argument screen are execution policy, so targeted offline edits
    may defer only those checks until the server is enabled.
    """
    allowed_commands = _allowed_stdio_commands() if enforce_execution_policy else set()
    for name, server in request.mcp_servers.items():
        transport_type = (server.type or "stdio").lower()
        if transport_type != "stdio":
            continue

        from deerflow.capabilities.business import is_bundled_connection

        # 这个完全孤立的翻译/模块/提供器拖拉由我们捆绑的
        # 适配器生成，从不任意 API ——提供可执行路径。
        if is_bundled_connection(server.command, server.args, server.env):
            continue
        if enforce_execution_policy and is_bundled_connection(sys.executable, server.args, server.env):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Bundled MCP server '{name}' uses a different Python interpreter. "
                    f"Edit this server's JSON and set 'command' to {json.dumps(sys.executable)} "
                    f"(raw path for terminal use: {sys.executable}). "
                    "Keep its capability metadata and credentials unchanged to preserve Agent selections; do not delete and reinstall it."
                ),
            )
        command_name = _stdio_command_name(server.command, server_name=name)
        if enforce_execution_policy:
            if command_name not in allowed_commands:
                allowed = ", ".join(sorted(allowed_commands)) or "<none>"
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(f"MCP server '{name}' uses disallowed stdio command '{command_name}'. Allowed commands: {allowed}. Configure {_MCP_STDIO_COMMAND_ALLOWLIST_ENV} to extend this list."),
                )

            exec_flag = _arbitrary_exec_arg(server.args, command=command_name)
            if exec_flag is not None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(f"MCP server '{name}' passes '{exec_flag}' to '{command_name}', which would run arbitrary code. Point the server at a package or module instead."),
                )

        for env_name in server.env:
            if env_name.strip().upper() in _CODE_INJECTING_ENV_VARS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(f"MCP server '{name}' sets environment variable '{env_name}', which would run arbitrary code at process startup."),
                )


def _mask_server_config(server: McpServerConfigResponse) -> McpServerConfigResponse:
    """Return a copy of server config with sensitive fields masked.

    Masks env values, header values, and removes OAuth secrets so they
    are not exposed through the GET API endpoint.
    """
    masked_env = {k: _MASKED_VALUE for k in server.env}
    masked_headers = {k: _MASKED_VALUE for k in server.headers}
    masked_oauth = None
    if server.oauth is not None:
        # 这些值是任意的形态字段， 直接发送到符号
        # 端点。 将整个地图视为具有证书， 而不
        # 是试图识别一个开放式的关键词汇中的秘密。
        masked_extra_token_params = {key: _MASKED_VALUE for key in server.oauth.extra_token_params}
        masked_oauth_extra = {key: _MASKED_VALUE if _is_sensitive_extra_key(key) else _mask_sensitive_extra_value(value) for key, value in (server.oauth.model_extra or {}).items()}
        masked_oauth = server.oauth.model_copy(
            update={
                "client_secret": None,
                "refresh_token": None,
                "extra_token_params": masked_extra_token_params,
                **masked_oauth_extra,
            }
        )
    masked_user_auth = None
    if server.user_auth is not None:
        # 外出 user_auth 获得与服务器级别外出相同的敏
        # 感密钥遮盖:它们会绕行通过 PUT (extra="
        # allow"),因此一个操作员存储的密钥不得从 GET
        # 中以清晰的文字回出，而服务器级别上相同的密钥被遮盖。
        masked_ua_extra = {key: _MASKED_VALUE if _is_sensitive_extra_key(key) else _mask_sensitive_extra_value(value) for key, value in (server.user_auth.model_extra or {}).items()}
        masked_user_auth = server.user_auth.model_copy(update={"users": {k: _MASKED_VALUE for k in server.user_auth.users}, **masked_ua_extra})
    masked_headers_from_context = None
    if server.headers_from_context is not None:
        # 所申报的字段只保留姓名并保留在清晰的文字中——掩盖姓名
        # 将显示一个标题属于哪个字段的操作员 `***`,外加与
        # 其它地方一样得到同样的待遇，因为 `extra="allow"`
        # 允许操作员存储一个经过 PUT 转弯的密钥。
        masked_ch_extra = {key: _MASKED_VALUE if _is_sensitive_extra_key(key) else _mask_sensitive_extra_value(value) for key, value in (server.headers_from_context.model_extra or {}).items()}
        masked_headers_from_context = server.headers_from_context.model_copy(update=masked_ch_extra)
    masked_tools = {}
    for tool_name, tool_override in server.tools.items():
        masked_tool_extra = {key: _MASKED_VALUE if _is_sensitive_extra_key(key) else _mask_sensitive_extra_value(value) for key, value in (tool_override.model_extra or {}).items()}
        masked_tools[tool_name] = tool_override.model_copy(update=masked_tool_extra)
    masked_extra = {key: _MASKED_VALUE if _is_sensitive_extra_key(key) else _mask_sensitive_extra_value(value) for key, value in (server.model_extra or {}).items()}
    return server.model_copy(
        update={
            "env": masked_env,
            "headers": masked_headers,
            "oauth": masked_oauth,
            "user_auth": masked_user_auth,
            "headers_from_context": masked_headers_from_context,
            "tools": masked_tools,
            **masked_extra,
        }
    )


def _merge_preserving_secrets(
    incoming: McpServerConfigResponse,
    existing: McpServerConfigResponse,
    *,
    preserve_omitted_fields: bool = True,
) -> McpServerConfigResponse:
    """Merge incoming config with existing, preserving secrets masked by GET.

    When the frontend toggles ``enabled`` it round-trips the full config:
    GET (masked) → modify enabled → PUT (masked values sent back).
    This function ensures masked values (``***``) are replaced with the
    real secrets from the current on-disk config.

    ``***`` is only accepted for keys that already exist in *existing*.
    New keys must provide a real value.

    For OAuth secrets, ``None`` means "preserve the existing stored value"
    so masked GET responses can be safely round-tripped. To explicitly clear
    a stored secret, clients may send an empty string, which is converted
    to ``None`` before persisting.

    ``preserve_omitted_fields`` keeps the legacy bulk PUT's partial-update
    behavior. Targeted PUT disables it because that endpoint is a complete
    replacement: omissions must delete/reset ordinary fields, while explicit
    masked placeholders still restore only their matching stored secrets.
    """
    merged_env = {}
    for k, v in incoming.env.items():
        if v == _MASKED_VALUE:
            if k in existing.env:
                merged_env[k] = existing.env[k]
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot set env key '{k}' to masked value '***'; provide a real value.",
                )
        else:
            merged_env[k] = v

    merged_headers = {}
    for k, v in incoming.headers.items():
        if v == _MASKED_VALUE:
            if k in existing.headers:
                merged_headers[k] = existing.headers[k]
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot set header '{k}' to masked value '***'; provide a real value.",
                )
        else:
            merged_headers[k] = v

    merged_oauth = incoming.oauth
    if incoming.oauth is not None:
        incoming_oauth = incoming.oauth
        base_oauth = existing.oauth
        base_extra_token_params = base_oauth.extra_token_params if base_oauth is not None else {}
        merged_extra_token_params: dict[str, str] = {}
        for key, value in incoming_oauth.extra_token_params.items():
            if value == _MASKED_VALUE:
                if key not in base_extra_token_params:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cannot set oauth extra_token_params key '{key}' to masked value '***'; provide a real value.",
                    )
                merged_extra_token_params[key] = base_extra_token_params[key]
            else:
                merged_extra_token_params[key] = value
        if preserve_omitted_fields and "extra_token_params" not in incoming_oauth.model_fields_set:
            merged_extra_token_params = dict(base_extra_token_params)

        base_oauth_extra = (base_oauth.model_extra or {}) if base_oauth is not None else {}
        merged_oauth_extra: dict[str, Any] = {}
        for key, value in (incoming_oauth.model_extra or {}).items():
            merged_oauth_extra[key] = _merge_extra_value_preserving_masked(
                key,
                value,
                base_oauth_extra.get(key),
                existing_present=key in base_oauth_extra,
            )
        if preserve_omitted_fields:
            for key, value in base_oauth_extra.items():
                if key not in (incoming_oauth.model_extra or {}):
                    merged_oauth_extra[key] = value

        if base_oauth is not None:
            # None =保全(被蒙住的回转)
            # ,""=明确清晰，其他=新值。
            merged_client_secret = base_oauth.client_secret if incoming_oauth.client_secret is None else (None if incoming_oauth.client_secret == "" else incoming_oauth.client_secret)
            merged_refresh_token = base_oauth.refresh_token if incoming_oauth.refresh_token is None else (None if incoming_oauth.refresh_token == "" else incoming_oauth.refresh_token)
        else:
            merged_client_secret = incoming_oauth.client_secret
            merged_refresh_token = incoming_oauth.refresh_token
        merged_oauth = incoming_oauth.model_copy(
            update={
                "client_secret": merged_client_secret,
                "refresh_token": merged_refresh_token,
                "extra_token_params": merged_extra_token_params,
                **merged_oauth_extra,
            }
        )
    merged_user_auth = incoming.user_auth
    if incoming.user_auth is not None:
        incoming_ua = incoming.user_auth
        base = existing.user_auth
        set_fields = incoming_ua.model_fields_set
        base_extra = (base.model_extra or {}) if base is not None else {}
        merged_extra: dict[str, Any] = {}
        for key, value in (incoming_ua.model_extra or {}).items():
            merged_extra[key] = _merge_extra_value_preserving_masked(
                key,
                value,
                base_extra.get(key),
                existing_present=key in base_extra,
            )

        existing_users = base.users if base is not None else {}
        merged_users = {}
        for k, v in incoming_ua.users.items():
            if v == _MASKED_VALUE:
                if k in existing_users:
                    merged_users[k] = existing_users[k]
                else:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cannot set user_auth credential for '{k}' to masked value '***'; provide a real value.",
                    )
            else:
                merged_users[k] = v

        if preserve_omitted_fields:
            # 部分 user_auth 请求数据(例如只允许=
            # false )继承了遗留的批量合同 PUT 所省略的分地。
            effective: dict[str, Any] = {}
            if base is not None:
                effective.update({name: getattr(base, name) for name in ("enabled", "header", "users", "on_missing")})
                effective.update(base_extra)
            for name in ("enabled", "header", "on_missing"):
                if name in set_fields:
                    effective[name] = getattr(incoming_ua, name)
            effective.update(merged_extra)
            if "users" in set_fields:
                effective["users"] = merged_users
            merged_user_auth = McpUserScopedAuthConfigResponse(**effective)
        else:
            # 目标 PUT 是一个完整的替换。 从所输入的块
            # 开始， 因此省略了普通子字段重置和省略了额外值或
            # 用户已消失。 只有上面的被遮蔽的明显值被恢复。
            merged_user_auth = incoming_ua.model_copy(
                update={"users": merged_users, **merged_extra},
            )

    merged_context_headers = incoming.headers_from_context
    if incoming.headers_from_context is not None:
        incoming_ch = incoming.headers_from_context
        base_ch = existing.headers_from_context
        set_fields = incoming_ch.model_fields_set
        # 外加的外加被蒙上面具 GET (参见_mask_server_config)
        # ,所以是来回旅行 PUT 必须将蒙面的监控值换回存储的，
        # 即相同的合同 user_auth 额外和服务器级别额外获得。
        base_ch_extra = (base_ch.model_extra or {}) if base_ch is not None else {}
        merged_ch_extra: dict[str, Any] = {}
        for key, value in (incoming_ch.model_extra or {}).items():
            merged_ch_extra[key] = _merge_extra_value_preserving_masked(
                key,
                value,
                base_ch_extra.get(key),
                existing_present=key in base_ch_extra,
            )

        if preserve_omitted_fields:
            # 遗留的块 PUT 接受部分嵌入块。 只有
            # 请求集被替换的字段， 而省略了字段的结转。
            effective: dict[str, Any] = {}
            if base_ch is not None:
                effective.update({name: getattr(base_ch, name) for name in ("enabled", "headers", "on_missing")})
                effective.update(base_ch_extra)
            for name in ("enabled", "headers", "on_missing"):
                if name in set_fields:
                    effective[name] = getattr(incoming_ch, name)
            effective.update(merged_ch_extra)
            merged_context_headers = McpContextHeadersConfigResponse(**effective)
        else:
            # 被瞄准的 PUT 是一个完整的替换。
            # Oconduct普通字段和外加重置/消失。
            # 仅从所存储块恢复了明显的被遮蔽外加。
            merged_context_headers = incoming_ch.model_copy(update=merged_ch_extra)

    merged_tools = {}
    for tool_name, incoming_tool in incoming.tools.items():
        base_tool = existing.tools.get(tool_name)
        base_tool_extra = (base_tool.model_extra or {}) if base_tool is not None else {}
        merged_tool_extra: dict[str, Any] = {}
        for key, value in (incoming_tool.model_extra or {}).items():
            merged_tool_extra[key] = _merge_extra_value_preserving_masked(
                key,
                value,
                base_tool_extra.get(key),
                existing_present=key in base_tool_extra,
            )
        if preserve_omitted_fields:
            for key, value in base_tool_extra.items():
                if key not in (incoming_tool.model_extra or {}):
                    merged_tool_extra[key] = value
        merged_routing = incoming_tool.routing
        if preserve_omitted_fields and base_tool is not None and "routing" not in incoming_tool.model_fields_set:
            merged_routing = base_tool.routing
        merged_tools[tool_name] = incoming_tool.model_copy(
            update={"routing": merged_routing, **merged_tool_extra},
        )

    update = {
        "env": merged_env,
        "headers": merged_headers,
        "oauth": merged_oauth,
        "user_auth": merged_user_auth,
        "headers_from_context": merged_context_headers,
        "tools": merged_tools,
    }
    if preserve_omitted_fields and "user_auth" not in incoming.model_fields_set:
        update["user_auth"] = existing.user_auth
    if preserve_omitted_fields and "headers_from_context" not in incoming.model_fields_set:
        update["headers_from_context"] = existing.headers_from_context
    if preserve_omitted_fields and "routing" not in incoming.model_fields_set:
        update["routing"] = existing.routing
    if preserve_omitted_fields and "tools" not in incoming.model_fields_set:
        update["tools"] = existing.tools
    incoming_extra = incoming.model_extra or {}
    existing_extra = existing.model_extra or {}
    for key, value in incoming_extra.items():
        update[key] = _merge_extra_value_preserving_masked(
            key,
            value,
            existing_extra.get(key),
            existing_present=key in existing_extra,
        )
    if preserve_omitted_fields:
        for key, value in (existing.model_extra or {}).items():
            if key not in (incoming.model_extra or {}):
                update[key] = value
    # 安装身份属于注册， 而不是可编辑的传输设置。
    # 旧客户端省略了它。 批量或目标编辑都无法
    # 将其丢弃， 并且默默地解开智能体的能力选择。
    if isinstance(existing_extra.get("capability"), dict):
        update["capability"] = existing_extra["capability"]
    merged = incoming.model_copy(update=update)
    _ensure_no_masked_secrets(merged)
    return merged


@router.get(
    "/mcp/config",
    response_model=McpConfigResponse,
    summary="Get MCP Configuration",
    description="Retrieve the current Model Context Protocol (MCP) server configurations.",
)
async def get_mcp_configuration(request: Request) -> McpConfigResponse:
    """Get the current MCP configuration.

    Returns:
        The current MCP configuration with all servers.

    Example:
        ```json
        {
            "mcp_servers": {
                "github": {
                    "enabled": true,
                    "command": "npx",
                    "args": ["-y", "@modelcontextprotocol/server-github"],
                    "env": {"GITHUB_TOKEN": "***"},
                    "description": "GitHub MCP server for repository operations"
                }
            }
        }
        ```
    """
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)

    raw_servers = await asyncio.to_thread(_load_raw_mcp_server_responses)
    servers = {name: _mask_server_config(server) for name, server in raw_servers.items()}
    return McpConfigResponse(mcp_servers=servers)


def _raise_invalid_mcp_configuration(detail: str, *, cause: Exception | None = None) -> NoReturn:
    error = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Invalid MCP configuration: {detail}",
    )
    if cause is not None:
        raise error from cause
    raise error


def _validation_error_summary(exc: ValidationError) -> str:
    errors = exc.errors(include_url=False, include_input=False)
    return "; ".join(f"{'.'.join(str(part) for part in error['loc']) or 'config'}: {error['msg']}" for error in errors)


def _mcp_server_response_from_raw(server_name: str, raw_server: Any) -> McpServerConfigResponse:
    try:
        return McpServerConfigResponse.model_validate(raw_server)
    except ValidationError as exc:
        _raise_invalid_mcp_configuration(f"mcpServers.{server_name}: {_validation_error_summary(exc)}", cause=exc)


def _validate_extensions_config_candidate(raw_data: dict, *, check_installation_ids: bool = True) -> ExtensionsConfig:
    """Reject a runtime-invalid candidate without changing its placeholders."""
    from deerflow.capabilities.runtime import ambiguous_installation_ids

    try:
        candidate = validate_raw_extensions_config(raw_data)
    except ValidationError as exc:
        _raise_invalid_mcp_configuration(_validation_error_summary(exc), cause=exc)
    if check_installation_ids and ambiguous_installation_ids(_raw_mcp_servers(raw_data)):
        _raise_invalid_mcp_configuration("Duplicate MCP installation IDs; remove conflicting entries or assign unique capability IDs in the deployment configuration")
    try:
        validate_mcp_task_config_snapshot(candidate)
    except McpTaskConfigurationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return candidate


class _McpCommittedReconciliationError(RuntimeError):
    """A committed config could not install its local binding fence."""

    def __init__(self, pending: McpReconciliationPending) -> None:
        super().__init__("MCP configuration was saved, but local cache reconciliation failed")
        self.pending = pending


def _commit_mcp_config_write(
    config_path: Path,
    raw_data: dict,
    *,
    previous_raw: dict,
    check_installation_ids: bool = True,
) -> McpReconciliationPending:
    """Persist one validated candidate and install its committed binding fence.

    ``previous_raw`` is the raw pre-mutation snapshot and is required: a
    controlled MCP write must never be able to silently skip the lifecycle
    generation update by omitting it.

    Must be called while the extensions-config write and file locks are held.
    The parsed candidate and the bytes on disk therefore describe the same
    transition even if another writer is waiting to re-add an identical server.
    """
    candidate = _validate_extensions_config_candidate(
        raw_data,
        check_installation_ids=check_installation_ids,
    )
    raw_data[LIFECYCLE_KEY] = plan_mcp_lifecycle(previous_raw, raw_data, candidate_config=candidate)
    # 重新拆开，让坚守的围栏看到我们刚写的分类账
    candidate = validate_raw_extensions_config(raw_data)
    atomic_write_extensions_config(config_path, raw_data)
    # 被禁用的服务器保留其存储 OAuth 的符。被移除的符不能再使用。
    forget_unconfigured_mcp_oauth_tokens(None, candidate.mcp_servers.keys())
    try:
        reload_extensions_config()
        return prepare_mcp_reconciliation(candidate, config_path=config_path)
    except Exception as exc:
        # 文件已经执行。 在此缓存条件下解析
        # 本地状态。 工人的外排包装器在此
        # 关键部分释放了配置锁后关闭了池中。
        raise _McpCommittedReconciliationError(fail_mcp_reconciliation(exc)) from exc


async def _run_drained_mcp_apply[**P, T](action: str, apply: Callable[P, T], /, *args: P.args) -> T:
    """Run one MCP config mutation drained across caller cancellation.

    The worker installs the committed transition while the extensions-config
    locks are held, then finishes teardown after those locks are released.
    ``await_drained`` keeps both phases attached to the request even when the
    client disconnects. Caller-facing ``HTTPException`` contracts and committed
    reconciliation failures already logged by the recovery layer re-raise
    unlogged through the persistence helper.
    """

    async def _apply_and_finish() -> T:
        try:
            return await run_drained_write(action, apply, (HTTPException, _McpCommittedReconciliationError), *args)
        except _McpCommittedReconciliationError as exc:
            # 写作落地了，但当地州只是被剥离了。
            # 完成在配置锁外的保守的拆解，然
            # 后报告不确定的结果而不是返回成功。
            await asyncio.to_thread(finish_mcp_reconciliation, exc.pending)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=("MCP configuration was saved, but local cache reconciliation failed; retry or restart SinopharmClaw before relying on the changed server."),
            ) from exc

    return await await_drained(_apply_and_finish())


def _apply_mcp_config_update(body: McpConfigUpdateRequest) -> dict:
    """Worker-thread body for :func:`update_mcp_configuration`.

    Resolving the config path, the existence probe, reading the raw JSON,
    writing the merged config, and reloading it are all blocking filesystem IO
    that must stay off the event loop. The merge is pure in-memory work but
    lives here too so the whole read-modify-write is a single worker hop.
    Returns the reloaded MCP server configs for the response.
    """
    # 在进入关键区之前先解决，所以每个编目都锁定
    # 了完整的读-修改-写周期的相同侧车服务路径。
    config_path = ExtensionsConfig.resolve_config_path()
    if config_path is None:
        config_path = ExtensionsConfig.default_config_path()
        logger.info(f"No existing extensions config found. Creating new config at: {config_path}")

    with extensions_config_write_lock, extensions_config_file_lock(config_path):
        # 从磁盘上装入原始(未解) JSON,用作合并源。
        # 这保留了 $VAR 嵌入值中的占位符和顶级密钥，
        # 如 mcpInterceptors,否则会丢失。
        raw_data = _load_raw_extensions_config(config_path, create=True)
        raw_servers = _raw_mcp_servers(raw_data)
        raw_other_keys: dict = {}
        raw_skills: dict[str, dict] | None = None
        if isinstance(raw_data.get("skills"), dict):
            raw_skills = raw_data["skills"]
        # 保存任何超出 mcpServers /技能的顶级密钥
        for key, value in raw_data.items():
            if key not in ("mcpServers", "skills"):
                raw_other_keys[key] = value

        # 将即将到来的服务器配置与原始的磁盘上机密合并
        merged_servers: dict[str, McpServerConfigResponse] = {}
        for name, incoming in body.mcp_servers.items():
            raw_server = raw_servers.get(name)
            if raw_server is not None:
                merged = _merge_preserving_secrets(
                    incoming,
                    _mcp_server_response_from_raw(name, raw_server),
                )
            else:
                merged = incoming
            _ensure_no_masked_secrets(merged)
            merged_servers[name] = merged

        # 构建配置数据， 从原始文件中保存所有顶级密钥
        config_data = dict(raw_other_keys)
        config_data["mcpServers"] = {name: server.model_dump() for name, server in merged_servers.items()}
        if raw_skills is None:
            current_config = get_extensions_config()
            raw_skills = {name: {"enabled": skill.enabled} for name, skill in current_config.skills.items()}
        config_data["skills"] = raw_skills

        pending = _commit_mcp_config_write(config_path, config_data, previous_raw=copy.deepcopy(raw_data))

    try:
        logger.info(f"MCP configuration updated and saved to: {config_path}")
        return _mcp_server_responses_from_committed_raw(config_data)
    finally:
        finish_mcp_reconciliation(pending)


def _apply_mcp_server_state_update(body: McpServerStateUpdateRequest) -> dict:
    """Update one server state while preserving the raw extensions config."""
    config_path = ExtensionsConfig.resolve_config_path()
    if config_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"MCP server '{body.server_name}' not found",
        )

    with extensions_config_write_lock, extensions_config_file_lock(config_path):
        if not config_path.exists():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"MCP server '{body.server_name}' not found",
            )

        raw_data = _load_raw_extensions_config(config_path, create=False)
        previous_raw = copy.deepcopy(raw_data)
        raw_servers = _raw_mcp_servers(raw_data)
        if body.server_name not in raw_servers:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"MCP server '{body.server_name}' not found",
            )
        raw_server = raw_servers[body.server_name]
        target_server = _mcp_server_response_from_raw(body.server_name, raw_server)

        if body.enabled:
            _validate_mcp_update_request(
                McpConfigUpdateRequest(
                    mcp_servers={body.server_name: target_server},
                )
            )

        raw_server["enabled"] = body.enabled
        pending = _commit_mcp_config_write(config_path, raw_data, previous_raw=previous_raw)

    try:
        logger.info("MCP server %s enabled state updated to %s", body.server_name, body.enabled)
        return _mcp_server_responses_from_committed_raw(raw_data)
    finally:
        finish_mcp_reconciliation(pending)


def _mcp_config_path(*, create: bool) -> Path:
    """Resolve the shared extensions config path for a targeted mutation."""
    config_path = ExtensionsConfig.resolve_config_path()
    if config_path is None:
        if create:
            config_path = ExtensionsConfig.default_config_path()
            logger.info("No existing extensions config found. Creating new config at: %s", config_path)
        else:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="MCP configuration not found",
            )
    return config_path


def _load_raw_extensions_config(config_path: Path, *, create: bool) -> dict:
    if config_path.exists():
        try:
            return read_raw_extensions_config(config_path)
        except ValueError as exc:
            _raise_invalid_mcp_configuration(str(exc), cause=exc)
    if not create:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP configuration not found",
        )
    return {}


def _raw_mcp_servers(raw_data: dict) -> dict[str, dict]:
    raw_servers = raw_data.get("mcpServers", {})
    if not isinstance(raw_servers, dict):
        _raise_invalid_mcp_configuration("`mcpServers` must be a JSON object")
    return raw_servers


def _mcp_server_responses_from_raw(raw_data: dict) -> dict[str, McpServerConfigResponse]:
    """Build editable API models without expanding environment placeholders."""
    return {name: _mcp_server_response_from_raw(name, server) for name, server in _raw_mcp_servers(raw_data).items()}


def _mcp_server_responses_from_committed_raw(raw_data: dict) -> dict[str, McpServerConfigResponse]:
    """Build a committed write's response without exposing conversion errors."""
    try:
        return _mcp_server_responses_from_raw(raw_data)
    except Exception as exc:
        logger.error("MCP configuration was saved, but response construction failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="MCP configuration was saved, but constructing the response failed; retry or inspect Gateway logs.",
        ) from exc


def _load_raw_mcp_server_responses() -> dict[str, McpServerConfigResponse]:
    """Read editable MCP server definitions under the shared config lock."""
    config_path = ExtensionsConfig.resolve_config_path()
    if config_path is None:
        return {}

    with extensions_config_write_lock, extensions_config_file_lock(config_path):
        raw_data = _load_raw_extensions_config(config_path, create=False)
        return _mcp_server_responses_from_raw(raw_data)


def _ensure_skills_key(raw_data: dict) -> None:
    if isinstance(raw_data.get("skills"), dict):
        return
    current_config = get_extensions_config()
    raw_data["skills"] = {name: {"enabled": skill.enabled} for name, skill in current_config.skills.items()}


def _apply_mcp_servers_create(body: McpConfigUpdateRequest) -> dict:
    """Atomically add servers without replacing entries already on disk."""
    config_path = _mcp_config_path(create=True)
    with extensions_config_write_lock, extensions_config_file_lock(config_path):
        raw_data = _load_raw_extensions_config(config_path, create=True)
        previous_raw = copy.deepcopy(raw_data)
        raw_servers = _raw_mcp_servers(raw_data)
        duplicate = next((name for name in body.mcp_servers if name in raw_servers), None)
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"MCP server '{duplicate}' already exists",
            )

        for name, incoming in body.mcp_servers.items():
            _ensure_no_masked_secrets(incoming)
            raw_servers[name] = incoming.model_dump()
        raw_data["mcpServers"] = raw_servers
        _ensure_skills_key(raw_data)
        pending = _commit_mcp_config_write(config_path, raw_data, previous_raw=previous_raw)

    try:
        logger.info("Added MCP servers: %s", ", ".join(body.mcp_servers))
        return _mcp_server_responses_from_committed_raw(raw_data)
    finally:
        finish_mcp_reconciliation(pending)


def _apply_mcp_server_config_update(body: McpServerConfigUpdateRequest) -> dict:
    """Atomically replace one server while preserving concurrent sibling edits."""
    config_path = _mcp_config_path(create=False)
    with extensions_config_write_lock, extensions_config_file_lock(config_path):
        raw_data = _load_raw_extensions_config(config_path, create=False)
        previous_raw = copy.deepcopy(raw_data)
        raw_servers = _raw_mcp_servers(raw_data)
        if body.server_name not in raw_servers:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"MCP server '{body.server_name}' not found",
            )
        existing_server = _mcp_server_response_from_raw(body.server_name, raw_servers[body.server_name])

        merged = _merge_preserving_secrets(
            body.server,
            existing_server,
            preserve_omitted_fields=False,
        )
        _ensure_no_masked_secrets(merged)
        raw_servers[body.server_name] = merged.model_dump()
        raw_data["mcpServers"] = raw_servers
        pending = _commit_mcp_config_write(config_path, raw_data, previous_raw=previous_raw)

    try:
        logger.info("Updated MCP server: %s", body.server_name)
        return _mcp_server_responses_from_committed_raw(raw_data)
    finally:
        finish_mcp_reconciliation(pending)


def _apply_mcp_server_delete(server_name: str) -> dict:
    """Atomically remove one server while preserving every sibling entry."""
    config_path = _mcp_config_path(create=False)
    with extensions_config_write_lock, extensions_config_file_lock(config_path):
        raw_data = _load_raw_extensions_config(config_path, create=False)
        previous_raw = copy.deepcopy(raw_data)
        raw_servers = _raw_mcp_servers(raw_data)
        if server_name not in raw_servers:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"MCP server '{server_name}' not found",
            )

        del raw_servers[server_name]
        raw_data["mcpServers"] = raw_servers
        # 排除不能引入相撞 ID,即使遗留
        # 的相撞对仍然存在，也允许逐步恢复。
        pending = _commit_mcp_config_write(
            config_path,
            raw_data,
            previous_raw=previous_raw,
            check_installation_ids=False,
        )

    try:
        logger.info("Deleted MCP server: %s", server_name)
        return _mcp_server_responses_from_committed_raw(raw_data)
    finally:
        finish_mcp_reconciliation(pending)


@router.post(
    "/mcp/cache/reset",
    response_model=McpCacheResetResponse,
    summary="Reset MCP Tools Cache",
    description=("Publish an MCP cache generation beside the runtime config and retire cached tools and pooled sessions so workers sharing that directory reload on next use."),
)
async def reset_mcp_tools_cache_endpoint(request: Request) -> McpCacheResetResponse:
    """Reset cached MCP tools and persistent sessions across Gateway workers.

    The next agent run or tool lookup will reload tools from the configured MCP
    servers. A durable marker next to the runtime-editable extensions config
    carries the invalidation to peer workers even when the config itself did
    not change (for example, a remote server changed ``tools/list``).
    """
    await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
    generation = await asyncio.to_thread(publish_mcp_tools_cache_reset)
    if generation is None:
        return McpCacheResetResponse(
            success=True,
            scope="process",
            message="MCP tools cache reset in the current Gateway process. Tools will reload on next use.",
        )
    return McpCacheResetResponse(
        success=True,
        scope="shared_config",
        message="MCP tools cache reset published through the shared config directory. Tools will reload on next use.",
    )


@router.put(
    "/mcp/config",
    response_model=McpConfigResponse,
    summary="Update MCP Configuration",
    description="Update Model Context Protocol (MCP) server configurations and save to file.",
)
async def update_mcp_configuration(request: Request, body: McpConfigUpdateRequest) -> McpConfigResponse:
    """Update the MCP configuration.

    This will:
    1. Save the new configuration to the mcp_config.json file
    2. Reload the configuration cache
    3. Reset MCP tools cache to trigger reinitialization

    Args:
        request: The new MCP configuration to save.

    Returns:
        The updated MCP configuration.

    Raises:
        HTTPException: 500 if the configuration file cannot be written.

    Example Request:
        ```json
        {
            "mcp_servers": {
                "github": {
                    "enabled": true,
                    "command": "npx",
                    "args": ["-y", "@modelcontextprotocol/server-github"],
                    "env": {"GITHUB_TOKEN": "$GITHUB_TOKEN"},
                    "description": "GitHub MCP server for repository operations"
                }
            }
        }
        ```
    """
    try:
        await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
        _validate_mcp_update_request(body)

        # 卸载被屏蔽的已修改的文字 extensions_config.json
        # (路径解析、存在探测、原始读取、合并写取、
        # 再装入)。 extensions_config_write_lock
        # 整个 RMW,因此它会保留原子并针对技能路由
        # 器(此文件的另一作者)进行序列化，即使这个请求被取消中写。
        reloaded_servers = await _run_drained_mcp_apply("MCP configuration update", _apply_mcp_config_update, body)

        servers = {name: _mask_server_config(McpServerConfigResponse(**server.model_dump())) for name, server in reloaded_servers.items()}
        return McpConfigResponse(mcp_servers=servers)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to update MCP configuration: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update MCP configuration")


@router.post(
    "/mcp/config/servers",
    response_model=McpConfigResponse,
    summary="Add MCP Servers",
    description="Add one or more MCP servers without replacing existing configurations.",
)
async def create_mcp_servers(request: Request, body: McpConfigUpdateRequest) -> McpConfigResponse:
    """Add servers atomically and reject names that already exist."""
    try:
        await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
        _validate_mcp_update_request(body)
        reloaded_servers = await _run_drained_mcp_apply("MCP servers create", _apply_mcp_servers_create, body)

        servers = {name: _mask_server_config(McpServerConfigResponse(**server.model_dump())) for name, server in reloaded_servers.items()}
        return McpConfigResponse(mcp_servers=servers)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to add MCP servers: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to add MCP servers")


@router.put(
    "/mcp/config/server",
    response_model=McpConfigResponse,
    summary="Update MCP Server",
    description="Replace one MCP server without replacing sibling configurations.",
)
async def update_mcp_server(request: Request, body: McpServerConfigUpdateRequest) -> McpConfigResponse:
    """Update one existing server and reload the MCP tool cache."""
    try:
        await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
        _validate_mcp_update_request(
            McpConfigUpdateRequest(mcp_servers={body.server_name: body.server}),
            enforce_execution_policy=body.server.enabled,
        )
        reloaded_servers = await _run_drained_mcp_apply("MCP server config update", _apply_mcp_server_config_update, body)

        servers = {name: _mask_server_config(McpServerConfigResponse(**server.model_dump())) for name, server in reloaded_servers.items()}
        return McpConfigResponse(mcp_servers=servers)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to update MCP server %s: %s", body.server_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update MCP server")


@router.delete(
    "/mcp/config/servers/{server_name:path}",
    response_model=McpConfigResponse,
    summary="Delete MCP Server",
    description="Delete one MCP server without replacing sibling configurations.",
)
async def delete_mcp_server(request: Request, server_name: str) -> McpConfigResponse:
    """Delete one existing server and reload the MCP tool cache."""
    try:
        await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
        reloaded_servers = await _run_drained_mcp_apply("MCP server delete", _apply_mcp_server_delete, server_name)

        servers = {name: _mask_server_config(McpServerConfigResponse(**server.model_dump())) for name, server in reloaded_servers.items()}
        return McpConfigResponse(mcp_servers=servers)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to delete MCP server %s: %s", server_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete MCP server")


@router.patch(
    "/mcp/config",
    response_model=McpConfigResponse,
    summary="Update MCP Server State",
    description="Enable or disable one MCP server without replacing the full extensions configuration.",
)
async def update_mcp_server_state(request: Request, body: McpServerStateUpdateRequest) -> McpConfigResponse:
    """Enable or disable one MCP server and reload the MCP tool cache."""
    try:
        await require_admin_user(request, detail=_ADMIN_REQUIRED_DETAIL)
        reloaded_servers = await _run_drained_mcp_apply("MCP server state update", _apply_mcp_server_state_update, body)

        servers = {name: _mask_server_config(McpServerConfigResponse(**server.model_dump())) for name, server in reloaded_servers.items()}
        return McpConfigResponse(mcp_servers=servers)
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to update MCP server %s state: %s", body.server_name, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update MCP server state")
