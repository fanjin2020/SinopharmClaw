"""Environment-variable policy for sandbox command execution (issue #3861).

Skill scripts run as sandbox subprocesses. By default a subprocess inherits the
Gateway process's entire ``os.environ`` — which holds platform credentials
(``OPENAI_API_KEY``, tracing keys, community-provider keys, ...). That makes any
scoped request-secret injection pointless: a script could simply read those
inherited platform secrets. This module scrubs secret-looking variables from the
inherited environment before request-scoped secrets are layered on top.

The pattern set mirrors codex's ``*KEY*/*SECRET*/*TOKEN*`` default excludes and
hermes's fixed provider blocklist; unlike codex (which defaults the exclude
*off*), DeerFlow scrubs by default — security first.
"""

from __future__ import annotations

import fnmatch
import os

# 密相可变名称的大小写无区分通配符模式。 匹配到大写可变名称。
# Benign system vars ()PATH, HOME,
# SHELL, LANG, PWD, TMPDIR, VIRTUAL_ENV,
# PYTHONPATH,.)中没有任何这些符文，因此被保存。
_SECRET_NAME_PATTERNS: tuple[str, ...] = (
    "*KEY*",
    "*SECRET*",
    "*TOKEN*",
    # ``*PASS*`` 包含完整的 ``PASSWORD`` / ``PASSWD``
    # 拼音 *和 * 无所不在的缩写形式 ``DB_PASS``, ``SMTP_PASS``,
    # ``MYSQL_PASS``,. 其平话值为密码本身，它也涵盖
    # ``PGPASSFILE`` (libpq's ``.pgpass`` 定位符).
    #
    # 其还刻意地抓住了 ``*_ASKPASS`` 证书助推器
    # ``GIT_ASKPASS``, ``SSH_ASKPASS``,
    # ``SUDO_ASKPASS``. 这些名词是*程序*
    # 而不是秘密，但该程序的存在是为了给呼叫者一个证书——继承指针
    # 是这个模块关闭的同一类漏出类，所以擦擦是有意的，不是偶然的。
    #
    # 仅包含 ``PASS`` (98730) ``COMPASS_*``
    # ``BYPASS_*`` 的偶然名称也被擦去。 这是本模块的
    # 故障安全方向: 真正需要任何擦去名称的技巧通过需要的机密来宣布它。
    # 贝尼尼 ``PWD`` / ``OLDPWD`` 携带号 ``PASS`` 子串并不受影响。
    "*PASS*",
    "*CREDENTIAL*",
    "*DSN*",  # 数据源名称——几乎总是带密码的连接字符串
)

# 连接-字符串 / 证书- 包含的可变名称， 包含编号 KEY / SECRET
# / TOKEN / DSN 子字符串， 但通常会嵌入密码 e.g.
# ``postgresql://user:pw@host/db``一条被子
# ``*URL*`` 故意避免设置块，这样可以剥去一种技能可以合法读取的良性服务URL。
# 真正需要其中一种技能的技巧必须通过要求的机密加以宣布(呼叫者
# 然后通过 context.secrets 提供，注射获胜)。
#
# 同样的理由包括客户直接阅读的证书来源。
# ``MYSQL_PWD`` 和 ``REDISCLI_AUTH`` 是记录的无旗证书来
# 源，用于 ``mysql`` 和 ``redis-cli``. ``REDIS_AUTH``
# 是任何标准的客户端的 * 不* 犬科 Redis ——它被防御性地封锁，因为客户
# 端库和部署图通常设置它。 ``PGSERVICEFILE`` 是Postgres模拟:
# libpq读取它指向 ``pg_service.conf`` 的(可能带一个密码字段)没
# 有旗帜。它的同父异母 ``PGPASSFILE`` 已经被 ``*PASS*`` 所抓住。
# 这些需要准确的条目: ``PWD``/``AUTH``/``SERVICEFILE`` 无法通配符， 因为
# ``*PWD*`` 脱去 ``PWD``/``OLDPWD`` 任何共同的标志，对他们来说都是独一无二的。``*PASS*``
# 已经覆盖 ``PGPASSWORD``, ``MYSQL_PASSWORD``, ``DB_PASS``,
# ``PGPASSFILE``, ...)
_BLOCKED_EXACT_NAMES: frozenset[str] = frozenset(
    {
        "DATABASE_URL",
        "DATABASE_URI",
        "REDIS_URL",
        "MONGODB_URI",
        "MONGO_URL",
        "AMQP_URL",
        "RABBITMQ_URL",
        "POSTGRES_URL",
        "POSTGRESQL_URL",
        "MYSQL_URL",
        "CLICKHOUSE_URL",
        "CONNECTION_STRING",
        "CONN_STR",
        "GH_PAT",
        "GITHUB_PAT",
        "MYSQL_PWD",
        "REDISCLI_AUTH",
        "REDIS_AUTH",
        "PGSERVICEFILE",
        # ``SSH_AUTH_SOCK`` 位于主机 ssh- agent
        # 套接字的点。 A 沙箱继承它的子进程可以用每个键签名和认
        # 证智能体持有( 快速推， sh 登录), 从未读取过密钥文件 —
        # — 与证书- * 指针* 的漏出类相同。 ``*_ASKPASS``
        # 帮助者故意擦洗 ``*PASS*`` 上方。没有通配符
        # ``*AUTH*`` 将剥去良性名称，
        # ``SOCK`` 并非独有凭据，因此需要精确的入录。
        "SSH_AUTH_SOCK",
    }
)


def is_blocked_env_name(name: str) -> bool:
    """Return True if ``name`` looks like a credential that must not be inherited
    by a sandbox subprocess."""
    upper = name.upper()
    if upper in _BLOCKED_EXACT_NAMES:
        return True
    return any(fnmatch.fnmatchcase(upper, pattern) for pattern in _SECRET_NAME_PATTERNS)


def build_sandbox_env(injected: dict[str, str] | None = None) -> dict[str, str]:
    """Build the environment dict for a sandbox subprocess.

    Inherits ``os.environ`` minus any secret-looking variables, then layers the
    explicitly injected request-scoped secrets on top. An injected secret wins
    even if its name matches a blocked pattern, because injection is authorized
    upstream (the skill declared it and the value came from the request, not from
    the host environment).
    """
    env = {key: value for key, value in os.environ.items() if not is_blocked_env_name(key)}
    if injected:
        env.update(injected)
    return env
