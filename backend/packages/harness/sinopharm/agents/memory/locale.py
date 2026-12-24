"""Capture the run preference without changing checkpoint or backend APIs."""

from sinopharm.agents.language import ui_locale

_MEMORY_LOCALE_KEY = "deerflow_ui_locale"


def with_memory_locale(messages: list, context: object) -> list:
    locale = ui_locale(context)
    captured = []
    for message in messages:
        kwargs = {key: value for key, value in message.additional_kwargs.items() if key != _MEMORY_LOCALE_KEY}
        if locale is not None:
            kwargs[_MEMORY_LOCALE_KEY] = locale
        # 印出每一份已排队的复制: 过滤和取出水印可能只
        # 留下一个助手尾巴。 绝不将这个标记写入图表状态。
        captured.append(message.model_copy(update={"additional_kwargs": kwargs}) if kwargs != message.additional_kwargs else message)
    return captured
