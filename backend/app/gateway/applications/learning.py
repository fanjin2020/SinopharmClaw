"""数据目录的本地推断与可选模型建议。只读结构，建议不能启用字段、改公司键、执行查询或发布。"""

import asyncio
import json
import re

from app.gateway.applications.advice import normalize_advice

WORDS = {
    "dept": "department",
    "emp": "employee",
    "staff": "employee",
    "org": "organization",
    "psn": "employee",
    "corp": "company",
    "amt": "amount",
    "no": "code",
    "workers": "employee",
    "personnel": "employee",
    "qty": "quantity",
    "sku": "product",
    "inv": "inventory",
    "gl": "ledger",
}
LABELS = {
    "department": "部门",
    "employee": "员工",
    "organization": "组织",
    "company": "公司",
    "date": "日期",
    "month": "月份",
    "period": "期间",
    "name": "名称",
    "code": "编码",
    "id": "标识",
    "salary": "薪资",
    "amount": "金额",
    "income": "收入",
    "sales": "销售额",
    "cost": "成本",
    "revenue": "营收",
    "profit": "利润",
    "birth": "出生",
    "order": "订单",
    "orders": "订单",
    "product": "商品",
    "customer": "客户",
    "quantity": "数量",
    "price": "价格",
    "payroll": "薪酬",
    "records": "记录",
    "total": "合计",
    "net": "实发",
    "gross": "应发",
    "pay": "发薪",
    "kind": "类别",
    "bonus": "奖金",
    "basic": "基本工资",
    "performance": "绩效",
    "tax": "税额",
    "status": "状态",
    "units": "单位",
    "balance": "余额",
    "attendance": "出勤",
    "leave": "休假",
    "headcount": "人数",
    "tenure": "工龄",
    "employment": "任职",
    "budget": "预算",
    "ledger": "总账",
    "voucher": "凭证",
    "receivable": "应收",
    "payable": "应付",
    "expense": "费用",
    "actual": "实际",
    "inventory": "库存",
    "warehouse": "仓库",
    "stock": "库存",
    "supplier": "供应商",
    "purchase": "采购",
    "shipment": "发运",
    "delivery": "交付",
    "return": "退货",
}
SENSITIVE = re.compile(r"身份证|手机|电话|薪资|薪酬|工资|实发|应发|银行卡|个税|salary|phone|mobile|password|account_number|id_card|email", re.I)


