"""Monocle telemetry: initialized once from the Gateway lifespan when ``MONOCLE_TRACING`` is set."""

from __future__ import annotations

import logging

from sinopharm.config import (
    get_enabled_tracing_providers,
    get_tracing_config,
    is_monocle_tracing_enabled,
)

logger = logging.getLogger(__name__)

# 由 build_tracing_callbacks () 来读取提示嵌入/ TUI 进程，这些
# 进程启用 MONOCLE_TRACING 但从未运行过 Gateway-lishspan 设置。
_setup_completed = False


def is_monocle_setup_completed() -> bool:
    """Whether :func:`setup_monocle_tracing_if_enabled` ran in this process."""
    return _setup_completed


def setup_monocle_tracing_if_enabled() -> bool:
    """Initialize Monocle telemetry when ``MONOCLE_TRACING`` is enabled; a no-op otherwise.

    ``monocle_apptrace.setup_monocle_telemetry()`` is idempotent, so this stays a thin,
    config-gated wrapper. Returns ``True`` when enabled.
    """
    if not is_monocle_tracing_enabled():
        return False

    monocle = get_tracing_config().monocle
    # 无法快速地在未知值 MONOCLE_EXPORTERS 或缺失值
    # OKAHU_API_KEY 上，在仪器使用前有清晰的信息。此
    # 处验证(不是每跑回调路径),所以一个配置字号永远不会中断智能体。
    monocle.validate()

    # 与Langfuse(v4,也基于OTel)的共存被验证:无论哪个库会
    # 第二次再用现有的Global TracerProvider 并附附
    # 着自己的跨度处理器，因此两个侧都失去跨度(参见
    # test_coexists_with_langfuse ). 两个处理器都看到所有跨度，
    # 因此Monocle的出口商在启用时也会捕获Langfuse的跨度。
    exporters = monocle.exporters

    # `console` 留在当地 stdout,因此只有远方出口商被标出。
    off_box = [e for e in monocle.exporter_list if e not in ("file", "console")]
    if off_box:
        # 摩诺克的出口商看到全球共享的提供方，所以一
        # 个共同的 OTel 提供方横跨的也离开盒子。
        langfuse_note = " Langfuse is also enabled and shares the global provider, so its spans are exported there as well." if "langfuse" in get_enabled_tracing_providers() else ""
        logger.warning(
            "Monocle is exporting trace data (prompts, tool inputs/outputs, completions) beyond the local .monocle/ file via: %s. Make sure that destination is trusted.%s",
            ", ".join(off_box),
            langfuse_note,
        )

    try:
        from monocle_apptrace import setup_monocle_telemetry
    except ImportError as exc:
        raise RuntimeError("MONOCLE_TRACING is enabled but monocle_apptrace is not installed. Install the 'monocle' extra: `uv sync --extra monocle` in backend/, or `pip install 'sinopharm-harness[monocle]'`.") from exc

    # monocle_exporters_list 取逗号分隔的字符串为-is monocle_apptrace 's API.
    setup_monocle_telemetry(workflow_name="sinopharm", monocle_exporters_list=exporters)
    global _setup_completed
    _setup_completed = True
    logger.info("Monocle telemetry enabled (exporters=%s)", exporters)
    return True
