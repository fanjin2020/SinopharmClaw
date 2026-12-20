"""调度实验只评价当前目录，不参与正式取数。拟合、校准和验收使用互斥的题组。"""

import math
import os
import re
from collections import Counter, defaultdict
from hashlib import blake2b

from . import embedder, projection, validation

PRIOR = [0.15, 0.10, 0.35, 0.08, 0.07, 0.10, 0.05, 0.10]


def candidate_dir():
    """调度候选只能使用正式配置或本机预置文件，实验目录不参与发布。"""
    from pathlib import Path

    return os.getenv("SC_ROUTER_BGE_DIR") or str(Path(__file__).parents[3] / ".deer-flow" / "models" / "bge-small-zh-v1.5")


def experiment_dir():
    return os.getenv("SC_ROUTER_EXPERIMENT_BGE_DIR") or candidate_dir()


def sigmoid(n):
    return 1 / (1 + math.exp(-max(-30, min(n, 30))))


def score(items, model=None):
    if len(items) != 8 or not any(items[:6]) and not items[7]:
        return 0.0
    if not model:
        return sum(a * b for a, b in zip(PRIOR, items, strict=True))
    return sigmoid(model[0] + sum(x * y for x, y in zip(model[1:], items, strict=True)))


def stats(scores, cosine, lexical):
    ranked = sorted(scores, reverse=True)[:5]
    if not ranked or len(ranked) < 2 or not sum(ranked) or cosine is None:
        return None
    p = [s / sum(ranked) for s in ranked if s > 0]
    semantic = max(0, min(1, (cosine - 0.45) / 0.50))
    return [ranked[0], ranked[0] - ranked[1], -sum(x * math.log(x) for x in p) / math.log(len(ranked)), cosine, max(0, lexical - semantic)]


def calibrate(scores, cosine, lexical, model):
    features = stats(scores, cosine, lexical)
    if features is None or not model:
        return None
    return sigmoid(model[0] + sum(x * y for x, y in zip(model[1:], features, strict=True)))


def fit(rows, nonnegative=True):
    """小样本禁止输出伪概率。权重与截距一起拟合，融合分量使用非负约束。"""
    if len(rows) < 20 or len({v for _, v in rows}) < 2:
        return None
    import numpy as np

    x = np.array([a for a, _ in rows], dtype=float)
    t = np.array([v for _, v in rows])
    w = np.zeros(x.shape[1])
    b = 0.0
    for _ in range(220):
        diff = 1 / (1 + np.exp(-np.clip(x @ w + b, -30, 30))) - t
        w -= 0.35 * (x.T @ diff / len(rows) + 0.01 * w)
        if nonnegative:
            w = np.maximum(w, 0)
        b -= 0.35 * diff.mean()
    return [float(b), *w.tolist()]


def features(text):
    """只对短业务代号保留数字。长数字标识不作为训练特征。"""
    clean = re.sub(r"\d{5,}", "", text.casefold())
    tokens = re.findall(r"(?=([\u4e00-\u9fff]{2}))|([a-z]+(?:[-_]\d{1,4})?)", clean)
    return Counter(a or b for a, b in tokens)


def project(text, vector):
    import numpy as np

    # 冻结编码器。固定投影与可训练残差分开，避免训练修改共享语义模型。
    if len(vector) != 512:
        return None
    char = np.zeros(32)
    for word, n in features(text).items():
        key = int.from_bytes(blake2b(word.encode(), digest_size=8).digest(), "big")
        char[key % 32] += n * (1 if key & 32 else -1)
    dense = np.asarray(vector).reshape(8, 64).sum(axis=0)
    return np.r_[dense / (np.linalg.norm(dense) + 1e-9), char / (np.linalg.norm(char) + 1e-9)]


