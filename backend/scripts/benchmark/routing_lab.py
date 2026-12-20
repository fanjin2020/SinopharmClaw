"""完全本地的中文模拟题实验。只输出合成问法和统计，不建立数据库连接，也不注册候选。"""

import argparse
import asyncio
import json
import math
from pathlib import Path
from time import perf_counter

from app.enterprise.router_v3 import ranker, routing
from app.gateway.dispatching import engine, manager

# 手写的留出题不参与模板扩充。各目标覆盖行政问法、口语和带限定的追问式表达。
DOMAINS = [
    (
        "hr",
        "人力资源",
        "staff",
        "员工编制人数、在岗结构与入离职分析",
        ["在职员工人数", "人员规模", "部门编制数量", "在岗人数", "入离职情况", "职工结构"],
        ["集团现在一共多少人在上班", "各部门还有多少空缺编制", "按学历看看我们的职工队伍", "今年有多少同事办理离职", "子公司人员净增加了多少", "查一查新员工的入职分布"],
    ),
    (
        "hr",
        "人力资源",
        "pay",
        "工资薪酬、人工成本、奖金与实发收入分析",
        ["基本工资", "人工成本", "年终奖金额", "绩效工资", "薪资总额", "实发收入"],
        ["今年养人花了多少钱", "奖金和工资一共发出去多少", "剔除派遣后的人均薪酬是多少", "社保扣完到手有多少", "研发团队的薪水涨了多少", "哪些单位人工费用超出预期"],
    ),
    (
        "finance",
        "财务核算",
        "budget",
        "费用预算占用、执行率及超支分析",
        ["费用预算执行率", "已用预算", "年度预算余额", "超支金额", "预算执行进度", "预算占用情况"],
        ["今年经费还能用多少", "哪些部门花钱超过了计划", "这笔费用占全年额度的几成", "按单位说说支出和预算的差额", "看看项目超预算风险", "剩下的预算能撑到年底吗"],
    ),
    (
        "finance",
        "财务核算",
        "ar",
        "应收账款、逾期客户、回款账龄与欠款分析",
        ["应收账款", "客户回款金额", "逾期欠款", "账龄分布", "回款率", "应收未收余额"],
        ["客户还有多少钱没付", "最近收回了多少货款", "哪些客户拖欠超过三个月", "销售款到账了几成", "列出应收款最长的账龄", "逾期款项比年初多了多少"],
    ),
    (
        "ops",
        "运营管理",
        "stock",
        "仓库库存周转、滞销积压与缺货预警",
        ["库存数量", "缺货商品", "周转天数", "库存余额", "积压商品数", "库龄情况"],
        ["哪些仓库的货压得最久", "存货够卖多少天", "有没有快断货的品种", "库存周转是不是慢了", "仓库还剩多少箱货", "超过半年没卖掉的产品有哪些"],
    ),
    (
        "ops",
        "运营管理",
        "orders",
        "销售订单、履约发货、签收与退单分析",
        ["销售订单数", "履约率", "未发货订单", "签收数量", "退单比例", "订单交付及时率"],
        ["上个月接了多少单", "还有哪些单子没发出去", "最近按时送到客户手里的比例", "发出的订单有多少被退回", "今天的订单签收了多少", "哪家公司的订单交付延迟最多"],
    ),
]


def directory():
    agents = {}
    for app, name, key, title, _, _ in DOMAINS:
        agent = agents.setdefault(app, engine.Agent(app, app, name, name, {}, reference=app))
        agent.skills[key] = title
    return list(agents.values())


def corpus():
    templates = ["请统计各公司{}", "今年的{}和去年有何不同", "给我一份按月汇总的{}报表", "华东区域的{}是多少", "整理本季度{}变化趋势", "帮忙分析一下集团的{}"]
    items = []
    for agent, _, skill, _, terms, blind in DOMAINS:
        for mode, questions in [(False, [pattern.format(term) for term in terms for pattern in templates]), (True, blind)]:
            for q in questions:
                items.append(dict(id=str(len(items) + 1), revision=1, question=q, approved=True, validation=mode, app_id=agent, agent_id=agent, skill=skill, intent="route"))
    return items


async def run():
    agents = directory()
    rows = corpus()
    cfg = manager.Policy(router_v3=True, train_gated=True)
    start = perf_counter()
    model, report = await asyncio.to_thread(manager.build, rows, agents, cfg)
    training = perf_counter() - start
    # 走与候选入库相同的 JSON 序列化，防止在内存中接受无法持久化的对象。
    weights = json.loads(json.dumps(model, allow_nan=False))
    results = []
    elapsed = []
    for row in rows:
        if not row["validation"]:
            continue
        begin = perf_counter()
        choice = await routing.select(row["question"], agents, cfg, weights)
        elapsed.append((perf_counter() - begin) * 1000)
        if choice.invalid_plan or choice.routing_tier != "bge":
            raise ValueError("本次题库未走预期的 BGE 调度分支，请检查编码器和路由版本。")
        results.append(
            dict(
                question=row["question"],
                expected_app=row["app_id"],
                expected_agent=row["agent_id"],
                expected=row["skill"],
                actual=choice.skill,
                actual_app=choice.app,
                actual_agent=choice.agent,
                state=choice.state,
                choices=choice.options,
                correct=choice.skill == row["skill"] and choice.agent == row["agent_id"] and choice.app == row["app_id"],
            )
        )
    if report["validation"]["correct"] != sum(r["correct"] for r in results):
        raise ValueError("版本验证摘要与逐题回放不一致")
    groups = {}
    for app in sorted({r["expected_app"] for r in results}):
        group = [r for r in results if r["expected_app"] == app]
        groups[app] = dict(
            total=len(group),
            direct_correct=sum(r["correct"] for r in group),
            wrong_selection=sum(bool(r["actual"]) and not r["correct"] for r in group),
            ask_with_choices=sum(bool(r["choices"]) for r in group),
            empty=sum(not r["choices"] and not r["actual"] for r in group),
        )
    return dict(
        synthetic=True,
        production=False,
        encoder=ranker.encoder_stamp(),
        train_seconds=round(training, 3),
        by_app=groups,
        split=report["projection"]["sizes"],
        threshold=cfg.threshold,
        margin=cfg.margin,
        conformal=report["projection"]["conformal"],
        ablation=report["projection"]["ablation"],
        sets=report["projection"]["sets"],
        count=len(results),
        correct=sum(r["correct"] for r in results),
        wrong_selection=sum(bool(r["actual"]) and not r["correct"] for r in results),
        needs_review=sum(not r["actual"] for r in results),
        p95_ms=round(sorted(elapsed)[math.ceil(0.95 * len(elapsed)) - 1], 2),
        results=results,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    report = asyncio.run(run())
    (args.out / "simulation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    (args.out / "corpus.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in corpus()), encoding="utf8")
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
