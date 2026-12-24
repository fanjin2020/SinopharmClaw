"""Integration tests for ``main`` dispatch (headless paths), with a fake session."""

import json
from types import SimpleNamespace

import pytest

from sinopharm.client import StreamEvent
from sinopharm.tui import cli


class _FakeClient:
    def __init__(self):
        self.stream_kwargs = None

    def stream(self, message, *, thread_id=None, **kwargs):
        self.stream_kwargs = kwargs
        yield StreamEvent(type="messages-tuple", data={"type": "ai", "content": "hi", "id": "m1"})
        yield StreamEvent(type="end", data={"usage": {"total_tokens": 1}})


class _FakeSession:
    latest = None

    def __init__(self):
        self.client = _FakeClient()
        type(self).latest = self

    def resolve_thread(self, plan):
        return None


def test_main_print_outputs_final_ai_answer(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_make_session", _FakeSession)
    rc = cli.main(["--print", "hello"])
    assert rc == 0
    assert capsys.readouterr().out == "hi\n"


def test_main_print_passes_explicit_recursion_limit(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_make_session", _FakeSession)
    rc = cli.main(["--recursion-limit", "250", "--print", "hello"])
    assert rc == 0
    assert _FakeSession.latest.client.stream_kwargs == {"recursion_limit": 250}


def test_main_print_omits_default_recursion_limit(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_make_session", _FakeSession)
    rc = cli.main(["--print", "hello"])
    assert rc == 0
    assert _FakeSession.latest.client.stream_kwargs == {}


def test_main_json_emits_ndjson_stream_events(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_make_session", _FakeSession)
    rc = cli.main(["--json", "hello"])
    assert rc == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    payloads = [json.loads(ln) for ln in lines]
    assert payloads[0]["type"] == "messages-tuple"
    assert payloads[-1]["type"] == "end"


def test_main_json_passes_explicit_recursion_limit(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_make_session", _FakeSession)
    rc = cli.main(["--recursion-limit", "250", "--json", "hello"])
    assert rc == 0
    assert _FakeSession.latest.client.stream_kwargs == {"recursion_limit": 250}


def test_invalid_recursion_limit_fails_before_session_creation(monkeypatch):
    def fail_if_called():
        raise AssertionError("session should not be created for invalid CLI input")

    monkeypatch.setattr(cli, "_make_session", fail_if_called)
    with pytest.raises(SystemExit):
        cli.main(["--recursion-limit", "0", "--print", "hello"])


def test_main_headless_help_returns_2_and_prints_usage(monkeypatch, capsys):
    # 在一个 TTY 上，没有消息，没有管子 stdin,--cli没有跑道。
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    rc = cli.main(["--cli"])
    assert rc == 2
    assert "sinopharm" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# 无头错误边界:客户端/设置失败不得以回溯为主()而逃脱。 --print
# 报告 stderr; --json 附加了1个终端错误记录，
# 同时保留了每 stdout 行有效 NDJSON.
# KeyboardInterrupt 和 SystemExit 不是边界的一部分。
# --------------------------------------------------------------------------- #


def _raising_session(exc, *, stream_events_before_failure=0):
    def fail(*args, **kwargs):
        raise exc

    def stream(message, *, thread_id=None, **kwargs):
        for _ in range(stream_events_before_failure):
            yield StreamEvent(type="messages-tuple", data={"type": "ai", "content": "hi", "id": "m1"})
        raise exc

    return SimpleNamespace(resolve_thread=lambda plan: "thread-1", client=SimpleNamespace(stream=stream))


def test_main_print_client_failure_reports_error_without_traceback(monkeypatch, capsys):
    session = _raising_session(RuntimeError("Thread requires delta mode"))
    monkeypatch.setattr(cli, "_make_session", lambda: session)
    rc = cli.main(["--print", "hello"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "Thread requires delta mode" in captured.err
    assert captured.out == ""
    assert "Traceback" not in captured.err


def test_main_json_failure_before_first_event_emits_single_error_record(monkeypatch, capsys):
    session = _raising_session(RuntimeError("Thread requires delta mode"))
    monkeypatch.setattr(cli, "_make_session", lambda: session)
    rc = cli.main(["--json", "hello"])
    captured = capsys.readouterr()
    assert rc == 1
    payloads = [json.loads(ln) for ln in captured.out.splitlines() if ln.strip()]
    assert payloads == [{"type": "error", "data": {"message": "Thread requires delta mode"}}]
    assert "Thread requires delta mode" in captured.err


def test_main_json_failure_after_event_keeps_every_line_valid_json(monkeypatch, capsys):
    session = _raising_session(RuntimeError("checkpoint mode mismatch"), stream_events_before_failure=1)
    monkeypatch.setattr(cli, "_make_session", lambda: session)
    rc = cli.main(["--json", "hello"])
    captured = capsys.readouterr()
    assert rc == 1
    payloads = [json.loads(ln) for ln in captured.out.splitlines() if ln.strip()]
    assert payloads[0]["type"] == "messages-tuple"
    assert payloads[-1] == {"type": "error", "data": {"message": "checkpoint mode mismatch"}}


def test_main_session_creation_failure_reports_error_without_traceback(monkeypatch, capsys):
    def fail():
        raise RuntimeError("no checkpointer configured")

    monkeypatch.setattr(cli, "_make_session", fail)
    rc = cli.main(["--print", "hello"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "no checkpointer configured" in captured.err
    assert "Traceback" not in captured.err


def test_main_thread_resolution_failure_emits_json_error_record(monkeypatch, capsys):
    def fail():
        raise RuntimeError("thread lookup failed")

    session = SimpleNamespace(resolve_thread=lambda plan: fail(), client=SimpleNamespace())
    monkeypatch.setattr(cli, "_make_session", lambda: session)
    rc = cli.main(["--json", "hello"])
    captured = capsys.readouterr()
    assert rc == 1
    payloads = [json.loads(ln) for ln in captured.out.splitlines() if ln.strip()]
    assert payloads[-1]["type"] == "error"


def test_main_headless_boundary_preserves_keyboard_interrupt(monkeypatch):
    session = _raising_session(KeyboardInterrupt())
    monkeypatch.setattr(cli, "_make_session", lambda: session)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["--print", "hello"])


class _BrokenStdout:
    """A stdout whose consumer closed the pipe early (e.g. ``| head``)."""

    def isatty(self):
        return False

    def write(self, *_args, **_kwargs):
        raise BrokenPipeError

    def flush(self):
        pass

    def fileno(self):
        raise OSError  # 迫使 Devnul dup2 走上其最优的路径


def test_main_print_broken_pipe_exits_without_traceback(monkeypatch):
    monkeypatch.setattr(cli, "_make_session", _FakeSession)
    monkeypatch.setattr(cli.sys, "stdout", _BrokenStdout())
    rc = cli.main(["--print", "hello"])
    assert rc == 1


def test_main_json_broken_pipe_error_record_fails_silently(monkeypatch):
    session = _raising_session(RuntimeError("boom"))
    monkeypatch.setattr(cli, "_make_session", lambda: session)
    monkeypatch.setattr(cli.sys, "stdout", _BrokenStdout())
    rc = cli.main(["--json", "hello"])
    assert rc == 1


# --------------------------------------------------------------------------- #
# 无头退出状态: a LLM 出错回退是一次失败的运行，而不是一个答案。
# --------------------------------------------------------------------------- #


def _ai(msg_id, content, **additional_kwargs):
    data = {"type": "ai", "content": content, "id": msg_id}
    if additional_kwargs:
        data["additional_kwargs"] = additional_kwargs
    return StreamEvent(type="messages-tuple", data=data)


class _ScriptedClient:
    def __init__(self, events):
        self._events = events

    def stream(self, message, *, thread_id=None, **kwargs):
        yield from self._events


class _ScriptedSession:
    def __init__(self, events):
        self.client = _ScriptedClient(events)

    def resolve_thread(self, plan):
        return "thread-1"


def _fallback_events():
    return [
        _ai("m1", "Let me look."),
        _ai(
            "m2",
            "The configured LLM provider rejected the request because authentication or access is invalid.",
            deerflow_error_fallback=True,
            error_type="AuthenticationError",
            error_reason="auth",
        ),
    ]


@pytest.fixture
def run_headless(monkeypatch):
    def _run(argv, events):
        monkeypatch.setattr(cli, "_make_session", lambda: _ScriptedSession(events))
        return cli.main(argv)

    return _run


@pytest.mark.parametrize("mode", ["--print", "--json"])
def test_headless_exits_nonzero_when_final_message_is_error_fallback(mode, run_headless, capsys):
    assert run_headless([mode, "hello"], _fallback_events()) == 1
    assert capsys.readouterr().err == "Error: LLM request failed (error_type=AuthenticationError, error_reason=auth)\n"


def test_json_appends_error_record_after_error_fallback(run_headless, capsys):
    assert run_headless(["--json", "hello"], _fallback_events()) == 1
    payloads = [json.loads(ln) for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert [p["type"] for p in payloads] == ["messages-tuple", "messages-tuple", "error"]
    assert payloads[-1]["data"] == {"message": "LLM request failed (error_type=AuthenticationError, error_reason=auth)"}


def test_print_still_writes_fallback_text_to_stdout(run_headless, capsys):
    run_headless(["--print", "hello"], _fallback_events())
    assert "authentication or access is invalid" in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["--print", "--json"])
def test_headless_detects_fallback_flag_sent_as_metadata_only_followup(mode, run_headless):
    events = [_ai("m1", "partial answer"), _ai("m1", "", deerflow_error_fallback=True, error_reason="Model returned an empty terminal response")]
    assert run_headless([mode, "hello"], events) == 1


@pytest.mark.parametrize("mode", ["--print", "--json"])
def test_headless_exits_zero_on_normal_answer(mode, run_headless, capsys):
    assert run_headless([mode, "hello"], [_ai("m1", "4")]) == 0
    assert capsys.readouterr().err == ""


def test_print_outputs_only_last_ai_message(run_headless, capsys):
    assert run_headless(["--print", "hello"], [_ai("m1", "draft"), _ai("m2", "fi"), _ai("m2", "nal")]) == 0
    assert capsys.readouterr().out == "final\n"


@pytest.mark.parametrize("mode", ["--print", "--json"])
def test_headless_recovered_run_is_not_a_failure(mode, run_headless):
    # 早些时候的会话A回退没有失败，其最终答案成功。
    events = [_ai("m1", "oops", deerflow_error_fallback=True, error_reason="auth"), _ai("m2", "real answer")]
    assert run_headless([mode, "hello"], events) == 0
