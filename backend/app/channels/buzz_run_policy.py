"""Run-policy registration for the Buzz channel (imported for side effect from manager.py)."""

from app.channels.run_policy import CHANNEL_RUN_POLICY, ChannelRunPolicy


def register_policy() -> None:
    # 同线的后继排队，而不是绊倒忙碌的回复(Feishu先例);
    # 适配器级的 Mapukey 允许列表是身份门，所以不需要绑定的身份。
    CHANNEL_RUN_POLICY["buzz"] = ChannelRunPolicy(serialize_thread_runs=True, requires_bound_identity=False)


register_policy()
