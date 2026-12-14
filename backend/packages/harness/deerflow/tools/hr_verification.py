"""限定在当前轮核验统计数字，优先展示经授权工具返回的合计。"""

import json
import re

from langchain.agents.middleware.types import ModelCallResult, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage

from deerflow.utils.messages import is_real_user_message

STAT_TOTAL_LABELS = {"headcount": "总人数", "hires": "入职人数", "departures": "离职人数"}


def current_statistics(messages) -> dict | None:
    """取本轮可核对的统计汇总。多种不同统计口径交给模型分别说明。"""
    result = None
    for message in reversed(messages):
        if is_real_user_message(message):
            break
        if not isinstance(message, ToolMessage) or message.name != "query_hr_database":
            continue
        if message.status == "error" or not isinstance(message.content, str):
            return None
        try:
            data = json.loads(message.content)
        except ValueError:
            return None
        if not isinstance(data, dict) or "error" in data:
            return None
        summary = data.get("summary")
        if not isinstance(summary, dict) or not summary or any(key not in STAT_TOTAL_LABELS or type(value) is not int for key, value in summary.items()):
            # 最后一次查询可能已改查人员明细，不能再用前面的汇总替换本轮答复。
            if result is None:
                return None
            continue
        if result is not None and result != data:
            return None
        result = data
    return result


def _tabular_statistics(data: dict) -> str:
    """在汇总引用不准确时直接展示数据库结果。"""
    if data.get("as_of"):
        period = f"统计日 {data['as_of']}"
        if data.get("population"):
            period += f"，口径为{data['population']}"
    elif data.get("start_date") and data.get("end_date"):
        period = f"统计期间 {data['start_date']} 至 {data['end_date']}"
    else:
        period = "当前查询结果"

    totals = " · ".join(f"{STAT_TOTAL_LABELS[key]} **{value:,}** 人" for key, value in data["summary"].items())
    sections = [period, totals]
    rows = data.get("rows", [])
    if rows:
        columns = list(rows[0])
        labels = {**data.get("group_labels", {}), **STAT_TOTAL_LABELS, "headcount": "人数"}
        headings = "| " + " | ".join(labels.get(key, key) for key in columns) + " |"
        divider = "| " + " | ".join("---" for _ in columns) + " |"

        def cell(value) -> str:
            if value is None:
                return "未填报"
            if type(value) is int:
                return f"{value:,}"
            return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")

        lines = ["| " + " | ".join(cell(row.get(key)) for key in columns) + " |" for row in rows]
        sections.append("\n".join((headings, divider, *lines)))
    if data.get("total", 0) > len(rows):
        sections.append(f"本页展示 {len(rows)} 组，共 {data['total']} 组。")
    return "\n\n".join(sections)


def verify_statistics(response: ModelCallResult, data: dict | None) -> ModelCallResult:
    if data is None or not isinstance(response, ModelResponse) or not response.result:
        return response
    final = response.result[-1]
    if not isinstance(final, AIMessage) or final.tool_calls or final.invalid_tool_calls:
        return response

    answer = re.sub(r"(?<=\d)[,，](?=\d{3}(?!\d))", "", final.text.replace("*", ""))
    # 分别核对指标与数值，避免入职和离职数字互换后仍通过校验。
    labels = {"headcount": "总人数|人数合计|合计人数", "hires": "入职(?:人数)?", "departures": "离职(?:人数)?"}
    for key, value in data["summary"].items():
        claims = re.findall(rf"(?:{labels[key]})\s*(?:为|是|[：:])?\s*(\d{{1,18}})(?![\d.万亿])", answer)
        if not claims and "profile" in data:
            # 图表与汇总直接取自本轮结果，保留模型的管理分析并补足总数。
            corrected = final.model_copy(update={"content": f"总人数 {value:,} 人。\n\n" + final.text})
            return ModelResponse(result=[*response.result[:-1], corrected], structured_response=response.structured_response)
        if not claims or any(int(claim) != value for claim in claims):
            break
    else:
        return response

    corrected = final.model_copy(update={"content": _tabular_statistics(data)})
    return ModelResponse(result=[*response.result[:-1], corrected], structured_response=response.structured_response)
