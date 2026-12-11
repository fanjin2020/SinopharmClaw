"""Memory manager contract + pluggable backend factory.

This module is the shared, backend-agnostic core of the memory package. It
defines the :class:`MemoryManager` interface (9 methods) that every backend
implements, plus a singleton :func:`get_memory_manager` factory that resolves
the active backend from ``MemoryConfig.manager_class``.

Swap backend = drop a ``backends/<name>/`` folder exposing ``MANAGER_CLASS``
and set ``manager_class: <name>``. Nothing else in deer-flow changes.

Scope note: this phase is *pluggable only*, not black-box. Agent-side
conventions (``enabled`` gating at call sites, ``<memory>`` wrapping in
``_get_memory_context``) stay where they are; they are backend-agnostic and
do not impede pluggability.
"""

from __future__ import annotations

import importlib
import inspect
import json
import logging
import os
import sys
import threading
from abc import abstractmethod
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from deerflow.config.memory_config import get_memory_config

logger = logging.getLogger(__name__)

# 后端包以 <this dir > /backends/ <name > /. 为单位
_BACKENDS_DIR = Path(__file__).parent / "backends"
# 哨兵属性每个后端的 _init_ 曝光 (a MemoryManager 子类).
_MANAGER_CLASS_ATTR = "MANAGER_CLASS"

# Singleton exactor +后端-注册缓存(由 reset_memory_manager 重置).
# _manager_lock卫所 get_memory_manager ()"被双检入地"(多条行走。
_memory_manager: MemoryManager | None = None
_backends_cache: dict[str, type[MemoryManager]] | None = None
_manager_lock = threading.Lock()
# 模拟管理器法官的配置签名是用。 ``memory.*`` 建造的，
# 记录为可热重装，但管理器单通(及其注入的法官)是一次建造。这样可以
# get_memory_manager ()在 memory.prescreen
# / memory.signal_classification
# 更改时只重建法官。 None =尚未建造(或重置)管理器。
_memory_judge_signature: str | None = None


def context_query_kwargs(get_context: Callable[..., str], query: str | None) -> dict[str, str | None]:
    """Pass the optional hint only when a backend accepts that keyword.

    Older plugins need no signature change. An uninspectable callable keeps
    the old call contract; backend TypeErrors must never trigger a retry.
    """
    if query is None:
        return {}
    try:
        parameters = inspect.signature(get_context).parameters.values()
    except (TypeError, ValueError):
        return {}
    if any(parameter.kind == inspect.Parameter.VAR_KEYWORD or (parameter.name == "query" and parameter.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)) for parameter in parameters):
        return {"query": query}
    return {}


class MemoryCallbacks:
    """Observability hooks for memory backends. Default implementations are
    no-ops; override the ones you need. The pre-LLM-call hook
    ``on_memory_llm_call`` mutates ``invoke_config`` before the LLM call so a
    tracer (e.g. langfuse) emits a span at the LLM boundary. (More hooks --
    post-extract / search / inject / error -- can be added when callers need
    them.)"""

    def on_memory_llm_call(
        self,
        invoke_config: dict[str, Any],
        *,
        thread_id: str | None,
        user_id: str | None,
        trace_id: str | None,
        model_name: str | None,
    ) -> None:
        """Pre-LLM-call: mutate ``invoke_config`` (e.g. merge trace metadata)
        before the backend invokes the model. Default: no-op."""

    def on_memory_llm_result(
        self,
        invoke_config: dict[str, Any],
        *,
        prompt: Any,
        response: Any,
        error: BaseException | None,
        duration_ms: float,
        model_name: str | None,
    ) -> None:
        """Post-LLM-call hook for host-owned observation. Default: no-op.

        This callback keeps the vendorable DeerMem backend independent from
        DeerFlow's extension API. It is invoked for both provider success and
        failure, and backend callers isolate exceptions raised by an
        implementation.
        """


class MemoryManagerError(RuntimeError):
    """Backend-neutral base error exposed at the MemoryManager boundary."""


class MemoryReadError(MemoryManagerError):
    """A required memory read failed, so callers must not continue without it."""


class MemoryConflictError(MemoryManagerError):
    """The requested write lost an optimistic-concurrency race."""


class MemoryCorruptionError(MemoryManagerError):
    """Persisted memory cannot be read safely."""


