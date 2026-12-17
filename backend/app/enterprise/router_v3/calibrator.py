"""用训练集内部留出法校准置信度。验证集和用户反馈不参与拟合。"""

import math
import re


def probability(score, gap, weights=None):
    if not weights:
        return score
    bias, a, b = weights
    return 1 / (1 + math.exp(-max(-18, min(18, bias + a * score + b * gap))))


def fit(rows, agents, cfg):
    from app.gateway.dispatching import engine

    if len(rows) < 40:
        return None
    # 拟合时剔除留出样本，防止整句匹配把置信度错误地推到 100%。
    training = [row for i, row in enumerate(rows) if i % 5]
    base = engine.fit(training)
    points = []
    for row in rows[::5][:500]:
        choice = engine.route(row["question"], agents, model=base, threshold=cfg.threshold, margin=cfg.margin)
        points.append((choice.score, choice.gap, int((choice.agent, choice.skill) == (row["agent_id"], row["skill"]))))
    if len({v for _, _, v in points}) < 2:
        return None
    weights = [-3.0, 5.0, 1.0]
    for _ in range(60):
        for x, y, label in points:
            delta = 0.04 * (label - probability(x, y, weights))
            weights = [weights[0] + delta, max(0, weights[1] + x * delta), max(0, weights[2] + y * delta)]
    return weights


def use_slm(choice, text, previous, weights=None):
    if choice.exact or choice.state == "general":
        return False
    if choice.state in {"multi_task", "skill_ambiguous", "ambiguous"} or re.search("同时|分别|对比|综合分析|结合政策", text) or previous and re.search("上一个|前面|这些|上述|刚才", text):
        return True
    confidence = probability(choice.score, choice.gap, weights)
    return confidence >= 0.35 and (confidence < 0.88 or choice.gap < 0.15)
