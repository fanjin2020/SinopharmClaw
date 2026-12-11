import io
import logging
from types import SimpleNamespace

import httpx

from deerflow.logging_config import TraceContextFilter, configure_logging
from deerflow.trace_context import request_trace_context


def test_trace_context_filter_injects_current_trace_id() -> None:
    record = logging.LogRecord("deerflow.test", logging.INFO, __file__, 1, "hello", (), None)

    with request_trace_context("trace-log-1"):
        assert TraceContextFilter().filter(record) is True

    assert record.trace_id == "trace-log-1"


def test_configure_logging_enhanced_text_includes_trace_id() -> None:
    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)

    try:
        root.handlers = [handler]
        root.setLevel(logging.INFO)
        config = SimpleNamespace(
            log_level="info",
            logging=SimpleNamespace(enhance=SimpleNamespace(enabled=True, format="text")),
        )
        configure_logging(config)

        with request_trace_context("trace-log-2"):
            logging.getLogger("deerflow.test").info("hello")

        assert "[trace_id=trace-log-2]" in stream.getvalue()
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)


# 安装的 httpx (0. 28.1) 释放出这个精确的记录来自 _client.py:
# logger.info (' HTTP ) 请求: %s %s %s %d %s",方法,url,版本，状态，原因)
_HTTPX_REQUEST_FORMAT = 'HTTP Request: %s %s "%s %d %s"'


def _httpx_record(url: str, method: str = "GET", status: int = 200) -> logging.LogRecord:
    return logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        _HTTPX_REQUEST_FORMAT,
        (method, httpx.URL(url), "HTTP/1.1", status, "OK"),
        None,
    )


def test_url_redaction_filter_rewrites_request_records() -> None:
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()

    # 记录用真实的httpx格式字符串和 httpx.URL args
    # (在已安装的版本上对照httpx/_client.py进行验
    # 证)来构建，因此单位测试将生产格式标出。 Redaction运行
    # 在格式化的消息上并清除了args;路径 AND 查询消失——可
    # 能仅保留了stem + hosts(再通的内向媒体日志规则).
    record = _httpx_record("https://host.example/private/BearerSecret?token=QuerySecret")
    assert filt.filter(record) is True
    formatted = record.getMessage()
    assert "host.example/<redacted>" in formatted
    assert "BearerSecret" not in formatted
    assert "token=" not in formatted
    assert "GET" in formatted and "200" in formatted  # 保持可观察性

    # 同级出泄，不同秘密地点:Telegram Bot API 在 PATH
    # api.telegram.org /bot <token> /method
    # 中携带了"活字符号";python-telegram-bot的
    # HTTPX请求搭乘相同的httpx日志——将重排到计划+主机是所保持的
    # telegram.py "活字符号" URL 永远不能到达日志"的保证。
    telegram = _httpx_record("https://api.telegram.org/bot123456:AAE-token-secret/sendMessage", method="POST")
    assert filt.filter(telegram) is True
    telegram_formatted = telegram.getMessage()
    assert "api.telegram.org/<redacted>" in telegram_formatted
    assert "AAE-token-secret" not in telegram_formatted
    assert "bot123456" not in telegram_formatted

    # 用户信息凭据在权威中(基本-自动样式的终点,httpx
    # 接受， e.g. MCP/扩展代理)也必须被空白——权威
    # 被分割，所以只有<redacted}>在主机前活下来。
    userinfo = _httpx_record("https://user:token123@internal-proxy.corp:8080/v1/secret-endpoint")
    assert filt.filter(userinfo) is True
    userinfo_formatted = userinfo.getMessage()
    assert "https://<redacted>@internal-proxy.corp:8080/<redacted>" in userinfo_formatted
    assert "token123" not in userinfo_formatted
    assert "user:" not in userinfo_formatted

    # 权威- ONLY URL (无路径/平地):休息在regex
    # 中是可选的，因此一个用户info证书中无处可藏，仍然被空白。
    authority_only = _httpx_record("https://user:tok@internal-proxy.corp")
    assert filt.filter(authority_only) is True
    authority_formatted = authority_only.getMessage()
    assert "https://<redacted>@internal-proxy.corp" in authority_formatted
    assert "tok" not in authority_formatted.replace("<redacted>", "")

    # 赤裸无证无生出自道/克来是所为。
    bare = _httpx_record("https://host.example")
    assert filt.filter(bare) is True
    assert "https://host.example" in bare.getMessage()
    assert "<redacted>" not in bare.getMessage()

    # 无 a URL 的记录通过未发(消息+ args 保存).
    plain = logging.LogRecord("httpx", logging.INFO, __file__, 1, "keep %s", ("this",), None)
    assert filt.filter(plain) is True
    assert plain.getMessage() == "keep this"


def test_url_redaction_filter_covers_urllib3_redirect_records() -> None:
    """Real-emitter wiring: urllib3 logs through CHILD loggers, and a filter on
    the bare ``urllib3`` logger never sees propagated records (logger filters
    are not inherited). Verified against the installed urllib3 2.7.0:
    ``urllib3.poolmanager`` logs ``Redirecting %s -> %s`` at INFO
    (poolmanager.py:500) and ``urllib3.connectionpool`` logs the same shape at
    DEBUG (connectionpool.py:922). Both must come out redacted through the
    real emit path with configure_logging's handler-level installation."""
    from deerflow.logging_config import configure_logging

    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)

    try:
        root.handlers = [handler]
        root.setLevel(logging.DEBUG)
        configure_logging(SimpleNamespace(log_level="debug", logging=SimpleNamespace(enhance=SimpleNamespace(enabled=False, format="text"))))

        logging.getLogger("urllib3.poolmanager").info(
            "Redirecting %s -> %s",
            "https://cdn.example/private/BearerSecret?token=QuerySecret",
            "https://mirror.example/private/BearerSecret?sig=OtherSecret",
        )
        logging.getLogger("urllib3.connectionpool").debug(
            "Redirecting %s -> %s",
            "https://cdn.example/private/BearerSecret?token=QuerySecret",
            "https://mirror.example/private/BearerSecret?sig=OtherSecret",
        )

        out = stream.getvalue()
        assert "BearerSecret" not in out
        assert "QuerySecret" not in out
        assert "OtherSecret" not in out
        assert out.count("cdn.example/<redacted>") == 2
        assert out.count("mirror.example/<redacted>") == 2
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)


