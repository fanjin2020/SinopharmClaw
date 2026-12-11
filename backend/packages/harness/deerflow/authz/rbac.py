"""Built-in RBAC authorization provider.

Reads a role→resource policy from config and compiles it into immutable
structures at construction time. Deny always wins over allow. Unknown or
missing roles raise ``ValueError`` (not a silent allow) so that the execution
layer's ``fail_closed`` can make the final decision.

See ``docs/plans/2026-07-15-authz-phase1a-implementation-plan.md`` §3.3 for
the full semantic table.
"""

from __future__ import annotations

from typing import Any

from deerflow.authz.provider import (
    AuthzDecision,
    AuthzReason,
    AuthzRequest,
    Principal,
)

# 明确资源类型 → 配置键映射。 防止静态误看当
# ``AuthzRequest.resource`` (单声道， e.g.
# "工具") 配置键不匹配时(平面， e.g. "工具").
_RESOURCE_POLICY_KEYS: dict[str, str] = {
    "tool": "tools",
    "model": "models",
    "skill": "skills",
    "sandbox": "sandbox",
    "mcp_server": "mcp_servers",
    "route": "routes",
    # 插件资源。 左侧是请求 ``resource``, 右侧是
    # ``config.yaml`` 键。 ``plugin_management`` 真正是
    # 自成型的( 如 ``sandbox`` ), 因此同名的配置密钥是合法的;
    # ``plugin_action``,而使
    # 用它作为配置密钥在构建时被拒绝。没有政策
    # 密钥的资源是不受限制的，这是记录的部署的
    # 不突破路径，可以不经列出这些密钥而授权。
    "plugin_action": "plugin_actions",
    "plugin_management": "plugin_management",
}

_ALL = object()  # 代表"让所有候选人都参加"
_ABSENT = object()  # 指"密钥在dict中不存在"的 sentinel 意思是"密钥在dict中不存在"


# 资源政策命令中唯一支持的密钥。 任何其它密钥( typos,
# 未知的字段) 都会在构建时被拒绝， 以防止默默的误赠。
_SUPPORTED_POLICY_KEYS: frozenset[str] = frozenset({"allow", "deny"})