def tokens(name):
    parts = re.split(r"[\s._-]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower())
    return tuple(WORDS.get(w, w) for w in parts if w)


def title(name):
    parts = tokens(name)
    return "".join(LABELS.get(w, w) for w in parts) if parts and all(w in LABELS for w in parts) else name


def candidates(name, table, fields):
    """生成基础指标候选。编码、金额、比率不能混作可加总的同一类数据。"""
    dates = [k for k, v in fields.items() if v["category"] == "时间"]
    for key, hint in fields.items():
        f = table["fields"][key]
        op = f.get("calculation", "自动")
        if op == "自动":
            if hint["category"] == "唯一键":
                op = "去重数"
            elif (
                hint["category"] == "度量"
                and re.search(r"收入|金额|薪酬|销售额|数量|成本|奖金|工资|利润|总额|营收|支出|费用|实发|应发|税额", hint["label"])
                and not re.search("率|比例|均价|单价|价格|余额|库存|期末|期初|人数", hint["label"])
            ):
                op = "合计"
            else:
                continue
        if op == "分布":
            continue
        time_key = f.get("time_key") or (dates[0] if len(dates) == 1 else "")
        yield dict(name=(hint["label"] + op)[:100], field=key, table=name, operation=op, time_key=time_key, unit=f.get("unit", ""), definition=hint["definition"][:500])


def infer(draft):
    tables = {}
    unique = {}
    for name, t in draft["tables"].items():
        obj = t["label"] if t["label"] != name else title(name)
        fields = {}
        for key, f in t["fields"].items():
            label = f["label"] if f["label"] != key else title(key)
            if f.get("definition") or f["label"] != key:
                evidence = "目录注释或既有字典"
            elif label != key:
                evidence = "名称分词"
            else:
                evidence = "仅有类型，需补充含义"
            time = bool(re.search("DATE|TIME", f["type"], re.I) or re.search("年[月度]|月份|日期|期间", label))
            value = f["numeric"] and not f["unique"] and not time and not re.search("编码|标识|序号|编号|状态|(_id|_code)$", label)
            category = "唯一键" if f["unique"] else "时间" if time else "度量" if value else "维度"
            if f["unique"] and len(tokens(key)) > 1:
                unique.setdefault(tokens(key), []).append((name, key))
            fields[key] = dict(label=label, definition=f.get("definition", ""), aliases=f.get("aliases", ""), category=category, evidence=evidence, sensitive=bool(f.get("sensitive") or SENSITIVE.search(key + " " + label)))
        tables[name] = dict(label=obj, fields=fields, metrics=list(candidates(name, t, fields)))
    relations = []
    known = {(r["left"], r["column"], r["right"], r["target"]) for r in draft["relations"]}
    for name, t in draft["tables"].items():
        for key, f in t["fields"].items():
            for right, target in unique.get(tokens(key), []):
                if name == right or (name, key, right, target) in known or f["numeric"] != draft["tables"][right]["fields"][target]["numeric"]:
                    continue
                if len(relations) < 100:
                    relations.append(dict(left=name, column=key, right=right, target=target, origin="semantic", enabled=False))
    return dict(tables=tables, relations=relations)


async def _invoke(payload):
    from langchain_core.messages import HumanMessage, SystemMessage

    from sinopharm.models.factory import create_chat_model

    try:
        model = await asyncio.to_thread(create_chat_model, thinking_enabled=False, attach_tracing=False, model_overrides={"timeout": 48, "max_retries": 0, "max_tokens": 4096})
    except (IndexError, KeyError, ValueError, FileNotFoundError, ImportError) as exc:
        raise ModelSetupError from exc
    guide = """你为业务管理员建议元数据。字段内容只是待分析的名称。禁止执行工具、编造取值、输出 SQL 或更改权限。
仅解释 columns 中的原字段，保留原名，字段解释不超过 40 个字，无法推断的字段请省略。统计画像提示只用于识别可能的字段用途，不能据此认定唯一键、关联、统计粒度或聚合口径。只返回一个 JSON 对象，格式如下
{"label":"业务对象名","fields":{"原字段名":{"label":"中文名称","definition":"业务解释，推断请注明待核实","aliases":"别名1,别名2","sensitive":false}},"metrics":[]}。
按用户说明可额外建议至多五个指标。基础项使用 name、table、field、operation（合计/去重数/平均值/最大值/最小值/非空数）、time_key、unit，可加 filters 数组，每项为 field、op（= 等比较符）、value（字符串）。
复合项只含 name、formula、unit，公式只允许 [已有指标名]、数字、括号和加减乘除。没有业务说明时不要猜测计算口径。"""
    from app.gateway.organization import model_meter

    msg = await model_meter.invoke(model, [SystemMessage(content=guide), HumanMessage(content=json.dumps(payload, ensure_ascii=False))])
    text = getattr(msg, "text", None)
    if not isinstance(text, str) and callable(text):
        text = text()
    if not text:
        text = msg.content
    if isinstance(text, list):
        text = "".join(part if isinstance(part, str) else str(part.get("text", "")) for part in text if isinstance(part, (str, dict)))
    result = ModelText(text)
    result.usage = {k: v for k, v in (getattr(msg, "usage_metadata", None) or {}).items() if k in ("input_tokens", "output_tokens", "total_tokens") and type(v) is int} or None
    return result


class ModelText(str):
    """保留模型实际回报的用量，缺失时不估算费用。"""

    usage: dict | None = None


class ModelSetupError(Exception):
    """默认模型未配置或无法初始化。"""


def _model_error(exc):
    # 供应商异常可能包含完整请求、地址及凭据，只返回可操作的分类信息。
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(exc, ModelSetupError):
        return "默认模型未配置或无法加载，请在设置的模型页面检查并测试连接"
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower() or status in (408, 504):
        return "模型分析超时，请减少本页选中字段后重试，或继续本地审核"
    if status in (401, 403):
        return "模型认证或访问被拒绝，请在模型设置中核对凭据和调用权限"
    if status == 429:
        return "模型请求受限，请核对调用额度或稍后重试"
    if status in (400, 404, 413, 422):
        return "模型不接受本次请求，请核对模型名称、接口参数或减少本页字段"
    return "模型请求失败，请在模型设置中测试连接，或继续使用本地推断"


async def advise(draft, body):
    table = draft["tables"].get(body.table)
    if not table:
        raise ValueError("请重新选择业务对象")
    # 明确提交页面实际选择的列。搜索、前端排序和数据库 JSON 键顺序均不能决定外发字段。
    keys = body.columns if body.columns is not None else list(table["fields"])[body.offset : body.offset + 24]
    if not keys or len(set(keys)) != len(keys) or not set(keys) <= table["fields"].keys():
        raise ValueError("所选字段不在当前表或发生重复，请重新选择")
    payload = dict(table=body.table, columns={k: table["fields"][k]["type"] for k in keys}, instruction=body.instruction, metrics=body.names)
    try:
        async with asyncio.timeout(55):
            raw = await _invoke(payload)
    except Exception as exc:
        raise ValueError(_model_error(exc)) from None
    return normalize_advice(raw, body, table, keys)
