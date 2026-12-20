"""解析模型给出的元数据建议。单项错误只淘汰该项，审核权限和真实列以服务端目录为准。"""

import json
import re

from pydantic import ValidationError

from app.gateway.applications.contracts import Metric
from app.gateway.applications.metrics import compile_formula


def _extract(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("模型返回空内容，请检查模型是否支持文本输出")
    if len(raw) > 64000:
        raise ValueError("模型返回过长，请减少本页字段或缩短学习说明")
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I).strip()
    try:
        # 允许模型附带简短前言和代码围栏，不从破损的外层 JSON 提取局部对象。
        start = text.index("{")
        data, _ = json.JSONDecoder().raw_decode(text, start)
    except (ValueError, RecursionError):
        raise ValueError("模型未返回完整 JSON，可能已截断。请减少本页字段后重试") from None
    return data


def _field_items(data):
    if isinstance(data, dict):
        return data.items()
    if isinstance(data, list):
        return ((item.get("field") or item.get("key") or item.get("name"), item) for item in data if isinstance(item, dict))
    return []


def _field(item):
    if isinstance(item, str):
        item = {"label": item}
    if not isinstance(item, dict):
        return None
    item = dict(item)
    if isinstance(item.get("aliases"), list):
        item["aliases"] = ",".join(x.strip() for x in item["aliases"] if isinstance(x, str) and x.strip())
    hint = {k: item[k].strip()[:size] for k, size in (("label", 100), ("definition", 500), ("aliases", 300)) if isinstance(item.get(k), str)}
    if not hint.get("label"):
        return None
    return {**hint, "sensitive": item.get("sensitive") is True, "evidence": "模型推断，待核实"}


def _metric(item, body, table, keys):
    if not isinstance(item, dict):
        return None
    if not item.get("formula"):
        item = {"table": body.table, **item}
    try:
        m = Metric.model_validate(item)
        if m.formula:
            if m.table or m.field or m.time_key or m.filters:
                return None
            compile_formula(m.formula, sorted(body.names, key=len, reverse=True))
        else:
            if m.table != body.table or m.field not in keys or (m.time_key and m.time_key not in keys) or any(c.field not in keys for c in m.filters):
                return None
            if m.operation in ("平均值", "合计", "最大值", "最小值") and table["fields"][m.field].get("numeric") is False:
                return None
    except (ValidationError, ValueError):
        return None
    return m.model_dump()


def normalize_advice(raw, body, table, keys, *, core=()):
    data = _extract(raw)
    hints = {}
    for key, item in _field_items(data.get("fields")):
        if isinstance(key, str) and key in keys and (hint := _field(item)):
            hints[key] = hint
    proposals = []
    seen = {name.casefold() for name in body.names}
    items = data.get("metrics", [])
    if isinstance(items, list):
        for item in items[:20]:
            metric = _metric(item, body, table, [*keys, *core])
            if metric and not metric.get("formula") and metric.get("field") not in keys:
                continue
            if not metric or metric["name"].casefold() in seen:
                continue
            seen.add(metric["name"].casefold())
            proposals.append(metric)
            if len(proposals) == 5:
                break
    if not hints and not proposals:
        raise ValueError("模型没有返回本页可用的原字段名或指标，请核对选列与学习说明")
    warnings = []
    if len(hints) < len(keys):
        warnings.append(f"本次解释了 {len(hints)}/{len(keys)} 个字段，未返回的字段仍可手动填写。")
    if not isinstance(items, list) or len(items) > len(proposals):
        warnings.append("已略过重复、格式错误、引用范围外或超出数量限制的指标。")
    label = data.get("label")
    return dict(label=label.strip()[:100] if isinstance(label, str) and label.strip() else table["label"], fields=hints, metrics=proposals, warnings=warnings)
