"""核验本轮数据与模型声明。无法证明时停止交付，不改写或代写回答。"""

import hashlib
import json
import logging
import re

from langchain.agents.middleware.types import ModelCallResult, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage

from sinopharm.tools.hr_routing import visible_text
from sinopharm.utils.messages import is_real_user_message

logger = logging.getLogger(__name__)
TOTALS = {"headcount": "总人数", "hires": "入职人数", "departures": "离职人数"}
FAILURE = "本次答复缺少可核验的查询依据或与统计结果不一致，已停止展示和导出。"
INVALID = {"invalid": True}


def blocked(reason: str) -> ModelResponse:
    """权限、能力和核验状态只供用户查看，不落为可导出的业务结果。"""
    return ModelResponse(result=[AIMessage(content=reason, additional_kwargs={"export_allowed": False, "delivery_blocked": True})])


def evidence_bundle(batches):
    """模型校验和下载使用同一份有序证据。多个查询的证据编号彼此独立。"""
    lines = [line for batch in batches for line in batch["evidence"]["lines"]]
    if len(batches) > 16 or len(lines) > 960 or len(set(lines)) != len(lines):
        return INVALID
    return {
        "evidence": {"lines": lines},
        "batches": batches,
        "export_allowed": all(batch.get("export_allowed") is True for batch in batches),
        "simulated": any(batch.get("simulated") is True for batch in batches),
    }


def current_statistics(messages) -> dict:
    """只认可本轮已完成的查询，拒绝以更早的成功结果掩盖最近的失败。"""
    selected = None
    batches = []
    metadata = False
    for message in reversed(messages):
        if is_real_user_message(message):
            break
        if not isinstance(message, ToolMessage) or message.name != "query_hr_database":
            continue
        try:
            data = json.loads(message.content) if isinstance(message.content, str) else None
        except (ValueError, RecursionError):
            return INVALID
        if message.status == "error" or not isinstance(data, dict) or "error" in data or not data:
            return INVALID
        if isinstance(data.get("evidence"), dict) and data["evidence"].get("lines"):
            batches.append(data)
            continue
        if "summary" not in data:
            # 元数据只用于制定下一次调用，不能证明业务数值。明细不冒充汇总。
            if selected is None:
                if "profile" in data:
                    return INVALID
                if data.get("fields") or data.get("sources"):
                    metadata = True
                    continue
                return {"unaggregated": True} if data.get("rows") or data.get("totals") else INVALID
            continue
        if selected is not None and selected != data:
            return INVALID
        selected = data
    return evidence_bundle(list(reversed(batches))) if batches else selected or ({"metadata_only": True} if metadata else INVALID)


