"""Integration tests for modal overlays: /model picker and /threads switcher."""

import asyncio

import pytest

from sinopharm.client import StreamEvent
from sinopharm.tui.app import SelectScreen, SinopharmTUI
from sinopharm.tui.cli import LaunchPlan


class _FakeClient:
    def list_models(self):
        return {"models": [{"name": "fast", "display_name": "Fast"}, {"name": "smart", "display_name": "Smart"}]}

    def list_skills(self, enabled_only=False):
        return {"skills": []}

    def list_threads(self, limit=10):
        return {
            "thread_list": [
                {"thread_id": "thread-aaaaaaaa", "title": "Refactor bridge"},
                {"thread_id": "thread-bbbbbbbb", "title": "Write docs"},
            ]
        }

    def stream(self, *args, **kwargs):
        yield StreamEvent(type="end", data={})


class _FakeSession:
    def __init__(self):
        self.client = _FakeClient()

    def resolve_thread(self, plan):
        return None

    def recent_threads(self, limit=20):
        return self.client.list_threads(limit=limit)["thread_list"]

    def resolve_ref(self, ref):
        threads = self.client.list_threads(limit=100)["thread_list"]
        if any(t["thread_id"] == ref for t in threads):
            return ref
        for t in threads:
            if (t.get("title") or "") == ref:
                return t["thread_id"]
        return ref


async def _settle(pilot, predicate, timeout=2.0):
    elapsed = 0.0
    while elapsed < timeout:
        await pilot.pause()
        if predicate():
            return True
        await asyncio.sleep(0.02)
        elapsed += 0.02
    return predicate()


@pytest.mark.asyncio
async def test_resume_command_with_title_switches_thread():
    app = SinopharmTUI(_FakeSession(), LaunchPlan(mode="tui"))
    async with app.run_test() as pilot:
        await pilot.pause()
        # 解决 a 会话以标题(不是id)——副标题恢复路径。
        app.query_one("#composer").value = "/resume Refactor bridge"
        await pilot.press("enter")
        await _settle(pilot, lambda: app._conv_thread_id == "thread-aaaaaaaa")
    assert app._conv_thread_id == "thread-aaaaaaaa"
    assert any(r.kind == "system" and "Resumed" in r.text for r in app.state.rows)


def test_resume_without_arg_routes_to_thread_switcher():
    # /resume with no id/title falls back to the thread switcher.
    app = SinopharmTUI(_FakeSession(), LaunchPlan(mode="tui"))
    calls = []
    app._open_thread_switcher = lambda: calls.append("switcher")
    app._handle_builtin("resume", "")
    assert calls == ["switcher"]


@pytest.mark.asyncio
async def test_model_command_opens_picker_and_sets_override():
    app = SinopharmTUI(_FakeSession(), LaunchPlan(mode="tui"))
    async with app.run_test() as pilot:
        await pilot.pause()
        for ch in ("slash", "m", "o", "d", "e", "l"):
            await pilot.press(ch)
        await _settle(pilot, lambda: app._palette_open and any(c.name == "model" for c in app._palette_items))
        await pilot.press("enter")  # 运行 /model - > 打开拾取器
        await _settle(pilot, lambda: isinstance(app.screen, SelectScreen))
        await pilot.press("enter")  # 选择第一个模式( 快速)
        await _settle(pilot, lambda: app._model_override is not None)
    assert app._model_override == "fast"
    assert any(r.kind == "system" and "Fast" in r.text or "fast" in r.text for r in app.state.rows)


@pytest.mark.asyncio
async def test_threads_command_opens_switcher_and_resumes():
    app = SinopharmTUI(_FakeSession(), LaunchPlan(mode="tui"))
    async with app.run_test() as pilot:
        await pilot.pause()
        for ch in ("slash", "t", "h", "r", "e", "a", "d", "s"):
            await pilot.press(ch)
        await _settle(pilot, lambda: app._palette_open and any(c.name == "threads" for c in app._palette_items))
        await pilot.press("enter")  # 运行 /threads - > 打开切换器
        await _settle(pilot, lambda: isinstance(app.screen, SelectScreen))
        await pilot.press("enter")  # 选择第一会话
        await _settle(pilot, lambda: app._conv_thread_id == "thread-aaaaaaaa")
    assert app._conv_thread_id == "thread-aaaaaaaa"


@pytest.mark.asyncio
async def test_picker_escape_cancels_without_change():
    app = SinopharmTUI(_FakeSession(), LaunchPlan(mode="tui"))
    async with app.run_test() as pilot:
        await pilot.pause()
        for ch in ("slash", "m", "o", "d", "e", "l"):
            await pilot.press(ch)
        await _settle(pilot, lambda: app._palette_open)
        await pilot.press("enter")
        await _settle(pilot, lambda: isinstance(app.screen, SelectScreen))
        await pilot.press("escape")
        await _settle(pilot, lambda: not isinstance(app.screen, SelectScreen))
    assert app._model_override is None


# 方括号是当一个部件收到平面字符串会话的标题
# 来自用户的第一个消息和来自配置的模型名时，
# 文字内容标记，因此取取者必须显示为已写。
_BRACKETED_THREADS = [
    {"thread_id": "thread-cccccccc", "title": "Fix [/bold] in parser"},
    {"thread_id": "thread-dddddddd", "title": "Index [a] then [b]"},
]
_BRACKETED_MODELS = [{"name": "beta", "display_name": "Qwen [beta]"}, {"name": "italic", "display_name": "x [/i] y"}]


class _BracketedClient(_FakeClient):
    def list_models(self):
        return {"models": _BRACKETED_MODELS}

    def list_threads(self, limit=10):
        return {"thread_list": _BRACKETED_THREADS}


class _BracketedSession(_FakeSession):
    def __init__(self):
        self.client = _BracketedClient()


def _picker_lines(app) -> list[str]:
    options = app.screen.query_one("#dialog-list")
    return [strip.text.strip() for strip in options.render_lines(options.region.reset_offset)[: options.option_count]]


@pytest.mark.asyncio
async def test_thread_switcher_shows_bracketed_titles_as_written():
    app = SinopharmTUI(_BracketedSession(), LaunchPlan(mode="tui"))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#composer").value = "/threads"
        await pilot.press("enter")
        assert await _settle(pilot, lambda: isinstance(app.screen, SelectScreen))
        assert _picker_lines(app) == ["Fix [/bold] in parser   ·   thread-c", "Index [a] then [b]   ·   thread-d"]
        await pilot.press("down", "enter")
        await _settle(pilot, lambda: app._conv_thread_id == "thread-dddddddd")
    assert app._conv_thread_id == "thread-dddddddd"


@pytest.mark.asyncio
async def test_model_picker_shows_bracketed_names_as_written():
    app = SinopharmTUI(_BracketedSession(), LaunchPlan(mode="tui"))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.query_one("#composer").value = "/model"
        await pilot.press("enter")
        assert await _settle(pilot, lambda: isinstance(app.screen, SelectScreen))
        assert _picker_lines(app) == ["Qwen [beta]", "x [/i] y"]
        await pilot.press("down", "enter")
        await _settle(pilot, lambda: app._model_override is not None)
    assert app._model_override == "italic"


@pytest.mark.asyncio
async def test_select_screen_title_is_shown_as_written():
    app = SinopharmTUI(_FakeSession(), LaunchPlan(mode="tui"))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.push_screen(SelectScreen("Pick [/b] one", [("only", "Only")]))
        assert await _settle(pilot, lambda: isinstance(app.screen, SelectScreen))
        title = app.screen.query_one("#dialog-title")
        assert title.render_line(0).text.strip() == "Pick [/b] one"
