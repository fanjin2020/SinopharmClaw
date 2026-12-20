"""瓶颈投影和门控残差。离线对照只保留当次参数，正式训练由管理器冻结为独立候选。"""


def _normalize(x):
    import numpy as np

    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)


def _forward(x, chars, model):
    import numpy as np

    pre = x @ model["projection"] + model["offset"]
    # 使用平滑双曲正切映射。按行归一化，避免把批内其他问题的特征带入推理。
    semantic = np.tanh(pre)
    u = np.concatenate([_normalize(semantic), chars], axis=1)
    residual = np.tanh(u @ model["residual"])
    gate = 1 / (1 + np.exp(-np.clip(u @ model["gate"] + model["bias"], -30, 30)))
    z = u + gate * residual
    return semantic, u, residual, gate, z, _normalize(z)


def train(rows, *, epochs=24):
    import numpy as np

    from .experimental import project

    labels = sorted(set(name for _, name, _ in rows))
    if len(labels) < 2 or len(rows) < max(20, len(labels) * 3):
        return None
    x = np.array([v for _, _, v in rows], dtype=float)
    if x.shape != (len(rows), 512) or not np.isfinite(x).all() or (np.linalg.norm(x, axis=1) == 0).any():
        return None
    y = np.asarray([labels.index(t) for _, t, _ in rows])
    if min(np.bincount(y)) < 3:
        return None
    chars = np.stack([project(q, v)[64:] for q, _, v in rows])
    rng = np.random.default_rng(20261220)
    model = dict(labels=labels, projection=rng.normal(0, 1 / 512**0.5, (512, 64)), offset=np.zeros(64), residual=np.zeros((96, 96)), gate=np.zeros((96, 96)), bias=np.zeros(96))

    def backward(grad, out, unit):
        return (grad - (grad * unit).sum(axis=1, keepdims=True) * unit) / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)

    def centers(z):
        return _normalize(np.stack([z[y == i].mean(axis=0) for i in range(len(labels))]))

    # 每轮按训练集重算原型，原型在本轮内固定。使用可见的全部其他类，不引入未审核负例。
    for _ in range(epochs):
        sem, u, h, gate, z, unit = _forward(x, chars, model)
        center = centers(unit)
        scores = 12 * (unit @ center.T)
        scores[np.arange(len(x)), y] -= 1.8
        dist = np.exp(scores - scores.max(axis=1, keepdims=True))
        dist /= dist.sum(axis=1, keepdims=True)
        dist[np.arange(len(x)), y] -= 1
        dz = backward(12 * dist @ center / len(x), z, unit)
        dg = dz * h * gate * (1 - gate)
        dh = dz * gate * (1 - h * h)
        du = dz + dh @ model["residual"].T + dg @ model["gate"].T
        dv = backward(du[:, :64], sem, u[:, :64]) * (1 - sem * sem)
        for name, grad in (("projection", x.T @ dv), ("gate", u.T @ dg), ("residual", u.T @ dh)):
            model[name] -= 0.03 * (grad + 0.02 * model[name])
        model["bias"] -= 0.03 * dg.sum(axis=0)
        model["offset"] -= 0.03 * dv.sum(axis=0)
    model["centers"] = centers(_forward(x, chars, model)[-1])
    return model


def predict(model, text, vector):
    import numpy as np

    from .experimental import project

    if not model or len(vector) != 512:
        return {}
    unit = _forward(np.asarray([vector]), project(text, vector)[None, 64:], model)[-1][0]
    return dict(zip(model["labels"], (model["centers"] @ unit).tolist(), strict=True))