def test_url_redaction_filter_covers_urllib3_request_line_records() -> None:
    """urllib3's per-request DEBUG line splits the URL across its format
    string, so the absolute-URL regex alone cannot catch it. The installed
    urllib3 (2.7.0) emits this exact record from
    HTTPConnectionPool._make_request (connectionpool.py:545):
    log.debug('%s://%s:%s "%s %s %s" %s %s', scheme, host, port, method,
    url, response.version_string, response.status,
    response.length_remaining) — the authority ends at a space (bare-origin
    early return) and the quoted origin-form target has no scheme, which is
    why the request line needs its own redaction shape."""
    from deerflow.logging_config import UrlRedactionFilter

    format_string = '%s://%s:%s "%s %s %s" %s %s'
    filt = UrlRedactionFilter()

    def _record(target: str, version: str = "HTTP/1.1", method: str = "GET") -> logging.LogRecord:
        return logging.LogRecord(
            "urllib3.connectionpool",
            logging.DEBUG,
            __file__,
            1,
            format_string,
            ("https", "cdn.example", 443, method, target, version, 200, None),
            None,
        )

    # 审查者重写形状: 主机: port, 然后是引
    # 用请求行， 其原出处- 格式目标带有已签名路
    # 径+query. 重写方案 + 主机+方法+
    # 版本用于可观察性， 并崩溃目标为/<已编辑>。
    record = _record("/private/BearerSecret?token=QuerySecret")
    assert filt.filter(record) is True
    formatted = record.getMessage()
    assert formatted == 'https://cdn.example:443 "GET /<redacted> HTTP/1.1" 200 None'
    assert "BearerSecret" not in formatted
    assert "token=" not in formatted

    # 没有查询的目标仍然隐藏路径: 输入媒体规
    # 则是只显示主机的能见度，而不是只显示查询。
    path_only = _record("/private/photo.jpg")
    assert filt.filter(path_only) is True
    assert '"GET /<redacted> HTTP/1.1"' in path_only.getMessage()
    assert "photo.jpg" not in path_only.getMessage()

    # HTTP /2回放在所引用行中保留
    # version_string;形状必须仍然相匹配并重写。
    http2 = _record("/private/BearerSecret?token=QuerySecret", version="HTTP/2")
    assert filt.filter(http2) is True
    assert '"GET /<redacted> HTTP/2"' in http2.getMessage()
    assert "BearerSecret" not in http2.getMessage()


def test_url_redaction_filter_covers_urllib3_request_line_through_real_emit() -> None:
    """Real-emitter wiring for the per-request line: urllib3 logs through the
    ``urllib3.connectionpool`` child logger at DEBUG, so only the
    handler-level filters installed by configure_logging can rewrite the
    record. Emits with the connectionpool.py:545 format string at root
    DEBUG."""
    from deerflow.logging_config import configure_logging

    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)

    try:
        root.handlers = [handler]
        root.setLevel(logging.DEBUG)
        configure_logging(SimpleNamespace(log_level="debug", logging=SimpleNamespace(enhance=SimpleNamespace(enabled=False, format="text"))))

        logging.getLogger("urllib3.connectionpool").debug(
            '%s://%s:%s "%s %s %s" %s %s',
            "https",
            "cdn.example",
            443,
            "GET",
            "/private/BearerSecret?token=QuerySecret",
            "HTTP/1.1",
            200,
            None,
        )

        out = stream.getvalue()
        assert "BearerSecret" not in out
        assert "QuerySecret" not in out
        assert 'https://cdn.example:443 "GET /<redacted> HTTP/1.1"' in out
        assert "200" in out  # 保留状态可观察性
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)


def test_url_redaction_filter_covers_urllib3_retry_lines() -> None:
    """urllib3's retry sites log the request target with no scheme and no
    quoting, so neither the absolute-URL nor the quoted request-line pattern
    can see it. Verified against the installed urllib3 (2.7.0):
    ``Retry: %s`` (connectionpool.py:954, DEBUG),
    ``Incremented Retry for (url='%s'): %r`` (util/retry.py:545, DEBUG —
    origin-form target on the request path), and
    ``Retrying (%r) after connection broken by '%r': %s``
    (connectionpool.py:869, WARNING — above the Gateway's INFO root). Each
    collapses the target to ``/<redacted>`` while keeping the surrounding
    format (status counts, error text) for observability."""
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()

    def _record(name: str, fmt: str, args: tuple) -> logging.LogRecord:
        return logging.LogRecord(name, logging.DEBUG, __file__, 1, fmt, args, None)

    # connectionpool.py 第 954 行在 “Retry: ” 后输出原始目标。
    retry_target = _record("urllib3.connectionpool", "Retry: %s", ("/private/BearerSecret?token=QuerySecret",))
    assert filt.filter(retry_target) is True
    assert retry_target.getMessage() == "Retry: /<redacted>"

    # 同一行的绝对目标就是通用通关的工作。
    retry_absolute = _record("urllib3.connectionpool", "Retry: %s", ("https://cdn.example/private/BearerSecret?token=QuerySecret",))
    assert filt.filter(retry_absolute) is True
    assert retry_absolute.getMessage() == "Retry: https://cdn.example/<redacted>"

    # util/ retry.py: 545 — 在所引用的url槽内有
    # 起源-形式目标。 ``'): `` 更接近的必须活过重写字节取字节。
    increment = _record(
        "urllib3.util.retry",
        "Incremented Retry for (url='%s'): %r",
        ("/private/BearerSecret?token=QuerySecret", "Retry(total=1, connect=2, read=None, redirect=None, status=None, other=None, allowed_methods=None)"),
    )
    assert filt.filter(increment) is True
    assert increment.getMessage() == "Incremented Retry for (url='/<redacted>'): 'Retry(total=1, connect=2, read=None, redirect=None, status=None, other=None, allowed_methods=None)'"

    # 方向路径的同一条线带有 ABSOLUTE 第八轮审查重
    # 审:通用通行证 ``rest`` 吞下这个 ``'): ``
    # 更近，并磨出线来—— ``rest`` 现在停
    # 止引用，所以绝对 URL 重新写在原地与更接近的完整。
    increment_absolute = _record(
        "urllib3.util.retry",
        "Incremented Retry for (url='%s'): %r",
        ("https://cdn.example/private/BearerSecret?token=QuerySecret", "Retry(total=1, connect=2)"),
    )
    assert filt.filter(increment_absolute) is True
    assert increment_absolute.getMessage() == "Incremented Retry for (url='https://cdn.example/<redacted>'): 'Retry(total=1, connect=2)'"

    # 绝对递增目标中的用户信息与其他所有
    # 地方一样被空白，而收尾的引号完整。
    increment_userinfo = _record(
        "urllib3.util.retry",
        "Incremented Retry for (url='%s'): %r",
        ("https://user:tok@internal-proxy.corp:8080/private/BearerSecret", "Retry(total=1)"),
    )
    assert filt.filter(increment_userinfo) is True
    assert increment_userinfo.getMessage() == "Incremented Retry for (url='https://<redacted>@internal-proxy.corp:8080/<redacted>'): 'Retry(total=1)'"

    # connectionpool.py:869 — WARNING 等位，所以
    # 它会通过一个 INFO 根。 错误 repr 保留了自己的引文。贪婪分取
    # 的仍然将目标钉入了最终 ``': ``,错误文本活下来了，以保持可观察性。
    # args是真实的对象，匹配urlopen如何称呼网站。
    import urllib3

    retries_obj = urllib3.Retry(total=2, redirect=0)
    timeout_err = urllib3.exceptions.ReadTimeoutError(None, None, "Read timed out.")
    retrying = _record(
        "urllib3.connectionpool",
        "Retrying (%r) after connection broken by '%r': %s",
        (retries_obj, timeout_err, "/private/BearerSecret?token=QuerySecret"),
    )
    assert filt.filter(retrying) is True
    # 精确行平等:只有目标更改。重试状态和
    # 出错文本(可观察性)在逐字记录中存活。
    assert retrying.getMessage() == f"Retrying ({retries_obj!r}) after connection broken by '{timeout_err!r}': /<redacted>"
    assert "BearerSecret" not in retrying.getMessage()
    assert "Read timed out" in retrying.getMessage()

    # 重定向 poolmanager.py:500 INFO / connectionpool.py:922 DEBUG:
    # 任意一个槽都可能是源格式目标 —
    # — 连接池通过源格式请求目标，
    # 而相对位置头没有方案。 源格式槽
    # 崩溃。 绝对槽是通用通关的工作。
    redirect_origin = logging.LogRecord("urllib3.connectionpool", logging.DEBUG, __file__, 1, "Redirecting %s -> %s", ("/private/BearerSecret?token=QuerySecret", "/other/BearerSecret?sig=OtherSecret"), None)
    assert filt.filter(redirect_origin) is True
    assert redirect_origin.getMessage() == "Redirecting /<redacted> -> /<redacted>"

    redirect_mixed = logging.LogRecord("urllib3.poolmanager", logging.INFO, __file__, 1, "Redirecting %s -> %s", ("/private/BearerSecret?token=QuerySecret", "https://mirror.example/other?sig=OtherSecret"), None)
    assert filt.filter(redirect_mixed) is True
    assert redirect_mixed.getMessage() == "Redirecting /<redacted> -> https://mirror.example/<redacted>"

    # 服务器上一个原始位置字段可以包含内
    # 部白空间。 它不能禁用源目标编辑。
    redirect_spaced_location = logging.LogRecord(
        "urllib3.connectionpool",
        logging.DEBUG,
        __file__,
        1,
        "Redirecting %s -> %s",
        ("/private/BearerSecret?token=QuerySecret", "/bad location"),
        None,
    )
    assert filt.filter(redirect_spaced_location) is True
    assert redirect_spaced_location.getMessage() == "Redirecting /<redacted> -> /<redacted>"

    # 小写自定义方法会骑同一种请求行形状(方法是大
    # 小写敏感的符号。呼叫者可以通过任何大小写).
    lowercase = logging.LogRecord(
        "urllib3.connectionpool",
        logging.DEBUG,
        __file__,
        1,
        '%s://%s:%s "%s %s %s" %s %s',
        ("https", "cdn.example", 443, "patch", "/private/BearerSecret?token=QuerySecret", "HTTP/1.1", 200, None),
        None,
    )
    assert filt.filter(lowercase) is True
    assert lowercase.getMessage() == 'https://cdn.example:443 "patch /<redacted> HTTP/1.1" 200 None'

    # 相邻的非- URL 行必须经过未受污染:形状被固定在
    # 精确的urlib3格式上，而不是"Retrich".
    plain_retry = _record("some.other.lib", "Retry: attempt scheduled soon", ())
    assert filt.filter(plain_retry) is True
    assert plain_retry.getMessage() == "Retry: attempt scheduled soon"
    plain_conn = _record("urllib3.connectionpool", "Starting new HTTP connection (%d): %s:%s", (1, "cdn.example", 443))
    assert filt.filter(plain_conn) is True
    assert plain_conn.getMessage() == "Starting new HTTP connection (1): cdn.example:443"


