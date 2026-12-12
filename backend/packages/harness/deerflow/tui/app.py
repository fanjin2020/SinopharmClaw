"""The Textual application — a terminal workbench over the embedded harness.

The app keeps a single immutable :class:`ViewState` and re-renders it through the
pure renderers. Agent runs execute on a daemon thread (``DeerFlowClient.stream``
is a synchronous generator); each yielded action is marshalled back onto the UI
thread via ``call_from_thread`` and folded into the reducer.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from threading import Event, Thread

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Label, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from deerflow.runtime.goal import parse_goal_command

from .command_registry import format_command_help
from .input_history import InputHistory
from .render import render_header, render_status, render_transcript
from .runtime import stream_actions
from .theme import SYMBOLS, THEME
from .view_state import (
    AssistantError,
    ClearRows,
    RunEnded,
    RunStarted,
    SystemMessage,
    ThreadTitle,
    UserSubmitted,
    initial_state,
    reduce,
)
from .widgets.composer import ComposerInput

_HELP_KEYS = "Keys:  Enter send · PgUp/PgDn scroll transcript · Ctrl+C interrupt or quit · Ctrl+L redraw · / commands · Esc close overlay"
_HELP_TEXT = f"{format_command_help()}\n{_HELP_KEYS}"
_QUIT_PENDING_TEXT = "Quitting once the previous run stops; its current step finishes first. Press Ctrl+C again to quit now."


@dataclass(eq=False)
class _Run:
    """Delivery and cancellation state owned by one worker run."""

    thread_id: str
    cancelled: Event = field(default_factory=Event)
    finished: bool = False
    # 由工人线程自己设定:同步智能体流无法被
    # 停止，因此在中断后一直运行到下个事件。
    started: Event = field(default_factory=Event)
    stopped: Event = field(default_factory=Event)

    def worker_running(self) -> bool:
        """Whether this run's worker may still write to its thread."""
        return self.started.is_set() and not self.stopped.is_set()


_TRANSPARENT_CSS = """
Screen,
#header,
#scroll,
#status,
#palette,
#composer,
SelectScreen #dialog,
SelectScreen OptionList {
    background: ansi_default;
}
"""