def statistics_ref(data: dict, body: str) -> str:
    """绑定来源、时间、分组值和最终正文，散列只校验一致性，授权仍由网关复核。"""
    raw = json.dumps([data, body.strip()], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf8")).hexdigest()


def _facts(data):
    summary = data.get("summary")
    if not isinstance(summary, dict) or set(summary) not in ({"headcount"}, {"hires", "departures"}):
        return None
    if any(type(v) is not int or v < 0 for v in summary.values()):
        return None
    facts = {TOTALS[k]: v for k, v in summary.items()}
    if "profile" in data:
        snapshot = data["profile"]
        if not isinstance(snapshot, dict) or summary != {"headcount": snapshot.get("total")} or snapshot.get("as_of") != data.get("as_of"):
            return None
        groups = snapshot.get("groups")
        if not isinstance(groups, dict) or not groups:
            return None
        for key, rows in groups.items():
            if not isinstance(rows, list) or any(not isinstance(pair, (tuple, list)) or len(pair) != 2 or not isinstance(pair[0], str) or type(pair[1]) is not int or pair[1] <= 0 for pair in rows):
                return None
            if sum(n for _, n in rows) != snapshot["total"] or len(dict(rows)) != len(rows):
                return None
            # 各维度可能含相同标签，必须按维度核对，不能只查数字是否出现过。
            for label, value in rows:
                facts[f"{key}.{label}"] = value
                if key == "sex" and label in ("女", "男", "未填报"):
                    facts[label] = value
                    if label != "未填报":
                        facts[label + "性"] = value
    elif summary.keys() == {"headcount"}:
        for row in data.get("rows") or []:
            if not isinstance(row, dict) or type(row.get("headcount")) is not int:
                return None
            dimensions = [k for k in row if k != "headcount"]
            if len(dimensions) == 1:
                key = dimensions[0]
                label = f"{key}.{row[key]}"
                if label in facts:
                    return None
                facts[label] = row["headcount"]
    return facts


# 仅验证声明本身，绝不从问题提取数字来生成答复。不能识别单位或归属的数字不放行。
_CLAIM = re.compile(r"(?P<label>[^，,、。！？；;\n]{1,540}?)(?:为|是|[:：])?(?P<count>[0-9]{1,18})人")


def verified_body(body: str, data: dict) -> bool:
    if evidence := (data.get("evidence") or {}).get("lines"):
        return matches_metric_evidence(body, evidence) and (not data.get("simulated") or "模拟" in body)
    facts = _facts(data)
    if not facts:
        return False
    remaining = {TOTALS[key] for key in data["summary"]}
    plain = re.sub(r"(?<=[0-9]),(?=[0-9]{3}(?:,|人))", "", body.replace("*", "").replace(" ", ""))
    for part in re.split(r"[,，。！？、；;\n]", plain):
        if not part:
            continue
        match = _CLAIM.fullmatch(part.removeprefix("其中"))
        if match:
            label = match["label"]
            if facts.get(label) != int(match["count"]):
                return False
            remaining.discard(label)
        elif re.search(r"\d|[%％]|[零〇一二两三四五六七八九十百千万亿]+(?:名|人|元|成|倍)|百分之|总人数|入职人数|离职人数", part):
            return False
    return not remaining


def matches_metric_evidence(body: str, lines: list[str]) -> bool:
    """允许技能编写解释，金额等数字只能放在与本轮授权事实一致的证据行。"""
    expected = set(lines)
    used = set()
    for line in body.splitlines():
        text = line.strip()
        if text in expected:
            if text in used:
                return False
            used.add(text)
        elif re.search(r"[0-9%％]|[零〇一二两三四五六七八九十百千万亿]+(?:名|人|元|成|倍)|百分之", text):
            return False
    return bool(used)


def verify_statistics(response: ModelCallResult, data: dict | None) -> ModelCallResult:
    if data is None:
        return response
    if not isinstance(response, ModelResponse) or not response.result or not isinstance(response.result[-1], AIMessage):
        return blocked(FAILURE)
    final = response.result[-1]
    if final.tool_calls and not final.invalid_tool_calls:
        # 模型仍在申请工具时不向界面透传未经核验的中间草稿。
        return ModelResponse(result=[final.model_copy(update={"content": ""})])
    body = visible_text(final.content)
    if evidence := (data.get("evidence") or {}).get("lines"):
        if final.invalid_tool_calls or not matches_metric_evidence(body, evidence) or data.get("simulated") and "模拟" not in body:
            return blocked(FAILURE)
        kwargs = {"statistics_ref": statistics_ref(data, body), "export_allowed": data.get("export_allowed") is True}
        return ModelResponse(result=[AIMessage(id=final.id, content=body, additional_kwargs=kwargs)])
    if data.get("metadata_only") and not final.invalid_tool_calls and body and not re.search(r"\d", body):
        return ModelResponse(result=[AIMessage(id=final.id, content=body, additional_kwargs={"export_allowed": False})])
    if data.get("unaggregated") and body and not final.invalid_tool_calls:
        return response
    if final.invalid_tool_calls or not verified_body(body, data):
        logger.warning("统计交付核验未通过，类型=%s", "证据缺失" if data.get("invalid") else "声明不匹配")
        return blocked(FAILURE)
    meta = {"statistics_ref": statistics_ref(data, body), "has_profile": "profile" in data}
    logger.info("统计交付核验通过")
    return ModelResponse(result=[AIMessage(id=final.id, content=body, additional_kwargs=meta)])