class MemoryManager(BaseModel):
    """Backend-neutral memory manager contract.

    A pydantic ``BaseModel`` (not a bare ``ABC``) so the contract gains field
    validation + serialization for free and shares the pydantic v2 type system
    with backend configs (e.g. ``DeerMemConfig``). Subclasses still MUST
    implement the ``@abstractmethod``s -- pydantic's ``ModelMetaclass`` derives
    from ``ABCMeta``, so unimplemented abstractmethods raise ``TypeError`` at
    instantiation (memory is persistent state; a backend missing ``add`` /
    ``get_context`` is a severe bug, caught at construction). Backend-private
    dependencies (storage / llm / queue / ...) are NOT fields -- they are
    ``PrivateAttr`` set in ``model_post_init`` (or ``from_config``), kept out of
    validation / serialization.

    Memories are bucketed per ``(agent_name, user_id)``; ``thread_id`` aligns
    with the deer-flow conversation thread. The contract is deliberately
    neutral so a third-party memory system can be adapted without deer-flow
    code changes:

    - :meth:`get_context` returns plain injection text; the *format* is the
      implementation's own choice and is NOT part of the contract (DeerMem
      does load + ``format_memory_for_injection``; another backend may do
      its own search + formatting).
    - :meth:`add` / :meth:`add_nowait` take raw conversation messages; any
      filtering / correction-/reinforcement-detection is the implementation's
      private concern (not on the contract).
    - No facts-model assumption: a backend need not store "facts" at all.

    Methods are tiered: tier-1 (``add`` / ``get_context``) are ``@abstractmethod``;
    tier-2 management ops and tier-3 optional hooks carry defaults (``raise
    NotImplementedError`` or a no-op) so a backend implements only what it
    supports. ``delete_memory`` / ``export_memory`` are dead contract (zero
    callers; ``/memory/export`` routes via ``get_memory``) kept available via the
    default raise.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # 后端-私人配置(factory passed it through). 后端需要解析 DeerMem ->
    # DeerMemConfig 的后端在 model_post_init / from_config 中完成。
    # None 被强迫去如此零配置 ``Backend(backend_config=None)``
    # 保留有效(BaseModel 否则将拒绝 None 用于一个字段(dict field).
    backend_config: dict[str, Any] = Field(default_factory=dict)
    # 操作模式镜像主机 ``MemoryConfig.mode`` ("中相""工具";
    # 厂牌 ``cfg.mode``。 不
    # 定的验证器需要工具模式后端支持搜索。
    mode: Literal["middleware", "tool"] = "middleware"
    # 观察回调(可选。 a ``MemoryCallbacks`` 例). 工厂注入
    # ``LangfuseMemoryCallbacks`` 所以内存- LLM 调用
    # langfuse; None = 无回调(直接构造/独立) 后端将此传递到他们
    # 的 LLM 路径和调用 ``on_memory_llm_call`` 后再引用。
    callbacks: MemoryCallbacks | None = None

    @field_validator("backend_config", mode="before")
    @classmethod
    def _coerce_backend_config(cls, value: Any) -> dict[str, Any]:
        """Accept None (zero-config) as an empty dict; leave dicts untouched."""
        return value or {}

    # 搜索能力旗 (E)ClassVar,不是字段):设置 True 如
    # 果后端覆盖搜索( )。 变化中的验证符检查了旗帜 MATCHES
    # 搜索是否被覆盖( 类型( 本身) )。 搜索不是 MemoryManager,
    # 因此两者不能漂移——模式="工具"(the 智能体电话
    # memory_search 在工具模式中，所以不搜索后端是配置错误
    # 默认 False:新的后
    # 端必须明确选择工具模式。
    supports_search: ClassVar[bool] = False
    # 管理网关的自选能力称这个名称为智能体范围。
    # 电话 HTTP 层拒绝一个已读/写的范围，除非后端声明此旗帜，
    # 因为接受 ``agent_name`` 中，一个
    # Python 签名并不能证明适配器实际上将存储和变异绑定在它上。
    # 留作它的后端 False 保留了无范围管理
    # API 并获得一个明确的501用于有范围管
    # 理，而不是默默地在用户的默认/全局桶上运行。
    supports_agent_scoped_management: ClassVar[bool] = False
    # 依赖对话级取而不用事实取而 CRUD 的后端可以在工具模
    # 式提供查询-认知搜索的同时保留 MemoryMiddleware
    # 写作。 大部分后端保留工具模式完全由模型定向。
    requires_passive_writes_in_tool_mode: ClassVar[bool] = False

    @classmethod
    def read_failures_are_fatal_for_config(
        cls,
        backend_config: dict[str, Any] | None,
    ) -> bool:
        """Honor legacy fail_closed using only in-memory config; do not perform I/O."""

        failure_policy = backend_config.get("failure_policy") if isinstance(backend_config, dict) else None
        return isinstance(failure_policy, dict) and failure_policy.get("read") == "fail_closed"

    @property
    def read_failures_are_fatal(self) -> bool:
        """Whether caller-owned timeouts must abort instead of degrading.

        Backends that require memory context override the class-level config
        resolver so this remains available before or after manager creation.
        The default honors legacy ``fail_closed``; other settings are permissive
        unless the backend overrides the config resolver.
        """

        return type(self).read_failures_are_fatal_for_config(self.backend_config)

    @model_validator(mode="after")
    def _check_invariants(self) -> MemoryManager:
        """Cross-field invariants every backend must satisfy at instantiation.

        Fires on the factory path AND when a backend is constructed directly
        (bypassing the factory), since it lives on the base model. DeerMem-private
        invariants (e.g. storage_path is a directory) stay on ``DeerMemConfig``.

        ``supports_search`` (ClassVar flag) must match whether ``search()`` is
        actually overridden, so the declarative flag can't drift from the
        implementation -- a backend that overrides ``search()`` but forgets
        ``supports_search = True`` (or sets the flag without overriding) is a bug
        caught at instantiation, not a misleading tool-mode rejection or a runtime
        ``NotImplementedError`` on the first ``memory_search`` call.
        """
        search_overridden = type(self).search is not MemoryManager.search
        if type(self).supports_search != search_overridden:
            raise ValueError(
                f"{type(self).__name__}.supports_search={type(self).supports_search} "
                f"is inconsistent with search(): search() is "
                f"{'overridden' if search_overridden else 'inherited (not implemented)'}. "
                f"Set supports_search={search_overridden} on the backend to match."
            )
        if self.mode == "tool" and not search_overridden:
            raise ValueError(
                f"memory mode='tool' requires a backend that implements search(), but {type(self).__name__} does not override search(). Use mode='middleware' or a backend that overrides search() (and sets supports_search=True)."
            )
        return self

    # QQ 第1级: @abstractmethod:
    # @每个后端 MUST 执行这些(写出+读入是
    # 后端的基本职责): 缺少一个是严重的错误记忆
    # -- -- @abstractmethod在即时
    # 捕获。 noop执行它们时是无-op / ")。
    @abstractmethod
    def add(
        self,
        thread_id: str,
        messages: list[Any],
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        """Queue a conversation for memory update (debounced, asynchronous).

        Args:
            thread_id: Conversation thread id.
            messages: Raw conversation messages; the implementation filters
                to user inputs + final assistant responses itself.
            agent_name: Per-agent bucket; ``None`` = global memory.
            user_id: Per-user bucket.
            trace_id: Request trace id captured for memory-LLM tracing.
        """

    @abstractmethod
    def get_context(
        self,
        user_id: str | None,
        *,
        agent_name: str | None = None,
        thread_id: str | None = None,
        query: str | None = None,
    ) -> str:
        """Return injection-ready memory text for the given bucket.

        ``query`` is an optional current-turn query hint. Backends that
        support query-aware ranking (DeerMem with
        ``retrieval_relevance_enabled``) may rank injected facts against it;
        other backends ignore it. ``None`` must preserve legacy behavior.

        Implementations load their memory and format it however they choose;
        the returned string is injected verbatim by call sites. Format
        parameters are the backend's own private config (received via
        ``backend_config`` at construction), NOT a host config on this method.

        Backends configured to tolerate read failures return an empty string.
        Backends configured to require memory context raise
        :class:`MemoryReadError`, which callers must propagate, and expose
        ``read_failures_are_fatal`` so caller-owned timeouts preserve the same
        policy before a backend call returns.
        """

    # QQ 第二级管理操作: 默认操作:QQ 一个不支持操作的后端继承默认操
    # 作( ceament ``NotImplementedError`` )
    # , 而不是不得不写入加价: ``add_nowait`` 默认授权给
    # ``add`` (一个没有防抖队列的后端没有"立即"对"被排出"区分)
    # ; ``shutdown_flush`` 默认为 True (a).
    # 无缓冲器后端无所可排),因此主机可以无条件称其为。
    # ``delete_memory`` / ``export_memory``
    # 是死合同(零呼叫者。 /memory/export 通过
    # get_memory 的线路-默认加价使其保持可用而无需强迫后端执行。
    def add_nowait(
        self,
        thread_id: str,
        messages: list[Any],
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
    ) -> None:
        """Queue a conversation for *immediate* memory update (emergency flush).

        Used right before summarization removes messages from state, so the
        content is captured instead of lost. Default: delegate to :meth:`add`
        (backends without a debounce queue override to enqueue with nowait
        priority).
        """
        self.add(thread_id, messages, agent_name=agent_name, user_id=user_id)

    def search(
        self,
        query: str,
        top_k: int = 5,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the bucket's memory for facts matching ``query``; return up to
        ``top_k`` ranked by relevance. ``category`` (optional) filters BEFORE the
        ``top_k`` slice so a category-scoped search is not starved by other
        categories' higher-ranked facts. Default: unsupported (raise); backends
        with retrieval override AND set ``supports_search = True`` (required for
        ``mode='tool'``)."""
        raise NotImplementedError(f"search not supported by {type(self).__name__}")

    def get_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        """Return the full memory document for the bucket. Default: unsupported."""
        raise NotImplementedError(f"get_memory not supported by {type(self).__name__}")

    def delete_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> None:
        """Delete the entire memory document for the bucket. Default: unsupported
        (dead contract -- zero callers)."""
        raise NotImplementedError(f"delete_memory not supported by {type(self).__name__}")

    def clear_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        """Clear the bucket's memory; return the cleared (now-empty) document.

        ``agent_name=None`` means all memory owned by the user. An explicit
        agent name clears only that agent's memory and must preserve shared
        user-level summaries. Default: unsupported (raise
        ``NotImplementedError``); backends that support clearing override.
        """
        raise NotImplementedError(f"clear_memory not supported by {type(self).__name__}")

    def cancel_by_agent(
        self,
        agent_name: str | None = None,
        *,
        user_id: str | None = None,
    ) -> int:
        """Cancel buffered memory-extraction work for a scope.

        Backends without a debounce queue have nothing to cancel and inherit
        the default ``0``. DeerMem drops matching pending contexts so a deleted
        or cleared agent cannot be resurrected by a late timer fire.

        Scope (must stay symmetric with ``clear_memory`` / storage buckets):

        - ``user_id`` selects the user bucket. ``user_id=None`` means the
          **legacy no-user root only**, never "every user in the process".
        - ``agent_name=None`` cancels every agent bucket inside that user
          scope (including the default/global bucket).
        - An explicit ``agent_name`` cancels only that agent's pending
          contexts inside the same user scope.

        There is no "cancel the whole process-local queue" form of this
        method; callers that need a broader sweep must iterate known user
        scopes explicitly.

        Returns:
            Number of pending contexts cancelled. Default: ``0``.
        """
        return 0

    def import_memory(
        self,
        memory_data: dict[str, Any],
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        """Import a memory document into the bucket; return the merged result.

        An explicit ``agent_name`` replaces only that agent's facts. Shared
        user/history summaries must remain unchanged even when the incoming
        document contains summary fields. Default: unsupported.
        """
        raise NotImplementedError(f"import_memory not supported by {type(self).__name__}")

    def export_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        """Export the memory document for the bucket. Default: unsupported (dead
        contract -- zero callers; /memory/export routes via get_memory)."""
        raise NotImplementedError(f"export_memory not supported by {type(self).__name__}")

    def shutdown_flush(self, timeout: float) -> bool:
        """Best-effort bounded drain of pending updates on graceful shutdown.

        Runs on the Gateway shutdown path (after IM channels and the scheduler
        stop, so no new IM/scheduler updates arrive during the drain) to flush
        updates still sitting in the backend's debounce buffer. Without it, any
        update enqueued since the last timer fire is lost on restart / rolling
        deploy / SIGTERM, because the buffer is pure in-memory and the debounce
        worker is a daemon thread killed on process exit.

        Implementations must honour a *hard* ``timeout``: the drain makes a
        synchronous LLM call that cannot be interrupted, so the caller (the
        Gateway lifespan) needs a real upper bound that lines up with the K8s
        ``terminationGracePeriodSeconds`` (the drain must finish inside the pod
        grace window, or K8s SIGKILLs it mid-drain and the loss the drain is
        fixing is silently re-introduced).

        Returns ``True`` if the drain genuinely finished within ``timeout``
        (buffer empty, no worker still running, no exception); ``False`` on
        timeout or failure (the caller logs a warning and proceeds to exit --
        any unfinished tail is dropped, strictly better than no flush). Default:
        ``True`` (a backend with no buffer has nothing to drain), so the host may
        call this unconditionally when memory is enabled; backends with a debounce
        queue override to flush within ``timeout``.
        """
        return True

    # QQ 第三级:可选钩子 QQA级:代理方有真正的呼叫者(
    # 启动热身，人工重载，事实 CRUD ). 先前通过
    # ``hasattr`` 检测达到。现在与默认的呼叫者直接援引
    # 并捕获 ``NotImplementedError``.
    # ``warm`` 默认为 None (无取暖。其余默认为起息。
    def warm(self) -> bool | None:
        """Pre-warm backend resources at startup (e.g. the tiktoken encoding
        cache). Probed off the event loop by the Gateway lifespan.

        Return contract (tri-state so the host logs accurately):
          * ``True``  -- warmed successfully (or already cached / unnecessary).
          * ``False`` -- warming was attempted and failed (host falls back).
          * ``None``  -- this backend has nothing to warm (the default). The
            host logs a "skipping" message instead of the misleading "warmed
            successfully", so a non-DeerMem backend doesn't claim a tiktoken
            cache it never touched.

        Backends with heavy one-time init override and return ``True``/``False``.
        """
        return None

    def reload_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        """Drop the cached memory document and reload from storage. Default:
        unsupported (callers fall back to :meth:`get_memory`). Backends with a
        cache override."""
        raise NotImplementedError(f"reload_memory not supported by {type(self).__name__}")

    def create_fact(
        self,
        content: str,
        category: str = "context",
        confidence: float = 0.5,
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        """Manually add one fact. Returns ``(memory_data, fact_id)`` -- ``fact_id``
        is None when a storage cap evicted the just-added fact. Default: unsupported."""
        raise NotImplementedError(f"create_fact not supported by {type(self).__name__}")

    def delete_fact(
        self,
        fact_id: str,
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Delete one fact by id. Default: unsupported."""
        raise NotImplementedError(f"delete_fact not supported by {type(self).__name__}")

    def update_fact(
        self,
        fact_id: str,
        content: str | None = None,
        category: str | None = None,
        confidence: float | None = None,
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Update one fact by id (preserving omitted fields). Default: unsupported."""
        raise NotImplementedError(f"update_fact not supported by {type(self).__name__}")

    # B级:还没有代理-侧呼叫器 -- 仅签名，用于未来的情况。
    # 默认的不- op 所以呼叫者可以无条件引用而不使用 gating.
    # (自用的钩子 on_delegation /
    # on_session_end / on_memory_write 是故意的
    # NOT 订约:没有呼叫者，没有事件源，或者被回调域所包含。 )
    def on_pre_compress(self, messages: list[Any]) -> str:
        """Memory -> compressor feedback (future memory-driven summary
        enrichment). Returns text to inject into the compression prompt
        (default: none)."""
        return ""

    def on_turn_start(self, turn_number: int, message: Any, **kwargs: Any) -> None:
        """Turn-start nudge (future background review). Default: no-op."""
        return None

    def refresh_judge(self, judge: Any) -> None:
        """Replace the injected memory judge after a judging-config hot-reload.

        Called by :func:`get_memory_manager` when ``memory.prescreen`` or
        ``memory.signal_classification`` changes in ``config.yaml``, so toggling
        a mode takes effect without restarting the process. Default: no-op (a
        backend without a judge ignores it).
        """
        return None

    # QQ Async ( spectulate) 界面占
    # 位符 QQ 界面占位符， 这样未来的 async
    # LLM 客户端就可以在不更改合同的情况下覆盖。 默认代表
    # 同步方法( 号码并发 ) 的好处 -- -- 真实的
    # LLM 调用保持同步。 今天的调用者使用同步路径。
    async def aadd(
        self,
        thread_id: str,
        messages: list[Any],
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        return self.add(thread_id, messages, agent_name=agent_name, user_id=user_id, trace_id=trace_id)

    async def aget_context(
        self,
        user_id: str | None,
        *,
        agent_name: str | None = None,
        thread_id: str | None = None,
        query: str | None = None,
    ) -> str:
        return self.get_context(user_id, agent_name=agent_name, thread_id=thread_id, **context_query_kwargs(self.get_context, query))

    async def asearch(
        self,
        query: str,
        top_k: int = 5,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.search(query, top_k, user_id=user_id, agent_name=agent_name, category=category)

    # 建筑工程
    @classmethod
    @abstractmethod
    def from_config(
        cls,
        backend_config: dict[str, Any],
        *,
        mode: Literal["middleware", "tool"] = "middleware",
        **host_hooks: Any,
    ) -> MemoryManager:
        """Build a fully-wired instance from backend config + host-provided hooks.

        The factory calls this instead of constructing the class directly, so
        each backend owns its own assembly (parse config, wire dependencies,
        consume the host hooks it needs). Adding a backend = implement
        ``from_config``; the factory stays unchanged. ``host_hooks`` carries
        host-provided callables/values (tracing, hidden-message filter,
        trace-context manager, a host-llm factory); a backend that needs none
        of them (e.g. noop) ignores them and returns
        ``cls(backend_config=backend_config, mode=mode)``.
        """

    def close(self) -> None:
        """Release backend resources during graceful process shutdown.

        Backends that own external resources may override this hook. The
        default is intentionally a no-op for lightweight or third-party
        implementations.
        """
        return None


# 后端发现( 滴入) QQ
def _scan_backends() -> dict[str, type[MemoryManager]]:
    """Discover pluggable backends under ``backends/<name>/``.

    Each subpackage that exposes a ``MANAGER_CLASS`` attribute (a
    :class:`MemoryManager` subclass) is registered under its folder name.
    Results are cached for the process. Folder name == backend name ==
    ``manager_class`` config value (drop-in contract). A backend that fails
    to import is logged and skipped so a broken optional backend never breaks
    the factory.
    """
    global _backends_cache
    if _backends_cache is not None:
        return _backends_cache

    registry: dict[str, type[MemoryManager]] = {}
    if not _BACKENDS_DIR.is_dir():
        _backends_cache = registry
        return registry

    for entry in sorted(_BACKENDS_DIR.iterdir()):
        if not entry.is_dir() or entry.name.startswith(("_", ".")):
            continue
        if not (entry / "__init__.py").is_file():
            continue
        dotted = f"deerflow.agents.memory.backends.{entry.name}"
        try:
            module: ModuleType = importlib.import_module(dotted)
        except Exception:  # noqa: BLE001 - a broken backend must not break the factory
            logger.exception("Failed to import memory backend %r; skipping", entry.name)
            continue
        cls = getattr(module, _MANAGER_CLASS_ATTR, None)
        if cls is None:
            continue
        if not (isinstance(cls, type) and issubclass(cls, MemoryManager)):
            logger.warning(
                "Memory backend %r exposes MANAGER_CLASS=%r which is not a MemoryManager subclass; skipping",
                entry.name,
                cls,
            )
            continue
        registry[entry.name] = cls

    _backends_cache = registry
    return registry


def _resolve_manager_class(manager_class: str, *, allow_discovery: bool = True) -> type[MemoryManager]:
    """Resolve a ``manager_class`` config value to a concrete class.

    Resolution order:
      1. Registered short name (from :func:`_scan_backends`).
      2. Dotted import path (``pkg.mod:Cls`` or ``pkg.mod.Cls``).

    A value that resolves to neither is a config error: raise rather than
    silently fall back to a different storage backend. Memory is persistent
    state, so silently substituting DeerMem when an explicit ``manager_class``
    fails to resolve (typo / import error / missing attr) would route writes to
    the wrong store -- a silent data-integrity footgun. Fail loud (the manager
    is resolved eagerly at startup so it can be warmed) so the operator fixes
    ``memory.manager_class`` instead of discovering the mismatch later.
    """
    # 超时准备可能只检查已装入的后端。 不要将冷的注册
    # 或被点入导入到事件启动文件/ 导入 I/ O 中。
    registry = _scan_backends() if allow_discovery else (_backends_cache or {})
    if manager_class in registry:
        return registry[manager_class]

    # 当作一虚道:支持" pkg.mod:Cl"和" pkg.mod.Cls "两种。
    dotted_error: str | None = None
    if ":" in manager_class:
        module_path, _, attr = manager_class.partition(":")
    else:
        module_path, _, attr = manager_class.rpartition(".")
    if module_path and attr:
        try:
            module = importlib.import_module(module_path) if allow_discovery else sys.modules.get(module_path)
        except ImportError as e:
            dotted_error = f"cannot import module {module_path!r}: {e}"
        else:
            if allow_discovery:
                cls = getattr(module, attr, None)
            else:
                cls = vars(module).get(attr) if module is not None else None
            if cls is None:
                dotted_error = f"attribute {attr!r} not found in {module_path!r}"
            elif not (isinstance(cls, type) and issubclass(cls, MemoryManager)):
                dotted_error = f"{manager_class!r} resolved to non-MemoryManager {cls!r}"
            else:
                return cls

    raise ValueError(
        f"memory.manager_class={manager_class!r} is not a registered backend name "
        f"(known: {sorted(registry)}) nor a resolvable 'pkg.mod:Cls' path" + (f": {dotted_error}" if dotted_error else "") + ". Fix memory.manager_class in config; refusing to silently fall back to a "
        "different storage backend (memory is persistent state -- a wrong store is a "
        "silent data-integrity footgun)."
    )


def backend_requires_passive_writes_in_tool_mode(manager_class: str) -> bool:
    """Return whether a backend needs middleware writes in tool mode.

    Resolve the class without constructing it so agent assembly does not run
    backend startup checks or perform network I/O.
    """
    return _resolve_manager_class(manager_class).requires_passive_writes_in_tool_mode


# ++ 主机默认钩提供方转至 from_config 工厂旁边的
#
# 这些可调用符是主机对后端可能消耗的插槽(跟踪，隐藏-消息过滤，微量
# -context绑定，主机默认 LLM )的默认。 便携式后端包从来不
# 命名鹿流概念。主机供给 HERE (外接主机代码
# ``backends/deermem/`` ). 工厂通过它们到
# ``cls.from_config(..., **host_hooks)``; 每个后端的
# ``from_config`` 消耗它需要的 DeerMem;Noop忽略它们。
# 明确值在 ``backend_config`` (设置程序
# 上)优先，未调整 from_config 合并跳过当前密钥。
#
# 进口很懒惰(匹配 ``runtime_home`` 先
# 例),因此这个模块保持了廉价的进口，因此另一个智能体销
# 售合同的供应商只需要编辑这些帮助者，而不是顶级的进口。
class LangfuseMemoryCallbacks(MemoryCallbacks):
    """Host default callbacks: emit langfuse spans at the memory-LLM boundary.

    Implements ``on_memory_llm_call`` (pre-LLM-call) by merging langfuse trace
    metadata into ``invoke_config`` -- identical to the former
    ``_host_default_tracing_callback`` (same signature, same timing, same
    mutation), repackaged as a callbacks method so the langfuse binding lives in
    host code and the portable backend package never names langfuse. No-op when
    langfuse is not an enabled tracing provider.
    """

    def __init__(self, *, extensions=None) -> None:
        if extensions is None:
            from deerflow.extensions import get_loaded_extensions

            extensions = get_loaded_extensions()
        self._extensions = extensions

    def on_memory_llm_call(
        self,
        invoke_config: dict[str, Any],
        *,
        thread_id: str | None,
        user_id: str | None,
        trace_id: str | None,
        model_name: str | None,
    ) -> None:
        from deerflow.tracing import inject_langfuse_metadata

        inject_langfuse_metadata(
            invoke_config,
            thread_id=thread_id,
            user_id=user_id,
            assistant_id="memory_agent",
            model_name=model_name,
            environment=os.environ.get("DEER_FLOW_ENV") or os.environ.get("ENVIRONMENT"),
            deerflow_trace_id=trace_id,
        )

    def on_memory_llm_result(
        self,
        invoke_config: dict[str, Any],
        *,
        prompt: Any,
        response: Any,
        error: BaseException | None,
        duration_ms: float,
        model_name: str | None,
    ) -> None:
        """Forward a DeerMem provider result using the captured snapshot."""
        extensions = self._extensions
        if not extensions.has_system_model_observers:
            return
        try:
            from deerflow_extension_api import (
                SystemModelRequest,
                SystemModelResult,
                SystemOperationKind,
            )

            from deerflow.extensions.notify import (
                dispatch_system_model_observation,
                notify_system_model_call,
                task_store_for_system_call,
            )

            dispatch_system_model_observation(
                notify_system_model_call(
                    extensions,
                    task_store_for_system_call(invoke_config),
                    SystemOperationKind.MEMORY,
                    SystemModelRequest(
                        messages=prompt,
                        model_name=model_name,
                        invoke_config=invoke_config,
                    ),
                    SystemModelResult(
                        response=response,
                        error=error,
                        duration_ms=duration_ms,
                    ),
                ),
                SystemOperationKind.MEMORY.value,
            )
        except Exception:
            # 只有桥本身的故障是非致命的。拆卸
            # 信号必须传播，与边界相匹配
            # DeerMem -侧调站文件和测试。
            logger.warning(
                "Extension observation of the memory model call failed (non-fatal)",
                exc_info=True,
            )


def _host_default_should_keep_hidden_message(additional_kwargs: Any) -> bool:
    """deer-flow default for DeerMem's ``should_keep_hidden_message`` slot.

    Keep a ``hide_from_ui`` message only when it carries a human-input
    clarification response, so the user's clarification is captured into
    memory; drop all other hidden messages (framework-internal reminders,
    view-image payloads, etc.). Restores the pre-abstraction behaviour where
    ``message_processing`` imported ``read_human_input_response`` directly.
    """
    from deerflow.agents.human_input import read_human_input_response

    return read_human_input_response(additional_kwargs) is not None


def _host_default_llm() -> Any:
    """deer-flow default for DeerMem's ``host_llm`` slot (zero-config extraction).

    Builds the host's default chat model (``create_chat_model(name=None)`` ->
    app default, ``attach_tracing=True`` so memory LLM calls surface in langfuse
    via the callbacks' ``on_memory_llm_call`` metadata merge), mirroring pre-abstraction
    ``model_name: null``. Returns ``None`` if no model is available (no models
    configured) so DeerMem no-ops extraction with a clear error rather than
    crashing startup.
    """
    try:
        from deerflow.models import create_chat_model

        return create_chat_model(name=None)
    except Exception:  # noqa: BLE001 - no default model is a config state, not a crash
        logger.warning("Could not build host default model for DeerMem memory extraction; memory extraction will be disabled", exc_info=True)
        return None


def _host_default_extraction_callback(payload: Any) -> None:
    """deer-flow default for DeerMem's ``extraction_callback`` slot.

    Logs post-extraction metrics (token usage, facts passing/rejected by the
    confidence filter, gate rejection rate) for ops observability, and flags a
    high rejection rate
    (>60%) so a prompt/threshold regression is visible without inspecting every
    trace. A Langfuse-aware callback can replace this to emit a dedicated
    extraction span; the metrics keys are stable for that handoff. Exceptions
    are never raised (the DeerMem side already wraps the call).
    """
    if not isinstance(payload, dict):
        return
    extracted = payload.get("facts_extracted")
    passed_confidence = payload.get("facts_passed_confidence")
    rejected = payload.get("rejected_low_confidence", 0)
    rejected_by_scope = payload.get("rejected_by_scope_gate", 0)
    scope_breakdown = payload.get("scope_gate_rejections")
    thread_id = payload.get("thread_id")
    model_name = payload.get("model_name")
    if isinstance(extracted, int) and isinstance(passed_confidence, int) and extracted > 0:
        rejection_rate = (extracted - passed_confidence) / extracted
        logger.info(
            "Memory extraction metrics: thread=%s model=%s extracted=%d passed_confidence=%d rejected=%d rejection_rate=%.2f",
            thread_id,
            model_name,
            extracted,
            passed_confidence,
            rejected,
            rejection_rate,
        )
        if rejection_rate > 0.6:
            logger.warning(
                "Memory extraction rejection rate %.0f%% exceeds 60%% - review extraction prompt / confidence threshold (thread=%s)",
                rejection_rate * 100,
                thread_id,
            )
    else:
        logger.info(
            "Memory extraction metrics: thread=%s model=%s success=%s token_usage=%s",
            thread_id,
            model_name,
            payload.get("success"),
            payload.get("token_usage"),
        )
    if isinstance(scope_breakdown, dict):
        logger.info(
            "Memory scope-gate metrics: thread=%s model=%s rejected=%s breakdown=%s",
            thread_id,
            model_name,
            rejected_by_scope,
            scope_breakdown,
        )
        fact_breakdown = scope_breakdown.get("facts")
        fact_scope_rejected = sum(value for value in fact_breakdown.values() if isinstance(value, int)) if isinstance(fact_breakdown, dict) else 0
        if isinstance(extracted, int) and extracted > 0 and fact_scope_rejected / extracted > 0.6:
            logger.warning(
                "Memory fact scope-gate rejection rate %.0f%% exceeds 60%% - review extraction model classification / prompt (thread=%s)",
                fact_scope_rejected / extracted * 100,
                thread_id,
            )
    prescreen = payload.get("prescreen")
    if isinstance(prescreen, dict):
        # 预屏记录是唯一可追踪的*skip*叶
        # 子(无 LLM 调用跑道),因此它携带
        # 了摘要和回退理由，而不是每批的概率。
        logger.info(
            "Memory pre-screen: thread=%s mode=%s verdict=%s p=%s cached=%s digest=%s fallback=%s",
            thread_id,
            prescreen.get("mode"),
            prescreen.get("verdict"),
            prescreen.get("probability"),
            prescreen.get("cached"),
            prescreen.get("digest"),
            prescreen.get("fallback_reason"),
        )
    signal_classification = payload.get("signal_classification")
    if isinstance(signal_classification, dict):
        logger.info(
            "Memory signal classification: thread=%s mode=%s labels=%s cached=%s digest=%s fallback=%s",
            thread_id,
            signal_classification.get("mode"),
            signal_classification.get("labels"),
            signal_classification.get("cached"),
            signal_classification.get("digest"),
            signal_classification.get("fallback_reason"),
        )
    if payload.get("skip_vetoed_by_model_signal"):
        logger.info("Memory pre-screen skip vetoed by a model signal (thread=%s)", thread_id)


def _collect_host_hooks() -> dict[str, Any]:
    """Provide host hook callables for backends to consume in ``from_config``.

    The factory is a hook *provider*; each backend's ``from_config`` is the
    *consumer* that decides which hooks to use (so adding a backend does not
    change this factory). ``host_llm`` is provided as a factory callable
    (``host_llm_factory``) rather than a built instance so a backend only
    builds the host default model when it actually needs one (i.e. has no model
    of its own) -- building an unused default on every startup would waste
    time. The others are direct values (cheap function refs).

    ``judge`` is built here from the host memory config (pre-screening and signal
    classification) and is ``None`` when both sides are off, which leaves the
    extraction path byte-identical to a deployment without the feature. A
    configured-but-unusable judge fails *here* (agent build time) rather than
    silently degrading on the first batch: it can decide whether a call happens,
    so a half-configured one must not run.
    """
    from deerflow.trace_context import ensure_trace_context

    return {
        "callbacks": LangfuseMemoryCallbacks(),
        "should_keep_hidden_message": _host_default_should_keep_hidden_message,
        "trace_context_manager": ensure_trace_context,
        "host_llm_factory": _host_default_llm,
        "extraction_callback": _host_default_extraction_callback,
        "judge": _host_default_judge(),
    }


def _host_default_judge() -> Any:
    """Build the memory judge from the host memory config (``None`` when every side is off)."""
    from deerflow.agents.memory.signals.coordinator import build_memory_judge

    return build_memory_judge()


def _judging_config_signature(cfg: Any) -> str:
    """Stable signature of the host judging config, for change detection.

    Covers both slots in full (mode, ``use``, and provider ``config``), the
    shared top-level ``typesafe:`` block, and each enabled side's *resolved*
    connection identity. A side that does not override a connection field
    (endpoint, model, credential, deadlines) inherits it from that block, so
    editing the block must invalidate the cached judge; the resolved identity
    also catches a credential rotated through its environment variable, which
    the block's own fields do not show.
    """
    from deerflow.typesafe.connection import typesafe_defaults

    return json.dumps(
        {
            "prescreen": cfg.prescreen.model_dump(mode="json"),
            "signal_classification": cfg.signal_classification.model_dump(mode="json"),
            "typesafe": typesafe_defaults(),
            "effective_connections": _effective_connection_signature(cfg),
        },
        sort_keys=True,
    )


def _effective_connection_signature(cfg: Any) -> dict[str, Any]:
    """Each judging side's resolved connection identity, keyed by slot.

    Uses the same ``resolve_connection_for_mode`` the providers use, so the
    signature reflects the *effective* settings (slot override > shared block >
    built-in defaults > environment credential) rather than config text alone.
    It records the credential's fingerprint, never the key. A side that is off
    resolves to ``None``; a side whose config cannot resolve is marked
    ``unresolved`` instead of raising, so this signature can never break
    ``get_memory_manager()`` — the rebuild that follows surfaces the same error.
    """
    from deerflow.agents.memory.prescreen.contract import CONFIGURATION_SOURCE as PRESCREEN_SOURCE
    from deerflow.agents.memory.signals.contract import CONFIGURATION_SOURCE as SIGNAL_SOURCE
    from deerflow.typesafe.connection import resolve_connection_for_mode, typesafe_defaults

    defaults = typesafe_defaults()
    signature: dict[str, Any] = {}
    for name, slot, source in (
        ("prescreen", cfg.prescreen, PRESCREEN_SOURCE),
        ("signal_classification", cfg.signal_classification, SIGNAL_SOURCE),
    ):
        try:
            connection = resolve_connection_for_mode(mode=slot.mode, settings=slot.config, defaults=defaults, configuration_source=source)
        except Exception:
            signature[name] = {"unresolved": True}
            continue
        signature[name] = None if connection is None else {**connection.public_parameters(), "credential": connection.credential_fingerprint()}
    return signature


def _refresh_judge_for_reloaded_config(manager: MemoryManager) -> None:
    """Rebuild and re-inject the judge when the host judging config changed.

    The manager singleton (and its judge) is built once, yet ``memory.*`` is
    documented as hot-reloadable and a mode toggle must take effect:
    ``enforce`` -> ``off`` must stop skipping extraction and sending the
    conversation to the provider, and ``off`` -> ``shadow`` must start
    recording. Rebuild here so storage / queue / LLM dependencies stay intact
    and only the judging hook is swapped.
    """
    global _memory_judge_signature
    signature = _judging_config_signature(get_memory_config())
    if signature == _memory_judge_signature:
        return
    try:
        judge = _host_default_judge()
    except Exception:
        # 判断一个瞬间断裂的配置，不能每次记忆电话都失败。
        # 保留上一位好评，记录签名，这样重建在重
        # 新编辑配置之前不会被重审，并大声地表面。
        logger.error("Failed to rebuild the memory judge from the reloaded config; keeping the previous judge", exc_info=True)
        with _manager_lock:
            _memory_judge_signature = signature
        return
    # 在管理器锁下发布， 重新验证配置世代 :
    # 另一种会话可能已经将配置 e.g 向后滚动，
    # 而此时法官正在建起， 然后安装它将会为已排入
    # 序的批次重新激活被取代的模式。 如果一代移动，
    # 则放弃此构建， 让下一次搜索重建当前配置。
    with _manager_lock:
        if _judging_config_signature(get_memory_config()) != signature:
            return
        manager.refresh_judge(judge)
        _memory_judge_signature = signature
    logger.info("Memory judge refreshed after a memory judging-config change")


def resolve_deermem_storage_path(backend_config: Mapping[str, Any]) -> str:
    """Return the absolute DeerMem data root the host injects for ``backend_config``.

    Zero-config UX: an empty ``storage_path`` is deer-flow's state dir (absolute,
    CWD-independent), so memory lands at ``{runtime_home}/users/{user_id}/memory.json``
    (deer-flow's base_dir, same as pre-abstraction). A relative value is resolved
    against ``runtime_home()`` to preserve those semantics; left as-is it would be
    CWD-relative and fragile. Resolved in host code so the portable ``paths.py``
    stays free of any runtime_home dependency. The Gateway startup gate reuses it
    to locate the derived retrieval index without constructing a backend.
    """
    from deerflow.config.runtime_paths import runtime_home

    storage_path = str(backend_config.get("storage_path") or "")
    if not storage_path:
        return str(runtime_home())
    if not Path(storage_path).is_absolute():
        return str((Path(runtime_home()) / storage_path).resolve())
    return storage_path


# 单子顿工厂
def get_memory_manager() -> MemoryManager:
    """Return the singleton :class:`MemoryManager` for the active config.

    Reads ``MemoryConfig.manager_class`` and resolves it via
    :func:`_resolve_manager_class`. The instance is cached; call
    :func:`reset_memory_manager` to force re-resolution (tests / runtime
    backend switching).
    """
    global _memory_manager, _memory_judge_signature
    if _memory_manager is not None:
        # 管理者是一次建造的。只有法官才刷新，这样热重装 memory.prescreen
        # / memory.signal_classification
        # 生效(模式开关不能让呆板法官决定或呆板跳过持续).
        _refresh_judge_for_reloaded_config(_memory_manager)
        return _memory_manager

    # 鹿流是多行的:记忆注入通过 asyncio.to_thread,
    # 更新的一款计时器上队列起火会话，以及网关/代理
    # 会话都到达这里。 双行的锁定确保了即使是在先调时，也只建
    # 一个实例 -- -- 因为后端现在拥有自己的状态依赖性
    # DeerMem 拥有其存储/排队/更新器。其他可能打开
    # 连接)在这里构建于_init_.
    with _manager_lock:
        if _memory_manager is not None:
            # 另一个会话在我们等待锁时建立了单通。它安
            # 装了匹配的裁判签名，上面的无锁快道是处
            # 理后期配置编辑的路径。 (在这里重新刷新
            # 会重新进入_manager_lock.)
            return _memory_manager

        cfg = get_memory_config()
        manager_class = cfg.manager_class
        cls = _resolve_manager_class(manager_class)
        backend_config = dict(cfg.backend_config or {})
        backend_config["storage_path"] = resolve_deermem_storage_path(backend_config)
        # storage_path -is-a-file guard s活在 DeerMemConfig.
        # model_validator 现在 DeerMem -私人语义。纵使工厂绕道时，也发生火灾。
        # 主机钩提供方:工厂作为克瓦格提供这些。每个后端的
        # from_config 决定消费哪个(工厂保
        # 持后端-可知性——它不再知道后端需要哪个接线).
        # 在 backend_config 中一个明确的值仍然会
        # 取胜 from_config 的合并跳过已经存在的密钥。
        host_hooks = _collect_host_hooks()
        # ``mode`` 镜像主机 MemoryConfig. mode 所以
        # 不常的验证器(mode="tool"需要搜索) 也可以向工厂路径开火。
        _memory_manager = cls.from_config(backend_config, mode=cfg.mode, **host_hooks)
        _memory_judge_signature = _judging_config_signature(cfg)
        logger.info("Memory manager resolved: %s (manager_class=%r)", cls.__name__, manager_class)
        return _memory_manager


def memory_read_failures_are_fatal(
    manager_class: str,
    backend_config: dict[str, Any] | None,
    *,
    resolved_only: bool = False,
) -> bool | None:
    """Resolve strict-read capability without constructing a new manager.

    With ``resolved_only``, never scan/import backends; return ``None`` when
    the class is not already loaded. The caller can finish discovery inside
    its bounded worker. Invalid config and full-resolution failures fail closed.
    """

    try:
        cls = _resolve_manager_class(manager_class, allow_discovery=not resolved_only)
    except Exception:
        if resolved_only:
            return None
        logger.exception("Could not resolve memory read failure policy; treating the read timeout as fatal")
        return True
    try:
        return cls.read_failures_are_fatal_for_config(backend_config)
    except Exception:
        logger.exception("Could not resolve memory read failure policy; treating the read timeout as fatal")
        return True


def reset_memory_manager() -> None:
    """Clear the cached singleton manager and the backend registry.

    The next :func:`get_memory_manager` call re-reads the config and re-scans
    backends. Use this in tests or when switching backends at runtime.
    """
    global _memory_manager, _backends_cache, _memory_judge_signature
    with _manager_lock:
        _memory_manager = None
        _backends_cache = None
        _memory_judge_signature = None
