"""解析飞书命令行返回值。进程启动、认证和重试仍由原有调用方控制。"""

from __future__ import annotations

import json
from typing import Any


def _lark_cli_json_result(returncode: int, stdout: str | None, stderr: str | None, *, allow_empty_success: bool) -> dict[str, Any]:
    stdout = (stdout or "").strip()
    stderr = (stderr or "").strip()
    raw = stdout or stderr
    parsed = _parse_json_object(raw)

    if returncode != 0:
        message = _auth_error_message(parsed) if parsed else raw
        raise ValueError(message or f"lark-cli exited with code {returncode}")

    if not raw and allow_empty_success:
        return {}
    if parsed is None:
        if allow_empty_success:
            return {}
        raise ValueError(raw or "lark-cli did not return JSON output.")
    return parsed


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _auth_error_message(data: dict[str, Any] | None) -> str | None:
    if not data:
        return None
    error = data.get("error")
    if isinstance(error, dict):
        for key in ("message", "hint", "type"):
            value = error.get(key)
            if value:
                return str(value)
    for key in ("message", "msg", "hint"):
        value = data.get(key)
        if value:
            return str(value)
    return None
