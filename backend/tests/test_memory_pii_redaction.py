"""Memory-queue PII redaction (#3190 vector 5, follow-up to #5527)."""

from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from sinopharm.agents.human_input import HUMAN_INPUT_RESPONSE_KEY
from sinopharm.agents.middlewares import memory_middleware as memory_middleware_module
from sinopharm.agents.middlewares.memory_middleware import MemoryMiddleware
from sinopharm.agents.middlewares.pii_redaction_middleware import redact_text
from sinopharm.config.memory_config import MemoryConfig
from sinopharm.config.pii_redaction_config import PiiRedactionConfig
from sinopharm.utils.messages import ORIGINAL_USER_CONTENT_KEY

_TOKEN_SECRET = "unit-test-deployment-secret-0123456789"

EMAIL_TOKEN = redact_text("alice@example.com", PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))


def _middleware(pii_config):
    manager = MagicMock()
    mw = MemoryMiddleware(
        agent_name="researcher",
        memory_config=MemoryConfig(enabled=True),
        pii_redaction_config=pii_config,
    )
    return mw, manager


def _run(mw, manager, monkeypatch, messages):
    monkeypatch.setattr(memory_middleware_module, "get_memory_manager", lambda: manager)
    runtime = Runtime(context={"thread_id": "thread-123", "user_id": "runtime-user"})
    mw.after_agent({"messages": messages}, runtime)
    return manager.add.call_args


def test_queue_payload_redacted_when_enabled(monkeypatch):
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    call = _run(mw, manager, monkeypatch, [HumanMessage("reach alice@example.com"), AIMessage("noted")])
    queued = call.args[1]
    assert EMAIL_TOKEN in queued[0].content and "alice@example.com" not in queued[0].content
    assert queued[1].content == "noted"


def test_queue_payload_untouched_without_config(monkeypatch):
    mw, manager = _middleware(None)
    call = _run(mw, manager, monkeypatch, [HumanMessage("reach alice@example.com")])
    assert "alice@example.com" in call.args[1][0].content


def test_queue_payload_untouched_when_disabled(monkeypatch):
    mw, manager = _middleware(PiiRedactionConfig(enabled=False))
    call = _run(mw, manager, monkeypatch, [HumanMessage("reach alice@example.com")])
    assert "alice@example.com" in call.args[1][0].content


def test_detector_toggles_respected(monkeypatch):
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, redact_email=False, token_secret=_TOKEN_SECRET))
    call = _run(mw, manager, monkeypatch, [HumanMessage("reach alice@example.com")])
    assert "alice@example.com" in call.args[1][0].content


def test_original_messages_not_mutated(monkeypatch):
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    original = HumanMessage("reach alice@example.com")
    _run(mw, manager, monkeypatch, [original])
    assert original.content == "reach alice@example.com"


def test_same_value_shares_token_across_turns(monkeypatch):
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    call = _run(
        mw,
        manager,
        monkeypatch,
        [HumanMessage("alice@example.com"), AIMessage("got alice@example.com")],
    )
    queued = call.args[1]
    assert queued[0].content == EMAIL_TOKEN
    assert EMAIL_TOKEN in queued[1].content


