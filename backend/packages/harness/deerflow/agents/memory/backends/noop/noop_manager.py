"""Noop memory backend -- a functional empty :class:`MemoryManager`.

Proves the pluggable mechanism end-to-end (factory + drop-in discovery + config
switch) and doubles as the **template** for a new backend.

Portability golden rule (see ``config.py`` for the full version): a backend
receives ALL host info through (1) the ABC method args and (2) the
``backend_config`` dict. The ONLY ``from deerflow`` import allowed in this
folder is the ABC contract line below -- change that one line to port the
backend to another agent. Do NOT import deer-flow path helpers, config
singletons, or models; get everything from ``backend_config``.

Writing a new backend:
  1. Copy this folder to ``backends/<yourname>/``.
  2. ``config.py``: declare your config knobs + ``from_backend_config`` (parse
     ``backend_config``; read ``storage_path`` from it, NOT from deer-flow).
  3. ``<yourname>_manager.py``: rename the class; declare your deps as
     ``PrivateAttr``; ``model_post_init`` parses ``self.backend_config`` into
     your config; implement the ABC methods against your memory system.
  4. (Optional) override the tier-3 hooks at the bottom (``create_fact`` /
     ``delete_fact`` / ``update_fact`` / ``reload_memory`` / ``warm``) -- they
     have base defaults (``warm``=True, the rest raise ``NotImplementedError``)
     so your backend only overrides the ones it supports; callers catch
     ``NotImplementedError`` for the rest.
  5. ``__init__.py``: set ``MANAGER_CLASS = YourManager`` (relative import).
  6. ``config.yaml``: ``manager_class: <yourname>``.

Return-shape note: the host gateway casts ``get_memory`` / ``export_memory`` /
``clear_memory`` / ``import_memory`` returns to a DeerMem-shape response
(``version`` / ``lastUpdated`` / ``user`` / ``history`` / ``facts[]``). A real
backend returns a dict castable to that shape (a non-DeerMem backend maps
its native records into this shape). Noop returns the minimal ``{"facts": []}`` -- the
gateway fills the rest with defaults.

With ``manager_class: noop`` the system runs with an empty memory: nothing is
stored, nothing is injected, every read returns empty. Useful for tests, for
disabling memory without touching ``enabled``, and as a baseline.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal

from pydantic import PrivateAttr

# ABC 合同 -- -- 合同 ONE 允许 `from deerflow`。在此后端文件夹中。
# 将这条单行线(到另一条智能体's MemoryManager )改为端口。
from deerflow.agents.memory.manager import MemoryManager

from .config import NoopConfig


def _empty_memory() -> dict[str, Any]:
    """A fresh empty memory document (callers may mutate).

    Minimal shape; the host gateway fills ``version`` / ``lastUpdated`` /
    ``user`` / ``history`` with defaults. A real backend returns the full
    DeerMem-shape doc (see the return-shape note in the module docstring).
    """
    return {"facts": []}


class NoopMemoryManager(MemoryManager):
    """Backend that stores and recalls nothing.

    ``model_post_init`` parses ``backend_config`` into a :class:`NoopConfig`
    purely to demonstrate the pattern -- noop ignores every field. A real
    backend reads its knobs (storage root, model, ...) from ``self._config``.
    """

    # 解析配置 PrivateAttr: 不是一个验证/序列化的
    # 字段。 Noop忽略了每个字段。一个真正的后端使用
    # self._config. *用于存储根，模型等 storage_path
    # 来自这里(被主机注入)——从不导入鹿流路径帮助器。
    _config: Any = PrivateAttr(default=None)

    # noop 覆盖了 search() to return [] (它的"存
    # 储/召回一无所求"设计——每个读回是空的，从不升起),所以它能够搜索。
    # 旗帜是 True 来匹配被覆盖(不常态需要lag === super).
    supports_search: ClassVar[bool] = True

    def model_post_init(self, __context: Any) -> None:
        self._config = NoopConfig.from_backend_config(self.backend_config)

    @classmethod
    def from_config(
        cls,
        backend_config: dict[str, Any] | None = None,
        *,
        mode: Literal["middleware", "tool"] = "middleware",
        **host_hooks: Any,
    ) -> NoopMemoryManager:
        """Noop has no dependencies to wire; ignore host_hooks."""
        return cls(backend_config=backend_config, mode=mode)

    # 写作 :
    def add(
        self,
        thread_id: str,
        messages: list[Any],
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        return None

    def add_nowait(
        self,
        thread_id: str,
        messages: list[Any],
        *,
        agent_name: str | None = None,
        user_id: str | None = None,
    ) -> None:
        return None

    # ── 读取 ──
    def get_context(
        self,
        user_id: str | None,
        *,
        agent_name: str | None = None,
        thread_id: str | None = None,
        query: str | None = None,
    ) -> str:
        return ""

    def search(
        self,
        query: str,
        top_k: int = 5,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        return []

    # 管理 QQ 管理 QQ
    def get_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        return _empty_memory()

    # delete_memory / export_memory 继承
    # 了基数第2级默认(cause NotImplementedError
    # ) -- -- 已死合同(0个呼叫者);Noop不比它们多。

    def clear_memory(
        self,
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        return _empty_memory()

    def import_memory(
        self,
        memory_data: dict[str, Any],
        *,
        user_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any]:
        return _empty_memory()

    # 生命周期
    def shutdown_flush(self, timeout: float) -> bool:
        """Nothing is ever queued, so shutdown drain is a clean no-op success."""
        return True

    # ++ 第三级钩子( 继承基默认。 如果您的后端支持的话， 覆盖) ++ 温 /
    # reload_memory /事实 CRUD 属于第三级可选钩 ON 底线
    # MemoryManager 默认值: 温暖=True (无取暖),其余的加高 NotImplementedError。
    # Noop 不支持事实 CRUD / 重新装入， 因此它继承默认值
    # ( 呼叫者抓取) NotImplementedError -> 501 / 回退).
    # 覆盖您的后端支持的。 签名必须匹配基础(
    # 见 DeerMem ) 才能完全执行:
    #
    # def create_fact(self, content, category="context", confidence=0.5, *,
    #                 agent_name=None, user_id=None) - > 二重奏[正则， str {} None]:
    #     ... # 返回 memory_data, fact_id, fact_id = None 如果一个帽子把它拆了
    # def delete_fact(self, fact_id, *, agent_name=None, user_id=None) -> dict: ...
    # def update_fact(self, fact_id, content=None, category=None, confidence=None,
    #                 *, agent_name=None, user_id=None) - > 命令:.
    # def reload_memory(self, *, user_id=None, agent_name=None) -> dict: ...
    # def warm(self) -> bool | None: ...   # default None (nothing to warm); override for heavy one-time init
