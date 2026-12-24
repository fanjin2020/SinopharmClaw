"""Neutral Guardrail->observer authorization outcome contract.

GuardrailMiddleware writes an AuthorizationOutcome into the per-run runtime
context; an observer pops it to record which policy actually decided a given
tool call. Neither side imports the other -- both depend only on this
contract. The context key is ``__``-prefixed so Gateway build_run_config
strips any caller-supplied forgery, matching ``__run_journal`` /
``__active_skill_secrets``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

AUTHORIZATION_OUTCOME_CONTEXT_KEY = "__authorization_outcome"

#:没有观察者的跑步从未出出入口 ``pop_authorization_outcome``
# 有:还没有出入口的叫牌，所以授
# 权的部署会:否则在跑道的寿命里会成长这家店，每工具调用个入店。
#: 被扣住的它将成长限制在固定的足迹。最古老的条目
# 是:先被逐出，因为一个呆滞的决定是最不可能被通缉的。
_MAX_TRACKED_OUTCOMES = 500


@dataclass(frozen=True)
class AuthorizationOutcome:
    decision: Literal["allowed", "denied"]
    policy_id: str
    policy_version: str
    reason_codes: tuple[str, ...] = ()


def put_authorization_outcome(context: object, tool_call_id: object, outcome: AuthorizationOutcome) -> None:
    if not isinstance(context, dict) or not tool_call_id:
        return
    store = context.get(AUTHORIZATION_OUTCOME_CONTEXT_KEY)
    if not isinstance(store, dict):
        store = {}
        context[AUTHORIZATION_OUTCOME_CONTEXT_KEY] = store
    store[tool_call_id] = outcome
    while len(store) > _MAX_TRACKED_OUTCOMES:
        store.pop(next(iter(store)))


def pop_authorization_outcome(context: object, tool_call_id: object) -> AuthorizationOutcome | None:
    if not isinstance(context, dict) or not tool_call_id:
        return None
    store = context.get(AUTHORIZATION_OUTCOME_CONTEXT_KEY)
    if not isinstance(store, dict):
        return None
    return store.pop(tool_call_id, None)
