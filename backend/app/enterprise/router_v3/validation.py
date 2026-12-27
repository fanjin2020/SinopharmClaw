"""独立留出集的调度评估。集合大小和行为信号都没有执行或发布权限。"""

import math
from collections import Counter
from decimal import ROUND_CEILING, Decimal

SCORER = "visible-eight-v2"


def conformal(true_scores, alpha=0.05):
    if not 0 < alpha < 1 or not all(0 <= x <= 1 and math.isfinite(x) for x in true_scores):
        raise ValueError("校准参数或真实候选分数无效")
    n = len(true_scores)
    k = int(((n + 1) * (1 - Decimal(str(alpha)))).to_integral_value(rounding=ROUND_CEILING))
    cutoff = sorted(1 - s for s in true_scores)[k - 1] if k <= n else None
    return dict(n=n, k=k, alpha=alpha, cutoff=cutoff, available=cutoff is not None, scorer=SCORER)


def prediction_set(scores, state):
    if not state.get("available") or state.get("scorer") != SCORER:
        return sorted(scores)
    return sorted(name for name, x in scores.items() if 1 - x <= state["cutoff"])


def ratio(a, b):
    return a / b if b else None


def summarize(pairs):
    n = len(pairs)
    hits = sum(y in group for y, group in pairs)
    singles = sum(len(group) == 1 for _, group in pairs)
    mistakes = sum(len(group) == 1 and y not in group for y, group in pairs)
    return dict(
        total=n,
        hits=hits,
        coverage=ratio(hits, n),
        mean_size=ratio(sum(len(g) for _, g in pairs), n),
        singleton_count=singles,
        singleton_error=ratio(mistakes, singles),
        singleton_wrong=mistakes,
        empty=sum(not g for _, g in pairs),
        multiple=sum(len(g) > 1 for _, g in pairs),
    )


def qualification(n, errors, tail=0.05):
    """二项分布单侧精确上界。只用于独立标注的陌生问题，缺少分母返回空。"""
    if not 0 <= errors <= n or not 0 < tail < 1:
        raise ValueError("样本数、错误数或尾概率无效")
    if not n:
        return dict(n=0, errors=0, upper=None)
    if not errors:
        upper = -math.expm1(math.log(tail) / n)
    elif errors == n:
        upper = 1.0
    else:
        # 以对数概率逐项合并，避免大题量的组合数溢出。
        low, high = 0.0, 1.0
        for _ in range(52):
            p = (low + high) / 2
            a, b = math.log(p), math.log1p(-p)
            prob = math.fsum(math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * a + (n - i) * b) for i in range(errors + 1))
            if prob > tail:
                low = p
            else:
                high = p
        upper = high
    return dict(n=n, errors=errors, upper=upper)


def behavioral_signal(events, explicit="", business=()):
    """合并评价前先检查方向。下载和重问只能提示复核，不能抵消另一类反馈。"""
    votes = {explicit, *business}
    signals = set()
    for action, seconds, same in set(events):
        if seconds < 0:
            continue
        if not same:
            signals.add("changed")
        elif action in ("download", "drilldown") and seconds <= 600:
            signals.add("review_positive")
        elif action in ("cancel", "reask") and seconds <= 60:
            signals.add("review_negative")
    positive = "good" in votes or "review_positive" in signals
    negative = bool(votes & {"wrong", "suggest"}) or "review_negative" in signals
    if (positive and negative) or len(signals) > 1:
        return "conflict"
    return next((v for v in ("wrong", "suggest", "good") if v in votes), next(iter(signals), "silent"))


def gate_review(approved_pairs, planning_pairs=0):
    return dict(target_pairs=approved_pairs, planning_pairs=planning_pairs, candidate_only=approved_pairs >= 10, planner_review=planning_pairs >= 500, external_transfer=False, auto_promote=False)


def bound_events(row):
    """接入脱敏事件回放。执行号、条件和目标由上游分别给出，不从问句相似度推断。"""
    seen = {}
    records = []
    for item in row.get("events", []):
        if isinstance(item, dict):
            key = item.get("event")
            if not key or not row.get("run") or item.get("run") != row["run"]:
                raise ValueError("行为未绑定本次执行")
            if key in seen:
                if seen[key] != item:
                    raise ValueError("同一事件编号存在冲突")
                continue
            seen[key] = item
            if not all(row.get(k) and item.get(k) for k in ("target", "scope")):
                raise ValueError("缺少目标或条件版本")
            action, seconds, same = item["action"], item["seconds"], all(row[k] == item[k] for k in ("target", "scope"))
        else:
            action, seconds, same = item
        if type(same) is not bool or action not in {"download", "drilldown", "cancel", "reask"} or type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError("行为标注格式无效")
        records.append((action, seconds, same))
    return records