def test_existing_placeholder_in_later_message_keeps_identity_stable(monkeypatch):
    # 回合5审查#5577:顺序编号使消息的符号不变
    # 取决于批量内容(以后批次中较高现有占位符会移
    # 动，被打破 OpenViking 捕获去掉).
    # 出值符使未变电文的身份保持稳定。
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    alice_token = redact_text("alice@example.com", PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    messages = [
        HumanMessage("Bob's email is bob@example.com"),
        AIMessage(f"Alice's email is {alice_token} and Bob's email is [EMAIL_2]"),
    ]
    first = _run(mw, manager, monkeypatch, messages).args[1]
    second = _run(mw, manager, monkeypatch, messages).args[1]
    bob_token = redact_text("bob@example.com", PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    assert first[0].content == f"Bob's email is {bob_token}"
    assert second[0].content == first[0].content
    assert f"Alice's email is {alice_token}" in first[1].content


def _flush_hook_call(monkeypatch, pii_config, messages):
    import sinopharm.agents.memory.summarization_hook as hook_module
    from sinopharm.agents.middlewares.summarization_middleware import SummarizationEvent

    manager = MagicMock()
    monkeypatch.setattr(hook_module, "get_memory_config", lambda: MemoryConfig(enabled=True))
    monkeypatch.setattr(hook_module, "get_memory_manager", lambda: manager)
    monkeypatch.setattr(hook_module, "resolve_runtime_user_id", lambda runtime: "u1")
    event = SummarizationEvent(
        messages_to_summarize=tuple(messages),
        preserved_messages=(),
        thread_id="thread-123",
        agent_name="researcher",
        runtime=None,
    )
    hook_module.memory_flush_hook(event, pii_redaction_config=pii_config)
    return manager.add_nowait.call_args.args[1]


def test_compaction_flush_hook_redacts_queued_payload(monkeypatch):
    # 评分第2轮在#5577:收缩-触发
    # memory_flush_hook 排出收缩即将从状态去掉的消
    # 息，因此后剂的校正永远无法修复这里所排入的生批。
    queued = _flush_hook_call(
        monkeypatch,
        PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET),
        [HumanMessage("reach alice@example.com"), AIMessage("noted")],
    )
    assert EMAIL_TOKEN in queued[0].content and "alice@example.com" not in queued[0].content
    assert queued[1].content == "noted"


def test_compaction_flush_hook_untouched_without_config(monkeypatch):
    queued = _flush_hook_call(monkeypatch, None, [HumanMessage("reach alice@example.com")])
    assert "alice@example.com" in queued[0].content


def test_compaction_flush_hook_untouched_when_disabled(monkeypatch):
    queued = _flush_hook_call(monkeypatch, PiiRedactionConfig(enabled=False), [HumanMessage("reach alice@example.com")])
    assert "alice@example.com" in queued[0].content


def test_compaction_flush_hook_does_not_capture_when_memory_is_disabled(monkeypatch):
    import sinopharm.agents.memory.summarization_hook as hook_module
    from sinopharm.agents.middlewares.summarization_middleware import SummarizationEvent

    manager_factory = MagicMock()
    monkeypatch.setattr(hook_module, "get_memory_config", lambda: MemoryConfig(enabled=False))
    monkeypatch.setattr(hook_module, "get_memory_manager", manager_factory)
    event = SummarizationEvent(
        messages_to_summarize=(HumanMessage("reach alice@example.com"),),
        preserved_messages=(),
        thread_id="thread-123",
        agent_name="researcher",
        runtime=None,
    )

    hook_module.memory_flush_hook(event, pii_redaction_config=PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))

    manager_factory.assert_not_called()


def test_tool_call_args_redacted(monkeypatch):
    # OpenViking - 有风格的保留保留了完整的消息对象，包括解析
    # tool_calls 和提供方-格式的参数 additional_kwargs.
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "memory_search", "args": {"query": "alice@example.com"}, "id": "call_1"}],
        additional_kwargs={
            "tool_calls": [
                {"function": {"name": "memory_search", "arguments": '{"query": "alice@example.com"}'}},
            ],
        },
    )
    call = _run(mw, manager, monkeypatch, [HumanMessage("hi"), ai])
    queued = call.args[1][1]
    assert "alice@example.com" not in str(queued.tool_calls)
    assert EMAIL_TOKEN in str(queued.tool_calls)
    assert "alice@example.com" not in str(queued.additional_kwargs.get("tool_calls"))
    assert EMAIL_TOKEN in str(queued.additional_kwargs.get("tool_calls"))


def test_non_text_block_text_field_redacted(monkeypatch):
    # DeerMem's format_conversation_for_update
    # 读出任何dict块的"文本"值，不仅有text=(text)——帮助者必须跟随。
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    call = _run(mw, manager, monkeypatch, [HumanMessage([{"type": "custom_card", "text": "alice@example.com"}])])
    block = call.args[1][0].content[0]
    assert block["text"] == EMAIL_TOKEN


def test_tool_argument_keys_redacted(monkeypatch):
    # 审查第6轮:工具参数可以在映射密钥时携带用户数据。
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    ai = AIMessage(
        content="",
        tool_calls=[
            {"name": "memory_search", "args": {"contacts": {"alice@example.com": "manager"}}, "id": "call_1"},
        ],
    )
    call = _run(mw, manager, monkeypatch, [HumanMessage("hi"), ai])
    args = call.args[1][1].tool_calls[0]["args"]
    assert args["contacts"] == {EMAIL_TOKEN: "manager"}
    assert "alice@example.com" not in str(args)


def test_distinct_identities_keep_distinct_tokens():
    # 第6轮:24位截断与众不同的身份相撞;
    # 128位时，评审的相撞对保持了相差，
    # 包括当两者在一个信息中一起出现时。
    cfg = PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET)
    a = redact_text("contact3513@example.com", cfg)
    b = redact_text("contact3727@example.com", cfg)
    assert a != b
    both = redact_text("contact3513@example.com and contact3727@example.com", cfg)
    assert a in both and b in both


