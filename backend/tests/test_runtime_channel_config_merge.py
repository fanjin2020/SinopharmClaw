"""Precedence tests for merge_runtime_channel_configs (pure, no event loop)."""

from __future__ import annotations

from types import SimpleNamespace

from app.channels.runtime_config_store import merge_runtime_channel_configs


def _store(data):
    return SimpleNamespace(load_all=lambda: data)


def test_runtime_config_wins_over_yaml_on_shared_keys():
    # 由 UI 输入的运行时商店持有凭据，存在此功能，因此部署
    # 可以配置一个频道"不需要编辑 config.yaml ".
    # 当同一提供方在 config.yaml 中也存在时， UI
    # 值必须让刚刚保存的用户取胜。而"活字"值不能默默地压倒它。
    channels_config = {
        "telegram": {"bot_token": "yaml_token", "webhook_secret": "from_yaml"},
    }
    connections = SimpleNamespace(enabled=True, telegram=SimpleNamespace(enabled=True))
    store = _store({"telegram": {"bot_token": "user_token", "bot_username": "mybot"}})

    merge_runtime_channel_configs(channels_config, connections, store=store)

    merged = channels_config["telegram"]
    # UI - 共享密钥上输入值获胜
    assert merged["bot_token"] == "user_token"
    # 添加只运行时间密钥
    assert merged["bot_username"] == "mybot"
    # 保留从未设置的 UI 仅 Yaml 键
    assert merged["webhook_secret"] == "from_yaml"


def test_runtime_only_provider_is_added():
    channels_config: dict = {}
    connections = SimpleNamespace(enabled=True, telegram=SimpleNamespace(enabled=True))
    store = _store({"telegram": {"bot_token": "user_token"}})

    merge_runtime_channel_configs(channels_config, connections, store=store)

    assert channels_config["telegram"] == {"bot_token": "user_token"}
