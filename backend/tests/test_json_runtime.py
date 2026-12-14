"""确认业务依赖使用同一套 JSON 实现，防止同步环境时旧二进制重新覆盖兼容模块。"""

from importlib import metadata

import pytest


def test_json_runtime_has_only_the_compatible_implementation():
    import meteorjson
    import orjson

    # 兼容模块保留 SDK 的导入路径，发行包与原生二进制均应完成替换。
    with pytest.raises(metadata.PackageNotFoundError):
        metadata.distribution("orjson")
    assert orjson.loads is meteorjson.loads
    assert orjson.dumps is meteorjson.dumps
    payload = {"公司": "示例", "分月统计": [0, 1, None], "本期": {"输入": 11, "输出": 8}}
    assert orjson.loads(orjson.dumps(payload)) == payload
    with pytest.raises(orjson.JSONDecodeError):
        orjson.loads(b"{")


def test_json_runtime_supports_sdk_serialization():
    from datetime import UTC, datetime
    from uuid import UUID

    import orjson

    body = {1: UUID(int=1), "time": datetime(2026, 1, 1, tzinfo=UTC), "result": orjson.Fragment(b'{"count":12}')}
    output = orjson.loads(orjson.dumps(body, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY))
    assert output == {"1": str(UUID(int=1)), "time": "2026-01-01T00:00:00+00:00", "result": {"count": 12}}