def head(rows):
    """在独立标注集训练小型残差分类头，返回归一化类向量用于目录内比较。"""
    import numpy as np

    labels = sorted({target for _, target, _ in rows})
    if len(labels) < 2 or len(rows) < max(20, len(labels) * 3):
        return None
    x = np.stack([project(q, v) for q, _, v in rows])
    y = np.array([labels.index(target) for _, target, _ in rows])
    centers = np.stack([x[y == k].mean(axis=0) for k in range(len(labels))])
    centers /= np.linalg.norm(centers, axis=1, keepdims=True) + 1e-9
    residual = np.zeros((96, 96))
    for _ in range(32):
        h = np.tanh(x @ residual)
        z = x + h
        norm = np.linalg.norm(z, axis=1, keepdims=True) + 1e-9
        unit = z / norm
        logits = 12 * unit @ centers.T
        logits[np.arange(len(x)), y] -= 1.8
        p = np.exp(logits - logits.max(axis=1, keepdims=True))
        p /= p.sum(axis=1, keepdims=True)
        p[np.arange(len(x)), y] -= 1
        d = 12 * p @ centers / len(x)
        grad = (d - (d * unit).sum(axis=1, keepdims=True) * unit) / norm
        residual -= 0.05 * (x.T @ (grad * (1 - h * h)) + 0.02 * residual)
    return labels, centers, residual


def neural(text, vector, model):
    if model is None or not vector:
        return {}
    import numpy as np

    if isinstance(model, dict):
        return projection.predict(model, text, vector)
    labels, centers, residual = model
    x = project(text, vector)
    z = x + np.tanh(x @ residual)
    return dict(zip(labels, (centers @ z / (np.linalg.norm(z) + 1e-9)).tolist(), strict=True))


def compare(agents, text, *, examples=None, model=None, rank=None, cal=None, previous="", encoded=None, training_target="", include_scores=False, root=None):
    """先使用调用者已获准的目录。不同技能的资产视图不互相借用。"""
    root = root or experiment_dir()
    vec = embedder.encode(text, root=root) if encoded is None else encoded
    learned = neural(text, vec, model)
    docs = {}
    raw = {}
    query = features(text)
    for a in agents:
        for k, v in a.skills.items():
            target = a.id + "/" + k
            assets = a.asset_views.get(k, "")
            label = f"{a.name} {k} {v}"
            docs[target] = features(label + " " + assets)
            raw[target] = (a, k, label, assets)
    size = len(docs)
    avg = sum(sum(d.values()) for d in docs.values()) / max(1, size) or 1
    df = Counter(w for d in docs.values() for w in d)
    rows = []
    for target, d in docs.items():
        a, k, label, assets = raw[target]
        bm25 = 0.0
        for w in sorted(set(d) & set(query)):
            bm25 += math.log(1 + (size - df[w] + 0.5) / (df[w] + 0.5)) * d[w] * 2.2 / (d[w] + 1.2 * (0.25 + 0.75 * sum(d.values()) / avg))
        sim = [embedder.similarity(vec, embedder._description(root, v)) for v in (label, assets) if v and vec]
        proto = max((embedder.similarity(vec, v) for v in (examples or {}).get(target, []) if vec), default=0.0)
        cosine = max(sim + [proto]) if vec else None
        fields = [
            len(set(d) & set(query)) / max(1, len(query)),
            1 - math.exp(-bm25 / 3),
            max(0, min(1, (max(sim, default=0) - 0.45) / 0.5)),
            max(proto, 0),
            max(learned.get(target, 0), 0),
            int(any(len(term) > 1 and term in text for tags in a.sources.values() for term in tags)),
            int(target == previous),
            int(text.strip() in (k, a.skills[k])),
        ]
        rows.append(dict(target=target, features=fields, score=score(fields, rank), cosine=cosine))
    rows.sort(key=lambda r: (-r["score"], r["target"]))
    if not rows:
        return None
    if training_target:
        # 融合组的每道题保留正确目标及最多三个最难区分的候选。标注永远不进入特征。
        other = [r for r in rows if r["target"] != training_target][:3]
        return [(r["features"], int(r["target"] == training_target)) for r in [*[x for x in rows if x["target"] == training_target], *other]]
    pick = rows[0]
    vector = [r["score"] for r in rows]
    attr = stats(vector, pick["cosine"], pick["features"][0])
    ood = bool(attr and attr[3] < 0.48 and attr[4] > 0.30)
    if include_scores:
        # 逐类分数用于冻结集合和离线复核，不能把首名置信度套给所有标签。
        pick = {**pick, "all_scores": {r["target"]: r["score"] for r in rows}}
    return {**pick, "calibration_input": attr, "probability": calibrate(vector, pick["cosine"], pick["features"][0], cal), "unknown": ood or not vector[0], "margin": vector[0] - vector[1] if len(vector) > 1 else None}


