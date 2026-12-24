"""Shared validation for PostgreSQL schema names."""

from __future__ import annotations

import re

# 仅按目的小写。 计划创建 * 引用 * (
# ``CREATE SCHEMA IF NOT EXISTS "<schema>"``,但通过未引用的*被
# 钉住 ``search_path`` 符号，该 PostgreSQL 折叠
# 到小写。 允许大写在此让两个相差的桌子静静地降落在 ``public``.
# 无锚:验证使用 ``re.fullmatch``,所以整个值必须相匹配。
# A ``$``-anchored ``re.match`` 将接受一条后继的新线(``"sinopharm\n"``):
# Python 's ``$`` 相匹配就在一行后行前 ``\n``,这
# 之后创造了一个*引用*的计数符，字面上命名为 ``sinopharm\n``
# 而"被引用*" ``search_path`` 折叠为
# ``sinopharm`` 并错过了它，默默地在 ``public`` 中着陆。
POSTGRES_SCHEMA_PATTERN = r"[a-z_][a-z0-9_]{0,62}"
_POSTGRES_SCHEMA_RE = re.compile(POSTGRES_SCHEMA_PATTERN)


def validate_postgres_schema(value: str) -> str:
    """Validate the v1 plain-identifier PostgreSQL schema contract."""
    if value == "":
        return value
    if not _POSTGRES_SCHEMA_RE.fullmatch(value):
        raise ValueError(f"postgres_schema must be a plain lowercase PostgreSQL identifier matching {POSTGRES_SCHEMA_PATTERN}; got {value!r}. Mixed-case and quoted identifiers are not supported.")
    return value
