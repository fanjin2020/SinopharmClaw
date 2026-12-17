"""离线语义特征。仅加载运维配置的本地文件，编码器缺失时保留原字符模型。"""

import logging
import math
import os
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _load(root):
    if not root or not Path(root).is_absolute():
        return None
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        tokenizer = Tokenizer.from_file(str(Path(root) / "tokenizer.json"))
        tokenizer.enable_truncation(max_length=128)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        session = ort.InferenceSession(str(Path(root) / "model_int8.onnx"), sess_options=options, providers=["CPUExecutionProvider"])
        return tokenizer, session
    except Exception as exc:
        logging.getLogger(__name__).warning("本地语义编码器不可用，沿用字符模型，类型=%s", type(exc).__name__)
        return None


def encode(text):
    model = _load(os.getenv("SC_ROUTER_BGE_DIR", ""))
    if not model:
        return []
    try:
        import numpy as np

        tokenizer, session = model
        ids = tokenizer.encode(text[:600])
        feed = {"input_ids": ids.ids, "attention_mask": ids.attention_mask, "token_type_ids": ids.type_ids}
        vector = session.run(None, {i.name: np.array([feed[i.name]], dtype=np.int64) for i in session.get_inputs()})[0]
        x = vector[0, 0] if vector.ndim == 3 else vector[0]
        norm = float(np.linalg.norm(x))
        if len(x) == 512 and math.isfinite(norm) and norm > 0:
            return (x / norm).tolist()
    except Exception as exc:
        logging.getLogger(__name__).warning("本地向量计算失败，类型=%s", type(exc).__name__)
    return []


@lru_cache(maxsize=1024)
def _description(root, text):
    # 只缓存授权目录的公开说明，用户输入和账号权限不进进程缓存。
    return encode(text)


def similarity(left, right):
    return sum(x * y for x, y in zip(left, right, strict=True)) if len(left) == len(right) == 512 else 0


def scores(text, agents):
    vector = encode(text)
    if not vector:
        return {}
    root = os.getenv("SC_ROUTER_BGE_DIR", "")
    result = {}
    for a in agents:
        for skill, desc in [("", a.description), *a.skills.items()]:
            key = a.id + ("/" + skill if skill else "")
            sim = similarity(vector, _description(root, f"{a.name} {skill} {desc}"))
            result[key] = max(0, min(1, (sim - 0.45) / 0.50))
    return result
