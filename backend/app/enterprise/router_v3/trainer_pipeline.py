"""训练集与门禁集按问法隔离。只导出可复核的路由偏好，机器上没有训练工具时仍能训练轻量分类器。"""

import hashlib
import json
from collections import defaultdict

import sqlalchemy as sa

from sinopharm.persistence.intelligence_router import anchors, samples

from . import sandbox_replay
from .anchor_memory import safe
from .schemas import Plan, validate


def held_out(question):
    return hashlib.sha256(question.encode()).digest()[0] % 5 == 0


async def pairs(db, agents):
    rows = (await db.execute(sandbox_replay.live().where(sandbox_replay.dpo_pairs.c.approved).order_by(sandbox_replay.dpo_pairs.c.id))).mappings()
    return [r for r in rows if sandbox_replay.usable(r, agents)]


async def review_training(db, agents):
    """只统计当前获准、通过沙箱、没有参加过训练的偏好。目标和规划错误分别复核。"""
    from .validation import gate_review

    wrong, planning = set(), set()
    for pair in await pairs(db, agents):
        if pair["used_in_model_id"] or pair["review"] != "approved" or held_out(pair["prompt_messages"][0]["content"]):
            continue
        if pair["failure_type"] == "BAD_DAG":
            planning.add(pair["sample_id"])
        elif confusion([pair]):
            wrong.add(pair["sample_id"])
    return gate_review(len(wrong), len(planning))


def label(target):
    _, agent, skill = target.split("::")
    return agent + ("/" + skill if skill else "")


def confusion(rows):
    result = defaultdict(set)
    for p in rows:
        if held_out(p["prompt_messages"][0]["content"]):
            continue
        good, bad = p["chosen_dag"]["steps"], p["rejected_dag"]["steps"]
        # 只选同一已授权目录内唯一且不同的目标，允许跨应用错派。顺序错误只用于规划回放。
        if len(good) != 1 or len(bad) != 1:
            continue
        name, other = label(good[0]["target"]), label(bad[0]["target"])
        if name != other:
            result[name].add(other)
    return {k: sorted(v) for k, v in result.items()}


def example(q, chosen, rejected):
    def reply(dag):
        return {"from": "gpt", "value": json.dumps(dag, ensure_ascii=False, separators=(",", ":"))}

    return dict(conversations=[{"from": "human", "value": q}], chosen=reply(chosen), rejected=reply(rejected))


async def dataset(db, agents):
    hard = {}
    for pair in await pairs(db, agents):
        q = pair["prompt_messages"][0]["content"]
        if not held_out(q):
            hard[q] = example(q, pair["chosen_dag"], pair["rejected_dag"])
    replay = {}
    query = (
        sa.select(anchors)
        .join(samples, (samples.c.id == anchors.c.sample_id) & (samples.c.revision == anchors.c.sample_revision))
        .where(anchors.c.active, anchors.c.reward_score >= 0.9, samples.c.approved, ~samples.c.validation)
        .order_by(anchors.c.id)
    )
    for row in (await db.execute(query)).mappings():
        q = row["sanitized_query"]
        if q in hard or held_out(q) or not safe(q):
            continue
        try:
            path = validate(Plan.model_validate(row["verified_dag"]), agents, executable=True)
        except ValueError:
            continue
        if not any(a.signatures == row["source_signatures"] and a.id == path.steps[0].target.split("::")[1] for a in agents):
            continue
        replay[q] = example(q, row["verified_dag"], dict(mode="clarify", steps=[]))
    controls = ["你好", "谢谢你的帮助", "给我写首诗", "讲个故事", "介绍一下四季", "如何练习书法", "解释什么是光合作用", "帮我整理读书计划", "帮我练习口语", "推荐一本小说"]
    groups = min(len(hard) // 2, len(replay) // 2, len(controls))
    if not groups:
        raise ValueError("至少需要两条审核通过的训练难例和两条独立高分锚点，留出题不参与训练")
    rows = list(hard.values())[: 2 * groups] + list(replay.values())[: 2 * groups]
    rows.extend(example(q, dict(mode="general", steps=[]), json.loads(rows[i]["chosen"]["value"])) for i, q in enumerate(controls[:groups]))
    return rows
