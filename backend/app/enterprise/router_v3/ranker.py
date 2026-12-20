"""将审核训练得到的数值参数随候选版本冻结。在线只比较当前会话已经获准的技能。"""

import hashlib
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from . import experimental, validation

VERSION = "sc-gated-1"


@lru_cache(maxsize=4)
def _stamp(paths):
    h = hashlib.sha256()
    for path, _, _ in paths:
        with open(path, "rb") as src:
            for data in iter(lambda: src.read(1024 * 1024), b""):
                h.update(data)
    return h.hexdigest()


def encoder_stamp():
    # 只在工作线程核对模型。路径、大小或修改时间变化后重新核验。
    root = Path(experimental.candidate_dir())
    files = [root / x for x in ("model_int8.onnx", "tokenizer.json")]
    try:
        stats = [f.stat() for f in files]
        return _stamp(tuple((str(p), s.st_size, s.st_mtime_ns) for p, s in zip(files, stats, strict=True)))
    except OSError:
        return ""


def freeze(agents, rows):
    stamp = encoder_stamp()
    if not stamp:
        raise ValueError("未找到本地 BGE 模型，当前正式版本保持不变。")
    selected = [r for r in rows if r.get("approved") and r.get("intent") == "route" and r["skill"] and any(a.id == r["agent_id"] and a.app == r["app_id"] and r["skill"] in a.skills for a in agents)]
    if len(selected) > 2000:
        raise ValueError("单次投影训练最多 2000 条，请先分批审核或精简重复样本。")
    bundle = {}
    report = experimental.evaluate(agents, selected, freeze=bundle)
    if not bundle:
        sizes = report.get("sizes", [])
        raise ValueError(report.get("reason") or f"投影、融合或校准样本不足。当前各组 {sizes}，请补充多类独立已审问法。")
    if stamp != encoder_stamp():
        raise ValueError("训练时编码器发生变化，请核对后重新训练。")
    bundle.update(version=VERSION, encoder=stamp, stamp=report["model_stamp"], apps={a.id: a.app for a in agents})
    return bundle, {k: report[k] for k in ("sizes", "dropped", "conformal", "ablation", "sets", "paired", "model_stamp")}


def applicable(choice):
    return not choice.exact and not choice.inherited and not choice.tasks and not choice.invalid_plan and choice.operation == "normal" and choice.state in {"unmatched", "ambiguous", "skill_ambiguous", "skill", "agent"}


def refine(choice, agents, text, bundle, cfg, previous=None):
    """在原计划校验前重排单任务。校准不足、目录缺失或版本变化时不擅自执行。"""
    if not applicable(choice):
        return choice
    if bundle.get("version") != VERSION or not bundle.get("encoder") or encoder_stamp() != bundle["encoder"]:
        return replace(choice, invalid_plan=True, reasons=["候选编码器与训练记录不一致"])
    visible = [a for a in agents if bundle["apps"].get(a.id) == a.app and not a.joint_blocked and a.skills]
    if not visible:
        return choice
    vector = experimental.embedder.encode(text, root=experimental.candidate_dir())
    if not vector:
        return replace(choice, invalid_plan=True, reasons=["候选编码器不可用，沿用原调度"])
    import numpy as np

    model = {k: v if k == "labels" else np.asarray(v, dtype=float) for k, v in bundle["network"].items()}
    prior = ""
    if previous and any(a.app == previous.get("app") and a.id == previous.get("agent") and previous.get("skill") in a.skills for a in visible):
        prior = previous["agent"] + "/" + previous["skill"]
    info = experimental.compare(visible, text, examples=bundle["prototypes"], model=model, rank=bundle["rank"], encoded=vector, previous=prior, include_scores=True, root=experimental.candidate_dir())
    if not info:
        return choice
    scores = info["all_scores"]
    members = validation.prediction_set(scores, bundle["state"])
    if info["unknown"] or not members:
        return replace(choice, state="ambiguous" if choice.state != "unmatched" else "unmatched", agent="", skill="", app="", reference="", sources=[], options=[], routing_tier="bge", reasons=["语义或集合证据不足"])
    strong = len(members) == 1 and bundle["state"]["available"] and info["score"] >= cfg.threshold and (info["margin"] is None or info["margin"] >= cfg.margin)
    if not strong:
        return replace(choice, state="ambiguous", agent="", app="", skill="", reference="", sources=[], options=members, routing_tier="bge", reasons=["候选需要本人确认"])
    target = members[0]
    a, skill = next((a, k) for a in visible for k in a.skills if a.id + "/" + k == target)
    sources = [s for s, terms in a.sources.items() if any(len(w) > 1 and w.casefold() in text.casefold() for w in terms)]
    return replace(choice, agent=a.id, app=a.app, reference=a.reference, skill=skill, sources=sources[:4], state="skill", score=round(scores[target], 4), routing_tier="bge", reasons=["已发布门控投影与校准集合唯一匹配"])
