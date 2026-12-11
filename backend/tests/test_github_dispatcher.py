"""Tests for the GitHub webhook fan-out helper.

We do not exercise the full agent run here — that path now lives in the
ChannelManager and is covered by integration tests. These tests verify
the fan-out logic: bot-loop prevention, target extraction, registry
lookup, trigger filtering, and that one InboundMessage with the right
shape lands on the bus per matching binding.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from app.channels.message_bus import InboundMessage, InboundQueueFullError, MessageBus
from app.gateway.github.dispatcher import fanout_event


def _write_agent(base: Path, user_id: str, name: str, body: dict) -> Path:
    agent_dir = base / "users" / user_id / "agents" / name
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "config.yaml").write_text(yaml.safe_dump(body), encoding="utf-8")
    return agent_dir


@pytest.fixture()
def base_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DEER_FLOW_HOME", str(tmp_path))
    from deerflow.config import paths as paths_module

    monkeypatch.setattr(paths_module, "_paths", None)
    # 每次测试都使用新鲜 tmp_path,所以注册处从先前
    # 测试中取出的时间缓存会短路扫描并返回[-]-将其放下。
    from app.gateway.github.registry import _invalidate_cache

    _invalidate_cache()
    return tmp_path


async def _drain(bus: MessageBus) -> list[InboundMessage]:
    out: list[InboundMessage] = []
    while not bus.inbound_queue.empty():
        out.append(await bus.get_inbound())
    return out


@pytest.mark.asyncio
async def test_fanout_redelivery_progresses_beyond_queue_sized_prefix(base_dir: Path) -> None:
    """A redelivery must not keep failing on the same queue-sized prefix."""
    from app.channels.manager import ChannelManager
    from app.channels.store import JsonChannelStore

    agent_names = {"alpha", "bravo", "charlie"}
    for name in agent_names:
        _write_agent(
            base_dir,
            "default",
            name,
            {
                "name": name,
                "github": {
                    "bindings": [
                        {
                            "repo": "a/b",
                            "triggers": {"pull_request": {"actions": ["opened"]}},
                        }
                    ]
                },
            },
        )

    bus = MessageBus(inbound_queue_maxsize=1)
    manager = ChannelManager(
        bus=bus,
        store=JsonChannelStore(path=base_dir / "fanout-store.json"),
        max_concurrency=1,
    )
    handled: list[str] = []
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def handle(msg: InboundMessage) -> None:
        if not handled:
            first_started.set()
            await release_first.wait()
        handled.append(msg.metadata["agent_name"])

    manager._handle_message = handle  # type: ignore[method-assign]
    await manager.start()
    try:
        payload = {
            "action": "opened",
            "pull_request": {"number": 1, "title": "x", "user": {"login": "u"}, "body": ""},
            "repository": {"full_name": "a/b"},
            "sender": {"login": "u"},
        }
        with pytest.raises(InboundQueueFullError):
            await fanout_event(bus, "pull_request", "delivery-over-capacity", payload)

        await asyncio.wait_for(first_started.wait(), timeout=1)
        release_first.set()
        await asyncio.wait_for(bus.join_inbound(), timeout=1)
        assert len(handled) == 2

        # 同样的交付id重排了已经获得的前缀，管理者去
        # dupe快速地消耗了它。 调度在
        # publish_inbound 中让工人在下次录取之前完成，
        # 所以之前被饿死的后缀在这个重试中会到达队列。
        result = await fanout_event(bus, "pull_request", "delivery-over-capacity", payload)
        await asyncio.wait_for(bus.join_inbound(), timeout=1)

        assert set(result["fired_agents"]) == agent_names
        assert set(handled) == agent_names
    finally:
        await manager.stop()


# ---------------------------------------------------------------------------
# 瓶子跑道预防——每名特工自发出入口
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_self_event_skips_the_owning_agent_only(base_dir: Path) -> None:
    """Events sent by an agent's own bot account skip THAT agent only.

    The reviewer (whose ``mention_login`` is ``llm-gateway-ai``) must not
    re-trigger on its own comment. The coder (different identity) should
    still fire on the same event if its triggers match.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer-llm-gateway",
        {
            "name": "reviewer-llm-gateway",
            "github": {
                "bindings": [
                    {
                        "repo": "zhfeng/llm-gateway",
                        "triggers": {
                            "issue_comment": {
                                "require_mention": True,
                                "mention_login": "llm-gateway-ai",
                            }
                        },
                    }
                ],
            },
        },
    )
    _write_agent(
        base_dir,
        "default",
        "coding-llm-gateway",
        {
            "name": "coding-llm-gateway",
            "github": {
                "bindings": [
                    {
                        "repo": "zhfeng/llm-gateway",
                        "triggers": {
                            "issue_comment": {
                                "require_mention": True,
                                "mention_login": "coding-llm-gateway-ai",
                            }
                        },
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 5, "pull_request": {"url": "..."}},
        "comment": {
            "body": "Following up @coding-llm-gateway-ai please address this.",
            "user": {"login": "llm-gateway-ai[bot]"},
        },
        "repository": {"full_name": "zhfeng/llm-gateway"},
        "sender": {"login": "llm-gateway-ai[bot]"},
    }
    result = await fanout_event(bus, "issue_comment", "del-self", payload)
    # 审阅员匹配但跳过——发送者是其自身身份。
    assert "reviewer-llm-gateway" in result["matched_agents"]
    assert "reviewer-llm-gateway" not in result["fired_agents"]
    assert any(s["agent"] == "reviewer-llm-gateway" and s["reason"] == "self_event" for s in result["skipped"])
    # 代码火——同事相克，自相异相。
    assert "coding-llm-gateway" in result["fired_agents"]
    messages = await _drain(bus)
    assert len(messages) == 1
    assert messages[0].metadata["agent_name"] == "coding-llm-gateway"


@pytest.mark.asyncio
async def test_third_party_bot_events_are_not_skipped(base_dir: Path) -> None:
    """Events from other bots (Copilot, CodeRabbit, …) must reach the agents.

    The old all-bots short-circuit blocked these as a side effect; the new
    per-agent self-event gate only fires when ``sender.login`` matches the
    agent's own identity.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer-llm-gateway",
        {
            "name": "reviewer-llm-gateway",
            "github": {
                "bindings": [
                    {
                        "repo": "zhfeng/llm-gateway",
                        "triggers": {
                            "issue_comment": {
                                "require_mention": True,
                                "mention_login": "llm-gateway-ai",
                            }
                        },
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 9, "pull_request": {"url": "..."}},
        "comment": {
            "body": "Hey @llm-gateway-ai, here is my review.",
            "user": {"login": "Copilot"},
        },
        "repository": {"full_name": "zhfeng/llm-gateway"},
        "sender": {"login": "Copilot", "type": "Bot"},
    }
    result = await fanout_event(bus, "issue_comment", "del-copilot", payload)
    assert "reviewer-llm-gateway" in result["fired_agents"]
    assert result["skipped"] == []
    messages = await _drain(bus)
    assert len(messages) == 1
    assert messages[0].metadata["agent_name"] == "reviewer-llm-gateway"


@pytest.mark.asyncio
async def test_agent_name_is_only_a_fallback_when_no_explicit_identity_is_set(base_dir: Path) -> None:
    """``agent.name`` must NOT be in the self-identity set when ``bot_login``
    or any ``mention_login`` is configured.

    Otherwise a real GitHub user whose login happens to equal an agent's
    directory name (``reviewer``, ``coder``, ``bot`` — all valid GitHub
    logins) would be silently dropped. The fallback only kicks in when the
    operator gave us nothing more specific.
    """
    bus = MessageBus()
    # 智能体命名为 ``reviewer``,并有区别的明文 bot_login.
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bot_login": "reviewer-app-bot",
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {"pull_request": {"actions": ["opened"]}},
                    }
                ],
            },
        },
    )
    # 登录 ``reviewer`` 的真人用户打开了 a PR.
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "user": {"login": "reviewer"}, "title": "Fix typo", "body": ""},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "reviewer"},
    }
    result = await fanout_event(bus, "pull_request", "del-collision", payload)
    # 电话智能体人类的登录与智能体目录名称，但
    # ``bot_login`` 是唯一一个 true 自我认同
    assert result["fired_agents"] == ["reviewer"]
    assert result["skipped"] == []


@pytest.mark.asyncio
async def test_agent_name_fallback_still_works_with_no_explicit_identity(base_dir: Path) -> None:
    """When no bot_login / mention_login is set, agent.name IS the self-identity.

    Preserves the safety net for the simplest config — an agent that just
    posts as ``@<agent-name>`` without configuring anything else still
    avoids re-triggering itself.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "solo-bot",
        {
            "name": "solo-bot",
            "github": {
                "bindings": [{"repo": "a/b", "triggers": {"pull_request": {"actions": ["opened"]}}}],
            },
        },
    )
    payload = {
        "action": "opened",
        "pull_request": {"number": 2, "user": {"login": "solo-bot"}, "title": "x", "body": ""},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "solo-bot[bot]"},
    }
    result = await fanout_event(bus, "pull_request", "del-solo", payload)
    assert result["fired_agents"] == []
    assert any(s["reason"] == "self_event" for s in result["skipped"])


# ---------------------------------------------------------------------------
# 无目标的事件
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ping_returns_no_target(base_dir: Path) -> None:
    bus = MessageBus()
    result = await fanout_event(bus, "ping", "del-1", {"zen": "x"})
    assert result["matched_agents"] == []
    assert any(r["reason"] == "no_target" for r in result["skipped"])
    assert await _drain(bus) == []


# ---------------------------------------------------------------------------
# 无匹配智能体
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_matching_agents_returns_empty(base_dir: Path) -> None:
    bus = MessageBus()
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "user": {"login": "zhfeng"}},
        "repository": {"full_name": "a/b"},
    }
    result = await fanout_event(bus, "pull_request", "del-1", payload)
    assert result == {"matched_agents": [], "fired_agents": [], "skipped": []}
    assert await _drain(bus) == []