def test_url_redaction_filter_covers_urllib3_retry_lines_through_real_emit() -> None:
    """Real-emitter wiring for the retry lines: the increment line is produced
    by actually calling ``Retry.increment`` (retry.py:545 logs through the
    ``urllib3.util.retry`` child logger at DEBUG), and the connectionpool
    shapes are emitted through the real child logger with the exact installed
    format strings. Only the handler-level filters installed by
    configure_logging can rewrite propagated records."""
    import urllib3
    from urllib3.util.retry import Retry

    from deerflow.logging_config import configure_logging

    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)

    try:
        root.handlers = [handler]
        root.setLevel(logging.DEBUG)
        configure_logging(SimpleNamespace(log_level="debug", logging=SimpleNamespace(enhance=SimpleNamespace(enabled=False, format="text"))))

        # retry.py:545 通过库自有的代码路径
        # (无弧增量取出通用响应分支和日志而无需加高).
        Retry(total=2).increment(method="GET", url="/private/BearerSecret?token=QuerySecret")

        logging.getLogger("urllib3.connectionpool").debug("Retry: %s", "/private/BearerSecret?token=QuerySecret")
        logging.getLogger("urllib3.connectionpool").warning(
            "Retrying (%r) after connection broken by '%r': %s",
            Retry(total=2, redirect=0),
            urllib3.exceptions.ReadTimeoutError(None, None, "Read timed out."),
            "/private/BearerSecret?token=QuerySecret",
        )
        logging.getLogger("urllib3.connectionpool").debug(
            "Redirecting %s -> %s",
            "/private/BearerSecret?token=QuerySecret",
            "https://mirror.example/other/BearerSecret?sig=OtherSecret",
        )

        out = stream.getvalue()
        assert "BearerSecret" not in out
        assert "QuerySecret" not in out
        assert "OtherSecret" not in out
        # 已编辑，没有被压制:每行仍然会用它的形状和包含有"
        # URL "(重试状态，错误文本，主机)的部分来制作。
        assert "Incremented Retry for (url='/<redacted>')" in out
        assert "Retry: /<redacted>" in out
        assert "after connection broken by" in out and "Read timed out" in out and "': /<redacted>" in out
        assert "Redirecting /<redacted> -> https://mirror.example/<redacted>" in out
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)


def test_configure_logging_installs_url_redaction_on_httpx_logger_and_root_handlers() -> None:
    from deerflow.logging_config import UrlRedactionFilter, _has_url_redaction_filter, configure_logging, install_url_log_redaction

    httpx_logger = logging.getLogger("httpx")
    root = logging.getLogger()
    old_filters = httpx_logger.filters[:]
    old_handlers = root.handlers[:]
    handler = logging.StreamHandler(io.StringIO())

    try:
        root.handlers = [handler]
        httpx_logger.filters = [f for f in old_filters if not isinstance(f, UrlRedactionFilter)]
        install_url_log_redaction()
        install_url_log_redaction()  # idempotent
        assert sum(isinstance(f, UrlRedactionFilter) for f in httpx_logger.filters) == 1
        assert all(_has_url_redaction_filter(h) for h in root.handlers)

        # 后加的手提箱由 configure_logging
        # 回路所覆盖，而不是由一发装机所覆盖。
        late = logging.StreamHandler(io.StringIO())
        root.handlers.append(late)
        configure_logging(SimpleNamespace(log_level="info", logging=SimpleNamespace(enhance=SimpleNamespace(enabled=False, format="text"))))
        assert _has_url_redaction_filter(late)
        assert _has_url_redaction_filter(root.handlers[0])
    finally:
        httpx_logger.filters = old_filters
        root.handlers = old_handlers


