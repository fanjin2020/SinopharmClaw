"""Explicit backend dotenv selection, independent of configuration imports."""

import os
from io import StringIO
from pathlib import Path

from dotenv import load_dotenv


def load_selected_env_file() -> bool:
    """Load DEER_FLOW_ENV_FILE; return False only when the option is unset.

    Relative paths use the process working directory. Callers retain their
    original load_dotenv() call for default discovery when this returns False.
    Existing process variables (including empty values) always take precedence.
    """
    selected = os.environ.get("DEER_FLOW_ENV_FILE")
    if selected is None:
        return False
    # 匹配 python-dotenv 的开关，而不默默地忽略明确的选择。
    if os.environ.get("PYTHON_DOTENV_DISABLED", "").casefold() in {"1", "true", "t", "yes", "y"}:
        raise ValueError("DEER_FLOW_ENV_FILE cannot be used while PYTHON_DOTENV_DISABLED disables dotenv loading. Unset PYTHON_DOTENV_DISABLED or DEER_FLOW_ENV_FILE.")

    try:
        path = Path(selected)
        if not selected or not path.is_file():
            raise ValueError("Expected a regular file")
        # 在解析解码失败之前读取完整， 无法部分装入内存。
        # utf-8-sig 消耗了一头铅 BOM (Notepad / PowerShell - 已写入文件):
        # plain utf-8 保留了 U+ FEFF, Dotenv 然
        # 后在 a BOM - 前置键下将第一个变量解析为没有消费者读取的。
        contents = path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        raise ValueError("DEER_FLOW_ENV_FILE must point to a readable UTF-8 regular file. Check the path and permissions; relative paths use the backend process working directory.") from None

    load_dotenv(stream=StringIO(contents), override=False)
    return True