class SelectScreen(ModalScreen):
    """A centered modal that returns the id of the chosen option (or None).

    Labels are shown as written. Textual parses a plain ``str`` as content
    markup, so a thread title like ``Fix [/bold] in parser`` would raise
    ``MarkupError`` and ``[a]`` would vanish; wrapping in ``Text`` keeps them
    literal.
    """

    BINDINGS = [Binding("escape", "cancel", "Close")]

    def __init__(self, title: str, options: list[tuple[str, str]]) -> None:
        super().__init__()
        self._title = title
        self._options = options

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(Text(self._title), id="dialog-title")
            yield OptionList(*[Option(Text(label), id=oid) for oid, label in self._options], id="dialog-list")

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class DeerFlowTUI(App):
    CSS = f"""
    Screen {{
        background: {THEME.bg};
        color: {THEME.text};
    }}
    #header {{
        height: 1;
        padding: 0 1;
        background: {THEME.panel};
    }}
    #scroll {{
        height: 1fr;
        padding: 1 2;
        background: {THEME.bg};
        scrollbar-size-vertical: 1;
    }}
    #transcript {{
        width: 100%;
        height: auto;
    }}
    #status {{
        height: 1;
        padding: 0 1;
        background: {THEME.panel};
        color: {THEME.muted};
    }}
    #palette {{
        height: auto;
        max-height: 10;
        margin: 0 1;
        padding: 0 1;
        background: {THEME.panel};
        border: round {THEME.border};
        display: none;
    }}
    #palette.open {{
        display: block;
    }}
    #composer {{
        height: 3;
        margin: 0 1 1 1;
        border: round {THEME.border};
        background: {THEME.panel};
    }}
    #composer:focus {{
        border: round {THEME.primary};
    }}
    #composer.multiline {{
        height: 5;
    }}
    SelectScreen {{
        align: center middle;
    }}
    SelectScreen #dialog {{
        width: 72;
        max-width: 90%;
        height: auto;
        max-height: 80%;
        padding: 1 2;
        background: {THEME.panel};
        border: round {THEME.primary};
    }}
    SelectScreen #dialog-title {{
        color: {THEME.primary};
        text-style: bold;
        padding: 0 0 1 0;
    }}
    SelectScreen OptionList {{
        background: {THEME.panel};
        border: none;
        height: auto;
        max-height: 20;
    }}
    SelectScreen OptionList > .option-list--option-highlighted {{
        background: {THEME.primary};
        color: {THEME.bg};
    }}
    """

    BINDINGS = [
        Binding("ctrl+c", "interrupt", "Interrupt / Quit", priority=True, show=True),
        Binding("ctrl+l", "redraw", "Redraw", show=False),
        Binding("ctrl+u", "clear_composer", "Clear input", show=False),
        # 打开后上下驱动调色板，否则输入历史。
        # Tab/Enter/Esc只在调色板打开时才行动。 check_action
        # 将所有这些门都打开， 这样他们就不会从模式上覆或作曲者那里偷取密钥。
        Binding("down", "nav_down", show=False, priority=True),
        Binding("up", "nav_up", show=False, priority=True),
        Binding("tab", "palette_complete", show=False, priority=True),
        Binding("escape", "escape", show=False, priority=True),
        Binding("enter", "palette_accept", show=False, priority=True),
        Binding("pageup", "transcript_page_up", show=False, priority=True),
        Binding("pagedown", "transcript_page_down", show=False, priority=True),
    ]

    def __init__(self, session, plan) -> None:
        transparent = bool(getattr(plan, "transparent", False))
        if transparent:
            self.CSS = f"{self.CSS}\n{_TRANSPARENT_CSS}"
        super().__init__(ansi_color=True if transparent else None)
        self.session = session
        self.plan = plan
        self.state = initial_state()
        self._conv_thread_id: str | None = None
        self._model = ""
        self._skill_names: list[str] = []
        self._skills = 0
        self._spinner_idx = 0
        self._streaming = False
        self._run: _Run | None = None
        self._interrupted_runs: list[_Run] = []
        self._quit_pending = False
        self._skills_meta: list[dict] = []
        self._model_override: str | None = None
        self._palette_open = False
        self._palette_items: list = []
        self._palette_index = 0
        self._restored_draft: str | None = None
        self._history = InputHistory()
        self._transcript_dirty = False
        self._transcript_scroll_pending = False

    # ----- 界面组合 ----- #

    def compose(self) -> ComposeResult:
        yield Static(id="header")
        with VerticalScroll(id="scroll"):
            yield Static(id="transcript")
        yield Static(id="status")
        yield Static(id="palette")
        yield ComposerInput(
            placeholder="Message SinopharmClaw…   ( / for commands )",
            id="composer",
            compact=True,
            highlight_cursor_line=False,
        )

    def on_mount(self) -> None:
        self._load_session_info()
        self._refresh_all()
        self.set_interval(0.1, self._tick_spinner)
        self.set_interval(0.06, self._flush_transcript)  # 串流重排
        self.query_one("#composer", ComposerInput).focus()
        if self.plan and getattr(self.plan, "message", None) and not self._send_to_agent(self.plan.message):
            self._restore_draft(self.plan.message)

    # ----会信息-------------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def _load_session_info(self) -> None:
        self._conv_thread_id = self.session.resolve_thread(self.plan) if self.plan else None
        client = self.session.client
        try:
            models = client.list_models().get("models", [])
            self._model = next((m.get("display_name") or m.get("name") for m in models if m.get("name")), "")
        except Exception:  # noqa: BLE001 - header is best-effort
            self._model = ""
        try:
            skills = client.list_skills(enabled_only=True).get("skills", [])
            self._skills_meta = [s for s in skills if s.get("name")]
            self._skill_names = [s["name"] for s in self._skills_meta]
            self._skills = len(self._skill_names)
        except Exception:  # noqa: BLE001
            self._skills_meta = []
            self._skill_names = []
            self._skills = 0

    # ----- 输入 ----- #

    def on_composer_input_submitted(self, event: ComposerInput.Submitted) -> None:
        # 发送粘贴文件，不变(引出缩进，后接新行);
        # 只有斜线命令被剪切，所以它们仍然像命令一样解决。
        stripped = event.value.strip()
        text = stripped if stripped.startswith("/") else event.value
        event.input.value = ""
        self._close_palette()
        if not stripped:
            return
        self._history.add(text)
        if not self._handle_submit(text):
            self._restore_draft(text)

    def _restore_draft(self, text: str) -> None:
        # 未启动的消息仍然是用户的草稿: 放回去， 以便
        # Enter 重新发送， 而不是只放在输入历史中。 一个光
        # " /skill " 会重新打开调色板， Enter
        # 而不是发送， 因此调色板在编辑草稿之前会一直关闭。
        self._restored_draft = text
        composer = self.query_one("#composer", ComposerInput)
        composer.value = text
        composer.cursor_position = len(text)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if not isinstance(event.text_area, ComposerInput):
            return
        value = event.text_area.value
        event.text_area.set_class("\n" in value, "multiline")
        if value == self._restored_draft:
            self._close_palette()
            return
        self._restored_draft = None
        if value.startswith("/") and not any(char.isspace() for char in value):
            from .command_registry import build_registry, filter_commands

            items = filter_commands(build_registry(self._skills_meta), value[1:])
            # 候选集更改了，所以之前的突出索引是被僵化的—
            # —重置到上方，而不是被夹住到现在不同的命令上。
            self._palette_index = 0
            self._open_palette(items)
        else:
            self._close_palette()

    # ----- 斜杠命令面板 ----- #

    def check_action(self, action: str, parameters):  # noqa: D401 - Textual hook
        custom = {
            "nav_up",
            "nav_down",
            "palette_complete",
            "palette_accept",
            "escape",
            "transcript_page_up",
            "transcript_page_down",
        }
        if action in custom:
            # 模式上覆 e.g. 型号/线程取取取取器
            # 被放在上-从不截取其键。让上覆在本土处理。
            if len(self.screen_stack) > 1:
                return None
            # 在多行粘贴内， Up/ Down 属于 TextArea,
            # 直到光标到达第一个/ 最后的文档行。 在这
            # 些边界上， 它们会回到 shell 风格的输入历史。
            if not self._palette_open and action in {"nav_up", "nav_down"}:
                composer = self.query_one("#composer", ComposerInput)
                if (action == "nav_up" and composer.can_move_up) or (action == "nav_down" and composer.can_move_down):
                    return None
            # 历史导航、记录、调试、调制解调器和
            # Esc 等其它用途都使用。调制解调器关
            # 闭后，请输入给作曲者，以便正常提交。
            if action in {
                "nav_up",
                "nav_down",
                "palette_complete",
                "escape",
                "transcript_page_up",
                "transcript_page_down",
            }:
                return True
            return True if self._palette_open else None
        return True

    def action_nav_up(self) -> None:
        if self._palette_open:
            self.action_palette_up()
        else:
            value = self._history.up(self.query_one("#composer", ComposerInput).value)
            if value is not None:
                self._history_move(value)

    def action_nav_down(self) -> None:
        if self._palette_open:
            self.action_palette_down()
        else:
            value = self._history.down()
            if value is not None:
                self._history_move(value)

    def _history_move(self, value: str) -> None:
        composer = self.query_one("#composer", ComposerInput)
        if composer.value == value:
            return
        composer.value = value
        composer.cursor_position = len(value)

    def _open_palette(self, items: list) -> None:
        if not items:
            self._close_palette()
            return
        self._palette_items = items
        self._palette_index = min(self._palette_index, len(items) - 1)
        self._palette_open = True
        palette = self.query_one("#palette", Static)
        palette.add_class("open")
        self._render_palette()

    def _close_palette(self) -> None:
        if not self._palette_open and not self._palette_items:
            return
        self._palette_open = False
        self._palette_items = []
        self._palette_index = 0
        self.query_one("#palette", Static).remove_class("open")

    def _render_palette(self) -> None:
        from .render import render_palette

        self.query_one("#palette", Static).update(render_palette(self._palette_items, self._palette_index))

    def _current_palette_item(self):
        if 0 <= self._palette_index < len(self._palette_items):
            return self._palette_items[self._palette_index]
        return None

    def action_palette_down(self) -> None:
        if self._palette_items:
            self._palette_index = min(self._palette_index + 1, len(self._palette_items) - 1)
            self._render_palette()

    def action_palette_up(self) -> None:
        if self._palette_items:
            self._palette_index = max(self._palette_index - 1, 0)
            self._render_palette()

    def action_palette_complete(self) -> None:
        # 当调色板打开后,Tab完成突出显示的命令。
        # 关闭后,Tab在此不开放(已消费),所
        # 以焦点留在作曲中，而不要移动到卷轴区域。
        if self._palette_open:
            self._fill_from_palette()

    def action_palette_accept(self) -> None:
        item = self._current_palette_item()
        if item is None:
            return
        if getattr(item, "category", "") == "skill":
            # 技能需要任务参数。填写并让用户继续打入。
            self._fill_from_palette()
            return
        self._close_palette()
        self.query_one("#composer", ComposerInput).value = ""
        self._handle_submit(f"/{item.name}")

    def _fill_from_palette(self) -> None:
        item = self._current_palette_item()
        if item is None:
            return
        composer = self.query_one("#composer", ComposerInput)
        composer.value = f"/{item.name} "
        composer.cursor_position = len(composer.value)
        self._close_palette()

    def _handle_submit(self, text: str) -> bool:
        """Route a submission; return False when a message for the agent did not start."""
        from .command_registry import resolve

        res = resolve(text, skills=self._skill_names)
        if res.kind == "builtin":
            self._handle_builtin(res.name, res.args)
            return True
        if res.kind == "unknown":
            self._dispatch(SystemMessage(f"Unknown command /{res.name}. Try /help.", tone="error"))
            return True
        # 平庸的信息或技能活化 /skill 任务)都去
        # 到智能体，这个任务在生文本上应用了技能活化语义。
        return self._send_to_agent(text)

    def _dispatch_still_working(self) -> None:
        self._dispatch(SystemMessage("Still working — wait for the current run to finish.", tone="info"))

    def _handle_builtin(self, name: str, args: str) -> None:
        if name == "quit":
            # 镜 action_interrupt (Ctrl+C)
            # :在拆掉应用之前必须中断活动跑道，否则工人线程会被
            # 丢弃在已经不存在的应用上——它的下个
            # call_from_thread 静悄悄地失败了，飞行中转道(加上
            # 任何运行后持续， e.g.线程标题)被悄悄地放弃了。
            if self._streaming:
                self._interrupt_run()
            self._request_quit()
        elif name == "help":
            self._dispatch(SystemMessage(_HELP_TEXT))
        elif name == "new":
            if self._streaming:
                self._dispatch_still_working()
                return
            self._conv_thread_id = None
            self.state = initial_state()
            self._dispatch(SystemMessage("Started a new thread."))
        elif name == "clear":
            if self._streaming:
                self._dispatch_still_working()
                return
            self._dispatch(ClearRows())
        elif name == "model":
            self._open_model_picker()
        elif name in {"threads", "switch"}:
            self._open_thread_switcher()
        elif name == "resume":
            self._resume_thread(args)
        elif name == "goal":
            self._handle_goal(args)
        elif name == "skills":
            self._show_skills()
        elif name == "mcp":
            self._show_mcp()
        elif name == "memory":
            self._show_memory()
        elif name == "usage":
            self._show_usage()
        elif name == "config":
            self._show_config()
        elif name == "tools":
            self._dispatch(SystemMessage("Tools are listed in the agent's runtime; use /mcp for MCP servers."))
        elif name == "uploads":
            self._show_uploads()
        elif name == "artifacts":
            self._dispatch(SystemMessage("Artifacts appear inline as the agent writes them.", tone="info"))
        elif name == "details":
            self._dispatch(SystemMessage("Verbose activity is always shown in this build.", tone="info"))
        else:
            self._dispatch(SystemMessage(f"/{name} is not available yet.", tone="info"))

    # ----- 浮层与信息命令 ----- #

    def _open_model_picker(self) -> None:
        try:
            models = self.session.client.list_models().get("models", [])
        except Exception:  # noqa: BLE001
            models = []
        options = [(m["name"], (m.get("display_name") or m["name"])) for m in models if m.get("name")]
        if not options:
            self._dispatch(SystemMessage("No models configured.", tone="error"))
            return

        def on_choice(choice: str | None) -> None:
            if choice:
                self._model_override = choice
                self._model = choice
                self._dispatch(SystemMessage(f"Model set to {choice}."))
                self._refresh_header()

        self.push_screen(SelectScreen("Select model", options), on_choice)

    def _open_thread_switcher(self) -> None:
        if self._streaming:
            self._dispatch_still_working()
            return
        try:
            threads = self.session.recent_threads(limit=20)
        except Exception:  # noqa: BLE001
            threads = []
        options: list[tuple[str, str]] = []
        for thread in threads:
            tid = thread.get("thread_id")
            if not tid:
                continue
            title = thread.get("title") or "untitled"
            options.append((tid, f"{title}   ·   {tid[:8]}"))
        if not options:
            self._dispatch(SystemMessage("No saved threads yet."))
            return

        def on_choice(choice: str | None) -> None:
            if choice:
                self._switch_to_thread(choice)

        self.push_screen(SelectScreen("Resume thread", options), on_choice)

    def _resume_thread(self, ref: str) -> None:
        """/resume [id-or-title]: switch to a thread, or open the picker if blank."""
        if self._streaming:
            self._dispatch_still_working()
            return
        ref = ref.strip()
        if not ref:
            self._open_thread_switcher()
            return
        try:
            thread_id = self.session.resolve_ref(ref)
        except ValueError as exc:
            self._dispatch(SystemMessage(str(exc), tone="error"))
            return
        self._switch_to_thread(thread_id)

    def _switch_to_thread(self, thread_id: str) -> None:
        if self._streaming:
            self._dispatch_still_working()
            return
        self._conv_thread_id = thread_id
        self.state = initial_state()
        self._dispatch(SystemMessage(f"Resumed thread {thread_id[:8]}."))
        self._refresh_header()

    def _handle_goal(self, args: str) -> None:
        command = parse_goal_command(args)

        if command.kind == "status":
            if not self._conv_thread_id:
                self._dispatch(SystemMessage("No active goal."))
                return
            try:
                goal = self.session.client.get_goal(self._conv_thread_id).get("goal")
            except Exception:  # noqa: BLE001
                self._dispatch(SystemMessage("Could not read goal.", tone="error"))
                return
            if not goal:
                self._dispatch(SystemMessage("No active goal."))
                return
            self._dispatch(SystemMessage(f"Goal: {goal.get('objective')}"))
            return

        if command.kind == "clear":
            if self._conv_thread_id:
                try:
                    self.session.client.clear_goal(self._conv_thread_id)
                except Exception:  # noqa: BLE001
                    self._dispatch(SystemMessage("Could not clear goal.", tone="error"))
                    return
            self._dispatch(SystemMessage("Goal cleared."))
            return

        if self._conv_thread_id is None:
            self._conv_thread_id = str(uuid.uuid4())
            self._refresh_header()
        try:
            goal = self.session.client.set_goal(self._conv_thread_id, command.objective).get("goal")
        except Exception:  # noqa: BLE001
            self._dispatch(SystemMessage("Could not set goal.", tone="error"))
            return
        self._dispatch(SystemMessage(f"Goal set: {goal.get('objective') if goal else command.objective}"))

    def _show_skills(self) -> None:
        names = ", ".join(self._skill_names) or "none"
        self._dispatch(SystemMessage(f"Enabled skills ({self._skills}): {names}"))

    def _show_mcp(self) -> None:
        try:
            servers = self.session.client.get_mcp_config().get("mcp_servers", {})
        except Exception:  # noqa: BLE001
            self._dispatch(SystemMessage("Could not read MCP config.", tone="error"))
            return
        if not servers:
            self._dispatch(SystemMessage("No MCP servers configured."))
            return
        lines = [f"{name}: {'on' if cfg.get('enabled') else 'off'}" for name, cfg in servers.items()]
        self._dispatch(SystemMessage("MCP servers — " + "  ·  ".join(lines)))

    def _show_memory(self) -> None:
        try:
            data = self.session.client.get_memory()
        except Exception:  # noqa: BLE001
            self._dispatch(SystemMessage("Could not read memory.", tone="error"))
            return
        facts = data.get("facts", []) if isinstance(data, dict) else []
        top = (data.get("topOfMind") if isinstance(data, dict) else "") or "—"
        self._dispatch(SystemMessage(f"Memory: {len(facts)} facts · top of mind: {top}"))

    def _show_usage(self) -> None:
        usage = self.state.usage or {}
        if not usage:
            self._dispatch(SystemMessage("No token usage recorded yet."))
            return
        parts = ", ".join(f"{k}={v}" for k, v in usage.items())
        self._dispatch(SystemMessage(f"Token usage — {parts}"))

    def _show_config(self) -> None:
        import os

        self._dispatch(SystemMessage(f"cwd: {os.getcwd()}   model: {self._model or 'default'}"))

    def _show_uploads(self) -> None:
        if not self._conv_thread_id:
            self._dispatch(SystemMessage("Start a thread before listing uploads."))
            return
        try:
            uploads = self.session.client.list_uploads(self._conv_thread_id).get("files", [])
        except Exception:  # noqa: BLE001
            self._dispatch(SystemMessage("Could not list uploads.", tone="error"))
            return
        if not uploads:
            self._dispatch(SystemMessage("No uploads in this thread."))
            return
        names = ", ".join(f.get("filename", "?") for f in uploads)
        self._dispatch(SystemMessage(f"Uploads ({len(uploads)}): {names}"))

    # ---智能体跑出---------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def _send_to_agent(self, text: str) -> bool:
        """Start a run for ``text``; return False when it was refused or failed to start."""
        if self._streaming:
            self._dispatch_still_working()
            return False
        if self._quit_pending:
            self._dispatch(SystemMessage(_QUIT_PENDING_TEXT, tone="info"))
            return False
        # 中断的工人不能被杀:在下一次溪流活动时停止，
        # 所以持续跑一圈工具调用，然后检查点。 在
        # 同一圈会话上的新跑会与其相竞争，而以到底哪
        # 个检查点地为最后的地势会话， 掉下另一圈。
        self._interrupted_runs = [run for run in self._interrupted_runs if run.worker_running()]
        if any(run.thread_id == self._conv_thread_id for run in self._interrupted_runs):
            self._dispatch(SystemMessage("The interrupted run is still stopping on this thread. Send again once it finishes, or use /new or /resume to continue elsewhere.", tone="info"))
            return False
        if self._conv_thread_id is None:
            self._conv_thread_id = str(uuid.uuid4())
        run = _Run(self._conv_thread_id)
        self._run = run
        self._streaming = True
        self._dispatch(UserSubmitted(text))
        try:
            self._start_run_thread(text, run)
        except Exception:  # noqa: BLE001 - worker creation must release the busy reservation
            run.cancelled.set()
            self._run = None
            self._streaming = False
            self._dispatch(SystemMessage("Could not start the run. Please try again.", tone="error"))
            return False
        return True

    def _start_run_thread(self, text: str, run: _Run) -> None:
        # 而不是文本会话工人:那些运行在 Ayncio 默认执行器上
        # 的工人，这些操作器 App.run 和翻译都退出，因此退
        # 出会被吊死直到一个中断的步骤结束。 停止等待运行工人本身。
        Thread(target=self._stream_worker, args=(text, run), name="deerflow-tui-run", daemon=True).start()

    def _stream_worker(self, text: str, run: _Run) -> None:
        # 在检查取消前标出开始: 中断或
        # 在此停工， 或是看到它开始等待。
        run.started.set()
        try:
            self._stream_run(text, run)
        except Exception as exc:  # noqa: BLE001 - no Textual worker reports a failure of this thread
            try:
                if self.call_from_thread(self._on_stream_action, run, AssistantError(str(exc) or exc.__class__.__name__)):
                    self.call_from_thread(self._on_stream_action, run, RunEnded())
            except Exception:  # noqa: BLE001 - the app may already have exited
                pass
        finally:
            run.stopped.set()

    def _stream_run(self, text: str, run: _Run) -> None:
        if run.cancelled.is_set():
            return
        thread_id = run.thread_id
        kwargs: dict = {}
        if self._model_override:
            kwargs["model_name"] = self._model_override

        writer = getattr(self.session, "writer", None)
        if writer is not None:
            # 使此终端会话在网络中可见 UI 边栏写作
            # threads_meta 本地默认用户下行( 最佳操作， 不打开)
            # 记忆后端。 完成于这个工人线程保留 UI 反应迅速
            writer.ensure_created(thread_id, assistant_id="lead-agent", metadata={"source": "tui"})

        latest_title: str | None = None
        for action in stream_actions(self.session.client, text, thread_id=thread_id, **kwargs):
            if run.cancelled.is_set():
                break
            if not self.call_from_thread(self._on_stream_action, run, action):
                break
            if isinstance(action, ThreadTitle):
                latest_title = action.title

        # 仅对正常完成的运行坚持一个标题——中断的
        # 运行可能只释放了标题中件的第一个短接猜想。
        if writer is not None and latest_title and run.finished and not run.cancelled.is_set():
            writer.set_title(thread_id, latest_title)

    def _on_stream_action(self, run: _Run, action) -> bool:
        # 取消和新发送可以在工人检查后
        # 发生，包括两者属于同一对话时。
        if self._run is not run or run.thread_id != self._conv_thread_id or run.cancelled.is_set() or run.finished:
            return False
        if isinstance(action, RunEnded):
            run.finished = True
        self._on_action(action)
        return True

    def _on_action(self, action) -> None:
        self.state = reduce(self.state, action)
        if isinstance(action, RunStarted):
            self._streaming = True
            self._transcript_dirty = True
        elif isinstance(action, RunEnded):
            self._streaming = False
            # 正在模糊，所以完成的信息会快速到它的Markdown渲染。
            self._transcript_dirty = False
            self._refresh_transcript()
        else:
            # 相干快流三角洲;_flush_transcript 使它们成为。
            self._transcript_dirty = True
        self._refresh_status()

    def _flush_transcript(self) -> None:
        if self._transcript_dirty:
            self._transcript_dirty = False
            self._refresh_transcript()

    # ----- 按键动作 ----- #

    def action_interrupt(self) -> None:
        if self._streaming:
            self._interrupt_run()
        else:
            self._request_quit()

    def action_escape(self) -> None:
        if self._palette_open:
            self._close_palette()
        elif self._streaming:
            self._interrupt_run()

    def _interrupt_run(self) -> None:
        if self._run is not None:
            self._run.cancelled.set()
            self._interrupted_runs.append(self._run)
        self._streaming = False
        self.state = reduce(self.state, RunEnded())
        self._dispatch(SystemMessage("Interrupted.", tone="info"))

    def _running_workers(self) -> list[_Run]:
        runs = [*self._interrupted_runs, *([self._run] if self._run is not None else [])]
        return [run for run in runs if run.worker_running()]

    def _request_quit(self) -> None:
        # 中断的工人完成目前的步骤(和检查点;
        # 完成的可能仍在写标题。一旦他们返回，退出就会退出，
        # 除非有第二次退出请求要求马上离开并放弃该工作。
        if self._quit_pending or not self._running_workers():
            self.exit()
            return
        self._quit_pending = True
        self._dispatch(SystemMessage(_QUIT_PENDING_TEXT, tone="info"))
        self.set_interval(0.1, self._exit_once_workers_stop)

    def _exit_once_workers_stop(self) -> None:
        if not self._running_workers():
            self.exit()

    def action_redraw(self) -> None:
        self.refresh(layout=True)
        self._refresh_all()

    def action_clear_composer(self) -> None:
        self.query_one("#composer", ComposerInput).value = ""

    def action_transcript_page_up(self) -> None:
        scroll = self.query_one("#scroll", VerticalScroll)
        self._transcript_scroll_pending = True
        scroll.scroll_page_up(animate=False, on_complete=self._finish_transcript_scroll)

    def action_transcript_page_down(self) -> None:
        scroll = self.query_one("#scroll", VerticalScroll)
        self._transcript_scroll_pending = True
        scroll.scroll_page_down(animate=False, on_complete=self._finish_transcript_scroll)

    def _finish_transcript_scroll(self) -> None:
        self._transcript_scroll_pending = False

    # ---渲染--------------------------------------------------------------------------------------------------------------------------------------------------------------------------

    def _dispatch(self, action) -> None:
        self.state = reduce(self.state, action)
        self._refresh_transcript()
        self._refresh_status()

    def _tick_spinner(self) -> None:
        if self._streaming:
            self._spinner_idx = (self._spinner_idx + 1) % len(SYMBOLS["spinner"])
            self._refresh_status()

    def _thread_label(self) -> str:
        if not self._conv_thread_id:
            return "new thread"
        return f"thread {self._conv_thread_id[:8]}"

    def _refresh_all(self) -> None:
        self._refresh_header()
        self._refresh_transcript()
        self._refresh_status()

    def _refresh_header(self) -> None:
        import os

        self.query_one("#header", Static).update(
            render_header(
                model=self._model,
                thread_label=self._thread_label(),
                cwd=os.getcwd(),
                skills=self._skills,
            )
        )

    def _refresh_transcript(self) -> None:
        scroll = self.query_one("#scroll", VerticalScroll)
        follow_transcript = scroll.is_vertical_scroll_end
        reading_position = scroll.scroll_y
        self.query_one("#transcript", Static).update(render_transcript(self.state))
        if self._transcript_scroll_pending:
            # 如果输出到达密钥的按键和Textual的
            # 下一个刷新周期， 让预定的页面移动获胜。
            return
        if follow_transcript:
            scroll.scroll_end(animate=False)
        else:
            # Static.update () 可以更改下次刷
            # 新前的布局。 在应用了该布局后恢复绝对读取位置。
            scroll.scroll_to(y=reading_position, animate=False)

    def _refresh_status(self) -> None:
        spinner = SYMBOLS["spinner"][self._spinner_idx] if self._streaming else ""
        self.query_one("#status", Static).update(render_status(self.state, model=self._model, thread_label=self._thread_label(), spinner=spinner))


def run_tui(plan) -> int:
    """Construct the embedded session and run the app. Returns a process exit code."""
    from .session import open_session

    session = open_session()
    app = DeerFlowTUI(session, plan)
    try:
        app.run()
    finally:
        # 停止背景 DB 回路+处置引擎，这样重复
        # run_tui 在一个过程中的调用不会泄露回路/连接池。
        session.close()
    return 0
