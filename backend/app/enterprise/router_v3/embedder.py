"""离线语义特征。仅加载运维配置的本地文件，编码器缺失时保留原字符模型。"""

import logging
import os
from functools import lru_cache
from itertools import batched
from pathlib import Path


def file_version(root):
    """模型文件替换后同时刷新会话和目录向量。调用方在工作线程中加载。"""
    if not root or not Path(root).is_absolute():
        return ()
    try:
        stats = [(Path(root) / name).stat() for name in ("model_int8.onnx", "tokenizer.json")]
        return tuple((s.st_size, s.st_mtime_ns) for s in stats)
    except OSError:
        return ()


@lru_cache(maxsize=2)
def _load(root, version):
    if not version:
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


def encode_many(texts, *, root=None):
    """动态批次按实际长度补齐。固定批大小的 ONNX 图使用声明的形状。"""
    root = os.getenv("SC_ROUTER_BGE_DIR", "") if root is None else root
    model = _load(root, file_version(root))
    if not model:
        return []
    tokenizer, session = model
    try:
        import numpy as np

        inputs = session.get_inputs()
        fixed = {item.shape[0] for item in inputs if isinstance(item.shape[0], int)}
        if len(fixed) > 1 or any(not 1 <= size <= 64 for size in fixed):
            raise ValueError("编码器批次形状不兼容")
        size = next(iter(fixed), 64)
        pad_id = tokenizer.token_to_id("[PAD]") or 0
        result = []
        for batch in batched(texts, size):
            tokens = tokenizer.encode_batch([text[:600] for text in batch])
            lengths = {item.shape[1] for item in inputs if isinstance(item.shape[1], int)}
            if len(lengths) > 1:
                raise ValueError("编码器输入长度不兼容")
            width = next(iter(lengths), max(len(t.ids) for t in tokens))
            feed = {
                "input_ids": (pad_id, [t.ids for t in tokens]),
                "attention_mask": (0, [t.attention_mask for t in tokens]),
                "token_type_ids": (0, [t.type_ids for t in tokens]),
            }
            count = size if fixed else len(tokens)
            tensors = {}
            for item in inputs:
                filler, rows = feed[item.name]
                values = np.full((count, width), filler, dtype=np.int64)
                for i, row in enumerate(rows):
                    values[i, : min(width, len(row))] = row[:width]
                tensors[item.name] = values
            vectors = session.run(None, tensors)[0]
            out = vectors[: len(tokens), 0] if vectors.ndim == 3 else vectors[: len(tokens)]
            if out.shape != (len(batch), 512) or not np.isfinite(out).all():
                raise ValueError("编码器返回向量无效")
            norms = np.linalg.norm(out, axis=1, keepdims=True)
            if (norms <= 0).any() or not np.isfinite(norms).all():
                raise ValueError("编码器返回零向量")
            result.extend((out / norms).tolist())
        return result
    except (ImportError, KeyError, ValueError, RuntimeError) as exc:
        logging.getLogger(__name__).warning("本地向量计算失败，类型=%s", type(exc).__name__)
    except Exception as exc:
        # ONNX Runtime 的不同版本通过原生绑定抛出不同的异常类。
        if type(exc).__module__.split(".")[0] != "onnxruntime":
            raise
        logging.getLogger(__name__).warning("本地向量计算失败，类型=%s", type(exc).__name__)
    return []


def encode(text, *, root=None):
    vectors = encode_many([text], root=root)
    return vectors[0] if vectors else []


def _description(root, text):
    return _cached_description(root, text, file_version(root))


@lru_cache(maxsize=1024)
def _cached_description(root, text, version):
    # 只缓存授权目录的公开说明，用户输入和账号权限不进进程缓存。
    return encode(text, root=root)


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
