"""Test for issue #1016: checkpointer should not return None."""

from unittest.mock import MagicMock, patch

import pytest
from langgraph.checkpoint.memory import InMemorySaver


class TestCheckpointerNoneFix:
    """Tests that checkpointer context managers return InMemorySaver instead of None."""

    @pytest.mark.anyio
    async def test_async_make_checkpointer_returns_in_memory_saver_when_not_configured(self):
        """make_checkpointer should return InMemorySaver when config.checkpointer is None."""
        from sinopharm.runtime.checkpointer.async_provider import make_checkpointer

        # 模拟 get_app_config 返回一个配置与检查点存储器 = None 和数据库= None
        mock_config = MagicMock()
        mock_config.checkpointer = None
        mock_config.database = None

        with patch("sinopharm.runtime.checkpointer.async_provider.get_app_config", return_value=mock_config):
            async with make_checkpointer() as checkpointer:
                # 应返回 InMemorySaver,而不是 None
                assert checkpointer is not None
                assert isinstance(checkpointer, InMemorySaver)

                # 能够用 AttributeError 来叫清单，这是
                # LangGraph 所做的，也是问题中的失败#1016
                result = []
                async for item in checkpointer.alist(config={"configurable": {"thread_id": "test"}}):
                    result.append(item)

                # 新鲜的列表检查点存储器需要空的
                assert result == []

    def test_sync_checkpointer_context_returns_in_memory_saver_when_not_configured(self):
        """checkpointer_context should return InMemorySaver when config.checkpointer is None."""
        from sinopharm.runtime.checkpointer.provider import checkpointer_context

        # 模拟 get_app_config 返回一个配置与检查点存储器 = None 和数据库= None
        mock_config = MagicMock()
        mock_config.checkpointer = None
        mock_config.database = None

        with patch("sinopharm.runtime.checkpointer.provider.get_app_config", return_value=mock_config):
            with checkpointer_context() as checkpointer:
                # 应返回 InMemorySaver,而不是 None
                assert checkpointer is not None
                assert isinstance(checkpointer, InMemorySaver)

                # 应能够调用列表( )而不调用 AttributeError
                result = list(checkpointer.list(config={"configurable": {"thread_id": "test"}}))

                # 新鲜的列表检查点存储器需要空的
                assert result == []