def _require_non_empty_string(value: object, *, field: str) -> str:
    """Return a validated request identifier or raise a stable boundary error."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string, got {value!r}")
    return value


class _CompiledPolicy:
    """Immutable, pre-validated policy for a single (role, resource_type) pair."""

    __slots__ = ("allowed", "denied")

    def __init__(self, *, allowed: frozenset[str] | object, denied: frozenset[str]):
        self.allowed = allowed
        self.denied = denied

    def is_allowed(self, target: str) -> bool:
        # 拒绝总是赢。
        if target in self.denied:
            return False
        if self.allowed is _ALL:
            return True
        return target in self.allowed


class RbacAuthorizationProvider:
    """Built-in role-based authorization provider.

    Configured via ``roles`` mapping where each role maps resource-type keys
    to ``{allow: ..., deny: [...]}`` policies. Policy configuration is fully
    validated at construction; the request path validates identifiers before
    performing membership checks.

    Policies are scoped by role, resource, and target. ``AuthzRequest.action``
    is accepted for protocol compatibility but is not a rule dimension in this
    built-in provider.

    Example config::

        roles:
          admin:
            tools: {allow: "*"}
          user:
            tools: {allow: "*", deny: ["update_agent"]}
          guest:
            tools: {allow: ["web_search", "read_file"]}
    """

    name = "rbac"

    def __init__(self, *, roles: dict[str, Any] | object = _ABSENT, **kwargs: Any) -> None:
        if kwargs:
            raise ValueError(f"unknown provider config keys {sorted(kwargs, key=repr)}; supported: ['roles']")
        if roles is _ABSENT:
            raise ValueError("missing required provider config key 'roles'")
        if not isinstance(roles, dict):
            raise ValueError(f"roles must be a dict, got {type(roles).__name__}")

        # 把所有政策都写到前面
        self._policies: dict[tuple[str, str], _CompiledPolicy] = {}
        self._known_roles: frozenset[str] = frozenset(roles.keys())

        for role_name, role_config in roles.items():
            if not isinstance(role_name, str) or not role_name:
                raise ValueError(f"role name must be a non-empty string, got {role_name!r}")
            if not isinstance(role_config, dict):
                raise ValueError(f"role '{role_name}' config must be a dict, got {type(role_config).__name__}")

            for resource_key, resource_policy in role_config.items():
                if not isinstance(resource_key, str) or not resource_key:
                    raise ValueError(f"role '{role_name}' has invalid resource key {resource_key!r}")
                mapped_resource_key = _RESOURCE_POLICY_KEYS.get(resource_key)
                if mapped_resource_key is not None and mapped_resource_key != resource_key:
                    raise ValueError(f"role '{role_name}' resource key '{resource_key}' is a reserved request alias; use '{mapped_resource_key}' in RBAC config")
                if not isinstance(resource_policy, dict):
                    raise ValueError(f"role '{role_name}' resource '{resource_key}' must be a dict, got {type(resource_policy).__name__}")

                compiled = self._compile_resource_policy(role_name, resource_key, resource_policy)
                self._policies[(role_name, resource_key)] = compiled

    @property
    def known_roles(self) -> frozenset[str]:
        """Role names declared in the ``roles`` configuration.

        Management surfaces (e.g. the Gateway's admin role-assignment API)
        use this to validate that an operator only assigns roles the provider
        actually has policies for.
        """
        return self._known_roles

    def validate_role(self, role: str, *, field: str = "role") -> None:
        """Fail fast when an operator-configured role is not defined."""
        role = _require_non_empty_string(role, field=field)
        if role not in self._known_roles:
            if field == "role":
                raise ValueError(f"Unknown role '{role}'; known roles: {sorted(self._known_roles)}")
            raise ValueError(f"{field} '{role}' is not defined; known roles: {sorted(self._known_roles)}")

    @staticmethod
    def _compile_resource_policy(
        role_name: str,
        resource_key: str,
        policy: dict[str, Any],
    ) -> _CompiledPolicy:
        """Validate and compile a single resource policy into immutable structures.

        Distinguishes "key absent" (use default) from "key present but null"
        (invalid — reject). Unknown keys (typos) are rejected to prevent
        silent mis-grants.
        """
        # -- -- 拒绝未知的密钥( 抓取“ 慢” 等打字) -- -- --
        unknown_keys = set(policy.keys()) - _SUPPORTED_POLICY_KEYS
        if unknown_keys:
            raise ValueError(f"role '{role_name}' resource '{resource_key}': unknown policy keys {sorted(unknown_keys, key=repr)}; supported: {sorted(_SUPPORTED_POLICY_KEYS)}")

        # - 允许 -- --
        raw_allow = policy.get("allow", _ABSENT)
        if raw_allow is _ABSENT:
            allowed: frozenset[str] | object = _ALL  # 缺少允许 = 允许全部( 仍然适用 )
        elif raw_allow is None:
            raise ValueError(f"role '{role_name}' resource '{resource_key}': allow must not be null; omit the key, or use '*' / bool / list")
        elif raw_allow is True:
            allowed = _ALL
        elif raw_allow is False:
            allowed = frozenset()  # 允许: false =拒绝所有
        elif isinstance(raw_allow, str):
            if raw_allow == "*":
                allowed = _ALL
            else:
                raise ValueError(f"role '{role_name}' resource '{resource_key}': allow string must be '*', got {raw_allow!r}")
        elif isinstance(raw_allow, (list, tuple)):
            for item in raw_allow:
                if not isinstance(item, str) or not item:
                    raise ValueError(f"role '{role_name}' resource '{resource_key}': allow list contains non-string or empty item {item!r}")
            allowed = frozenset(raw_allow)
        else:
            raise ValueError(f"role '{role_name}' resource '{resource_key}': allow must be '*', bool, or list of strings, got {type(raw_allow).__name__}")

        # - 否认 - -
        raw_deny = policy.get("deny", _ABSENT)
        if raw_deny is _ABSENT or raw_deny is None:
            if raw_deny is None:
                raise ValueError(f"role '{role_name}' resource '{resource_key}': deny must not be null; omit the key for no deny list")
            denied: frozenset[str] = frozenset()
        elif isinstance(raw_deny, (list, tuple)):
            for item in raw_deny:
                if not isinstance(item, str) or not item:
                    raise ValueError(f"role '{role_name}' resource '{resource_key}': deny list contains non-string or empty item {item!r}")
            denied = frozenset(raw_deny)
        else:
            raise ValueError(f"role '{role_name}' resource '{resource_key}': deny must be a list of strings, got {type(raw_deny).__name__}")

        return _CompiledPolicy(allowed=allowed, denied=denied)

    def _resolve_policy(
        self,
        principal: Principal,
        resource: str,
        *,
        resource_field: str = "resource",
    ) -> _CompiledPolicy | None:
        """Look up the compiled policy for (role, resource_type).

        Returns ``None`` if no policy is configured for this role+resource
        (meaning: unrestricted). Raises ``ValueError`` for invalid resource
        identifiers and unknown or missing roles.
        """
        role = principal.role
        if role is None or role == "":
            raise ValueError("Principal has no role; cannot evaluate RBAC policy")

        self.validate_role(role)

        resource = _require_non_empty_string(resource, field=resource_field)
        resource_key = _RESOURCE_POLICY_KEYS.get(resource, resource)
        return self._policies.get((role, resource_key))

    def authorize(self, request: AuthzRequest) -> AuthzDecision:
        """Evaluate a single authorization request."""
        policy = self._resolve_policy(request.principal, request.resource)
        target = _require_non_empty_string(request.target, field="target")
        if policy is None:
            # 对该角色+资源没有政策限制。
            return AuthzDecision(
                allow=True,
                reasons=[AuthzReason(code="authz.no_policy", message="no policy configured")],
                policy_id="rbac:unrestricted",
            )

        if policy.is_allowed(target):
            return AuthzDecision(
                allow=True,
                reasons=[AuthzReason(code="authz.allowed")],
                policy_id="rbac:allow",
            )
        return AuthzDecision(
            allow=False,
            reasons=[
                AuthzReason(
                    code="authz.denied",
                    message=f"role '{request.principal.role}' is denied '{target}' on resource '{request.resource}'",
                )
            ],
            policy_id="rbac:deny",
        )

    async def aauthorize(self, request: AuthzRequest) -> AuthzDecision:
        return self.authorize(request)

    def filter_resources(
        self,
        principal: Principal,
        resource_type: str,
        candidates: list[str],
    ) -> list[str]:
        """Batch visibility filter.

        Preserves candidate order and duplicates, never adds items, and raises
        the same role/resource errors as :meth:`authorize`.
        """
        policy = self._resolve_policy(principal, resource_type, resource_field="resource_type")
        if not isinstance(candidates, list):
            raise ValueError(f"candidates must be a list, got {type(candidates).__name__}")
        validated_candidates = [_require_non_empty_string(candidate, field=f"candidates[{index}]") for index, candidate in enumerate(candidates)]
        if policy is None:
            return validated_candidates

        return [candidate for candidate in validated_candidates if policy.is_allowed(candidate)]
