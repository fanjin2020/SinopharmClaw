"""The anchor table and the single composition entry point.

This is where DeerFlow's stack shape is encoded. Two structural facts drive it:

* The stack is built at two nested points — `build_lead_runtime_middlewares()`
  produces the base, then `build_middlewares()` appends ~18 lead-specific
  middlewares that are all *inner* of it. MODEL_PHYSICAL lands in the second
  group, so extension injection must happen after the final list is assembled,
  never inside the base builder.
* First item in the list is the outermost wrapper (LangChain composition rule).
"""

from __future__ import annotations

from collections.abc import Sequence

from deerflow_extension_api import AgentBuildContext, AgentScope, Placement

from deerflow.extensions.anchors import (
    PlacementAnchor,
    inner_of_last,
    inner_of_last_after,
    innermost,
    outer_of,
    outer_of_last,
    outermost,
)
from deerflow.extensions.injection import inject_middlewares
from deerflow.extensions.ordering import assert_ordering
from deerflow.extensions.registry import LoadedExtensions


def _anchors() -> dict[Placement, PlacementAnchor]:
    from deerflow.agents.middlewares.clarification_middleware import ClarificationMiddleware
    from deerflow.agents.middlewares.llm_error_handling_middleware import LLMErrorHandlingMiddleware
    from deerflow.agents.middlewares.safety_finish_reason_middleware import SafetyFinishReasonMiddleware
    from deerflow.agents.middlewares.terminal_response_middleware import TerminalResponseMiddleware

    return {
        # 重试回回路圈外，所以一个逻辑决定即使
        # LLMErrorHandlingMiddleware在下方重试时，仍会保留一个事件。
        Placement.MODEL_LOGICAL: outer_of(LLMErrorHandlingMiddleware),
        # 内在的每个铅剂请求都变了。 故意 NOT 最内在的( ):
        # ClarificationMiddleware 今
        # 天坐在这里， 移动锚过去会改变“ 最后的要求” 是什么。
        # means.
        Placement.MODEL_PHYSICAL: PlacementAnchor.of(
            inner_of_last_after(
                SafetyFinishReasonMiddleware,
                after=(TerminalResponseMiddleware,),
            ),
            inner_of_last(TerminalResponseMiddleware),
            outer_of_last(ClarificationMiddleware),
            innermost(),
        ),
        Placement.TOOL_VISIBLE: outermost(),
        # 与可调用的工具相近，如链条允许。 故意地 NOT
        # inner_of ToolErrorHandlingMiddleware:
        # 后被修正的中件，如 ClarificationMiddleware
        # 也用包接工具调用来固定，因此将"
        # 行"的内在包装放在那里，而放置静静地停止了它所说的意义。
        #
        # ClarificationMiddleware 仍然是被所隔开的
        # 一环，形状与上行 MODEL_PHYSICAL 相同:它必须保
        # 持最后行(它短路与Command(goto= END )),它只
        # 截取过 ask_clarification ——它不会改变任何
        # 实际执行的工具的结果，所以 TOOL_RAW 仍然看到原始结果。
        Placement.TOOL_RAW: PlacementAnchor.of(
            outer_of_last(ClarificationMiddleware),
            innermost(),
        ),
        Placement.STANDARD: PlacementAnchor.of(
            outer_of(LLMErrorHandlingMiddleware),
            innermost(),
        ),
    }


class _AnchorTable(dict):
    """Resolve the table lazily so importing this module stays cheap and
    free of middleware import cycles."""

    _loaded = False

    def _ensure(self) -> None:
        if not _AnchorTable._loaded:
            self.update(_anchors())
            _AnchorTable._loaded = True

    def __getitem__(self, key):
        self._ensure()
        return dict.__getitem__(self, key)

    def get(self, key, default=None):
        self._ensure()
        return dict.get(self, key, default)

    def __iter__(self):
        self._ensure()
        return dict.__iter__(self)

    def __len__(self):
        self._ensure()
        return dict.__len__(self)

    def snapshot(self) -> dict[Placement, PlacementAnchor]:
        """Return a populated plain-dict copy.

        CPython's ``dict(subclass)`` fast path can copy the underlying storage
        without calling this class's lazy ``__iter__`` or ``__len__`` hooks.
        Callers that need a copy must therefore force resolution explicitly.
        """
        self._ensure()
        return dict(self)


PLACEMENT_ANCHORS = _AnchorTable()


def _placement_anchors_for_scope(scope: AgentScope) -> dict[Placement, PlacementAnchor]:
    if scope != AgentScope.SUBAGENT:
        return PLACEMENT_ANCHORS

    from deerflow.agents.middlewares.system_message_coalescing_middleware import SystemMessageCoalescingMiddleware

    anchors = PLACEMENT_ANCHORS.snapshot()
    anchors[Placement.MODEL_PHYSICAL] = PlacementAnchor.of(
        inner_of_last(SystemMessageCoalescingMiddleware),
        PLACEMENT_ANCHORS[Placement.MODEL_PHYSICAL],
    )
    return anchors


def compose_with_extensions(
    middlewares: Sequence[object],
    scope: AgentScope,
    ctx: AgentBuildContext | None,
    extensions: LoadedExtensions | None = None,
) -> list[object]:
    """Merge extension contributions into a fully-assembled stack and validate.

    Call this once, at the end of the outermost builder. Calling it inside the
    base builder would place MODEL_PHYSICAL contributions above the ~18
    lead-specific middlewares appended afterwards.
    """
    from deerflow.extensions import get_agent_build_extensions, record_runtime_diagnostic

    resolved = extensions if extensions is not None else get_agent_build_extensions()

    if not resolved.has_middleware_contributors:
        assert_ordering(middlewares, {})
        return middlewares if isinstance(middlewares, list) else list(middlewares)

    if ctx is None:
        raise ValueError("AgentBuildContext is required when middleware extensions are loaded")

    result = list(middlewares)

    result, provenance, diagnostics = inject_middlewares(
        result,
        _placement_anchors_for_scope(scope),
        scope,
        ctx,
        resolved,
        isolation_diagnostic_sink=record_runtime_diagnostic,
    )
    _record_diagnostics(diagnostics)
    assert_ordering(result, provenance)
    return result


def _record_diagnostics(diagnostics) -> None:
    """Diagnostics raised while building a stack are logged by their producers;
    this hook exists so the Gateway can also surface them on app.state."""
    from deerflow.extensions import record_runtime_diagnostics

    record_runtime_diagnostics(diagnostics)


def middleware_implements(middleware: object, hook_name: str) -> bool:
    """Whether ``middleware`` actually overrides ``hook_name``.

    Placement guarantees are per hook chain, not per list index: a middleware's
    position only means something on the chains it participates in. This is how
    the guarantee tests tell participation from mere presence.
    """
    from langchain.agents.middleware import AgentMiddleware

    own = getattr(type(middleware), hook_name, None)
    base = getattr(AgentMiddleware, hook_name, None)
    return own is not None and own is not base
