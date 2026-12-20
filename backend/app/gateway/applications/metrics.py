"""将业务员编写的口径解析为有界的四则运算和指标引用。没有代码执行或 SQL 文本入口。"""

import re
from decimal import Decimal, DecimalException, localcontext

from app.gateway.applications.contracts import Metric

OPERATORS = {"加上": "+", "加": "+", "减去": "-", "减": "-", "乘以": "*", "乘": "*", "除以": "/", "÷": "/", "×": "*", "（": "(", "）": ")", "＋": "+", "－": "-", "％": "%"}
PREC = {"+": 1, "-": 1, "*": 2, "/": 2}


def terms(metric):
    return [metric.name, *filter(None, re.split(r"[,，、;；\s]+", metric.aliases))]


def compile_formula(text, names):
    """优先匹配长名称，允许使用方括号消除同名歧义。输出逆波兰序列供十进制计算器执行。"""
    text = text.strip()
    if not any(text.startswith(n) for n in names):
        text = re.sub(r"^(?:用|将|计算|等于|=)\s*", "", text)
    operators = []
    result = []
    expected = True
    while text:
        if not expected:
            text = re.sub(r"^[，,]?\s*再(?=加|减|乘|除)", "", text)
        if len(result) + len(operators) > 80:
            raise ValueError("公式过长，请拆成多个指标")
        name = next((n for n in names if text.startswith(n)), None) if expected else None
        number = re.match(r"\d{1,12}(?:\.\d{1,8})?", text)
        if expected and (name or text.startswith("[")):
            if text.startswith("["):
                name, sep, text = text[1:].partition("]")
                if not sep or name not in names:
                    raise ValueError("公式中包含未知指标或缺少右方括号")
            else:
                text = text[len(name) :]
            result.append(("ref", name))
            expected = False
        elif expected and number:
            result.append(("num", Decimal(number[0])))
            text = text[number.end() :]
            expected = False
        else:
            token = next((k for k in OPERATORS if text.startswith(k)), text[0])
            text = text[len(token) :]
            op = OPERATORS.get(token, token)
            if op == "(" and expected:
                operators.append(op)
            elif op == ")" and not expected:
                while operators and operators[-1] != "(":
                    result.append(("op", operators.pop()))
                if not operators:
                    raise ValueError("公式括号不匹配")
                operators.pop()
            elif op in PREC and not expected:
                while operators and PREC.get(operators[-1], 0) >= PREC[op]:
                    result.append(("op", operators.pop()))
                operators.append(op)
                expected = True
            else:
                raise ValueError("公式仅支持已定义的指标、数字、括号和加减乘除")
        text = text.lstrip()
    if expected or "(" in operators or not any(k == "ref" for k, _ in result):
        raise ValueError("请检查公式括号、指标引用和运算符")
    return result + [("op", k) for k in reversed(operators)]