def partitions(rows, allowed):
    """同一模板只计一个样本。通过会话相连的不同模板也不能跨训练区和验证区。"""
    parent = {}

    def find(key):
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def link(left, right):
        x, y = find(left), find(right)
        parent[max(x, y)] = min(x, y)

    buckets = defaultdict(list)
    for item in rows:
        target = item["agent_id"] + "/" + item["skill"]
        if target not in allowed or not item["approved"]:
            continue
        text = item["question"].strip()
        clean = re.sub(r"\d+|\s+", "", text).casefold() or text
        key = blake2b(clean.encode(), digest_size=8).hexdigest()
        thread = item.get("_thread")
        if thread:
            link(key, "t" + thread)
        buckets[key].append((text, target, item["validation"]))
    held = {find(key) for key, items in buckets.items() if any(x[2] for x in items)}
    output = [[], [], [], []]
    dropped = Counter()
    for key, items in sorted(buckets.items()):
        root = find(key)
        if len({x[1] for x in items}) != 1:
            dropped["conflicting"] += len(items)
            continue
        group = 3 if root in held else [0, 0, 0, 1, 2][int(root, 16) % 5]
        eligible = [i for i in items if group != 3 or i[2]]
        dropped["held_out"] += len(items) - len(eligible)
        if not eligible:
            continue
        text, target, _ = min(eligible)
        dropped["duplicate"] += len(eligible) - 1
        output[group].append((text, target))
    return output, dict(dropped)


def paired_projections(base, blind, fold, gated):
    """用相同盲测分母对照原向量原型、折叠分类头和训练投影头。缺模型时不补零。"""
    import numpy as np

    if not base or not blind or fold is None or gated is None:
        return None
    labels = sorted({name for _, name, _ in base})
    centers = np.stack([np.mean([v for _, k, v in base if k == name], axis=0) for name in labels])
    centers /= np.maximum(np.linalg.norm(centers, axis=1, keepdims=True), 1e-9)
    counts = dict(raw=0, fold=0, gated=0)
    for text, name, vec in blind:
        counts["raw"] += int(labels[int(np.argmax(centers @ vec))] == name)
        for key, model in (("fold", fold), ("gated", gated)):
            scores = neural(text, vec, model)
            counts[key] += int(max(scores, key=scores.get) == name)
    return dict(n=len(blind), **counts)


def frozen_digest(net, rank, prototypes):
    """只返回当前拟合产物的摘要，用于区分同一批样本产生的不同权重。"""
    import numpy as np

    stamp = blake2b(digest_size=32)

    def add(x):
        if isinstance(x, dict):
            for key in sorted(x):
                add(key)
                add(x[key])
        elif isinstance(x, (tuple, list)) and x and not isinstance(x[0], (int, float)):
            for part in x:
                add(part)
        elif isinstance(x, str) or x is None:
            stamp.update(repr(x).encode())
        else:
            a = np.asarray(x, dtype="<f8")
            stamp.update(str(a.shape).encode())
            stamp.update(a.tobytes())

    add(net)
    add(rank or PRIOR)
    add(prototypes)
    return stamp.hexdigest()