def test_url_redaction_filter_long_input_stays_linear_time() -> None:
    """Long-input regression (round-9 review finding): both scheme-bearing
    patterns start with a character class, so re.sub-style scanning retries
    every suffix of a long token — the reviewer measured ~1.79 s for a 64K
    path and ~3.10 s for a URL-free 64K error body, per filter call, and the
    filter runs synchronously in every root handler. The scheme passes are
    driven from "://" occurrences instead, so the same inputs cost
    milliseconds. The bound is generous (the quadratic path at 256K would
    take tens of seconds) to stay robust on slow CI runners, while still
    going red against any regression to per-position rescanning."""
    import time

    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()

    # 普通 HTTPX URL,其路径为256K个字母运行。
    # httpx.URL 拒绝如此长的URL,因此记录直接用 URL
    # 来建立为平通字符串的词格——已成正本的消息形状是相同的。
    record = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        _HTTPX_REQUEST_FORMAT,
        ("GET", "https://cdn.weixin.qq.com/private/" + "A" * 262144, "HTTP/1.1", 200, "OK"),
        None,
    )
    started = time.perf_counter()
    assert filt.filter(record) is True
    elapsed_url = time.perf_counter() - started
    assert elapsed_url < 5.0, f"URL-bearing record took {elapsed_url:.2f}s"
    formatted = record.getMessage()
    assert "cdn.weixin.qq.com/<redacted>" in formatted  # 仍然被修改，和
    assert "A" * 64 not in formatted  # 长道本身没有活下来

    # A URL - 通过真接线解开64K字母错误正
    # 文:过滤器在根接管器中运行，消息必须逐字通过。
    root = logging.getLogger()
    old_handlers = root.handlers[:]
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    try:
        root.handlers = [handler]
        root.setLevel(logging.INFO)
        configure_logging(SimpleNamespace(log_level="info", logging=SimpleNamespace(enhance=SimpleNamespace(enabled=False, format="text"))))
        body = "E" * 65536
        started = time.perf_counter()
        logging.getLogger("some.error.reporter").error("payload too large: %s", body)
        elapsed_plain = time.perf_counter() - started
        assert elapsed_plain < 5.0, f"URL-free record took {elapsed_plain:.2f}s"
        assert stream.getvalue().endswith("payload too large: " + body + "\n")
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)


def test_url_redaction_filter_nested_scheme_in_path_keeps_both_passes() -> None:
    """The scheme-bearing passes run per "://" start, so a scheme-shaped
    target NESTED inside another URL's path still gets its own pass attempt:
    the outer absolute URL is rewritten first (its rest swallows the inner
    scheme text), and the inner request-line shape — if the path is followed
    by urllib3 quoting — is rewritten by the request-line pass that ran
    before it. Pins the leftmost-non-overlapping equivalence with the old
    two-pass re.sub behavior on overlapping candidates."""
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()
    record = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        "fetch failed for %s and %s",
        ("https://gateway.example/redirect?to=https://evil.example/sink", 'https://evil.example "GET /private/BearerSecret?token=QuerySecret HTTP/1.1" 200 None'),
        None,
    )
    assert filt.filter(record) is True
    formatted = record.getMessage()
    assert "BearerSecret" not in formatted
    assert "token=" not in formatted
    assert "gateway.example/<redacted>" in formatted
    # 巢求行也保留了被引用的目标被修改。
    assert 'https://evil.example "GET /<redacted> HTTP/1.1"' in formatted


def test_url_redaction_filter_scheme_start_skips_non_letter_run_head() -> None:
    """The linear scan walks back over the full scheme charset (letters,
    digits, +, -, .) but a regex match can only start at the run's first
    LETTER — digits are valid scheme tail characters, never the head. A
    digit glued in front of a URL shifts the match start past it, exactly
    like re.sub's leftmost scan; a run with no letter at all ("123://x")
    cannot start any match and passes through with nothing rewritten."""
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()
    glued = logging.LogRecord("httpx", logging.INFO, __file__, 1, "fetch %s", ("9https://host.example/private/x?token=QuerySecret",), None)
    assert filt.filter(glued) is True
    assert glued.getMessage() == "fetch 9https://host.example/<redacted>"

    digits_only = logging.LogRecord("httpx", logging.INFO, __file__, 1, "fetch %s", ("123://host.example/private/x?token=QuerySecret",), None)
    assert filt.filter(digits_only) is True
    # "123"不是计划头，所以没有计划开始这个":
    # // "——文字被计划通过(号: URL 重新写出，
    # 没有信号丢失。记录本身不是有效的 URL 形状。
    assert digits_only.getMessage() == "fetch 123://host.example/private/x?token=QuerySecret"


def test_url_redaction_filter_embedded_quotes_stay_inside_rest() -> None:
    """Boundary rule for the rest quote-stop (round-10 residual): a quote is
    a closing mark only when whitespace, ``)``, or end of string follows —
    the shapes that actually close a quoted URL (urllib3's
    ``Incremented Retry for (url='…')`` scaffolding, surrounding prose). A
    quote EMBEDDED in the URL itself (``/path'quoted'?token=…``) must be
    consumed so the whole path+query stays redacted; the earlier
    quote-stop-at-any-quote behavior kept the suffix after the quote
    verbatim."""
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()

    # 复读，通过真实的 httpx 记录形状: httpx.URL
    # 保留了 aposrope 原始，所以嵌入式引文在已发
    # 送的信件中是逐字记录。 休息必须消耗它—— 证书后缀是不
    # 存在的。 ( httpx 格式引用“ 版本状态理由 ” )
    # together.)
    embedded = _httpx_record("https://host.example/path'quoted'?token=QuerySecret")
    assert filt.filter(embedded) is True
    assert embedded.getMessage() == 'HTTP Request: GET https://host.example/<redacted> "HTTP/1.1 200 OK"'
    assert "quoted" not in embedded.getMessage()
    assert "token=" not in embedded.getMessage()

    # 原始嵌入式 DOUBLE 引号 httpx.URL
    # 将%-encode%22,因此这个乘以平正字符串的
    # 正格 MCP /扩展的骑手可能登录预先发送的URL.
    embedded_double = logging.LogRecord(
        "httpx",
        logging.INFO,
        __file__,
        1,
        _HTTPX_REQUEST_FORMAT,
        ("GET", 'https://host.example/pa"th?token=QuerySecret', "HTTP/1.1", 200, "OK"),
        None,
    )
    assert filt.filter(embedded_double) is True
    assert embedded_double.getMessage() == 'HTTP Request: GET https://host.example/<redacted> "HTTP/1.1 200 OK"'
    assert "token=" not in embedded_double.getMessage()

    # 边界引用仍然很贴切地休息:道人引用时保持了它的发音。
    prose_double = logging.LogRecord("some.lib", logging.INFO, __file__, 1, "see %s in the docs", ('"https://host.example/private/x?tok=1"',), None)
    assert filt.filter(prose_double) is True
    assert prose_double.getMessage() == 'see "https://host.example/<redacted>" in the docs'
    prose_single = logging.LogRecord("some.lib", logging.INFO, __file__, 1, "see %s please", ("'https://host.example/private/x?tok=1'",), None)
    assert filt.filter(prose_single) is True
    assert prose_single.getMessage() == "see 'https://host.example/<redacted>' please"

    # 递增行的url捕获用它固定 ``')`` 更
    # 接近的应用同样的规则:目标内部的嵌入引出不再
    # 会切换捕获，因此整个起源-形式的目标会倒塌。
    increment = logging.LogRecord(
        "urllib3.util.retry",
        logging.DEBUG,
        __file__,
        1,
        "Incremented Retry for (url='%s'): %r",
        ("/a'b?tok=QuerySecret", "Retry(total=1)"),
        None,
    )
    assert filt.filter(increment) is True
    assert increment.getMessage() == "Incremented Retry for (url='/<redacted>'): 'Retry(total=1)'"
    assert "tok=" not in increment.getMessage()


