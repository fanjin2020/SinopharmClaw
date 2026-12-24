"""Built-in guardrail providers that ship with Sinopharm."""

from sinopharm.guardrails.provider import GuardrailDecision, GuardrailReason, GuardrailRequest


class AllowlistProvider:
    """Simple allowlist/denylist provider. No external dependencies."""

    name = "allowlist"
    policy_id = "sinopharm.guardrails.allowlist"
    policy_version = "1.0.0"

    def __init__(self, *, allowed_tools: list[str] | None = None, denied_tools: list[str] | None = None):
        # 区分“ 不配置允许列表” None - > 允许全部)
        # 从一个明确空的允许列表 ([ ] - > 不允许任
        # 何内容。 真实度测试会崩溃为 None 失败时允许访
        # 问， 当操作员打算允许任何内容时， 让每个工具都通过。
        self._allowed = set(allowed_tools) if allowed_tools is not None else None
        self._denied = set(denied_tools) if denied_tools else set()

    def release_policy_parameters(self) -> dict[str, object]:
        return {
            "allowed_tools": None if self._allowed is None else sorted(self._allowed),
            "denied_tools": sorted(self._denied),
        }

    def evaluate(self, request: GuardrailRequest) -> GuardrailDecision:
        if self._allowed is not None and request.tool_name not in self._allowed:
            return GuardrailDecision(allow=False, reasons=[GuardrailReason(code="oap.tool_not_allowed", message=f"tool '{request.tool_name}' not in allowlist")])
        if request.tool_name in self._denied:
            return GuardrailDecision(allow=False, reasons=[GuardrailReason(code="oap.tool_not_allowed", message=f"tool '{request.tool_name}' is denied")])
        return GuardrailDecision(allow=True, reasons=[GuardrailReason(code="oap.allowed")])

    async def aevaluate(self, request: GuardrailRequest) -> GuardrailDecision:
        return self.evaluate(request)