@pytest.mark.asyncio
async def test_matching_agent_for_different_repo_skips(base_dir: Path) -> None:
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "bot",
        {
            "name": "bot",
            "github": {"bindings": [{"repo": "other/repo"}]},
        },
    )
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "user": {"login": "zhfeng"}},
        "repository": {"full_name": "a/b"},
    }
    result = await fanout_event(bus, "pull_request", "del-1", payload)
    assert result == {"matched_agents": [], "fired_agents": [], "skipped": []}
    assert await _drain(bus) == []


# ---------------------------------------------------------------------------
# 快乐的路
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pull_request_opened_fires_and_publishes(base_dir: Path) -> None:
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "installation_id": 1234,
                "bindings": [
                    {
                        "repo": "zhfeng/llm-gateway",
                        "triggers": {"pull_request": {"actions": ["opened"]}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "opened",
        "pull_request": {
            "number": 7,
            "title": "Add feature",
            "user": {"login": "zhfeng"},
            "body": "This is my change.",
        },
        "repository": {"full_name": "zhfeng/llm-gateway"},
        "sender": {"login": "zhfeng"},
    }
    result = await fanout_event(bus, "pull_request", "del-abc", payload)
    assert result["matched_agents"] == ["reviewer"]
    assert result["fired_agents"] == ["reviewer"]
    assert result["skipped"] == []

    messages = await _drain(bus)
    assert len(messages) == 1
    msg = messages[0]
    assert msg.channel_name == "github"
    assert msg.chat_id == "zhfeng/llm-gateway"
    # topic_id 双对 PR 编号，带有智能体名字是这样
    # ChannelStore 键按每名代理人分开会话同样的 PR.
    assert msg.topic_id == "7:reviewer"
    assert msg.user_id == "zhfeng"
    assert msg.owner_user_id == "default"
    assert "Add feature" in msg.text
    assert msg.metadata["agent_name"] == "reviewer"
    gh = msg.metadata["github"]
    assert gh["repo"] == "zhfeng/llm-gateway"
    assert gh["number"] == 7
    assert gh["installation_id"] == 1234
    assert gh["event"] == "pull_request"
    assert gh["delivery_id"] == "del-abc"
    # recursion_limit 默认为 None 当智能体还没设置一个;
    # ChannelManager._resolve_run_params
    # 回到了该情况下的频道默认值(250).
    assert gh["recursion_limit"] is None
    # 定型会话id被浮出水面为 preferred_thread_id,
    # 因此管理者最早创造出的道路将 LangGraph 会话钉入了它。
    assert msg.metadata["preferred_thread_id"] == gh["thread_id"]
    assert msg.metadata["preferred_thread_id"]  # non-empty


@pytest.mark.asyncio
async def test_per_agent_recursion_limit_flows_through_metadata(base_dir: Path) -> None:
    """An agent's ``github.recursion_limit`` is ferried to ChannelManager.

    This is the bridge between the YAML config field and the actual
    ``run_config["recursion_limit"]`` the manager hands LangGraph: the
    dispatcher reads it from the binding at fanout time and stashes it
    in ``msg.metadata["github"]["recursion_limit"]`` so the manager
    doesn't need to re-load the AgentConfig per delivery.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "refactorer",
        {
            "name": "refactorer",
            "github": {
                "installation_id": 1234,
                "recursion_limit": 500,
                "bindings": [
                    {
                        "repo": "owner/big-repo",
                        "triggers": {"pull_request": {"actions": ["opened"]}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "user": {"login": "zhfeng"}, "title": "x", "body": ""},
        "repository": {"full_name": "owner/big-repo"},
        "sender": {"login": "zhfeng"},
    }
    await fanout_event(bus, "pull_request", "del-rl", payload)
    messages = await _drain(bus)
    assert len(messages) == 1
    assert messages[0].metadata["github"]["recursion_limit"] == 500


@pytest.mark.asyncio
async def test_issue_comment_with_mention_fires(base_dir: Path) -> None:
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "assistant",
        {
            "name": "assistant",
            "github": {
                "bindings": [
                    {
                        "repo": "zhfeng/llm-gateway",
                        "triggers": {
                            "issue_comment": {
                                "require_mention": True,
                                "mention_login": "assistant",
                            }
                        },
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 11, "pull_request": {"url": "..."}},
        "comment": {
            "body": "Hey @assistant can you review this?",
            "user": {"login": "zhfeng"},
        },
        "repository": {"full_name": "zhfeng/llm-gateway"},
        "sender": {"login": "zhfeng"},
    }
    result = await fanout_event(bus, "issue_comment", "del-def", payload)
    assert "assistant" in result["fired_agents"]
    messages = await _drain(bus)
    assert len(messages) == 1
    assert messages[0].metadata["agent_name"] == "assistant"


@pytest.mark.asyncio
async def test_issue_comment_without_mention_skipped(base_dir: Path) -> None:
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "bot",
        {
            "name": "bot",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {"issue_comment": {"require_mention": True}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 2, "pull_request": {"url": "..."}},
        "comment": {"body": "general chat without mention", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "issue_comment", "del-xyz", payload)
    assert result["fired_agents"] == []
    assert len(result["skipped"]) == 1
    assert "mention" in result["skipped"][0]["reason"]
    assert await _drain(bus) == []


@pytest.mark.asyncio
async def test_require_mention_uses_bot_login_when_trigger_omits_mention_login(base_dir: Path) -> None:
    """Regression pin for willem-bd's finding #2 on PR #3754.

    Mention gating must default to ``github.bot_login`` (the App's
    @-handle, the same identity used by the self-event gate), not to the
    agent's directory name. Previously this fell back to ``agent.name``,
    so an operator who set ``github.bot_login: deerflow-bot`` on an agent
    whose directory was named ``coder`` would see every legitimate
    ``@deerflow-bot`` mention rejected with ``mention required for @coder``
    — the two gates disagreed on identity.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "coder",  # 智能体目录名称与App的bot 手柄不同
        {
            "name": "coder",
            "github": {
                "bot_login": "deerflow-bot",
                "bindings": [
                    {
                        "repo": "a/b",
                        # 没有被一次触发 mention_login
                        # 的超接——默认回退路径是正在测试的。
                        "triggers": {"issue_comment": {"require_mention": True}},
                    }
                ],
            },
        },
    )

    # 提到配置的 bot_login 应该发射智能体。
    mention_payload = {
        "action": "created",
        "issue": {"number": 7, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @deerflow-bot please look at this", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "issue_comment", "del-bot-mention", mention_payload)
    assert result["fired_agents"] == ["coder"], result
    drained = await _drain(bus)
    assert len(drained) == 1

    # 提到智能体的目录名称(前作回退)必须
    # NOT 起火——这是所报道的准确的不当行为。
    bus_2 = MessageBus()
    dirname_payload = {
        **mention_payload,
        "comment": {"body": "hey @coder look at this", "user": {"login": "alice"}},
    }
    result_2 = await fanout_event(bus_2, "issue_comment", "del-dir-mention", dirname_payload)
    assert result_2["fired_agents"] == [], result_2
    assert len(result_2["skipped"]) == 1
    assert "mention required for @deerflow-bot" in result_2["skipped"][0]["reason"]


@pytest.mark.asyncio
async def test_require_mention_falls_back_to_agent_name_when_no_bot_login(base_dir: Path) -> None:
    """When ``github.bot_login`` is unset, the agent's directory name is the
    fallback — matching the precedence the self-event gate uses. This
    preserves the existing behaviour for agents that never configured a
    distinct App identity.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "assistant",
        {
            "name": "assistant",
            "github": {
                # 号 bot_login 于此。
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {"issue_comment": {"require_mention": True}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 9, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @assistant please look", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "issue_comment", "del-fallback", payload)
    assert result["fired_agents"] == ["assistant"], result


# ---------------------------------------------------------------------------
# 操作员设置默认提及登录 R8 - channels.github.default_mention_login
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_operator_default_mention_login_used_when_agent_omits_bot_login(base_dir: Path) -> None:
    """Regression pin for willem-bd's R8 on PR #3754.

    CLAUDE.md documents ``channels.github.default_mention_login`` as the
    global default for ``require_mention`` triggers. When neither the
    trigger nor the agent's ``github.bot_login`` sets a handle, this
    operator-set default must be used as the fallback — *before* the
    agent's directory name. Previously the chain skipped this step
    entirely, so an operator setting ``default_mention_login:
    deerflow-bot`` saw mentions still gated on ``@coder`` (the agent's
    directory name).
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "coder",
        {
            "name": "coder",
            "github": {
                # 编号 bot_login -练习操作员-默认分支。
                "bindings": [
                    {"repo": "a/b", "triggers": {"issue_comment": {"require_mention": True}}},
                ],
            },
        },
    )

    # @deerflow-bot (the configured operator default) must fire.
    fire_payload = {
        "action": "created",
        "issue": {"number": 7, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @deerflow-bot please look", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(
        bus,
        "issue_comment",
        "del-opdef-fire",
        fire_payload,
        operator_default_mention_login="deerflow-bot",
    )
    assert result["fired_agents"] == ["coder"], result

    # @coder (the agent-name last-resort fallback) must NOT fire when an
    # 操作员默认配置——操作员的意图取胜。
    bus_2 = MessageBus()
    skip_payload = {
        **fire_payload,
        "comment": {"body": "hey @coder look", "user": {"login": "alice"}},
    }
    result_2 = await fanout_event(
        bus_2,
        "issue_comment",
        "del-opdef-skip",
        skip_payload,
        operator_default_mention_login="deerflow-bot",
    )
    assert result_2["fired_agents"] == [], result_2
    assert "mention required for @deerflow-bot" in result_2["skipped"][0]["reason"]


@pytest.mark.asyncio
async def test_agent_bot_login_outranks_operator_default(base_dir: Path) -> None:
    """Per-agent ``github.bot_login`` outranks the global operator default.

    An agent that opts into its own App identity is the authority for its
    own mention handle. The operator default is the *fallback* for agents
    that haven't configured one — it must not override the per-agent
    setting (otherwise distinct App-per-agent deployments break).
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bot_login": "reviewer-bot",  # 代理身份
                "bindings": [
                    {"repo": "a/b", "triggers": {"issue_comment": {"require_mention": True}}},
                ],
            },
        },
    )

    # 操作员默认设定，但每名代理 bot_login 获胜。
    fire_payload = {
        "action": "created",
        "issue": {"number": 7, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @reviewer-bot please review", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(
        bus,
        "issue_comment",
        "del-perbot",
        fire_payload,
        operator_default_mention_login="deerflow-bot",
    )
    assert result["fired_agents"] == ["reviewer"], result

    # 提及操作员默认，而智能体本身 bot_login
    # 必须 NOT 起火——操作员默认在此无关紧要。
    bus_2 = MessageBus()
    miss_payload = {
        **fire_payload,
        "comment": {"body": "hey @deerflow-bot review please", "user": {"login": "alice"}},
    }
    result_2 = await fanout_event(
        bus_2,
        "issue_comment",
        "del-perbot-skip",
        miss_payload,
        operator_default_mention_login="deerflow-bot",
    )
    assert result_2["fired_agents"] == [], result_2
    assert "mention required for @reviewer-bot" in result_2["skipped"][0]["reason"]


@pytest.mark.asyncio
async def test_trigger_mention_login_outranks_operator_default(base_dir: Path) -> None:
    """Per-trigger ``mention_login`` is the most specific override — it
    must outrank both ``github.bot_login`` and the operator default.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "agent-x",
        {
            "name": "agent-x",
            "github": {
                "bot_login": "agent-x-bot",
                "bindings": [
                    {
                        "repo": "a/b",
                        # 被触发者超常——最具体的赢家。
                        "triggers": {
                            "issue_comment": {
                                "require_mention": True,
                                "mention_login": "trigger-handle",
                            }
                        },
                    },
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 7, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @trigger-handle please", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(
        bus,
        "issue_comment",
        "del-trigger-override",
        payload,
        operator_default_mention_login="deerflow-bot",
    )
    assert result["fired_agents"] == ["agent-x"], result


@pytest.mark.asyncio
async def test_operator_default_blank_string_treated_as_none(base_dir: Path) -> None:
    """An empty / whitespace-only operator default must not silently
    substitute itself as the mention handle.

    A misconfigured ``channels.github.default_mention_login: ""`` would
    otherwise yield ``require_mention`` gating on the empty string,
    which silently lets every mention through (or rejects everything,
    depending on how downstream logic treats it). Whitespace is stripped
    and falsy values fall through to the existing ``agent.name``
    fallback — preserving the pre-R8 contract for misconfigured installs.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "assistant",
        {
            "name": "assistant",
            "github": {
                "bindings": [
                    {"repo": "a/b", "triggers": {"issue_comment": {"require_mention": True}}},
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 7, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @assistant please", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    # 白空独接操作员默认 ~ 掉入到 agent.name.
    result = await fanout_event(
        bus,
        "issue_comment",
        "del-blank-opdef",
        payload,
        operator_default_mention_login="   ",
    )
    assert result["fired_agents"] == ["assistant"], result


@pytest.mark.asyncio
async def test_bot_login_whitespace_only_treated_as_none(base_dir: Path) -> None:
    """A whitespace-only ``github.bot_login`` must not silently become the
    mention-gating handle.

    AGENTS.md documents the whole ``require_mention`` precedence chain
    (``trigger.mention_login`` -> ``github.bot_login`` ->
    ``channels.github.default_mention_login`` -> ``agent.name``) as treating
    whitespace-only defaults as unset. A misconfigured ``bot_login: "   "``
    (e.g. a YAML templating slip) is truthy in Python, so an unstripped
    ``github.bot_login or operator_default or agent.name`` never falls
    through to the working ``agent.name`` fallback — every legitimate
    ``@assistant`` mention is silently rejected and the trigger can never
    fire again until an operator notices and fixes the typo.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "assistant",
        {
            "name": "assistant",
            "github": {
                "bot_login": "   ",  # 仅白空格——必须作为未设置处理
                "bindings": [
                    {"repo": "a/b", "triggers": {"issue_comment": {"require_mention": True}}},
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 7, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @assistant please", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    # 白相间-只 bot_login -倒入 agent.name -回退。
    result = await fanout_event(bus, "issue_comment", "del-blank-bot-login", payload)
    assert result["fired_agents"] == ["assistant"], result


@pytest.mark.asyncio
async def test_trigger_mention_login_whitespace_only_treated_as_none(base_dir: Path) -> None:
    """A whitespace-only per-trigger ``mention_login`` must not silently
    become the mention-gating handle either.

    Same contract as ``test_bot_login_whitespace_only_treated_as_none``, one
    link higher in the precedence chain: ``event_should_fire`` reads
    ``trigger.mention_login`` first. A misconfigured
    ``mention_login: "   "`` is truthy, so an unstripped
    ``trigger.mention_login or default_mention_login`` never falls through
    to the agent's real ``github.bot_login`` handle.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "coder",
        {
            "name": "coder",
            "github": {
                "bot_login": "deerflow-bot",  # 实际操作的回退手柄
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {
                            "issue_comment": {
                                "require_mention": True,
                                "mention_login": "   ",  # 仅白空格——必须作为未设置处理
                            }
                        },
                    },
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 7, "pull_request": {"url": "..."}},
        "comment": {"body": "hey @deerflow-bot please look", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    # 白地-只 trigger.mention_login _ github.bot_login _(倒入).
    result = await fanout_event(bus, "issue_comment", "del-blank-trigger-mention", payload)
    assert result["fired_agents"] == ["coder"], result


# ---------------------------------------------------------------------------
# 多重智能体
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multiple_agents_on_same_repo_event(base_dir: Path) -> None:
    bus = MessageBus()
    for n in ("alpha", "beta"):
        _write_agent(
            base_dir,
            "default",
            n,
            {
                "name": n,
                "github": {
                    "bindings": [
                        {"repo": "a/b", "triggers": {"pull_request": {}}},
                    ],
                },
            },
        )
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "user": {"login": "x"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "x"},
    }
    result = await fanout_event(bus, "pull_request", "del-multi", payload)
    assert sorted(result["fired_agents"]) == ["alpha", "beta"]
    messages = await _drain(bus)
    assert sorted(m.metadata["agent_name"] for m in messages) == ["alpha", "beta"]


# ---------------------------------------------------------------------------
# 登记册扫描不包含事件循环
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fanout_offloads_registry_scan_to_thread(base_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry rebuild must not block the asyncio event loop.

    A slow filesystem (NFS, container volume, large agent set) would
    otherwise push the webhook past GitHub's 10s delivery timeout. We
    offload via ``asyncio.to_thread``; verify by intercepting
    ``build_github_agent_registry`` and asserting it runs on a non-main
    thread.
    """
    import threading

    main_thread = threading.get_ident()
    seen_threads: list[int] = []

    from app.gateway.github import dispatcher as dispatcher_module

    real = dispatcher_module.build_github_agent_registry

    def _spy() -> dict:
        seen_threads.append(threading.get_ident())
        return real()

    monkeypatch.setattr(dispatcher_module, "build_github_agent_registry", _spy)

    _write_agent(
        base_dir,
        "default",
        "agent-x",
        {"name": "agent-x", "github": {"bindings": [{"repo": "a/b", "triggers": {"pull_request": {"actions": ["opened"]}}}]}},
    )
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "user": {"login": "u"}, "title": "x", "body": ""},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "u"},
    }
    await fanout_event(MessageBus(), "pull_request", "del-thread", payload)

    assert seen_threads, "registry scan was not invoked"
    assert main_thread not in seen_threads, "registry scan must run off the event loop"


# ---------------------------------------------------------------------------
# 人均剂分会话
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_coder_and_reviewer_on_same_pr_get_distinct_threads(base_dir: Path) -> None:
    """Two agents bound to the same PR must NOT share a LangGraph thread.

    Headline guarantee of the per-agent thread design. If both agents
    landed on one thread:
        * ``multitask_strategy="reject"`` would silently drop one run
          on every dual-mention (``@coder @reviewer please ...``).
        * Their message histories and sandbox state would interleave.
        * Cancelling one would interrupt the other.

    Verify here that ``preferred_thread_id`` and ``topic_id`` both
    diverge between bindings on the same ``(repo, number)``. ``topic_id``
    is the ChannelStore key component, so the manager will look up a
    different cached thread per agent and pin each to its own deterministic
    UUID5 on first arrival.
    """
    bus = MessageBus()
    for n, login in (("coder", "coder-bot"), ("reviewer", "reviewer-bot")):
        _write_agent(
            base_dir,
            "default",
            n,
            {
                "name": n,
                "github": {
                    "bot_login": login,
                    "bindings": [
                        {
                            "repo": "a/b",
                            "triggers": {"pull_request": {"actions": ["opened"]}},
                        }
                    ],
                },
            },
        )
    payload = {
        "action": "opened",
        "pull_request": {"number": 7, "user": {"login": "alice"}, "title": "x", "body": ""},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "pull_request", "del-split", payload)
    assert sorted(result["fired_agents"]) == ["coder", "reviewer"]

    messages = await _drain(bus)
    assert len(messages) == 2
    by_agent = {m.metadata["agent_name"]: m for m in messages}

    coder, reviewer = by_agent["coder"], by_agent["reviewer"]

    # 相分 LangGraph 会话。
    assert coder.metadata["preferred_thread_id"] != reviewer.metadata["preferred_thread_id"]
    # 区分的存储行(管理键在 channel_name, chat_id, topic_id ).
    assert coder.topic_id != reviewer.topic_id
    assert coder.topic_id == "7:coder"
    assert reviewer.topic_id == "7:reviewer"
    # 每元数据一一照出自相会话id.
    assert coder.metadata["preferred_thread_id"] == coder.metadata["github"]["thread_id"]
    assert reviewer.metadata["preferred_thread_id"] == reviewer.metadata["github"]["thread_id"]


# ---------------------------------------------------------------------------
# 入境去都身份——再交付/再玩保护
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delivery_id_populates_inbound_dedupe_identity(base_dir: Path) -> None:
    """Each fanned-out message carries the identity ChannelManager dedupes on.

    The inbound dedupe added for the IM channels in PR #3584 keys on a
    top-level ``metadata["message_id"]`` plus a workspace id. The GitHub
    channel added later (PR #3754) never populated either, so a redelivered
    webhook (native "Redeliver" button, REST API, or an operator's own
    recovery script — GitHub does not auto-retry a failed delivery) re-ran
    the agent. Fan-out now stamps the ``X-GitHub-Delivery`` GUID (scoped per owning
    user + agent) as the message id and the repo as the workspace id,
    exactly where ``ChannelManager._inbound_dedupe_key`` looks.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {"name": "reviewer", "github": {"installation_id": 1234, "bindings": [{"repo": "zhfeng/llm-gateway", "triggers": {"pull_request": {"actions": ["opened"]}}}]}},
    )
    payload = {
        "action": "opened",
        "pull_request": {"number": 7, "title": "x", "user": {"login": "zhfeng"}, "body": ""},
        "repository": {"full_name": "zhfeng/llm-gateway"},
        "sender": {"login": "zhfeng"},
    }
    await fanout_event(bus, "pull_request", "del-abc", payload)
    (msg,) = await _drain(bus)

    # 工作空间 id: 管理器没有一台闭塞。 仓库是稳定的+独有。
    assert msg.workspace_id == "zhfeng/llm-gateway"
    # 平稳的 per-( 交付， 用户， 智能体) 消息 id
    # 管理器键去dupe上， 从顶层读取元数据 (不是被嵌
    # 入的 ``github`` 块). ``user_id``
    # 这里有"默认"—— 拥有的用户此智能体配置活在下面。
    assert msg.metadata["message_id"] == "del-abc:default:reviewer"


@pytest.mark.asyncio
async def test_dedupe_identity_stable_across_redelivery_and_distinct_per_agent(base_dir: Path) -> None:
    """Redelivery reproduces the same ids (deduped); agents/deliveries differ.

    A single delivery fans out to N agents, so the dedupe id is scoped to
    (delivery, agent): replaying the same ``X-GitHub-Delivery`` yields identical
    ids per agent (the manager drops the replay) while two agents on one
    delivery — or a genuinely new delivery — keep distinct ids and still fire.
    """
    bus = MessageBus()
    for n in ("coder", "reviewer"):
        _write_agent(base_dir, "default", n, {"name": n, "github": {"bindings": [{"repo": "a/b", "triggers": {"pull_request": {"actions": ["opened"]}}}]}})
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "title": "x", "user": {"login": "u"}, "body": ""},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "u"},
    }

    async def _ids(delivery: str) -> dict[str, str]:
        await fanout_event(bus, "pull_request", delivery, payload)
        return {m.metadata["agent_name"]: m.metadata["message_id"] for m in await _drain(bus)}

    first = await _ids("del-1")
    redelivery = await _ids("del-1")
    second = await _ids("del-2")

    # 一次性交货内的代理人:是不同的，因此两个智能体都没有被放弃。
    assert first["coder"] != first["reviewer"]
    # 重发同 GUID:每智能体一模一样(经理会去除去".
    assert redelivery == first
    # 新快递:每张ID都会改变，所以两者智能体都再次起火。
    assert second["coder"] != first["coder"]
    assert second["reviewer"] != first["reviewer"]


@pytest.mark.asyncio
async def test_dedupe_identity_distinguishes_same_agent_name_across_users(base_dir: Path) -> None:
    """Two different users' same-named agents must not collide (willem-bd, PR #4104).

    ``ChannelManager._inbound_dedupe_key`` indexes on
    ``(channel, workspace_id, chat_id, message_id)``. For GitHub both
    ``workspace_id`` and ``chat_id`` are the repo, so ``owner_user_id`` was
    never represented anywhere in the key. Before folding ``match.user_id``
    into the per-message id, two users each binding an agent named
    ``reviewer`` to the same repo+event produced the *identical* id
    ``f"{delivery_id}:reviewer"`` for both fan-out messages, so
    ``ChannelManager._is_duplicate_inbound`` silently dropped the second
    user's run as a false-positive duplicate of the first — even though
    GitHub only delivered the webhook once and both users' agents matched.
    """
    bus = MessageBus()
    for user_id in ("alice", "bob"):
        _write_agent(
            base_dir,
            user_id,
            "reviewer",
            {
                "name": "reviewer",
                "github": {
                    "bindings": [
                        {"repo": "a/b", "triggers": {"pull_request": {"actions": ["opened"]}}},
                    ],
                },
            },
        )
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "title": "x", "user": {"login": "u"}, "body": ""},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "u"},
    }
    result = await fanout_event(bus, "pull_request", "del-cross-user", payload)
    assert result["fired_agents"] == ["reviewer", "reviewer"]

    messages = await _drain(bus)
    assert len(messages) == 2
    by_owner = {m.owner_user_id: m for m in messages}
    assert set(by_owner) == {"alice", "bob"}

    # 被去dupe id必须不同，即使智能
    # 体名称相同——否则两个用户的粉丝出局
    # 消息与管理器去dupe是无法区分的。
    assert by_owner["alice"].metadata["message_id"] != by_owner["bob"].metadata["message_id"]

    # 证明实际可观测的后果，而不仅仅是原始的ID不同:
    # 两个用户的訊息都作为同一 ChannelManager
    # 去dupe窗口内另一个的复制品处理。
    from app.channels.manager import ChannelManager
    from app.channels.store import JsonChannelStore

    manager = ChannelManager(bus=MessageBus(), store=JsonChannelStore(path=base_dir / "dedupe-store.json"))
    assert await manager._is_duplicate_inbound(by_owner["alice"]) is False
    assert await manager._is_duplicate_inbound(by_owner["bob"]) is False


@pytest.mark.asyncio
async def test_missing_delivery_header_leaves_dedupe_open(base_dir: Path) -> None:
    """Absent ``X-GitHub-Delivery`` fails open (no dedupe id), never collapses.

    ``delivery_id`` originates from an optional header and can be empty. An
    empty value must not become a constant key that would silently drop
    distinct deliveries — it yields no dedupe id, i.e. the pre-fix behavior.

    This asserts the actual manager-level consequence, not just the raw
    dispatcher-layer id: today ``_inbound_dedupe_key`` returns ``None`` for a
    falsy ``message_id``, so ``_is_duplicate_inbound`` returns ``False`` and
    never records a key. A future change that let a missing id fall through
    as a real (constant) key would silently collapse every header-less
    delivery into "the same" message; asserting on two separate header-less
    deliveries pins that neither is ever treated as a duplicate of the other
    (willem-bd, PR #4104 review).
    """
    from app.channels.manager import ChannelManager
    from app.channels.store import JsonChannelStore

    bus = MessageBus()
    _write_agent(base_dir, "default", "reviewer", {"name": "reviewer", "github": {"bindings": [{"repo": "a/b", "triggers": {"pull_request": {"actions": ["opened"]}}}]}})
    payload = {
        "action": "opened",
        "pull_request": {"number": 1, "title": "x", "user": {"login": "u"}, "body": ""},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "u"},
    }
    manager = ChannelManager(bus=MessageBus(), store=JsonChannelStore(path=base_dir / "dedupe-store.json"))

    await fanout_event(bus, "pull_request", "", payload)
    (first,) = await _drain(bus)
    assert first.metadata["message_id"] is None
    assert await manager._is_duplicate_inbound(first) is False

    await fanout_event(bus, "pull_request", "", payload)
    (second,) = await _drain(bus)
    assert second.metadata["message_id"] is None
    assert await manager._is_duplicate_inbound(second) is False


# ---------------------------------------------------------------------------
# 重复审查-评论扇出式压制(问题#4121,更窄的片段)
#
# GitHub 发射一发 `pull_request_review_comment`
# Webhook 审评材料所附的内在评论， IN ADDITION
# 改为单曲 `pull_request_review` 用于整个审查
# 的机器人审查员。 CodeRabbit 通常每一次审查都会留下20-30
# 个内含的评论，所以这次洪水 Webhook 几乎重复的交货，但无任何物品
# 智能体还没有-- 它处理父事件 `pull_request_review`
# 时会获取每条内在评论(通过 `gh api` ) 本身， 每一个此
# 类同僚评论都包含 `pull_request_review_id` 和(
# 除非它本身就是现有会话第 `in_reply_to_id` 号的答复)。
#
# PR #4131 评论(willem-bd,zhfeng --
# -- "要求更改"):这个过滤器的第一剪接在注册查询/每条代理环
# 甚至运行之前，无条件压制了每一个这样的附带评论。对于一个 ALSO
# 同样仓库订阅 `pull_request_review` 的约
# 束来说，这是唯一安全的 -- -- 它有自己的审查内容路径，通过
# `_pr_review_prompt`,因此，该伴评对它来说是
# 真正多余的。一个订阅的绑定符 `pull_request_review_comment`
# ALONE 从未收到过母审查事件(
# 事件是选择输入的， 包含在绑定中， 参见 `triggers.py`)
# ,所以母事件从来就没有替代过它——压制伴者的评论也会
# 默不作声地将整个审查呈件的内含内容降为约束，没有
# 恢复路径。现在每个匹配的约束都应用过滤器:它只有在
# 约束 SAME 也拥有它自己的
# `pull_request_review` 触发器时仓库才被压制。
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_comment_companion_to_review_is_suppressed(base_dir: Path) -> None:
    """A `pull_request_review_comment` that is pure fan-out from a parent
    `pull_request_review` submission is suppressed for a binding that is
    ALSO registered for `pull_request_review` on the same repo -- that
    binding has its own path to the review content, so the companion
    comment is genuinely redundant for it. This is the original bug fix's
    value and must be preserved by the binding-scoped gate.

    ``pull_request_review_id`` is set (this comment belongs to a review)
    and ``in_reply_to_id`` is absent (this is not a reply-to-a-reply), so
    this is the classic "CodeRabbit storm" companion event.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {
                            # 双订阅:此绑定也为母审
                            # 查事件收听，因此它有
                            # 自己对审查内容的路径。
                            "pull_request_review": {},
                            "pull_request_review_comment": {"require_mention": False},
                        },
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 7},
        "comment": {
            "body": "nit: consider renaming this variable.",
            "user": {"login": "coderabbitai[bot]"},
            "pull_request_review_id": 999001,
            "in_reply_to_id": None,
        },
        "repository": {"full_name": "a/b"},
        "sender": {"login": "coderabbitai[bot]"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-storm-1", payload)
    # 装订的有镜的门在每代理环内运行(在登记查询之后),所以
    # 智能体 DOES 显示为匹配的--它不会开火。这比全球早
    # 期的旧回归(它报告说， `matched_agents: []`
    # 即便当智能体本来是匹配的... PR #
    # 4131 评， zhfeng"minor"的可观察性说明。
    assert result["matched_agents"] == ["reviewer"], result
    assert result["fired_agents"] == [], result
    assert any(s["agent"] == "reviewer" and s["reason"] == "redundant_review_comment" for s in result["skipped"]), result
    assert await _drain(bus) == []


@pytest.mark.asyncio
async def test_review_comment_only_binding_not_suppressed(base_dir: Path) -> None:
    """Regression fix (PR #4131 review, Concern 1 -- zhfeng, "Request
    changes"): a binding registered for `pull_request_review_comment`
    ALONE (no `pull_request_review` trigger) must still fire on a
    companion comment, even though the payload has the exact same
    fan-out shape as the previous test.

    Such a binding never receives the parent `pull_request_review` event
    at all -- events are opt-in per binding (`triggers.py`) -- so the
    companion comment is its ONLY delivery of this review's inline
    content. Unconditionally suppressing it (the as-reviewed behavior)
    would be a silent, total loss of the review's inline comments for
    this binding, not noise reduction. This is the same operator config
    zhfeng's review used as the concrete failure scenario:
    `pull_request_review_comment: {require_mention: false}` with no
    `pull_request_review` binding, receiving a CodeRabbit-style inline
    comment.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        # 单订阅者: NO `pull_request_review` 启动。
                        "triggers": {"pull_request_review_comment": {"require_mention": False}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 7},
        "comment": {
            "body": "nit: consider renaming this variable.",
            "user": {"login": "coderabbitai[bot]"},
            "pull_request_review_id": 999001,
            "in_reply_to_id": None,
        },
        "repository": {"full_name": "a/b"},
        "sender": {"login": "coderabbitai[bot]"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-storm-2", payload)
    assert result["matched_agents"] == ["reviewer"], result
    assert result["fired_agents"] == ["reviewer"], result
    assert result["skipped"] == [], result
    messages = await _drain(bus)
    assert len(messages) == 1
    assert messages[0].metadata["agent_name"] == "reviewer"


@pytest.mark.asyncio
async def test_review_comment_not_suppressed_when_review_trigger_is_on_different_repo(base_dir: Path) -> None:
    """The binding-scoped gate must key off the trigger on THIS repo, not
    merely "does this agent have a `pull_request_review` trigger anywhere".

    An agent can have multiple `github` bindings (one per repo). An agent
    that listens for `pull_request_review` on repo X and
    `pull_request_review_comment`-only on repo Y must still fire on Y's
    companion comments -- the review coverage on X is irrelevant to Y.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "multi-repo-bot",
        {
            "name": "multi-repo-bot",
            "github": {
                "bindings": [
                    {
                        "repo": "owner/x",
                        "triggers": {"pull_request_review": {}},
                    },
                    {
                        "repo": "owner/y",
                        "triggers": {"pull_request_review_comment": {"require_mention": False}},
                    },
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 3},
        "comment": {
            "body": "nit on repo Y.",
            "user": {"login": "coderabbitai[bot]"},
            "pull_request_review_id": 42,
            "in_reply_to_id": None,
        },
        "repository": {"full_name": "owner/y"},
        "sender": {"login": "coderabbitai[bot]"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-storm-3", payload)
    assert result["fired_agents"] == ["multi-repo-bot"], result
    assert result["skipped"] == [], result


@pytest.mark.asyncio
async def test_review_comment_reply_within_thread_still_fires(base_dir: Path) -> None:
    """A genuine reply within an existing review-comment thread is a
    distinct interaction, not fan-out noise -- it must still fire even
    though ``pull_request_review_id`` is set, because ``in_reply_to_id``
    marks it as a reply rather than a fresh review-companion comment.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {"pull_request_review_comment": {"require_mention": False}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 7},
        "comment": {
            "body": "Good catch, fixed in the latest push.",
            "user": {"login": "alice"},
            "pull_request_review_id": 999001,
            "in_reply_to_id": 555002,
        },
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-reply-1", payload)
    assert result["fired_agents"] == ["reviewer"], result
    assert result["skipped"] == []
    messages = await _drain(bus)
    assert len(messages) == 1


@pytest.mark.asyncio
async def test_review_comment_without_review_id_still_fires(base_dir: Path) -> None:
    """A `pull_request_review_comment` with no `pull_request_review_id` at
    all is not part of any review fan-out and must still fire.

    (Every real GitHub `pull_request_review_comment` carries this field,
    but the filter must key off its actual presence rather than assume
    it, so a malformed/legacy payload is never silently swallowed.)
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {"pull_request_review_comment": {"require_mention": False}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 7},
        "comment": {
            "body": "Standalone inline comment, no parent review.",
            "user": {"login": "alice"},
        },
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-noreviewid-1", payload)
    assert result["fired_agents"] == ["reviewer"], result
    assert result["skipped"] == []


@pytest.mark.asyncio
async def test_issue_comment_unaffected_by_review_comment_filter(base_dir: Path) -> None:
    """A standalone top-level `issue_comment` must be completely unaffected
    by the review-comment redundancy filter -- it is a different event
    name entirely, so the filter must not touch it.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "assistant",
        {
            "name": "assistant",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {"issue_comment": {"require_mention": False}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "issue": {"number": 3, "pull_request": {"url": "..."}},
        "comment": {"body": "just a regular comment", "user": {"login": "alice"}},
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "issue_comment", "del-issue-1", payload)
    assert result["fired_agents"] == ["assistant"], result
    assert result["skipped"] == []


# ---------------------------------------------------------------------------
# require_mention 有条件交付差距(
# PR #4131 第二轮审查，针对已根据《公约》第
# 2条发运的每道装有约束力大门， FIRST 圆)
#
# 每一个装订的大门的前提是，一个装订也登记在了下列地点:
# `pull_request_review` 上面这个仓库拥有一条独
# 立的审查内容路径，因此其附带评论对它来说是真正多余的。
# GUARANTEED 如果装订在... `pull_request_review`
# 触发本身有`require_mention:
# true `, the review event can be silently dropped by its own mention check against `
# 评论["体" ` (the review's top-level summary) -- a field this `
# pull_request_review_comment
# ` payload never carries, so there is no way to verify from here whether that check would pass. A human `
# @mention '只生活在一个内线评论中(不是评论).
# )然后会丢失两次:审查被过滤 `no_mention`
# * * 和* 实际包含该提法的内行注释被放在这里
# 作"冗余"——与原始错误相同的无声-损失形状，只是通
# 过更窄的路径。 `dispatcher.py` 现在
# 将一个提及的评论触发器当作 NOT,包含其同行评论。
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_comment_not_suppressed_when_review_trigger_requires_mention(base_dir: Path) -> None:
    """Reproduces willem-bd's exact Medium-finding scenario: a dual-subscribed
    binding whose `pull_request_review` trigger has `require_mention: true`,
    and a review whose summary would carry no mention typed only inside one
    inline comment.

    Only the `pull_request_review_comment` half of the scenario can be
    exercised at this layer -- the two events are separate webhook
    deliveries -- but that is exactly where the bug lived: on the
    as-reviewed code, this binding's mere registration for
    `pull_request_review` was enough to mark it "covered" and suppress the
    companion, regardless of that trigger's own `require_mention`. Since the
    paired review event's delivery can't be verified from a comment
    payload, that was a silent loss. The fix lets this companion fire on
    its own terms instead.

    The companion's own `pull_request_review_comment` trigger ALSO requires
    a mention here (the strictest version of the scenario), and the mention
    is present only in the comment body -- proving the fix actually
    delivers the content, not just an incidental extra fire.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {
                            # 空档:需要提及这个触发符意味着对接
                            # `pull_request_review`
                            # 的事件不是此绑定的保证提供路径。
                            "pull_request_review": {"require_mention": True},
                            "pull_request_review_comment": {"require_mention": True},
                        },
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 7},
        "comment": {
            # 此处提到的活 ONLY ——(单独，
            # 本请求数据中未作模型)审查摘要没有。
            "body": "@reviewer this needs another look before merging.",
            "user": {"login": "alice"},
            "pull_request_review_id": 999001,
            "in_reply_to_id": None,
        },
        "repository": {"full_name": "a/b"},
        "sender": {"login": "alice"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-req-mention-1", payload)
    assert result["fired_agents"] == ["reviewer"], result
    assert result["skipped"] == [], result
    messages = await _drain(bus)
    assert len(messages) == 1
    assert messages[0].metadata["agent_name"] == "reviewer"
    assert "@reviewer this needs another look" in messages[0].text


@pytest.mark.asyncio
async def test_review_comment_gate_is_independent_per_agent_in_same_call(base_dir: Path) -> None:
    """Two bindings on the same repo/event, evaluated in the SAME
    `fanout_event` call: one dual-subscribed (genuinely covered ->
    suppressed) and one review-comment-only (not covered -> fires).
    Willem-bd's review flagged this combined case as untested -- the
    per-binding decision must be independent within a single call, not
    accidentally global or order-dependent.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "coder",
        {
            "name": "coder",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {
                            "pull_request_review": {},
                            "pull_request_review_comment": {"require_mention": False},
                        },
                    }
                ],
            },
        },
    )
    _write_agent(
        base_dir,
        "default",
        "notifier",
        {
            "name": "notifier",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {"pull_request_review_comment": {"require_mention": False}},
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 7},
        "comment": {
            "body": "nit: consider renaming this variable.",
            "user": {"login": "coderabbitai[bot]"},
            "pull_request_review_id": 999001,
            "in_reply_to_id": None,
        },
        "repository": {"full_name": "a/b"},
        "sender": {"login": "coderabbitai[bot]"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-multi-agent-1", payload)
    assert set(result["matched_agents"]) == {"coder", "notifier"}, result
    assert result["fired_agents"] == ["notifier"], result
    assert result["skipped"] == [{"agent": "coder", "reason": "redundant_review_comment"}], result
    messages = await _drain(bus)
    assert len(messages) == 1
    assert messages[0].metadata["agent_name"] == "notifier"


@pytest.mark.asyncio
async def test_review_comment_redundant_skip_prefers_own_trigger_reason_when_it_also_fails(base_dir: Path) -> None:
    """Minor finding (willem-bd): when a companion is suppressed as
    redundant AND would independently have failed its own trigger filter
    (e.g. its own `require_mention` isn't satisfied), the more specific
    reason is reported instead of the generic `redundant_review_comment` --
    useful for operator debugging even though the event is skipped either
    way.
    """
    bus = MessageBus()
    _write_agent(
        base_dir,
        "default",
        "reviewer",
        {
            "name": "reviewer",
            "github": {
                "bindings": [
                    {
                        "repo": "a/b",
                        "triggers": {
                            # 更不用说了，真的被包住了
                            "pull_request_review": {},
                            # 但是 THIS 触发需要
                            # 提及下面的评论机构没有。
                            "pull_request_review_comment": {"require_mention": True},
                        },
                    }
                ],
            },
        },
    )
    payload = {
        "action": "created",
        "pull_request": {"number": 7},
        "comment": {
            "body": "nit: consider renaming this variable.",
            "user": {"login": "coderabbitai[bot]"},
            "pull_request_review_id": 999001,
            "in_reply_to_id": None,
        },
        "repository": {"full_name": "a/b"},
        "sender": {"login": "coderabbitai[bot]"},
    }
    result = await fanout_event(bus, "pull_request_review_comment", "del-precedence-1", payload)
    assert result["fired_agents"] == [], result
    assert len(result["skipped"]) == 1
    reason = result["skipped"][0]["reason"]
    assert reason != "redundant_review_comment", result
    assert "mention" in reason, result
