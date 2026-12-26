#!/usr/bin/env python3
"""Resolve uv extras for local `uv sync` based on environment + config.yaml.

Order of resolution:
1. `UV_EXTRAS` env var. Comma- or whitespace-separated names so multiple
   extras can be layered (e.g. ``UV_EXTRAS=postgres,ollama``). The same
   parsing semantics apply in the Docker dev container via
   ``docker/dev-entrypoint.sh`` and in the production Docker image build via
   ``backend/Dockerfile``.
2. Auto-detection from config.yaml — currently maps:
   - database.backend == postgres        -> postgres
   - checkpointer.type == postgres       -> postgres
   - stream_bridge.type == redis         -> redis
   - tools[].name == browser_navigate    -> browser
   - sandbox.ownership.type == redis     -> redis
   - channels.discord.enabled == true    -> discord
   - channels.buzz.enabled == true       -> buzz
   - channel_connections.enabled and channel_connections.discord.enabled -> discord
   - channel_connections.enabled and channel_connections.buzz.enabled    -> buzz
   - models[].use == langchain_ollama:*  -> ollama
3. Runtime environment toggles that enable optional backends:
   - SINOPHARM_STREAM_BRIDGE_REDIS_URL   -> redis
   - SINOPHARM_SANDBOX_OWNERSHIP_REDIS_URL -> redis

Each extra name is validated against ``^[A-Za-z][A-Za-z0-9_-]*$`` (the same
shape uv enforces for `[project.optional-dependencies]` keys). Anything else
is dropped with a stderr warning so a stray shell metacharacter in `.env`
cannot reach the `uv sync` invocation downstream.

Output: space-separated `--extra <name>` flags ready for splat into
`uv sync`, e.g. `--extra postgres`. Empty output means "no extras".

Intentionally implemented with the standard library only: this script must run
*before* `uv sync` has populated the venv, so it cannot depend on PyYAML.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# Mirrers uv 接受的外名外形——即使 `UV_EXTRAS`
# 来自 `.env` 或另一个半受托来源时，仍然可以免去外
# 壳元相引用 `uv sync --extra <name>`.
_EXTRA_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def _validate_extras(names: list[str]) -> list[str]:
    valid: list[str] = []
    for name in names:
        if _EXTRA_NAME_RE.match(name):
            valid.append(name)
        else:
            print(
                f"detect_uv_extras: ignoring invalid UV_EXTRAS entry {name!r} (must match [A-Za-z][A-Za-z0-9_-]*)",
                file=sys.stderr,
            )
    return valid


def parse_env_extras(value: str) -> list[str]:
    """Split UV_EXTRAS into a list, accepting comma or whitespace separators."""
    parts = re.split(r"[\s,]+", value.strip())
    return _validate_extras([p for p in parts if p])


def find_config_file() -> Path | None:
    """Prefer explicit config and project-root settings before legacy locations."""
    explicit = os.environ.get("SINOPHARM_CONFIG_PATH")
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return candidate
    if project_root := os.environ.get("SINOPHARM_PROJECT_ROOT"):
        candidate = Path(project_root) / "config.yaml"
        if candidate.is_file():
            return candidate
    for path in (Path("config.yaml"), Path("backend/config.yaml")):
        if path.is_file():
            return path
    return None


_SECTION_RE = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*$")
_INDENTED_SECTION_RE = re.compile(r"^\s+([A-Za-z_][\w-]*)\s*:\s*$")
_KEY_RE = re.compile(r"^\s+([A-Za-z_][\w-]*)\s*:\s*(\S.*?)\s*$")
_LIST_ITEM_KEY_RE = re.compile(r"^(\s*)-\s+([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*$")
# 识别模型列表项中的 use 字段，兼容将其放在首行或后续行的写法。
# 部分升级脚本不缩进列表项，因此不能强制要求行首有空格。
# 调用方再结合当前模型的缩进层级，排除其他对象中的同名字段。
# 给模型的提供方。
_MODEL_USE_RE = re.compile(r"^\s*(?:-\s+)?use\s*:\s*(\S.*?)\s*$")
# 序列项: 第一组是线段的缩进， 第2
# 组是线段加项目第一个键前的空格，所
# 以它们的总长度就是该件键所坐的位置。
_LIST_ITEM_RE = re.compile(r"^(\s*)(-\s+)\S")

# 提供方模块(前部分) `:` 内 `models[].use`) - > 额外运送。
# `[project.optional-dependencies]` 装在套装里
_PROVIDER_EXTRAS = {"langchain_ollama": "ollama"}


def _strip_comment(line: str) -> str:
    """Drop trailing `#` comments while preserving `#` inside quoted strings."""
    in_quote: str | None = None
    out: list[str] = []
    for ch in line:
        if in_quote is not None:
            out.append(ch)
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).rstrip()


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def section_value(lines: list[str], section: str, key: str) -> str | None:
    """Return the value of `section.key` from a flat-ish YAML, or None.

    Only handles the shallow shape Sinopharm uses for these settings:
        database:
          backend: postgres
    Nested mappings deeper than the immediate child level are ignored on
    purpose — that keeps this parser predictable without a full YAML stack.
    """
    inside = False
    child_indent: int | None = None
    for raw in lines:
        line = _strip_comment(raw)
        if not line.strip():
            continue
        sect_match = _SECTION_RE.match(line)
        if sect_match:
            inside = sect_match.group(1) == section
            child_indent = None
            continue
        if not inside:
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if indent == 0:
            inside = False
            continue
        if child_indent is None:
            child_indent = indent
        if indent < child_indent:
            inside = False
            continue
        if indent != child_indent:
            continue
        key_match = _KEY_RE.match(line)
        if key_match and key_match.group(1) == key:
            return _unquote(key_match.group(2).strip())
    return None


def nested_section_value(lines: list[str], section_path: str, key: str) -> str | None:
    """Return the value of a nested YAML key like ``channels.discord.enabled``.

    Handles two levels of nesting:
        channels:
          discord:
            enabled: true
    """
    parts = section_path.split(".")
    if len(parts) != 2:
        return None
    parent_section, child_section = parts

    inside_parent = False
    inside_child = False
    parent_indent: int | None = None
    child_indent: int | None = None

    for raw in lines:
        line = _strip_comment(raw)
        if not line.strip():
            continue

        stripped = line.lstrip()
        indent = len(line) - len(stripped)

        # 顶级区域匹配
        sect_match = _SECTION_RE.match(line)
        if sect_match:
            if indent == 0:
                inside_parent = sect_match.group(1) == parent_section
            inside_child = False
            parent_indent = None
            child_indent = None
            continue

        if not inside_parent:
            continue

        # 从第一个孩子开始跟踪父缩进
        if parent_indent is None and indent > 0:
            parent_indent = indent

        # 如果缩进0,我们离开母部分
        if indent == 0:
            inside_parent = False
            inside_child = False
            continue

        # 检查是否属于父母的孩子级别(分节)
        if parent_indent is not None and indent == parent_indent:
            # 这可以是父的分节或直接的密钥
            sub_match = _INDENTED_SECTION_RE.match(line)
            if sub_match and sub_match.group(1) == child_section:
                inside_child = True
                child_indent = None
                continue
            else:
                inside_child = False
                continue

        if not inside_child:
            continue

        # 我们进入小节了追踪孩子的缩进
        if child_indent is None and indent > (parent_indent or 0):
            child_indent = indent

        if child_indent is not None and indent != child_indent:
            continue

        key_match = _KEY_RE.match(line)
        if key_match and key_match.group(1) == key:
            return _unquote(key_match.group(2).strip())

    return None


def tools_include_name(lines: list[str], tool_name: str) -> bool:
    """Return True when the top-level tools list has an active item name.

    The first list item fixes the list indent, and each item's first key column
    identifies its direct fields. The name may appear anywhere in the mapping;
    deeper-nested names are ignored in both indented and indentless lists.
    """
    inside = False
    list_indent: int | None = None
    field_indent: int | None = None
    for raw in lines:
        line = _strip_comment(raw)
        if not line.strip():
            continue
        sect_match = _SECTION_RE.match(line)
        if sect_match:
            inside = sect_match.group(1) == "tools"
            list_indent = None
            field_indent = None
            continue
        if not inside:
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        item_match = _LIST_ITEM_KEY_RE.match(line)
        if item_match:
            indent = item_match.end(1)
            if list_indent is None:
                list_indent = indent
            if indent != list_indent:
                continue
            # 第一个映射密钥不需要名称。 它的列决定
            # 了哪些是工具的续作密钥， 而不是选项。
            field_indent = item_match.start(2)
            key, value = item_match.group(2, 3)
        elif indent == 0:
            inside = False
            continue
        else:
            key_match = _KEY_RE.match(line)
            if indent != field_indent or key_match is None:
                continue
            key, value = key_match.group(1, 2)
        if key == "name" and _unquote(value.strip()) == tool_name:
            return True
    return False


def models_use_providers(lines: list[str]) -> set[str]:
    """Return provider modules referenced by `models[].use`.

    Only each model's own `use` counts. The first sequence item under `models:`
    fixes the indent of the model list; later items at that indent start a new
    model and set where its keys sit. That handles both the indented layout in
    config.example.yaml and the unindented one `yaml.safe_dump` emits. Deeper
    content — a sub-mapping such as `when_thinking_enabled`, or a sequence
    inside a model option such as `stop:` — is skipped and never moves the key
    indent, so key order within a model does not change the result.

    Commented-out example blocks are dropped by ``_strip_comment`` before
    matching, which keeps the fully-commented `models:` section shipped in
    config.example.yaml from enabling an extra.
    """
    inside = False
    item_indent: int | None = None
    key_indent: int | None = None
    providers: set[str] = set()
    for raw in lines:
        line = _strip_comment(raw)
        if not line.strip():
            continue
        sect_match = _SECTION_RE.match(line)
        if sect_match:
            inside = sect_match.group(1) == "models"
            item_indent = key_indent = None
            continue
        if not inside:
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        item_match = _LIST_ITEM_RE.match(line)
        if item_match and (item_indent is None or len(item_match.group(1)) == item_indent):
            # 模型条目。 在下面的节末测试之前检查过， 因为
            # `yaml.safe_dump` 将这些放在了第 0 栏。
            item_indent = len(item_match.group(1))
            key_indent = item_indent + len(item_match.group(2))
        elif indent == 0 or (item_indent is not None and indent <= item_indent):
            # 一个新的顶级密钥，或一个从模型列表上经过的缩写。
            inside = False
            item_indent = key_indent = None
            continue
        elif item_match or indent != key_indent:
            # 模型选项中的序列项，或内容比模型自己
            # 的密钥更深地嵌入。模型的提供方也不是。
            continue
        use_match = _MODEL_USE_RE.match(line)
        if use_match:
            target = _unquote(use_match.group(1).strip())
            providers.add(target.split(":", 1)[0].split(".", 1)[0])
    return providers


def detect_from_config(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    lines = text.splitlines()
    extras: set[str] = set()
    if (section_value(lines, "database", "backend") or "").lower() == "postgres":
        extras.add("postgres")
    if (section_value(lines, "checkpointer", "type") or "").lower() == "postgres":
        extras.add("postgres")
    if (section_value(lines, "stream_bridge", "type") or "").lower() == "redis":
        extras.add("redis")
    if (nested_section_value(lines, "sandbox.ownership", "type") or "").lower() == "redis":
        extras.add("redis")
    connections_enabled = (section_value(lines, "channel_connections", "enabled") or "").lower() == "true"
    # 只列出在 backend/pyproject.toml 的可选依赖中定义了附加包的通道与云沙箱。
    for provider in ("discord", "buzz", "slack", "telegram"):
        legacy_enabled = (nested_section_value(lines, f"channels.{provider}", "enabled") or "").lower() == "true"
        browser_enabled = connections_enabled and (nested_section_value(lines, f"channel_connections.{provider}", "enabled") or "").lower() == "true"
        if legacy_enabled or browser_enabled:
            extras.add(provider)
    sandbox_use = (section_value(lines, "sandbox", "use") or "").lower()
    if "e2b_sandbox" in sandbox_use:
        extras.add("e2b")
    if tools_include_name(lines, "browser_navigate"):
        extras.add("browser")
    for provider in models_use_providers(lines):
        extra = _PROVIDER_EXTRAS.get(provider)
        if extra is not None:
            extras.add(extra)
    return sorted(extras)


def detect_from_runtime_env() -> list[str]:
    extras: set[str] = set()
    if os.environ.get("SINOPHARM_STREAM_BRIDGE_REDIS_URL", "").strip():
        extras.add("redis")
    if os.environ.get("SINOPHARM_SANDBOX_OWNERSHIP_REDIS_URL", "").strip():
        extras.add("redis")
    return sorted(extras)


def merge_extras(*groups: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for extra in group:
            if extra in seen:
                continue
            seen.add(extra)
            merged.append(extra)
    return merged


def resolve_extras() -> list[str]:
    runtime_env_extras = detect_from_runtime_env()
    env = os.environ.get("UV_EXTRAS", "")
    if env.strip():
        return merge_extras(parse_env_extras(env), runtime_env_extras)
    config = find_config_file()
    if config is None:
        return runtime_env_extras
    return merge_extras(detect_from_config(config), runtime_env_extras)


def format_flags(extras: list[str]) -> str:
    return " ".join(f"--extra {e}" for e in extras)


def main() -> int:
    extras = resolve_extras()
    if extras:
        sys.stdout.write(format_flags(extras))
    return 0


if __name__ == "__main__":
    sys.exit(main())
