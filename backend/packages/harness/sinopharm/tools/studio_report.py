"""工坊 Skill 的已披露证据说明。此处只排版，不推算、补值或读取来源。"""

STATES = {"pending": "待结账", "unavailable": "无可披露数据", "undefined": "不可计算"}


def state_label(cell):
    label = STATES[cell["state"]]
    if cell["state"] == "pending":
        label += "（" + (cell.get("pending_reason") or "本期关账尚未完成") + "）"
    return label


def period_label(cells):
    # 比较基期保留在指标说明中，报告期间仅取本轮已核验的主期间。
    periods = sorted({cell["period"] for cell in cells})
    if not periods:
        return ""
    return periods[0] if len(periods) == 1 else periods[0] + "至" + periods[-1]


def report_notes(cells, references):
    for cell in cells:
        if cell.get("evidence"):
            detail = f"派生证据 {cell['id']}　{cell['method']}　引用 " + "、".join(cell["evidence"])
            if cell["kind"] == "anomaly":
                detail += f"。同期间 {cell['sample_size']} 组，中位数 {cell['median']}，绝对中位差 {cell['mad']}，阈值 {cell['threshold']}。偏离仅供复核。"
            else:
                detail += f"。同期间全部可比公司净变化为 {cell['net']}。比例可能为负或超过 100%。"
            yield detail
        if cell.get("diagnostic_note"):
            yield f"{cell['id']}　{cell['diagnostic_note']}"
    for item in references:
        yield "制度依据　" + item["title"] + (f"　第 {item['page']} 页" if item.get("page") else "")
        if item.get("clause"):
            yield "条款定位　" + item["clause"]
            yield "触发待复核条件的证据　" + ("、".join(item["review"]) or "无可确认项") + "。仅复核可见数值，不判定合规性。"
