from sinopharm.runtime.events.store.base import RunEventStore, RunEventStoreNotCommittedError
from sinopharm.runtime.events.store.memory import MemoryRunEventStore


def make_run_event_store(config=None) -> RunEventStore:
    """Create a RunEventStore based on run_events.backend configuration."""
    if config is None or config.backend == "memory":
        return MemoryRunEventStore()
    if config.backend == "db":
        from sinopharm.persistence.engine import get_session_factory

        sf = get_session_factory()
        if sf is None:
            # database.backend=记忆不过 run_events后端=db - >。 回退
            return MemoryRunEventStore()
        from sinopharm.runtime.events.store.db import DbRunEventStore

        return DbRunEventStore(sf, max_trace_content=config.max_trace_content)
    if config.backend == "jsonl":
        from sinopharm.runtime.events.store.jsonl import JsonlRunEventStore

        return JsonlRunEventStore()
    raise ValueError(f"Unknown run_events backend: {config.backend!r}")


__all__ = ["MemoryRunEventStore", "RunEventStore", "RunEventStoreNotCommittedError", "make_run_event_store"]
