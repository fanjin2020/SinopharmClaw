"""Sandbox metadata for cross-process discovery and state persistence."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class SandboxInfo:
    """Persisted sandbox metadata that enables cross-process discovery.

    This dataclass holds all the information needed to reconnect to an
    existing sandbox from a different process (e.g., gateway vs langgraph,
    multiple workers, or across K8s pods with shared storage).
    """

    sandbox_id: str
    sandbox_url: str  # e.g. http://localhost:8080 或 http://k3s:30001 互联网档案馆的存檔，存档日期2013-12-02.
    container_name: str | None = None  # 仅用于本地容器后端
    container_id: str | None = None  # 运行时生成:容器 ID 或波德 UID
    created_at: float = field(default_factory=time.time)
    # 由本地 Docker 发现的Ephemeral Control-plane
    # 凭据重建而来，有意从 to_dict ()和
    # repr中排除，因此无法通过元数据持久性或常规生命周期日志泄露。
    request_headers: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    # 发现唯一的生命周期信号。 一个后端可能报
    # 告一个运行沙箱，其持续提供政策与这一过程
    # 不相容，但不能在仅仅列举时就摧毁它沙箱。
    # 提供方消耗了这面旗帜，只有在获得当地
    # 拆解保留和跨内地拆解租赁后才能进行替换。
    requires_replacement: bool = field(default=False, repr=False, compare=False)
    # None 指老远提供商未证明实际模式。
    lark_cli_broker: bool | None = False

    def to_dict(self) -> dict:
        return {
            "sandbox_id": self.sandbox_id,
            "sandbox_url": self.sandbox_url,
            "container_name": self.container_name,
            "container_id": self.container_id,
            "created_at": self.created_at,
            "lark_cli_broker": self.lark_cli_broker,
        }

    @classmethod
    def from_dict(cls, data: dict) -> SandboxInfo:
        return cls(
            sandbox_id=data["sandbox_id"],
            sandbox_url=data.get("sandbox_url", data.get("base_url", "")),
            container_name=data.get("container_name"),
            container_id=data.get("container_id"),
            created_at=data.get("created_at", time.time()),
            lark_cli_broker=data.get("lark_cli_broker"),  # 遗失的证明未经核实 None,从未无声无息地证明为非经纪人。
        )