class Graph:
    """每次发布检查全部依赖，递归求值时同一基础指标只读取一次。"""

    def __init__(self, items):
        self.items = {}
        self.program = {}
        self.dependencies = {}
        self.lookup = {}
        for item in items:
            m = Metric.model_validate(item)
            if re.search(r"[\[\]\n\r]", m.name):
                raise ValueError("指标名称不能含方括号或换行")
            for term in terms(m):
                if term.casefold() in self.lookup:
                    raise ValueError("指标名称或别名重复，请修改后发布")
                self.lookup[term.casefold()] = m.name
            self.items[m.name] = m
        names = sorted(self.items, key=len, reverse=True)
        for name, m in self.items.items():
            if m.formula:
                if m.table or m.field or m.time_key or m.filters or m.time_mode != "自动":
                    raise ValueError("复合指标不能同时配置基础字段或筛选条件")
                expression = re.sub(r"^" + re.escape(name) + r"\s*(?:等于|=|＝)\s*", "", m.formula)
                self.program[name] = compile_formula(expression, names)
            elif not m.table or not m.field:
                raise ValueError("请指定基础指标的业务表和字段")
            self.dependencies[name] = list(dict.fromkeys(v for k, v in self.program.get(name, []) if k == "ref"))
        for name in names:
            self.leaves(name)

    def leaves(self, name):
        found = []
        visited = set()

        def visit(key, path):
            if key in path:
                raise ValueError("指标存在循环引用，请检查依赖关系")
            if len(path) > 16:
                raise ValueError("指标依赖最多支持 16 层")
            if key in visited:
                return
            visited.add(key)
            if key not in self.program:
                found.append(key)
            for child in self.dependencies[key]:
                visit(child, path | {key})

        visit(name, set())
        if len(found) > 24:
            raise ValueError("单次计算最多引用 24 个基础指标")
        return found

    def value(self, name, data):
        memo = {}

        def calc(key):
            if key not in self.program:
                return None if data.get(key) is None else Decimal(str(data[key]))
            if key in memo:
                return memo[key]
            stack = []
            for kind, token in self.program[key]:
                if kind == "num":
                    stack.append(token)
                elif kind == "ref":
                    v = calc(token)
                    if v is None:
                        return None
                    stack.append(v)
                else:
                    b, a = stack.pop(), stack.pop()
                    if token == "/" and not b:
                        return None
                    stack.append(a + b if token == "+" else a - b if token == "-" else a * b if token == "*" else a / b)
            memo[key] = stack[0]
            return stack[0]

        with localcontext() as context:
            context.prec = 38
            context.Emax = 80
            try:
                return calc(name)
            except DecimalException:
                return None


def validate(pub, items, system):
    """只接受已勾选的字段及合法的时间口径。人员历史、工资金额另受系统固定约束。"""
    from deerflow.persistence.organization.payroll import MONEY

    graph = Graph(items)
    for m in graph.items.values():
        if m.formula:
            continue
        table = pub["tables"].get(m.table, {})
        fields = table.get("fields", {})
        refs = [m.field, *(c.field for c in m.filters)]
        if m.time_key:
            refs.append(m.time_key)
        if not table.get("enabled") or not all(fields.get(key, {}).get("enabled") for key in refs):
            raise ValueError(f"指标“{m.name}”使用了未发布的表或字段")
        if m.operation in ("平均值", "合计", "最大值", "最小值") and not fields[m.field]["numeric"]:
            raise ValueError("金额、平均值与最值只能选择数值字段")
        for rule in m.filters:
            if fields[rule.field]["numeric"] and not re.fullmatch(r"-?\d{1,24}(?:\.\d{1,12})?", rule.value):
                raise ValueError("数值筛选条件必须填写有效数字")
        if m.time_key and m.time_mode == "日期" and fields[m.time_key]["numeric"]:
            raise ValueError("数值期间请使用年月模式，日期模式需使用日期或标准日期文本")
        if m.time_mode in ("期末在职", "期初在职", "变动事件"):
            if not system or m.table != "personnel_records" or m.time_key != "begindate" or m.field != "psncode" or m.operation != "去重数":
                raise ValueError("任职与异动指标需使用系统人员表、人员编码去重和记录开始日期")
        elif m.time_mode != "自动" and not m.time_key:
            raise ValueError("选择时间类型后请指定时间字段")
        if system and m.table == "payroll_records":
            from app.gateway.applications import catalog

            _, path = catalog.scope_path(pub["tables"], pub["relations"], m.table, m.route)
            if not path or catalog._edges(path[0]) != ("payroll_records", "record_id", "personnel_records", "record_id"):
                raise ValueError("工资单需经 record_id 关联人员任职记录")
            if m.field not in MONEY or m.time_key != "pay_month" or m.time_mode not in ("自动", "年月"):
                raise ValueError("薪酬指标需选择金额及工资月份")
            if m.operation not in ("合计", "平均值", "记录数", "非空数"):
                raise ValueError("薪酬指标不允许通过金额最值或去重数披露工资")
            if any(c.field != "pay_kind" or c.op != "=" or c.value not in ("regular", "bonus") for c in m.filters):
                raise ValueError("薪酬仅允许按常规工资或年终奖筛选")
    return [m.model_dump() for m in graph.items.values()]