def evaluate(agents, rows, probe="", *, freeze=None):
    """在内存中比较实验模型。无盲测数据时只报告缺口，不能据此晋升。"""
    import numpy as np

    available = {a.id + "/" + s for a in agents for s in a.skills}
    root = candidate_dir() if freeze is not None else experiment_dir()
    groups, dropped = partitions(rows, available)
    partitions_encoded = [[], [], [], []]
    for group, items in enumerate(groups):
        for q, name in items:
            vec = embedder.encode(q, root=root)
            if not vec:
                return {"reason": "本机语义模型尚未就绪", "available": False}
            partitions_encoded[group].append((q, name, vec))
    base, training, calibration, blind = partitions_encoded
    use_gate = freeze is not None or os.getenv("SC_ROUTER_EXPERIMENT_GATED") == "1"
    fold = head(base)
    gated = projection.train(base) if use_gate else None
    net = gated if use_gate else fold
    ablation = paired_projections(base, blind, fold, gated)
    prototypes = defaultdict(list)
    for label in {r[1] for r in base}:
        center = np.mean([v for _, k, v in base if k == label], axis=0)
        prototypes[label].append((center / (np.linalg.norm(center) + 1e-9)).tolist())

    def predict(row, rank=None, cal=None, *, include_scores=False):
        return compare(agents, row[0], examples=prototypes, model=net, rank=rank, cal=cal, encoded=row[2], include_scores=include_scores, root=root)

    fusion = []
    for row in training:
        pairs = compare(agents, row[0], examples=prototypes, model=net, encoded=row[2], training_target=row[1], root=root)
        fusion.extend(pairs or [])
    rank = fit(fusion) if len(training) >= 20 else None
    calibrated = [(r, predict(r, rank, include_scores=True)) for r in calibration]
    cal = fit([(p["calibration_input"], int(p["target"] == r[1])) for r, p in calibrated if p and p["calibration_input"]], False)
    truth = [p["all_scores"][r[1]] for r, p in calibrated if p and r[1] in p["all_scores"]]
    state = validation.conformal(truth if len(truth) == len(calibration) else [])
    if freeze is not None and net is not None and rank and state["available"]:
        # 只导出数值参数和标签。审批与激活在管理器的独立事务内完成。
        freeze.update(network={k: v.tolist() if hasattr(v, "tolist") else v for k, v in net.items()}, prototypes=dict(prototypes), rank=rank, state=state)
    preview = None
    if probe and state["available"]:
        # 试问只读取这次已冻结的候选集合，不进入拟合或校准样本。
        vector = embedder.encode(probe, root=root)
        outcome = predict((probe, "", vector), rank, cal, include_scores=True) if vector else None
        if outcome:
            members = validation.prediction_set(outcome["all_scores"], state)
            preview = dict(members=members, unknown=outcome["unknown"])
    cases = []
    initial = candidate = wins = losses = 0
    for row in blind:
        base_pick = compare(agents, row[0], encoded=row[2], root=root)
        pick = predict(row, rank, cal, include_scores=True)
        before = bool(base_pick and not base_pick["unknown"] and base_pick["target"] == row[1])
        after = bool(pick and not pick["unknown"] and pick["target"] == row[1])
        initial += before
        candidate += after
        wins += after and not before
        losses += before and not after
        if state["available"]:
            cases.append((row[1], validation.prediction_set(pick["all_scores"] if pick else {}, state)))
    return dict(
        available=bool(base),
        sizes=list(map(len, partitions_encoded)),
        dropped=dropped,
        ablation=ablation,
        preview=preview,
        model_stamp=frozen_digest(net, rank, prototypes),
        head=net is not None,
        projection="gated" if use_gate else "fold",
        ranker=rank is not None,
        calibrated=cal is not None,
        baseline=initial if blind else None,
        candidate=candidate if blind else None,
        paired=dict(wins=wins, losses=losses, delta_pp=100 * (wins - losses) / len(blind) if blind else None),
        conformal=state,
        sets=validation.summarize(cases),
        offline_only=True,
    )


async def shadow_summary(agents, text, choice, locked, previous):
    """仅记录与正式技能是否一致和本地耗时。没有可见候选时不记录。"""
    if os.getenv("SC_ROUTER_EXPERIMENT_SHADOW") != "1":
        return None
    import asyncio
    from time import perf_counter

    permitted = [a for a in agents if a.app == choice.app and (not locked or a.id == locked)]
    if not any(a.id == choice.agent and choice.skill in a.skills for a in permitted):
        return None
    previous = previous or {}
    prior = previous.get("agent", "") + "/" + previous.get("skill", "") if previous.get("app") == choice.app else ""
    start = perf_counter()
    try:
        async with asyncio.timeout(1.5):
            outcome = await asyncio.to_thread(compare, permitted, text, previous=prior)
    except (TimeoutError, ValueError, ImportError, RuntimeError):
        return None
    if not outcome:
        return None
    return dict(policy="eight-prior-v2", same=outcome["target"] == choice.agent + "/" + choice.skill, unknown=outcome["unknown"], ms=round((perf_counter() - start) * 1000, 2))
