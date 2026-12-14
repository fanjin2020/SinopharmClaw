"""离线对照实验。只用固定的合成问法，不读账号、聊天记录或业务连接。"""

import json
from argparse import ArgumentParser
from statistics import median, quantiles
from time import perf_counter

from app.gateway.dispatching import engine, starter


def fixture():
    person = "hr-organization-personnel-report-v3"
    pay = "payroll-report"
    income = "finance-revenue"
    expense = "finance-expense"
    catalog = [
        engine.Agent("people", "hr", "人力分析", "人员与组织、薪资统计", {person: "人力资源报告，人员结构与流动", pay: "薪酬报告，工资与奖金"}),
        engine.Agent("finance", "fin", "财务分析", "财务收支与经营分析", {income: "营业收入、销售额、营收增长", expense: "费用报销、差旅费、管理费用"}),
    ]
    labels = [("people", person), ("people", pay), ("finance", income), ("finance", expense)]
    train = [
        ["在册人数按分公司汇总", "月底在岗的员工有几个", "本月离职人数有多少", "各单位人员净增多少", "各部门有多少人"],
        ["上月到手的钱一共多少", "年终奖按部门汇总", "上个月发了多少工资", "每个人平均拿到多少钱", "今年发了多少奖金"],
        ["公司上月营业收入多少", "今年卖了多少钱", "各公司营收同比增长", "主营业务收入变化趋势", "各区域销售额排名"],
        ["报销总额按部门统计", "各单位出差花了多少钱", "管理费用比去年高吗", "本月差旅费总额", "按月分析办公开销"],
    ]
    test = [
        ["各公司员工人数是多少", "去年有多少人离职", "这季度人员净增多少", "咱们现在还有多少人在这儿上班"],
        ["各部门工资总额", "上季度发了多少奖金", "今年到手的钱比去年多吗", "扣完个税和社保大概能拿多少"],
        ["上半年营业收入", "上个月卖了多少钱", "各公司营收排名", "咱们靠卖货进账了多少"],
        ["各公司差旅费合计", "我们去年出差花了多少钱", "这个月办公开销多少", "员工垫付的车票一共报了多少"],
    ]
    examples = [dict(agent_id=a, skill=b, question=q) for (a, b), qs in zip(labels, train, strict=True) for q in qs]
    cases = [((a, b), q) for (a, b), qs in zip(labels, test, strict=True) for q in qs]
    assert {engine.clean(e["question"]) for e in examples}.isdisjoint(engine.clean(q) for _, q in cases)
    assert all(engine.clean(q) != engine.clean(t) for _, q in cases for qs in starter.EXAMPLES.values() for t in qs)

    for e in examples:
        e["app_id"] = next(a.app for a in catalog if a.id == e["agent_id"])
    return catalog, examples, cases


def compare(agents, examples, cases):
    summary = {}
    start = perf_counter()
    model = engine.train(examples)
    summary.update(train_ms=round((perf_counter() - start) * 1000, 2), bytes=len(json.dumps(model, separators=(",", ":")).encode()))
    engine.initial_model()
    for name, weights in [("builtin", None), ("centroid", engine.fit(examples)), ("hybrid", model)]:
        checks = [engine.route(q, agents, model=weights) for _, q in cases]
        errors = [dict(question=q, expected=target, actual=[r.agent, r.skill], state=r.state) for (target, q), r in zip(cases, checks, strict=True) if (r.agent, r.skill) != target or r.state != "skill"]
        summary[name] = dict(total=len(cases), correct=len(cases) - len(errors), deferred=sum(r.state != "skill" for r in checks), errors=errors)
    return summary


def load_test(agents, examples, cases, count):
    # 只扩充压力测试规模。编号不代表新的业务知识，不能据此估计泛化能力。
    rows = [dict(examples[i % len(examples)], question=f"区域{i}" + examples[i % len(examples)]["question"]) for i in range(count)]
    start = perf_counter()
    model = engine.train(rows)
    training = (perf_counter() - start) * 1000
    times = []
    for _, q in cases * 20:
        start = perf_counter()
        engine.route(q, agents, model=model)
        times.append((perf_counter() - start) * 1000)
    return dict(samples=count, bytes=len(json.dumps(model, separators=(",", ":")).encode()), train_ms=round(training, 2), p50_ms=round(median(times), 3), p95_ms=round(quantiles(times, n=100)[94], 3), requests=len(times))


if __name__ == "__main__":
    parser = ArgumentParser(description="使用已固定的问法复核调度模型")
    parser.add_argument("--load", type=int, default=0, help="可选的合成压测规模，最多一万条")
    size = parser.parse_args().load
    if not 0 <= size <= 10000:
        parser.error("压测数量应在 0 至 10000 之间")
    directory, samples, holdout = fixture()
    result = compare(directory, samples, holdout)
    signatures = {frozenset(engine.features(r["question"])) for r in samples}
    distinct = [(target, q) for target, q in holdout if frozenset(engine.features(q)) not in signatures]
    result["distinct"] = compare(directory, samples, distinct)
    if size:
        result["load"] = load_test(directory, samples, holdout, size)
    print(json.dumps(result, ensure_ascii=False, indent=2))
