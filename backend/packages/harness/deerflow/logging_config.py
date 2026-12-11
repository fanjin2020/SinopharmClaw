"""Logging setup helpers for DeerFlow."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from deerflow.config.app_config import apply_logging_level
from deerflow.trace_context import get_current_trace_id

DEFAULT_LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
DEFAULT_LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
TRACE_TEXT_LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - [trace_id=%(trace_id)s] - %(message)s"
_TRACE_FILTER_NAME = "deerflow_trace_context_filter"

# httpx日志 ``HTTP Request: GET <full URL> HTTP/x.x <status> <duration>``
# 在任何响应处理运行前为
# INFO,urlib3日志 ``Redirecting <url> -> <url>``
# 在 INFO 在跟踪重定向时为(98730). 入境媒体URL签名——
# 凭据活在查询字符串中，而重播的全域内媒体规则是，除主机外，没有一部分媒体 URL.
# 可能到达日志，所以除非记录本身被重写，否则甚至成功的下载也会出漏。权
# 限被分割为用户信息(基本自动) ``user:pass@`` 凭据，
# 被 httpx 接受为 MCP/扩展/社区-工具端点)也被空白，而
# 不仅仅是路径和查询。 ``rest`` 只能是权威的可选 URL (
# ``scheme://user:pass@host`` -没有路径)
# 仍然在重写。 赤裸的无证书源通过 as-is。
# ``rest`` 将引出作为闭合标记，只在边界上——后面是白空，收尾后括
# 号，或弦尾——所以用周围的通俗或格式本身的引出(urlib3's
# ``Incremented Retry for (url='…')`` )来包
# 裹的URL保持了收尾的出声，而 URL ``/path'quoted'?token=…``
# )中的引出 EMBEDDED 被消耗了，并且被取出。
# 之后的一切都保持编辑
_URL_REDACT_RE = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<userinfo>[^/?#\s@]*@)?(?P<host>[^/?#\s]+)(?P<rest>[/?#](?:[^\s'\"]|['\"](?!$|\s|\)))*)?")

# urlib3的每行要求 DEBUG 行 connectionpool.py:545
# 在urlib3 2.7.0上将 URL 分出，横跨格式字符串:
# ``'%s://%s:%s "%s %s %s" %s %s'`` 变成
# ``scheme://host:port "GET /private/x?token=y HTTP/1.1" 200 None``
# ——权威和
# 所签出自式目标为两个相独立的正格。URL 上面的正则形无法看到两个半:权
# 威后是空间(所以) ``rest`` 永远不匹配， 和出自空地的早期返回
# 引用的目标没有方案。因此，请求行会获得自己的形状—
# —立即被引用 ``METHOD target HTTP/x.x``
# 的行重写为: 被崩溃的目标被重写为
# ``/<redacted>`` 的子方案+主机。
# HTTP 方法为对大小写敏感的符号，呼叫者可能会将小
# 写自定义方法传递到urlib3. 目标可能包含空格，
# 原因相同 ``Redirecting`` 槽可能:在
# 递归重定向框上是生值 ``Location``,其语
# 法允许内地空间，而白空限制目标类让所签名路径活下来。
# 仍然停留在关闭的引号， 所以通过保持线性时间。
_URLLIB3_REQUEST_LINE_RE = re.compile(r'(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<userinfo>[^/?#\s"@]*@)?(?P<host>[^/?#\s"]+) "(?P<method>[A-Za-z]+) (?P<target>/[^"]*) (?P<version>HTTP/[0-9.]+)"')

# urlib3的重试站点登录请求目标时，会使用 NO 和 NO
# 请求行脚手架，因此上面两个模式都无法看到(安装2.7.0):
# - ``Retry: %s`` - connectionpool.py:954, DEBUG,起源-形式目标。
# - ``Incremented Retry for (url='%s'): %r``
#   — util/ retry.py: 545, DEBUG 通过
#   ``urllib3.util.retry`` 日志。 目标是请求路径上的起源-形式， 而在方向
#   路径上的绝对( 池管理者在重新尝试之前解决位置)。 url 捕获应用了与
#   ``rest`` 相同的边界概念， 缩小到这个格式的固定 ``')``: 更接近: a
#   嵌入式引号被消耗，收尾引号被直接接通 ``)``.
#   绝对目标被留给通用的绝对- URL 通过——
#   其 ``rest`` 在收尾引号被停止——而出源-
#   形式目标倒闭到 ``/<redacted>``.
# - ``Retrying (%r) after connection broken by '%r': %s`` —
#   connectionpool.py:869,** WARNING **,
#   所以它通过网关的根 INFO 而不启用 DEBUG;贪婪的前缀组将分出
#   后钉入到最后后缀 ``': `` 上，所以含有引文的误差回转不能转移。
# 后入-目标形状都取出一个会跑到消息末端而不是第一个空间的目标，
# 因为 ``url`` 是呼叫者的原始请求目标，在递归方向
# 框上，生 ``Location`` 字段值
# connectionpool.py:923-925——其语法承认内部空间，
# 与 ``Redirecting`` 的槽(圆13)完全相同。
# 目标左起 ``Retry: /download a file.pdf?sig=...``,
# 而同一在 WARNING 行上签的标的未被删除，
# 而两个已经取出松散尾巴的兄弟姐妹通过它被重新编辑。目标仍必须先从
# ``/`` 开始，所以只用 ``Retry: `` 开始的道词仍然流传。
_URLLIB3_RETRY_TARGET_RE = re.compile(r"^Retry: (?P<target>/\S.*)$")
_URLLIB3_INCREMENT_RETRY_RE = re.compile(r"Incremented Retry for \(url='(?P<url>(?:[^']|'(?!\)))*)'\)")
_URLLIB3_RETRYING_RE = re.compile(r"^(?P<head>Retrying \(.*\) after connection broken by .*'): (?P<target>/\S.*)$")

# urlib3's ``Redirecting %s -> %s`` (
# poolmanager.py:500 at INFO, connectionpool.py:922
# at DEBUG ) 可以在两个槽中都携带一个原产地-形式目标:
# 连接池通过原产地-形式请求目标，位置头可能本身是一个相对的参照 RFC 9110
# 允许它). 通用绝对- URL 传入只看到有计划的一半，所以原产地-形式插槽。
# 折叠到 ``/<redacted>`` 这里。只有在通行证消耗了整个通行证时，
# 才会为通行证留下一个槽(见_url_pass_consumes_slot.
# 模式保留了 ``^Redirecting `` 前缀锚地-urlib3自有
# 的字形-因为 ``-> /path`` 一箭不是urlib3自有的外形:.
# un- URL 的日志也使其沙箱上映绘图日志
# ``sandbox.mounts entry <host_path> -> <container_path>``,
# 并重制出一个可操作错误 CI 中容器路径的下接匹配。
# 尾巴是故意松开的: ``redirect_location``
# 是一个原始位置头字符串，内部空间是
# 法律字段语法，一个行为不端的服务器可以发出——一个
# 白空间限制尾巴会将通关完全无效，并泄露出第一个槽
# (回合13)中的起源-形式请求目标。 ``/``:
# 通用通路在白空空间停止了 ``rest``,所以绝对
# 的空间载接槽保持了所签的尾巴(回转16),第一个槽得
# 到相同的语法处理:回转的urlopen框通过之前的
# 原始位置作为url,所以t1也可以携带内部空间——它
# 懒惰地，分出 FIRST `` -> `` 的方式。
# 线条被建为从左到右。
_URLLIB3_REDIRECTING_ORIGIN_RE = re.compile(r"^Redirecting (?P<t1>\S.*?) -> (?P<t2>\S.*)$")


# 只有在通用绝对值时才保留一个重定向槽。URL 传球消耗了它
# WHOLE因此，要求规则是，通过本身而不是可以漂移的近似。只要
# 比赛提前停止，通过就会留下一条条尾巴: ``rest`` 在白
# 空和引号中停止，该引号读作收尾标记(``https://h/a')b?sig=…``
# 保留 ``')b?sig=…``),
# 和第一个 ``/?#`` ``https:///path?sig=…``
# 之前的空主机完全匹配，因为 ``host``
# 需要一个字符。这两个字符都是法律绝对URL,所以手写“是绝对
# 的还是空白的”测试无法看到它们。所有通过都不会消耗整个崩溃。
def _url_pass_consumes_slot(slot: str) -> bool:
    match = _URL_REDACT_RE.match(slot)
    return match is not None and match.end() == len(slot)


# urllib3 的解析请求头警告来自 connection.py 第 575 至 581 行。
# WARNING 级别高于网关默认的 INFO。锁定的 2.7.0 会把 “Failed to parse
# headers (url=%s): %s” 的第二个参数转为 “<defects>, unparsed
# data: <payload!r>”，格式见 exceptions.py 第 324 行。
# 生头块到达 ``unparsed_data``:
# assert_header_parsing 设置为 ``headers.get_payload()``,
# 电子邮件将 FIRST 后行的错位线所有
# 东西都排入请求数据，因此出漏的证书字段是后行的——倒向 ONE 物
# 理行，其逻辑断点是四个字符 ``\r\n``,而不是真实的新行。
# 忽略了这个形状的图案无法维持:第一个可锚场 ``[^\r\n]*``
# 值级吞噬了其余信息，因此一个完全崩溃了，而前面的签
# 名 ``Location`` 却完全没有被击出 ``\b``,
# 因为逃出的时间 ``n`` 在 ``Location`` 之
# 前没有留下字词边界。 因此，这一通路将垃圾场按逻辑分割开来。
# 断开并锁定每个段的一个字段:每个包含证书的名称倒塌，操
# 作员可识别性所留下的名称，一个不敏感的字段保持其值，任何
# 其他日志中一个标题外观行没有被触及，因为传出只运行在带
# urlib3自身字段的文本上。 ``location``
# 位于列表中，因为字段值是同一个原出地表所签名的目标。
# 重定向并重试通过崩溃。 锚被应用在一段的斜面标记上( 见
# _OBS_FOLD_RE)而不是写入图案，因为折叠的
# 值是下面的一个标题值 RFC 7230 正在展开:在字段
# 下折叠的无记名符号，本列表中并不列出名称仍为无记号符号。
_CREDENTIAL_FIELD_RE = re.compile(r"(?i)(?P<name>set-cookie2?|cookie|authorization|proxy-authorization|www-authenticate|proxy-authenticate|authentication-info|proxy-authentication-info|location)[ \t]*:[ \t]*(?P<value>.*)$")
# 日志中出现的请求数据行断:在repr中逃出，如果未来格式停
# 止引用块，则真实。 Repr的开口引出也是个断口——垃圾
# 场的第一个字段跟 ``unparsed data: ``
# 和它的 ``b?`` 字节在警告本身的脚手架上形成，所以
# 没有它，第一个字段就永远不会开始一个段，也永远不会被锚起。
# 每一个断开的拼写都需要两种形式，一个赤裸裸的 CR 是一个分隔符，以
# ``parse_headers`` 虽然 RFC 9112 仅定义 CRLF,所以一个请
# 求数据可以在 ``\r`` 单独。 在 repr 中， 即两个字符 ``\\r``,
# 该 ``\\r\\n`` 财务报告和已审计财务报表 ``\\n`` 永远不
# 匹配，它会把整个垃圾堆放进一个区段， 所以领先的场名不是在区段开始，没有锚火,
# 并且区块中的每一段证书都是用逐字记录记录的。 ``\\r\\n``
# 必须比 ``\\r`` 更领先:交替是最左先的，
# 所以领先的 ``\\r`` 是每跑出一次 CRLF,其中的空
# 段会提前结束一圈被打出一圈的行走——在 ``\r\n``
# 个中断下一个证书折叠加一圈 ``\t`` 再继续漏出整个。
_DUMP_LOGICAL_BREAK_RE = re.compile(r"(\\r\\n|\\r|\\n|\r\n|\r|\n|unparsed data: b?['\"])")
_HEADER_DUMP_PREFIX = "Failed to parse headers (url="
# 一条 RFC 5322相上下行的相上下行的相上下行
# 保持了字段值，并被一条正弦 SP / HTAB 所标
# 记。 此警告存在倾斜畸形上游字节，所以折叠的证书不
# 能假设没有:倒塌字段值的其余部分——或者整个部分，当
# 字段为空时——活在断开后段。 标记有两种拼写方式:
# 登录副本， 因为请求数据到达记录通过 ``!r``: 一个
# 真实的标签是两个字符反斜- t, 而一个空间则永远无法逃脱。
_OBS_FOLD_RE = re.compile(r"^(?:[ \t]|\\t)+")
# HeaderParsingError 自己发来的信息，所以记
# 录的例外文本——重复了倒数字形——被承认为同形状而非自由文本。
_HEADER_DUMP_MARKER = "unparsed data: "


def _redact_credential_headers(message: str) -> str:
    parts = _DUMP_LOGICAL_BREAK_RE.split(message)
    # 抓取分页返回 [文本、 断开、 文本、 断
    # 开、...]; 只有偶数索引片段为页眉行。
    for index in range(0, len(parts), 2):
        segment = parts[index]
        fold = _OBS_FOLD_RE.match(segment)
        lead = fold.group(0) if fold else ""
        match = _CREDENTIAL_FIELD_RE.match(segment, len(lead))
        if match is None:
            continue
        # 空值在自己行上隐藏了任何东西，而重写它会声
        # 称一个从未发生过的修饰——但这个场仍然是
        # 它继续属于的场，所以下面的行走是任意跑道。
        if match.group("value"):
            parts[index] = lead + match.group("name") + ": <redacted>"
        walk = index + 2
        while walk < len(parts) and _OBS_FOLD_RE.match(parts[walk]):
            parts[walk] = "<redacted>"
            walk += 2
    return "".join(parts)


# 两个图案的图案从字符类开始，所以 re.sub
# 在长符的每个位置重复匹配——一个字母运行于
# ``://``,使每次尝试行走到跑道的尾端，整个
# 运行是四相(每张记录一个64K-特征路径或错误的
# 体价秒，这个过滤器在每个根处理器中同步运行).
# 驱动从字面上 ``://`` 发生: 每个都返回到方
# 案字符集中的最大运行的第一个字母， 而模式只尝试在那
# 里。 只有在这样的位置上才能启动 regex 匹配，
# 如果运行的第一个字母失败， 运行的每个其它字母都
# 会同样失败( 方案组是唯一不同的部分), 因此此操作
# 复制 re.sub'最左最不重叠的结果是线性时间。下面的横跨-滑动
# 是安全的，原因相同:任意一种模式的匹配总是在方案字符集之外的一个字
# 符上结束(whitespace, 引出， ``/``, ``?``,
# ``#``,或字符串的结束——从不写出字母/数字/``+``
# /``-``/ ``.``因此，一个计划——并由此开始——永远不能
# 跨越之前的比赛结束。同样
# re.sub 也不再进入所消耗的跨度。
_SCHEME_TAIL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+.-")
_SCHEME_HEAD_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


def _scheme_starts(message: str) -> Iterator[int]:
    pos = message.find("://")
    while pos != -1:
        start = pos
        while start > 0 and message[start - 1] in _SCHEME_TAIL_CHARS:
            start -= 1
        # 引导非字母(数字,+,-.)是有效的方案
        # TAIL 字符，但不能启动方案，因此匹配从跑出的第
        # 一个字母开始。一个没有的运行完全不能启动匹配。
        while start < pos and message[start] not in _SCHEME_HEAD_CHARS:
            start += 1
        if start < pos:
            yield start
        pos = message.find("://", pos + 1)


def _redact_scheme_bearing(pattern: re.Pattern[str], rewrite, message: str) -> str:
    parts: list[str] = []
    last = 0
    for start in _scheme_starts(message):
        if start < last:  # 在上一个匹配的间距内
            continue
        match = pattern.match(message, start)
        if match is None:
            continue
        parts.append(message[last:start])
        parts.append(rewrite(match))
        last = match.end()
    if not parts:
        return message
    parts.append(message[last:])
    return "".join(parts)


class UrlRedactionFilter(logging.Filter):
    """Redact URLs in httpx/urllib3 request log records down to scheme + host.

    Path, query, fragment, and any userinfo credentials in the authority are
    replaced; the host (and port) stay for operator debuggability. urllib3
    splits or disassembles the URL across several of its own log formats, and
    the generic absolute-URL pattern only sees a scheme-bearing URL in one
    piece, so each remaining shape gets its own rewrite anchored to the
    exact urllib3 format — ``^``-anchored for whole-message lines, literal-
    prefix-anchored otherwise: the
    per-request ``scheme://host:port "METHOD target HTTP/x.x"`` line, the
    retry lines that log a bare origin-form target (``Retry: <target>``,
    ``Incremented Retry for (url='<target>')``, ``Retrying (…) after
    connection broken by '…': <target>``), and every ``Redirecting <target>
    -> <target>`` slot the generic pass would not consume whole
    (see _url_pass_consumes_slot). The record is rewritten in place
    (``msg`` set to the redacted formatted message, ``args`` cleared) so
    every downstream handler and formatter — text or JSON — sees the same
    redacted line, while the method/status/error observability is preserved.
    Where a record's exception repeats a secret the message pass collapsed
    (urllib3's header-parse warning logs with ``exc_info=True``), ``exc_text``
    is produced through the same passes, because a formatter appends that text
    to the output whatever the format string says.
    The scheme-bearing patterns are attempted only at ``://``-anchored
    scheme starts, so filtering a record costs linear time in its message
    length. A URL is rewritten only when it carries something to hide
    (userinfo, path, query, or fragment); a bare credential-free origin and
    records without any URL pass through untouched.
    """

    def _redact_message(self, message: str) -> str:
        def _redact(match: re.Match[str]) -> str:
            if not (match.group("userinfo") or match.group("rest")):
                return match.group(0)  # 赤源: 无可编辑
            userinfo = "<redacted>@" if match.group("userinfo") else ""
            return match.group("scheme") + userinfo + match.group("host") + "/<redacted>"

        def _redact_request_line(match: re.Match[str]) -> str:
            userinfo = "<redacted>@" if match.group("userinfo") else ""
            return match.group("scheme") + userinfo + match.group("host") + ' "' + match.group("method") + " /<redacted> " + match.group("version") + '"'

        def _redact_increment(match: re.Match[str]) -> str:
            url = match.group("url")
            if _URL_REDACT_RE.fullmatch(url):
                # 绝对目标(再定向路径):通用绝对-
                # URL 通过重写，其休息会停留在收尾引号。
                return match.group(0)
            return "Incremented Retry for (url='/<redacted>')"

        def _redact_retry_target(match: re.Match[str]) -> str:
            return "Retry: /<redacted>"

        def _redact_retrying(match: re.Match[str]) -> str:
            return match.group("head") + ": /<redacted>"

        def _redact_redirecting_origin(match: re.Match[str]) -> str:
            # 只有后续的通用绝对 URL 处理会完整接
            # 管该字段时，它才保持原文。参见
            # _url_pass_consumes_slot。
            # 其他一切崩溃:位置字段值语法 RFC 3986相对
            # 部分)也承认了斜线无相对引用 ``download?sign=…``,
            # ``?sign=…``,
            # ``#frag``,网络-路径引用 ``//host/x``,
            # 其用户info随其崩溃),以及非等级计划。
            # ``data:…`` )——没有一张通行证可以
            # 通过，无斜线的表格保持了他们签名的查询逐字记录(
            # 第15轮). 空间所携带的插槽也是合法的地处语
            # 法，通用通关在白空地上停止了 ``rest``,
            # 所以第一个空间后被签名的尾巴也一样地活了下来。
            # 16号回合
            def _slot(target: str) -> str:
                return target if _url_pass_consumes_slot(target) else "/<redacted>"

            return "Redirecting " + _slot(match.group("t1")) + " -> " + _slot(match.group("t2"))

        # urlib3形状在绝对 URL 通过之前运
        # 行:他们重写时要么留下包含图案的文字，用于
        # 处理该通关，要么在目标与周围的平分发生相
        # 接之前将其崩溃，而反向顺序则已经将一个权威
        # 重写成形状，从而不再匹配urlib3模式。
        # 两次带有图案的通行证扫描来自 ``://`` 事件(见
        # _scheme_starts)而不是 re.sub,因此任何记录中的长字母行
        # 走—— URL 路径或 URL ——自由出错机构——保持线性时间。
        redacted = message
        # 在 URL 通车前跑道: 绝对- URL 重
        # 写会消耗更近的 ``): `` 和将url辩
        # 数与头部倾斜相分离的再生脚手架，这会使两者混淆
        # 在一起并留下一个被消耗的唯一边界更相近的值。
        if message.startswith(_HEADER_DUMP_PREFIX) or _HEADER_DUMP_MARKER in message:
            # 唱片本身的第二个参数，而不是 URL
            # 行:urlib3无法解析时回放的
            # 响应头块。 标记分支覆盖了例外文本，
            # 其最后一行重复了在警告前缀外的阻断。
            redacted = _redact_credential_headers(redacted)
        redacted = _redact_scheme_bearing(_URLLIB3_REQUEST_LINE_RE, _redact_request_line, redacted)
        redacted = _URLLIB3_INCREMENT_RETRY_RE.sub(_redact_increment, redacted)
        redacted = _URLLIB3_RETRY_TARGET_RE.sub(_redact_retry_target, redacted)
        redacted = _URLLIB3_RETRYING_RE.sub(_redact_retrying, redacted)
        redacted = _URLLIB3_REDIRECTING_ORIGIN_RE.sub(_redact_redirecting_origin, redacted)
        redacted = _redact_scheme_bearing(_URL_REDACT_RE, _redact, redacted)
        return redacted

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = self._redact_message(message)
        if redacted != message:
            record.msg = redacted
            record.args = None
        if record.exc_info and _HEADER_DUMP_MARKER in message:
            # urlib3 以页眉警告 exc_info=True,
            # 以及 Formatter.format 附录
            # formatException()对于任何携带一个——独立于格式
            # 字符串——的唱片，所以回溯的最后一行是垃圾堆的第二个整份
            # 副本，消息传出刚刚崩溃了。 exc_text 胜负在于
            # Formatter 只在未设置时才重算它。
            # 门读取了已经格式化的消息而不是例外:
            # 警告将例外插入其中， 因此标记是相同的信
            # 号， 而没有其它错误记录会为这个过滤器的
            # 格式化一个可追溯到的信息而支付任何费用。
            record.exc_text = self._redact_message(logging.Formatter().formatException(record.exc_info))
        return True


# 过滤器类在格式化信件之上是通用的，因此它为任何 HTTP
# 客户端库服务，其记录嵌入了完整的URL。如果必须
# ATTACHED,则每个库不同，因为日志上的
# logging.Filter 只运行通过该精确日志发送的记
# 录——它不是由儿童日志继承的，从不看到被传播的记录:
# - httpx通过光 ``httpx`` 的日志器发出，因此一个日志器过滤器可以工作。
# - urlib3 通过儿童(``urllib3.poolmanager`` 日志
#   ``Redirecting <url> -> <url>`` 时间 INFO, ``urllib3.connectionpool``
#   日志重定向行、按请求授权/引用目标行和 ``Retry:``/``Retrying``
#   线条在 DEBUG/WARNING,以及 ``urllib3.util.retry`` 日志
#   ``Incremented Retry for (url=…)`` 时间 DEBUG),所以一个过滤器裸露
#   ``urllib3`` 是已死代码。 Handler-level
#   filters DO 见已被传播的记录，因此过滤器也附着在每个根处理
#   器上——覆盖urlib3和任何未来的库，而不知道它的logger名。
# ullib3' URL - 有线的点数对已安装源(
# 2.7.0)关闭: 所有其他发件人日志主机:仅传送(连
# 接建立/重设)或绝对 URL 成片地
# ``connection.py`` 的发件人-parse警告，其第
# 二个论点是原始响应头块而不是一个 URL,并经过了。
# 参见 _redact_credential_headers。闭包的行为固定在相应版本。
# a urlib3 升级可以改变这些格式字符串并默
# 默地重新打开它——在撞倒依赖时重运行发送器计数。
_REDACTED_LOGGER_NAMES = ("httpx",)


def _has_url_redaction_filter(handler: logging.Handler) -> bool:
    return any(isinstance(item, UrlRedactionFilter) for item in handler.filters)


def _install_url_redaction_filter(handler: logging.Handler) -> None:
    if not _has_url_redaction_filter(handler):
        handler.addFilter(UrlRedactionFilter())


def install_url_log_redaction() -> None:
    """Attach URL redaction to the ``httpx`` logger and to every root handler.

    The httpx logger filter covers records at their emission point (httpx
    logs via the bare ``httpx`` name); the root-handler filters cover
    propagated records from libraries that emit through child loggers, such
    as urllib3's ``urllib3.poolmanager`` / ``urllib3.connectionpool``.
    """
    for logger_name in _REDACTED_LOGGER_NAMES:
        target = logging.getLogger(logger_name)
        if not any(isinstance(item, UrlRedactionFilter) for item in target.filters):
            target.addFilter(UrlRedactionFilter())
    for handler in logging.root.handlers:
        _install_url_redaction_filter(handler)


class TraceContextFilter(logging.Filter):
    """Inject the current request trace id into every log record."""

    name = _TRACE_FILTER_NAME

    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = get_current_trace_id() or "-"
        return True


class JsonTraceFormatter(logging.Formatter):
    """Small JSON formatter used when ``logging.enhance.format=json``."""

    _deerflow_trace_formatter = True

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "trace_id"):
            record.trace_id = get_current_trace_id() or "-"
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "logger": record.name,
            "level": record.levelname,
            "trace_id": record.trace_id,
            "message": record.getMessage(),
        }
        if record.exc_info:
            # 跟踪 logging.Formatter 缓存和再用
            # exc_text:一个已经修改过 UrlRedactionFilter
            # 的过滤器，用于urlib3的头部-parse警
            # 告) 否则将在此重算，结果被丢弃，重新全文发布例外的文本。
            if not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
            payload["exc_info"] = record.exc_text
        if record.stack_info:
            payload["stack_info"] = self.formatStack(record.stack_info)
        return json.dumps(payload, ensure_ascii=False)


class TraceTextFormatter(logging.Formatter):
    """Marker subclass so trace formatting can be reverted cleanly in tests."""

    _deerflow_trace_formatter = True


def _ensure_root_handler() -> None:
    if logging.root.handlers:
        return
    logging.basicConfig(level=logging.INFO, format=DEFAULT_LOG_FORMAT, datefmt=DEFAULT_LOG_DATE_FORMAT)


def _has_trace_filter(handler: logging.Handler) -> bool:
    return any(getattr(f, "name", None) == _TRACE_FILTER_NAME or isinstance(f, TraceContextFilter) for f in handler.filters)


def _install_trace_filter(handler: logging.Handler) -> None:
    if not _has_trace_filter(handler):
        handler.addFilter(TraceContextFilter())


def _remove_trace_filter(handler: logging.Handler) -> None:
    handler.filters = [f for f in handler.filters if not (getattr(f, "name", None) == _TRACE_FILTER_NAME or isinstance(f, TraceContextFilter))]


def _default_formatter() -> logging.Formatter:
    return logging.Formatter(DEFAULT_LOG_FORMAT, datefmt=DEFAULT_LOG_DATE_FORMAT)


def _trace_formatter(format_name: str | None) -> logging.Formatter:
    if (format_name or "text").strip().lower() == "json":
        return JsonTraceFormatter()
    return TraceTextFormatter(TRACE_TEXT_LOG_FORMAT, datefmt=DEFAULT_LOG_DATE_FORMAT)


def configure_logging(config: object) -> None:
    """Configure DeerFlow logging from an AppConfig-like object.

    With logging enhancement disabled this preserves the previous
    ``basicConfig + apply_logging_level`` behavior. With enhancement enabled,
    root handlers gain a trace-context filter and a formatter that includes
    only the additional ``trace_id`` field.
    """
    _ensure_root_handler()
    install_url_log_redaction()

    logging_config = getattr(config, "logging", None)
    enhance = getattr(logging_config, "enhance", None)
    enhanced = bool(getattr(enhance, "enabled", False))

    for handler in logging.root.handlers:
        _install_url_redaction_filter(handler)
        # URL 校正是可知级的，无论是否进行微量增强都
        # 适用。操作者过滤器从儿童记录器(urlib3等)
        # 中看到所传播的记录，而记录器过滤器无法进行。
        if enhanced:
            _install_trace_filter(handler)
            handler.setFormatter(_trace_formatter(getattr(enhance, "format", "text")))
        else:
            _remove_trace_filter(handler)
            if getattr(handler.formatter, "_deerflow_trace_formatter", False):
                handler.setFormatter(_default_formatter())

    apply_logging_level(getattr(config, "log_level", None))
