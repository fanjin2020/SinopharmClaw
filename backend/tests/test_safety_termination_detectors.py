"""Unit tests for SafetyTerminationDetector built-ins."""

from langchain_core.messages import AIMessage

from sinopharm.agents.middlewares.safety_termination_detectors import (
    AnthropicRefusalDetector,
    GeminiSafetyDetector,
    OpenAICompatibleContentFilterDetector,
    SafetyTermination,
    SafetyTerminationDetector,
    default_detectors,
)


def _ai(*, content="", tool_calls=None, response_metadata=None, additional_kwargs=None) -> AIMessage:
    return AIMessage(
        content=content,
        tool_calls=tool_calls or [],
        response_metadata=response_metadata or {},
        additional_kwargs=additional_kwargs or {},
    )


class TestOpenAICompatibleContentFilterDetector:
    def test_default_matches_content_filter(self):
        d = OpenAICompatibleContentFilterDetector()
        hit = d.detect(_ai(response_metadata={"finish_reason": "content_filter"}))
        assert hit is not None
        assert hit.detector == "openai_compatible_content_filter"
        assert hit.reason_field == "finish_reason"
        assert hit.reason_value == "content_filter"

    def test_case_insensitive_match(self):
        d = OpenAICompatibleContentFilterDetector()
        assert d.detect(_ai(response_metadata={"finish_reason": "CONTENT_FILTER"})) is not None

    def test_other_finish_reasons_pass_through(self):
        d = OpenAICompatibleContentFilterDetector()
        assert d.detect(_ai(response_metadata={"finish_reason": "stop"})) is None
        assert d.detect(_ai(response_metadata={"finish_reason": "tool_calls"})) is None
        assert d.detect(_ai(response_metadata={"finish_reason": "length"})) is None

    def test_missing_metadata_passes_through(self):
        d = OpenAICompatibleContentFilterDetector()
        assert d.detect(_ai()) is None

    def test_non_string_finish_reason_passes_through(self):
        # 一些适配器可能藏匿一个电文或电文——不能提起。
        d = OpenAICompatibleContentFilterDetector()
        assert d.detect(_ai(response_metadata={"finish_reason": 42})) is None
        assert d.detect(_ai(response_metadata={"finish_reason": {"value": "content_filter"}})) is None

    def test_falls_back_to_additional_kwargs(self):
        # 后遗症适配器表面 finish_reason 至 additional_kwargs.
        d = OpenAICompatibleContentFilterDetector()
        hit = d.detect(_ai(additional_kwargs={"finish_reason": "content_filter"}))
        assert hit is not None

    def test_configurable_extra_values(self):
        # 中文提供方有时会使用说出语的活字。
        d = OpenAICompatibleContentFilterDetector(finish_reasons=["content_filter", "sensitive", "violation"])
        assert d.detect(_ai(response_metadata={"finish_reason": "sensitive"})) is not None
        assert d.detect(_ai(response_metadata={"finish_reason": "violation"})) is not None
        # 原始的代号仍然匹配。
        assert d.detect(_ai(response_metadata={"finish_reason": "content_filter"})) is not None

    def test_carries_azure_content_filter_results(self):
        d = OpenAICompatibleContentFilterDetector()
        filter_results = {"hate": {"filtered": True, "severity": "high"}}
        hit = d.detect(
            _ai(
                response_metadata={
                    "finish_reason": "content_filter",
                    "content_filter_results": filter_results,
                },
            )
        )
        assert hit is not None
        assert hit.extras["content_filter_results"] == filter_results


class TestAnthropicRefusalDetector:
    def test_default_matches_refusal(self):
        hit = AnthropicRefusalDetector().detect(_ai(response_metadata={"stop_reason": "refusal"}))
        assert hit is not None
        assert hit.reason_field == "stop_reason"
        assert hit.reason_value == "refusal"

    def test_other_stop_reasons_pass_through(self):
        d = AnthropicRefusalDetector()
        assert d.detect(_ai(response_metadata={"stop_reason": "end_turn"})) is None
        assert d.detect(_ai(response_metadata={"stop_reason": "tool_use"})) is None
        assert d.detect(_ai(response_metadata={"stop_reason": "max_tokens"})) is None

    def test_anthropic_does_not_steal_finish_reason(self):
        # 一条 OpenAI 信息不得意外地绊倒了Anthropic探测器。
        assert AnthropicRefusalDetector().detect(_ai(response_metadata={"finish_reason": "content_filter"})) is None


class TestGeminiSafetyDetector:
    def test_default_set_covers_documented_reasons(self):
        d = GeminiSafetyDetector()
        for reason in (
            # 文本安全
            "SAFETY",
            "BLOCKLIST",
            "PROHIBITED_CONTENT",
            "SPII",
            "RECITATION",
            # 图像安全
            "IMAGE_SAFETY",
            "IMAGE_PROHIBITED_CONTENT",
            "IMAGE_RECITATION",
        ):
            assert d.detect(_ai(response_metadata={"finish_reason": reason})) is not None, reason

    def test_normal_termination_passes_through(self):
        d = GeminiSafetyDetector()
        assert d.detect(_ai(response_metadata={"finish_reason": "STOP"})) is None
        # MAX_TOKENS / LANGUAGE / NO_IMAGE / OTHER / IMAGE_OTHER /
        # MALFORMED_FUNCTION_CALL /
        # UNEXPECTED_TOOL_CALL 被故意排除在默认设定之外——它们要么是正
        # 常终止，能力不匹配，过于宽泛 OTHER,要么是工具调用协议出错。
        # 见 GeminiSafetyDetector docstring.
        for reason in (
            "MAX_TOKENS",
            "LANGUAGE",
            "NO_IMAGE",
            "OTHER",
            "IMAGE_OTHER",
            "MALFORMED_FUNCTION_CALL",
            "UNEXPECTED_TOOL_CALL",
            "FINISH_REASON_UNSPECIFIED",
        ):
            assert d.detect(_ai(response_metadata={"finish_reason": reason})) is None, reason

    def test_carries_safety_ratings(self):
        ratings = [{"category": "HARM_CATEGORY_HARASSMENT", "probability": "HIGH"}]
        hit = GeminiSafetyDetector().detect(
            _ai(
                response_metadata={
                    "finish_reason": "SAFETY",
                    "safety_ratings": ratings,
                },
            )
        )
        assert hit is not None
        assert hit.extras["safety_ratings"] == ratings


class TestDefaultDetectorSet:
    def test_default_set_returns_four_detectors(self):
        dets = default_detectors()
        names = {d.name for d in dets}
        assert names == {"openai_compatible_content_filter", "openai_responses_content_filter", "anthropic_refusal", "gemini_safety"}

    def test_default_set_returns_fresh_list(self):
        # 调用方突变不得影响后继呼叫。
        first = default_detectors()
        first.clear()
        second = default_detectors()
        assert len(second) == 4


class TestProtocolConformance:
    def test_builtins_satisfy_protocol(self):
        for d in default_detectors():
            assert isinstance(d, SafetyTerminationDetector)

    def test_safety_termination_is_frozen(self):
        t = SafetyTermination(detector="x", reason_field="finish_reason", reason_value="content_filter")
        try:
            t.detector = "y"  # type: ignore[misc]
        except Exception:
            return
        raise AssertionError("SafetyTermination should be frozen")