def audit(records):
    """离线验收只接收标签与计数，拒绝重复问法族和跨集合复用。"""
    groups = {}
    latency = []
    positive = negative = missed = unmatched = wrong = 0
    preference = set()
    planning = set()
    used_runs = set()
    sessions = {}
    feedback = Counter()
    for row in records:
        if row["split"] not in {"train", "blind"}:
            raise ValueError("样本分组只能为 train 或 blind")
        if (token := row.get("session")) and sessions.setdefault(token, row["split"]) != row["split"]:
            raise ValueError("会话不能跨训练与盲测复用")
        if token := row.get("run"):
            if token in used_runs:
                raise ValueError("同一次执行不能重复计入")
            used_runs.add(token)
        for field in ("approved", "valid_target", "unknown", "executed", "should_clarify", "clarified", "rename", "suggested", "correct", "correction"):
            if field in row and type(row[field]) is not bool:
                raise ValueError("验收标签必须是布尔值")
        key = row["family"]
        if not key or key in groups:
            raise ValueError("问法族重复，不能按独立问题计数")
        groups[key] = row["split"]
        if row["split"] == "train":
            if row.get("approved") and row.get("pair") and row.get("valid_target") and row.get("sandbox_verified") is True and not row.get("used"):
                if row.get("mistake") == "target":
                    preference.add(row["pair"])
                elif row.get("mistake") == "planning":
                    planning.add(row["pair"])
            continue
        if row.get("unknown"):
            unmatched += 1
            wrong += int(row["executed"])
        if "should_clarify" in row:
            expected, actual = row["should_clarify"], row["clarified"]
            positive += int(actual and expected)
            negative += int(actual and not expected)
            missed += int(not actual and expected)
        if "ms" in row:
            if not math.isfinite(row["ms"]) or row["ms"] < 0:
                raise ValueError("耗时记录无效")
            latency.append(row["ms"])
        feedback[behavioral_signal(bound_events(row), row.get("vote"))] += 1
    return dict(
        ood=qualification(unmatched, wrong),
        clarification=dict(true_positive=positive, false_positive=negative, false_negative=missed, precision=ratio(positive, positive + negative), recall=ratio(positive, positive + missed)),
        p95_ms=sorted(latency)[math.ceil(0.95 * len(latency)) - 1] if latency else None,
        feedback=dict(feedback),
        review=gate_review(len(preference), len(planning)),
    )


def report(records):
    """对已标注的离线用例计算分母，不对空样本或缺失的基准给出达标结论。"""
    result = audit(records)
    blind = [row for row in records if row["split"] == "blind"]

    def paired(before, after):
        eligible = [row for row in blind if before in row and after in row]
        if any(type(row[k]) is not bool for row in eligible for k in (before, after)):
            raise ValueError("配对标签必须是布尔值")
        return len(eligible), sum(row[before] for row in eligible), sum(row[after] for row in eligible)

    n, old, new = paired("baseline_hit", "candidate_hit")
    result["top1"] = dict(n=n, before=old, after=new, delta_pp=ratio((new - old) * 100, n))
    n, old, new = paired("baseline_missing", "candidate_missing")
    result["dependency"] = dict(n=n, before=old, after=new, missing_rate=ratio(new, n), relative_reduction=ratio(old - new, old))
    rename = [r for r in blind if "rename" in r]
    actual = sum(r["rename"] for r in rename)
    suggested = [r for r in rename if r["suggested"]]
    correct = sum(bool(r["correct"]) and r["rename"] for r in suggested)
    result["rename"] = dict(actual=actual, suggested=len(suggested), correct=correct, abstained=len(rename) - len(suggested), recall=ratio(correct, actual), error_rate=ratio(len(suggested) - correct, len(suggested)))
    tagged = [r for r in blind if "correction" in r]
    inferred = [r for r in tagged if behavioral_signal(bound_events(r)) == "review_negative"]
    hit = sum(r["correction"] for r in inferred)
    result["correction"] = dict(n=len(tagged), predicted=len(inferred), correct=hit, precision=ratio(hit, len(inferred)), recall=ratio(hit, sum(r["correction"] for r in tagged)))
    result["limits"] = {key: sum(r[key] for r in blind if key in r) if any(key in r for r in blind) else None for key in ("dropped_condition", "unexpected_read", "interrupted", "unblocked", "stale_grant", "unverified_cell")}
    result["promotable"] = False
    return result


def main():
    """从本机验收样本生成汇总，不读线上数据，不自动发送或启用任何模型。"""
    import argparse
    import hashlib
    import json
    from pathlib import Path

    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("samples", type=Path, help="本地脱敏验收标签 JSONL")
    options = args.parse_args()
    raw = options.samples.read_bytes()
    lines = [json.loads(line) for line in raw.decode("utf-8-sig").splitlines() if line.strip()]
    result = report(lines)
    result["manifest"] = dict(dataset=hashlib.sha256(raw).hexdigest(), scorer=SCORER, records=len(lines))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