def test_url_redaction_filter_leaves_arrow_paths_in_other_logs_alone() -> None:
    """The Redirecting origin pass is anchored to the WHOLE ``Redirecting
    <t> -> <t>`` message because an ``-> /path`` arrow is not urllib3-owned
    shape: the sandbox provider's actionable mount error renders
    ``sandbox.mounts entry <host_path> -> <container_path>`` and a substring
    match rewrote the container path to ``/<redacted>``, breaking the error's
    instructions (backend-unit-tests shard 3 on CI, round 11)."""
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()
    sandbox_error = (
        "sandbox.mounts entry /srv/deer-flow/knowledge -> /mnt/knowledge ignored: host_path "
        "/srv/deer-flow/knowledge does not exist from the perspective of the gateway process. "
        "In Docker deployments (make up / docker-compose), this path must also be bind-mounted "
        "into the gateway container — add a matching volume entry under services.gateway.volumes "
        "in docker/docker-compose.yaml (and use the in-container path here), or run in local mode "
        "(make dev) where the gateway sees the host filesystem directly."
    )
    record = logging.LogRecord("deerflow.sandbox.local.local_sandbox_provider", logging.ERROR, "provider.py", 1, "%s", (sandbox_error,), None)
    assert filt.filter(record) is True
    assert record.getMessage() == sandbox_error  # 字节换字节通过
    assert "/mnt/knowledge" in record.getMessage()
    assert "<redacted>" not in record.getMessage()


def test_url_redaction_filter_redirecting_survives_spacey_location() -> None:
    """Round-13 P3: the Redirecting anchor keeps the ``^Redirecting `` prefix
    (the urllib3-owned literal that stops the sandbox false positive) but the
    tail must be loose — ``redirect_location`` is the raw Location header
    string, and interior spaces are legal field syntax a misbehaving server
    can emit. A whitespace-strict tail voided the pass entirely and leaked
    the origin-form request target in the first slot; a space-carrying
    second slot now collapses whole."""
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()

    # 审者回:两凭据都去，形状保存。
    spacey = logging.LogRecord(
        "urllib3.connectionpool",
        logging.DEBUG,
        __file__,
        1,
        "Redirecting %s -> %s",
        ("/private/BearerSecret?token=QuerySecret", "/bad location"),
        None,
    )
    assert filt.filter(spacey) is True
    assert spacey.getMessage() == "Redirecting /<redacted> -> /<redacted>"
    assert "BearerSecret" not in spacey.getMessage()

    # 槽 FIRST 得到相同的语法处理:递归
    # urlopen框架通过上一个原始位置作
    # 为其url,因此t1也可以携带内部空间。
    spacey_t1 = logging.LogRecord(
        "urllib3.connectionpool",
        logging.DEBUG,
        __file__,
        1,
        "Redirecting %s -> %s",
        ("/bad target?token=QuerySecret", "/private/x"),
        None,
    )
    assert filt.filter(spacey_t1) is True
    assert spacey_t1.getMessage() == "Redirecting /<redacted> -> /<redacted>"
    assert "QuerySecret" not in spacey_t1.getMessage()

    # 带有内地空间的绝对位置必须 NOT 交给通用的绝对-
    # URL 通关:该通关会停止在白空空间 ``rest``,所以
    # 第一个用于生存的空间(16回合)后被签名的尾巴会被接通。
    # 槽倒塌了，就像其他任何不
    # 可完全覆盖的槽形状一样。
    spacey_absolute = logging.LogRecord(
        "urllib3.connectionpool",
        logging.DEBUG,
        __file__,
        1,
        "Redirecting %s -> %s",
        ("/private/BearerSecret?token=QuerySecret", "https://mirror.example/other page?sig=OtherSecret"),
        None,
    )
    assert filt.filter(spacey_absolute) is True
    assert spacey_absolute.getMessage() == "Redirecting /<redacted> -> /<redacted>"
    assert "BearerSecret" not in spacey_absolute.getMessage()
    assert "OtherSecret" not in spacey_absolute.getMessage()
    assert "QuerySecret" not in spacey_absolute.getMessage()

    # 第一个槽相同，其中递归urlopen
    # 框架搭载了上一个原始位置。
    spacey_absolute_t1 = logging.LogRecord(
        "urllib3.connectionpool",
        logging.DEBUG,
        __file__,
        1,
        "Redirecting %s -> %s",
        ("https://mirror.example/other page?sig=OtherSecret", "/private/x"),
        None,
    )
    assert filt.filter(spacey_absolute_t1) is True
    assert spacey_absolute_t1.getMessage() == "Redirecting /<redacted> -> /<redacted>"
    assert "OtherSecret" not in spacey_absolute_t1.getMessage()

    # 箭头沙箱正数 false 被排除:前缀锚地，
    # 不是一尾一尾，是使非重定向消息不受影响的原因。
    sandbox = logging.LogRecord("deerflow.sandbox.local.local_sandbox_provider", logging.ERROR, "p.py", 1, "sandbox.mounts entry /srv/knowledge -> /mnt/knowledge ignored: missing", (), None)
    assert filt.filter(sandbox) is True
    assert sandbox.getMessage() == "sandbox.mounts entry /srv/knowledge -> /mnt/knowledge ignored: missing"


