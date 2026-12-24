"""Tests for automatic thread title generation."""

import pytest

from sinopharm.agents.middlewares.title_middleware import TitleMiddleware
from sinopharm.config.title_config import TitleConfig, get_title_config, set_title_config


class TestTitleConfig:
    """Tests for TitleConfig."""

    def test_default_config(self):
        """Test default configuration values."""
        config = TitleConfig()
        assert config.enabled is True
        assert config.max_words == 6
        assert config.max_chars == 60
        assert config.model_name is None

    def test_custom_config(self):
        """Test custom configuration."""
        config = TitleConfig(
            enabled=False,
            max_words=10,
            max_chars=100,
            model_name="gpt-4",
        )
        assert config.enabled is False
        assert config.max_words == 10
        assert config.max_chars == 100
        assert config.model_name == "gpt-4"

    def test_config_validation(self):
        """Test configuration validation."""
        # max_words 应为1至20岁
        with pytest.raises(ValueError):
            TitleConfig(max_words=0)
        with pytest.raises(ValueError):
            TitleConfig(max_words=21)

        # max_chars 应为10至200之间
        with pytest.raises(ValueError):
            TitleConfig(max_chars=5)
        with pytest.raises(ValueError):
            TitleConfig(max_chars=201)

    @pytest.mark.parametrize("field_name", ["max_words", "max_chars"])
    @pytest.mark.parametrize("bad_value", [True, False])
    def test_config_rejects_boolean_limits(self, field_name: str, bad_value: bool):
        """YAML booleans must fail loudly instead of coercing into integers."""
        with pytest.raises(ValueError, match="must be an integer, not a boolean"):
            TitleConfig(**{field_name: bad_value})

    def test_config_still_accepts_numeric_strings(self):
        """Numeric strings remain valid after the boolean guard."""
        config = TitleConfig(max_words="8", max_chars="80")
        assert config.max_words == 8
        assert config.max_chars == 80

    def test_get_set_config(self):
        """Test global config getter and setter."""
        original_config = get_title_config()

        # 设置新配置
        new_config = TitleConfig(enabled=False, max_words=10)
        set_title_config(new_config)

        # 校验它已经设定
        assert get_title_config().enabled is False
        assert get_title_config().max_words == 10

        # 恢复原始配置
        set_title_config(original_config)


class TestTitleMiddleware:
    """Tests for TitleMiddleware."""

    def test_middleware_initialization(self):
        """Test middleware can be initialized."""
        middleware = TitleMiddleware()
        assert middleware is not None
        assert middleware.state_schema is not None

    # TODO: 加入融合测试与模拟运行时
    # def test_should_generate_title(self):
    #     """试题生成触发逻辑"".
    #     pass

    # def test_generate_title(self):
    #     """试题生成".
    #     pass

    # def test_after_agent_hook(self):
    #     """试取 after_agent 钩取".
    #     pass


# TODO: 添加整合测试
# - 实相试验 LangGraph 运行时
# - 测试标题是否持续使用检查点存储器
# - 测试回退行为当 LLM 失败
# - 测试同时生成标题
