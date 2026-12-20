"""从零训练字符分类网络。只依赖标准库，离线训练和在线打分共用同一套特征。"""

import math
import random
import re
from collections import Counter
from hashlib import blake2b
from unicodedata import normalize

ALGORITHM = "SC-Router 2"
WIDTH = 16
EPOCHS = 8
VOCABULARY = 16384
# 常见语气词和单位不单独作为业务证据，仍保留它们构成的短语。
STOP = frozenset("的了呢么是我有几多什把个这那一在也吗比都按从给少看上本下月年季度到去你请帮会能来为公司单位部门做和与")


def _tokens(text):
    chars = set()
    pairs = set(re.findall(r"(?<![a-z0-9])[a-z]{2,8}[-_]\d{1,4}(?!\d)", text.casefold()[:300]))
    for part in re.findall(r"[\u4e00-\u9fff]+|[a-z]+", normalize("NFKC", text).casefold()[:300]):
        chars.update(c for c in part if c not in STOP)
        pairs.update(part[i : i + 2] for i in range(len(part) - 1) if not all(c in STOP for c in part[i : i + 2]))
    # 限制每条问法的计算量。单字帮助识别口语改写，连续词组提供更强证据。
    return [(blake2b(k.encode(), digest_size=8).hexdigest(), w) for tokens, w in ((sorted(pairs)[:32], 1.0), (sorted(chars)[:20], 0.55)) for k in tokens]


def _hidden(inputs):
    result = [0.0] * WIDTH
    for vector, weight in inputs:
        for i, v in enumerate(vector):
            result[i] += weight * v
    return [math.tanh(x) for x in result]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def _inputs(tokens, vectors):
    parts = [(vectors[k], w) for k, w in tokens if k in vectors]
    norm = math.sqrt(sum(w * w for _, w in parts)) or 1
    return [(v, w / norm) for v, w in parts]


def train(rows, hard_negatives=None):
    """小批量负采样控制类别很多时的开销。只用训练集构造词表、隐层和输出权重。"""
    data = [(label, _tokens(text)) for label, text in rows]
    names = sorted({label for label, t in data if t})
    if len(names) < 2:
        return {}
    rng = random.Random(20261214)
    counts = Counter(k for _, t in data for k, _ in t)
    vectors = {k: [0.0] * WIDTH for k, _ in counts.most_common(VOCABULARY)}
    outputs = {name: [rng.uniform(-0.45, 0.45) for _ in range(WIDTH)] for name in names}
    index = {k: i for i, k in enumerate(names)}
    # 最多一半负类来自已审核的历史混淆对，其他负类继续随机抽取，保留未见类别的覆盖。
    hard = {index[k]: sorted({index[x] for x in others if x in index and x != k}) for k, others in (hard_negatives or {}).items() if k in index}
    encoded = [(index[k], _inputs(tokens, vectors)) for k, tokens in data if tokens]
    for epoch in range(EPOCHS):
        rng.shuffle(encoded)
        rate = 0.36 / (1 + epoch * 0.15)
        for target, inputs in encoded:
            if not inputs:
                continue
            hidden = _hidden(inputs)
            # 正类始终参与更新。负类按固定种子重采样，保证同一批数据可复算。
            if len(names) <= 5:
                subset = range(len(names))
            elif target not in hard:
                other = rng.sample(range(len(names) - 1), 4)
                subset = [target, *(i + (i >= target) for i in other)]
            else:
                similar = hard.get(target, [])
                subset = [target, *rng.sample(similar, min(2, len(similar)))]
                for other in rng.sample(range(len(names)), 5):
                    if other not in subset:
                        subset.append(other)
                    if len(subset) == 5:
                        break
            logits = [(i, _dot(hidden, outputs[names[i]])) for i in subset]
            peak = max(x for _, x in logits)
            denom = sum(math.exp(x - peak) for _, x in logits)
            grad = [0.0] * WIDTH
            for i, logit in logits:
                delta = rate * ((i == target) - math.exp(logit - peak) / denom)
                out = outputs[names[i]]
                for j, v in enumerate(hidden):
                    grad[j] += delta * out[j] * (1 - v * v)
                    out[j] += delta * v
            for vec, w in inputs:
                for j, g in enumerate(grad):
                    vec[j] += w * g

    def rounded(weights):
        return {k: [round(x, 6) for x in vector] for k, vector in weights.items()}

    return dict(vectors=rounded(vectors), outputs=rounded(outputs), width=WIDTH, epochs=EPOCHS)


def predict(net, text, allowed):
    """未见词、证据太少或类别已撤权时放弃推荐。分数是排序依据，不是正确概率。"""
    if not net or not allowed:
        return {}
    tokens = _tokens(text)
    inputs = _inputs(tokens, net["vectors"])
    mass = sum(w for k, w in tokens if k in net["vectors"])
    if mass < 1.55:
        return {}
    hidden = _hidden(inputs)
    coverage = min(1.0, 1.6 * mass / sum(w for _, w in tokens))
    matches = {}
    for label in allowed:
        out = net["outputs"].get(label)
        if out is None:
            continue
        # 不对剩余类别重新归一化，避免撤权后把最后一个类别的分数抬到满分。
        strength = _dot(hidden, out)
        if strength > 0:
            matches[label] = round(0.94 * math.sqrt(coverage) * math.tanh(strength), 6)
    return matches