def _emit_real_header_parse_warning(url: str, raw: bytes, *, json_format: bool = False) -> str:
    """Drive urllib3's own header-parse warning end to end and return the log line.

    ``http.client.parse_headers`` + ``assert_header_parsing`` build the real
    ``HeaderParsingError``, and the emission copies ``connection.py`` including
    ``exc_info=True``, so the result is what a handler's formatter writes - not
    just ``record.getMessage()``.
    """
    import http.client
    import io

    from urllib3.exceptions import HeaderParsingError
    from urllib3.util.response import assert_header_parsing

    from deerflow.logging_config import UrlRedactionFilter

    headers = http.client.parse_headers(io.BytesIO(raw))
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    if json_format:
        from deerflow.logging_config import JsonTraceFormatter

        handler.setFormatter(JsonTraceFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(UrlRedactionFilter())
    root.handlers = [handler]
    root.setLevel(logging.WARNING)
    try:
        try:
            assert_header_parsing(headers)
            raise AssertionError("expected HeaderParsingError")
        except (HeaderParsingError, TypeError) as hpe:
            logging.getLogger("urllib3.connection").warning("Failed to parse headers (url=%s): %s", url, hpe, exc_info=True)
        return stream.getvalue()
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def test_url_redaction_filter_collapses_credentials_in_a_header_parse_dump() -> None:
    """urllib3's header-parse warning embeds the raw response header block.

    ``connection.py:575-581`` logs ``Failed to parse headers (url=%s): %s`` at
    WARNING with ``exc_info=True``, and the pinned 2.7.0 ``HeaderParsingError``
    stringifies as ``"<defects>, unparsed data: <payload!r>"`` - the payload
    being everything after the FIRST malformed line of the response. Every
    credential-bearing field therefore sits behind that break, repr-escaped onto
    one physical line whose breaks are the literal four characters ``\\r\\n``.
    Field order is the response's choice, so both a leading ``Location`` and a
    leading ``Set-Cookie`` must collapse, and the emitted traceback must not
    re-carry the block the message line just lost.
    """
    url = "https://cdn.example.com:443/tenant-42/reports/q1?sig=UrlSecret"
    secrets = ("SignedPathSecret", "CookieSecret", "TokenSecret", "UrlSecret", "session=", "Bearer ")
    blocks = (
        # 地点第一: 签名的原产地-形式目标领导请求数据。
        b"bad line\r\nLocation: /tenant-42/reports/q1?sig=SignedPathSecret\r\nSet-Cookie: session=CookieSecret; Path=/\r\nWWW-Authenticate: Bearer TokenSecret\r\nContent-Type: application/json\r\n\r\n",
        # Set-Cookie first: the credentials trail it.
        b"bad line\r\nSet-Cookie: session=CookieSecret; Path=/\r\nWWW-Authenticate: Bearer TokenSecret\r\nLocation: /tenant-42/reports/q1?sig=SignedPathSecret\r\nContent-Type: application/json\r\n\r\n",
    )

    for raw in blocks:
        formatted = _emit_real_header_parse_warning(url, raw)
        for secret in secrets:
            assert secret not in formatted, secret
        # 字段名称，非敏感字段和缺陷本身都留下。
        assert "Set-Cookie: <redacted>" in formatted
        assert "WWW-Authenticate: <redacted>" in formatted
        assert "Location: <redacted>" in formatted
        assert "Content-Type: application/json" in formatted
        assert "bad line" in formatted


def test_url_redaction_filter_collapses_credentials_behind_escaped_bare_cr_separators() -> None:
    """A payload separated on bare CR alone must collapse too.

    ``http.client`` accepts ``\\r`` as a line terminator even though RFC 9112
    defines only CRLF, so ``parse_headers`` + ``assert_header_parsing`` yield a
    ``HeaderParsingError`` whose payload carries every field after a bare-CR
    break. That block reaches the record through ``!r``, so its separators are
    the two characters ``\\r`` rather than the four of ``\\r\\n``: a splitter
    that knows escaped CRLF and escaped LF but not escaped bare CR keeps the
    whole dump in one segment. No field name then sits at a segment start, the
    anchor never fires, and the cookie and the signed ``Location`` are logged
    verbatim in both the message and the ``exc_text`` that repeats it, and the
    deployed JSON format renders the same repr, so it must collapse there too.
    """
    url = "https://cdn.example.com:443/tenant-42/reports/q1?sig=UrlSecret"
    raw = b"bad line\rSet-Cookie: session=BareCRSecret\rLocation: /p?sig=LocationSecret\r\r"

    formatted = _emit_real_header_parse_warning(url, raw)
    # ``logging.enhance.format=json`` 是
    # 网关的设置，它的前题使例外本身而不是过滤器被修改 exc_text.
    for out in (formatted, _emit_real_header_parse_warning(url, raw, json_format=True)):
        for secret in ("BareCRSecret", "LocationSecret", "session=", "UrlSecret"):
            assert secret not in out, secret
    # 名字可以识别， 也能够识别错误的行号。
    assert "Set-Cookie: <redacted>" in formatted
    assert "Location: <redacted>" in formatted
    assert "bad line" in formatted


def test_url_redaction_filter_collapses_folded_continuations_and_proxy_auth_info() -> None:
    """A collapsed field's value can continue on the following line, and
    ``Proxy-Authentication-Info`` is the proxy-side twin of a field already on
    the list.

    RFC 5322 obs-fold marks a continuation with a leading SP/HTAB, and this
    warning dumps malformed upstream bytes, so folded lines cannot be assumed
    absent: replacing only the matched segment would log ``Set-Cookie:
    <redacted>`` followed by the still-plain ``CookieSecret; Path=/``. A
    non-sensitive field keeps its own continuation, which is what bounds the
    rewrite to the fields this pass actually collapses.
    """
    url = "https://cdn.example.com:443/tenant-42/reports/q1?sig=UrlSecret"
    raw = b'bad line\r\nSet-Cookie: session=\r\n CookieSecret; Path=/\r\nProxy-Authentication-Info: nextnonce="ProxySecret"\r\nContent-Type: application/json\r\n\tcharset=utf-8\r\n\r\n'

    formatted = _emit_real_header_parse_warning(url, raw)
    for secret in ("CookieSecret", "ProxySecret", "session=", "UrlSecret"):
        assert secret not in formatted, secret
    assert "Set-Cookie: <redacted>" in formatted
    assert "Proxy-Authentication-Info: <redacted>" in formatted
    # 续作是倒塌地的一部分，所以也去。
    assert "Set-Cookie: <redacted>\\r\\n<redacted>" in formatted
    assert "Content-Type: application/json" in formatted
    assert "charset=utf-8" in formatted


def test_url_redaction_filter_collapses_a_credential_folded_under_an_unlisted_field() -> None:
    """A folded credential is still that header's value, whatever field it folds under.

    Under RFC 7230 unfolding ``X-Trace: keep\\r\\n Authorization: Bearer …`` is one
    header whose value carries the bearer token, so the fold is a credential leak
    even though the field it attaches to is not on the list. Anchoring the field
    name only at the segment start let exactly this segment through while the
    unindented ``Set-Cookie`` right after it collapsed, which is the proof the
    pass ran rather than that a name matched.
    """
    url = "https://cdn.example.com:443/tenant-42/reports/q1?sig=UrlSecret"
    raw = b"bad line\r\nX-Trace: keep\r\n Authorization: Bearer FoldSecret\r\nSet-Cookie: session=CookieSecret\r\n\r\n"

    formatted = _emit_real_header_parse_warning(url, raw)
    for secret in ("FoldSecret", "CookieSecret", "Bearer", "UrlSecret"):
        assert secret not in formatted, secret
    # 折叠标记和名称会保留操作员的可识别性，
    # 而证书折叠后的非敏感字段会保留自己的值。
    assert " Authorization: <redacted>" in formatted
    assert "X-Trace: keep" in formatted
    assert "Set-Cookie: <redacted>" in formatted


def test_url_redaction_filter_collapses_an_escaped_htab_continuation() -> None:
    """A tab continuation reaches the log as ``\\t``, not as a real HTAB.

    ``HeaderParsingError`` renders the payload with ``!r``, so the RFC 5322
    marker in front of a folded value survives into the record as the two
    characters backslash-t. A fold test that uses a space for the sensitive
    continuation therefore never asks the walk about that spelling, and a
    bearer token sitting behind it is logged whole.
    """
    url = "https://cdn.example.com:443/tenant-42/reports/q1?sig=UrlSecret"
    raw = b"bad line\r\nSet-Cookie: session=AlphaSecret\r\n\tBetaSecret; Path=/\r\nContent-Type: application/json\r\n\tcharset=utf-8\r\n\r\n"

    formatted = _emit_real_header_parse_warning(url, raw)
    for secret in ("AlphaSecret", "BetaSecret", "session=", "UrlSecret"):
        assert secret not in formatted, secret
    assert "Set-Cookie: <redacted>\\r\\n<redacted>" in formatted
    # 所逃出拼写下的不对称性:是名字无证
    # 书字段所保留的延续，因此这个通取不
    # 能被"将所有白相间所取来"所取代。
    assert "Content-Type: application/json" in formatted
    assert "\\tcharset=utf-8" in formatted


def test_url_redaction_filter_collapses_a_credential_entirely_inside_the_fold() -> None:
    """An empty first segment does not mean the folded field has no value.

    ``Set-Cookie:\\r\\n CookieSecret`` puts the whole value on the continuation.
    Gating the fold walk on the matched segment having a non-empty value
    skipped the walk for exactly this shape, so the credential was logged
    while a same-shaped field with a value collapsed. The field itself stays
    as written — nothing on that segment was redacted.
    """
    url = "https://cdn.example.com:443/tenant-42/reports/q1?sig=UrlSecret"
    raw = b"bad line\r\nSet-Cookie:\r\n GammaSecret; Path=/\r\nX-Other: keep\r\n\r\n"

    formatted = _emit_real_header_parse_warning(url, raw)
    for secret in ("GammaSecret", "UrlSecret"):
        assert secret not in formatted, secret
    assert "Set-Cookie:\\r\\n<redacted>" in formatted
    assert "X-Other: keep" in formatted


def test_url_redaction_filter_collapses_dump_credentials_in_json_logging_too() -> None:
    """JSON output must not reopen the leak the text path closes.

    ``JsonTraceFormatter`` renders the exception itself rather than going
    through ``logging.Formatter.format``, so it can discard a filter's redacted
    ``exc_text`` and re-emit the payload; the Gateway runs with
    ``logging.enhance.format=json``, which makes that the deployed path.
    """
    url = "https://cdn.example.com:443/tenant-42/reports/q1?sig=UrlSecret"
    raw = b"bad line\r\nSet-Cookie: session=CookieSecret; Path=/\r\nLocation: /tenant-42/reports/q1?sig=SignedPathSecret\r\n\r\n"

    formatted = _emit_real_header_parse_warning(url, raw, json_format=True)
    for secret in ("SignedPathSecret", "CookieSecret", "UrlSecret", "session="):
        assert secret not in formatted, secret
    assert "Set-Cookie: <redacted>" in formatted
    assert "unparsed data:" in formatted  # 形状仍然可诊断


def test_url_redaction_filter_collapses_credentials_carried_by_the_traceback() -> None:
    """The warning's traceback text is a second copy of the dump.

    ``logging.Formatter.format`` appends ``formatException`` to any record that
    carries ``exc_info``, independently of the format string, and that text ends
    with the exception's own ``unparsed data: '<payload>'`` line. Redacting the
    message alone leaves the credentials in the log whole, so the filter
    pre-populates ``exc_text`` - the Formatter only recomputes it when unset.
    """
    from urllib3.exceptions import HeaderParsingError

    from deerflow.logging_config import UrlRedactionFilter

    payload = "Set-Cookie: session=CookieSecret\r\n"
    record = logging.LogRecord("urllib3.connection", logging.WARNING, __file__, 1, "Failed to parse headers (url=%s): %s", ("https://cdn.example.com/tenant-42/x?sig=UrlSecret", HeaderParsingError([], payload)), None)
    record.exc_info = (HeaderParsingError, HeaderParsingError([], "Set-Cookie: session=CookieSecret\r\n"), None)

    assert UrlRedactionFilter().filter(record) is True
    assert record.exc_text is not None
    assert "CookieSecret" not in record.getMessage() + record.exc_text
    assert "Set-Cookie: <redacted>" in record.exc_text
    assert "unparsed data:" in record.exc_text


def test_url_redaction_filter_does_not_format_exceptions_of_other_records() -> None:
    """The traceback pass is gated on urllib3's own literal, like the dump pass.

    Formatting an arbitrary record's exception to scan it would cost every error
    log a ``linecache`` read for no redaction benefit, so a record that is not
    urllib3's header-parse warning keeps its ``exc_text`` unset.
    """
    from deerflow.logging_config import UrlRedactionFilter

    record = logging.LogRecord("deerflow.something", logging.ERROR, __file__, 1, "upstream call failed", (), None)
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record.exc_info = sys.exc_info()

    assert UrlRedactionFilter().filter(record) is True
    assert record.exc_text is None


def test_url_redaction_filter_anchors_every_repr_form_of_the_payload() -> None:
    """The dump pass anchors on the payload's own delimiters, not on guesses.

    ``HeaderParsingError`` renders ``unparsed_data`` through ``!r``, so the field
    lines are separated by the four characters ``\\r\\n`` and the first field
    follows the repr's opening quote - which is ``'``, ``"``, ``b'`` or ``b"``
    depending on the payload's type and on whether the value holds a quote. Each
    of those is an anchor this pass must recognise, or the field glued to it
    stays whole.
    """
    from deerflow.logging_config import UrlRedactionFilter

    cases = [
        # 初地胶入回历开口引出。
        (
            """Failed to parse headers (url=https://h/p): [D], unparsed data: 'Set-Cookie: session=CookieSecret\\r\\nContent-Type: text/plain\\r\\n'""",
            "Set-Cookie: <redacted>",
            "Content-Type: text/plain",
        ),
        # 请求数据持有aposrophe,因此再生开关为双引出。
        (
            '''Failed to parse headers (url=https://h/p): [D], unparsed data: "Set-Cookie: it's-CookieSecret\\r\\n"''',
            "Set-Cookie: <redacted>",
            None,
        ),
        # 字节请求数据。
        (
            """Failed to parse headers (url=https://h/p): [D], unparsed data: b'Set-Cookie: session=CookieSecret\\r\\n'""",
            "Set-Cookie: <redacted>",
            None,
        ),
        # 后场携带绝对 URL:其秘密是证书场自己
        # 的，在 URL 传出之前，场倒塌可能需要。
        (
            """Failed to parse headers (url=https://h/p): [D], unparsed data: 'bad\\r\\nLocation: https://cdn.example/tenant-42/x?sig=SignedPathSecret\\r\\n'""",
            "Location: <redacted>",
            None,
        ),
        # 单字符出逃断取而代之 CRLF 对。
        (
            """Failed to parse headers (url=https://h/p): [D], unparsed data: 'bad\\nWWW-Authenticate: Bearer TokenSecret\\n'""",
            "WWW-Authenticate: <redacted>",
            None,
        ),
    ]
    secrets = ("CookieSecret", "SignedPathSecret", "TokenSecret")

    for message, collapsed, kept_field in cases:
        record = logging.LogRecord("urllib3.connection", logging.WARNING, __file__, 1, message, (), None)
        assert UrlRedactionFilter().filter(record) is True
        formatted = record.getMessage()
        for secret in secrets:
            assert secret not in formatted, (message, secret)
        assert "unparsed data:" in formatted
        assert collapsed in formatted, formatted
        if kept_field:
            assert kept_field in formatted, formatted


def test_url_redaction_filter_leaves_header_looking_text_outside_the_dump_alone() -> None:
    """The dump pass is gated on urllib3's own literal, not on header syntax.

    A ``Set-Cookie:`` shaped line in some other component's log is that
    component's data, and rewriting it here would silently widen a URL
    redactor into a general PII filter.
    """
    from deerflow.logging_config import UrlRedactionFilter

    record = logging.LogRecord(
        "deerflow.something",
        logging.INFO,
        __file__,
        1,
        "parsed upstream reply: Set-Cookie: session=OtherCookieSecret",
        (),
        None,
    )

    assert UrlRedactionFilter().filter(record) is True
    assert "OtherCookieSecret" in record.getMessage()


def test_url_redaction_filter_redirecting_covers_all_relative_ref_forms() -> None:
    """Round-15 residual: a Redirecting slot stayed verbatim unless it
    started with "/", but the Location field-value grammar (RFC 3986
    relative-part) also admits slash-less relative references —
    ``download?sign=…`` and ``?sign=…`` kept their signed queries verbatim,
    and neither the slot rule nor the generic absolute-URL pass (which
    needs a scheme) could see them. A slot is now kept ONLY when the generic
    pass itself consumes it whole, so every relative-reference form collapses,
    non-hierarchical schemes (``data:…``) collapse, a space-carrying
    absolute slot collapses instead of leaking its signed tail (round 16),
    and so does a slot the pass stops early on — a quote that reads as a
    closing mark, or an empty host the ``host`` group never matches;
    network-path references collapse with any
    userinfo credentials they carry."""
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()

    cases = [
        # (t1,t2,在通关后预期的t2渲染).
        ("/private/BearerSecret?token=QuerySecret", "download?sign=LeakedSig", "Redirecting /<redacted> -> /<redacted>"),  # 回合15重排
        ("/private/BearerSecret?token=QuerySecret", "?sign=LeakedSig", "Redirecting /<redacted> -> /<redacted>"),  # query-only
        ("/private/x", "#frag", "Redirecting /<redacted> -> /<redacted>"),  # fragment-only
        ("/private/x", "data:application/json;base64,SECRET", "Redirecting /<redacted> -> /<redacted>"),  # 非等级计划
        ("/private/x", "//cdn.example/private/x?sig=OtherSecret", "Redirecting /<redacted> -> /<redacted>"),  # network-path
        ("/private/x", "//user:tok@cdn.example/private/x?sig=OtherSecret", "Redirecting /<redacted> -> /<redacted>"),  # 网络-路径+用户info 绝对URL 仍然
        # 保存完整，用于通用的绝对- URL 通关。
        ("/private/BearerSecret?token=QuerySecret", "https://mirror.example/other?sig=OtherSecret", "Redirecting /<redacted> -> https://mirror.example/<redacted>"),
        # ...但只有在通用通关消耗了槽 WHOLE 后，其
        # ``host`` / ``rest`` 组会停在白空上，所以一个空
        # 间所携带的绝对槽会泄露出其被交出(16轮)后被签名的尾巴。
        ("/private/BearerSecret?token=QuerySecret", "https://mirror.example/other page?sig=OtherSecret", "Redirecting /<redacted> -> /<redacted>"),
        ("https://mirror.example/other page?sig=OtherSecret", "/private/x", "Redirecting /<redacted> -> /<redacted>"),
        ("/private/x", "https://mirror.example/a\tb?sig=OtherSecret", "Redirecting /<redacted> -> /<redacted>"),  # 任何空白， 不只是一个空白
        ("/private/x", "https://mirror.example/a%20b?sig=Ok", "Redirecting /<redacted> -> https://mirror.example/<redacted>"),  # 百分位编码空间保持绝对传出时间也提前地
        # INSIDE 年)停止了无白空绝对槽，所以"是绝
        # 对"测试本身仍然不够(评论#5687):引
        # 文读作此处的收尾 ``rest``,而第一个
        # ``/?#`` 之前的空主机完全没有匹配。
        ("/private/x", "https://mirror.example/a')b?sig=LeakedSigQuote", "Redirecting /<redacted> -> /<redacted>"),
        ("https://mirror.example/a')b?sig=LeakedSigQuote", "/private/x", "Redirecting /<redacted> -> /<redacted>"),
        ("/private/x", "https:///path?sig=LeakedSigEmptyHost", "Redirecting /<redacted> -> /<redacted>"),
        ("https:///path?sig=LeakedSigEmptyHost", "/private/x", "Redirecting /<redacted> -> /<redacted>"),
        ("/private/x", 'https://mirror.example/a")b?sig=LeakedSigDQuote', "Redirecting /<redacted> -> /<redacted>"),
        # 一个嵌入式中路的引号是 NOT 一个收尾标记，
        # 这样槽仍然被整个消耗并保持其主机的可调试性。
        ("/private/x", "https://mirror.example/a'b?sig=Ok", "Redirecting /<redacted> -> https://mirror.example/<redacted>"),
    ]
    for t1, t2, expected in cases:
        record = logging.LogRecord("urllib3.connectionpool", logging.DEBUG, __file__, 1, "Redirecting %s -> %s", (t1, t2), None)
        assert filt.filter(record) is True
        assert record.getMessage() == expected, (t1, t2)
        assert "LeakedSig" not in record.getMessage()
        assert "token=QuerySecret" not in record.getMessage()


def test_url_redaction_filter_collapses_space_carrying_targets_in_every_retry_shape() -> None:
    """Every urllib3 shape that carries a raw request target has to tolerate
    interior spaces, not only ``Redirecting``.

    On the recursive redirect frame urllib3 hands the raw ``Location`` field
    value on as ``url`` (connectionpool.py:923-925), and that field grammar
    admits interior spaces — the same fact rounds 13 and 16 rest on. The three
    shapes pinned here bounded their target at the first space, so a signed
    path survived all of them while the two sibling passes that never did
    (``Incremented Retry for (url='…')`` and ``Redirecting``) redacted it.
    """
    from deerflow.logging_config import UrlRedactionFilter

    filt = UrlRedactionFilter()

    def _formatted(fmt: str, args: tuple) -> str:
        record = logging.LogRecord("urllib3.connectionpool", logging.DEBUG, __file__, 1, fmt, args, None)
        assert filt.filter(record) is True
        return record.getMessage()

    signed = "/private/a b?sig=LeakedSig"

    # connectionpool.py:954 — "重回:"字后赤出目标。
    assert _formatted("Retry: %s", (signed,)) == "Retry: /<redacted>"

    # connectionpool.py:869 — WARNING,故能清出网关根 INFO.
    retries_repr = "Retry(total=0, connect=None, read=None, redirect=None, status=None)"
    error_repr = "ProtocolError('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))"
    retrying = _formatted("Retrying (%r) after connection broken by '%r': %s", (retries_repr, error_repr, signed))
    assert retrying == f"Retrying ({retries_repr!r}) after connection broken by '{error_repr!r}': /<redacted>"

    # connectionpool.py:545 — 引用的按要求行。
    request_line = _formatted('%s://%s:%s "%s %s %s" %s %s', ("https", "cdn.example", 443, "GET", signed, "HTTP/1.1", 200, None))
    assert request_line == 'https://cdn.example:443 "GET /<redacted> HTTP/1.1" 200 None'

    for formatted in (retrying, request_line, _formatted("Retry: %s", (signed,))):
        assert "LeakedSig" not in formatted
        assert "sig=" not in formatted

    # 松散的尾巴贸易达到一种道具:一条用urlib3自己的 ``Retry: ``
    # 立方 AND 打开的线条，纵使不是请求目标，斜-起步的尾巴会整体倒塌。
    # propse after ``Retry: ``,没有从 ``/`` 开始
    # 的后期一直未受波及地穿行，而
    # test_url_redaction_filter_covers_urllib3_retry_lines 已经被钉入地。
    assert _formatted("Retry: /tmp/build.sock went away", ()) == "Retry: /<redacted>"