def test_original_user_content_provenance_redacted(monkeypatch):
    # 12回评#5577: UploadsMiddleware 保留了原始
    # 用户的回评 additional_kwargs.
    # original_user_content,因此仅一个被编辑的内容仍然会将原始值泄露给记
    # 忆后端。 排队副本也必须将出处字段也编辑好，而线条状态信息必须保留。
    # untouched.
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    original = HumanMessage("reach alice@example.com", additional_kwargs={ORIGINAL_USER_CONTENT_KEY: "reach alice@example.com"})
    _run(mw, manager, monkeypatch, [original])
    queued = manager.add.call_args.args[1][0]
    assert EMAIL_TOKEN in queued.content and "alice@example.com" not in queued.content
    assert EMAIL_TOKEN in queued.additional_kwargs[ORIGINAL_USER_CONTENT_KEY]
    assert "alice@example.com" not in queued.additional_kwargs[ORIGINAL_USER_CONTENT_KEY]
    assert original.additional_kwargs[ORIGINAL_USER_CONTENT_KEY] == "reach alice@example.com"
    assert original.content == "reach alice@example.com"


def test_original_user_content_redacted_in_compaction_flush_hook(monkeypatch):
    # 相同的出处通过收缩-触发钩子泄露，该钩子共用
    # redact_queued_messages:一个接头必须覆盖两个接头。
    queued = _flush_hook_call(
        monkeypatch,
        PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET),
        [HumanMessage("reach alice@example.com", additional_kwargs={ORIGINAL_USER_CONTENT_KEY: "reach alice@example.com"})],
    )
    assert EMAIL_TOKEN in queued[0].additional_kwargs[ORIGINAL_USER_CONTENT_KEY]
    assert "alice@example.com" not in queued[0].additional_kwargs[ORIGINAL_USER_CONTENT_KEY]


def _human_input_response(value: str) -> dict:
    return {
        "version": 1,
        "kind": "human_input_response",
        "source": "clarification",
        "request_id": "req-1",
        "response_kind": "text",
        "value": value,
    }


def test_human_input_response_value_redacted(monkeypatch):
    # 13回想#5577:澄清答复保留了原始用户的回答 additional_kwargs.
    # human_input_response.value
    # DeerMem 读取了"映射",所以排队副本必须在保留协议字段的同时重写出数
    # 值。 同一信息还携带了 original_user_content ——
    # 两个重写必须活在一个合并后 additional_kwargs 更新中。
    mw, manager = _middleware(PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET))
    original = HumanMessage(
        "my email is alice@example.com",
        additional_kwargs={
            HUMAN_INPUT_RESPONSE_KEY: _human_input_response("my email is alice@example.com"),
            ORIGINAL_USER_CONTENT_KEY: "my email is alice@example.com",
        },
    )
    _run(mw, manager, monkeypatch, [original])
    queued = manager.add.call_args.args[1][0]
    assert EMAIL_TOKEN in queued.content and "alice@example.com" not in queued.content

    queued_response = queued.additional_kwargs[HUMAN_INPUT_RESPONSE_KEY]
    assert EMAIL_TOKEN in queued_response["value"] and "alice@example.com" not in queued_response["value"]
    assert queued_response["version"] == 1
    assert queued_response["kind"] == "human_input_response"
    assert queued_response["source"] == "clarification"
    assert queued_response["request_id"] == "req-1"
    assert queued_response["response_kind"] == "text"
    assert EMAIL_TOKEN in queued.additional_kwargs[ORIGINAL_USER_CONTENT_KEY]
    assert "alice@example.com" not in str(queued.additional_kwargs)

    assert original.additional_kwargs[HUMAN_INPUT_RESPONSE_KEY]["value"] == "my email is alice@example.com"
    assert original.additional_kwargs[ORIGINAL_USER_CONTENT_KEY] == "my email is alice@example.com"
    assert original.content == "my email is alice@example.com"


def test_human_input_response_redacted_in_compaction_flush_hook(monkeypatch):
    # 同样的出漏通过收缩-触发钩，它共用
    # redact_queued_messages:一个固定必须覆盖两个被子。
    queued = _flush_hook_call(
        monkeypatch,
        PiiRedactionConfig(enabled=True, token_secret=_TOKEN_SECRET),
        [HumanMessage("my email is alice@example.com", additional_kwargs={HUMAN_INPUT_RESPONSE_KEY: _human_input_response("my email is alice@example.com")})],
    )
    assert EMAIL_TOKEN in queued[0].additional_kwargs[HUMAN_INPUT_RESPONSE_KEY]["value"]
    assert "alice@example.com" not in str(queued[0].additional_kwargs[HUMAN_INPUT_RESPONSE_KEY])
