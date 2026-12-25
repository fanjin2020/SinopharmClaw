"""验证草稿隔离、模型建议的信任范围和人力跨表指标的实际结果。"""

from datetime import date
from decimal import Decimal

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
import test_semantic_analysis as business

from app.gateway.applications import learning, runtime, service
from app.gateway.applications.contracts import Advice, Inspection, Knowledge, Source, Trial
from sinopharm.persistence.organization.business import user_business_roles
from sinopharm.persistence.organization.payroll import payroll_records, simulate_salary

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_draft_inspection_isolated_from_approval_and_scan(hr_data):
    uid, aid, sid, sf, body = await business.prepare_app(hr_data)
    await fixtures.grant_resources(sf, aid, sid, [uid], ["personnel_records"])
    body.revision += 1
    inspection = Inspection(**body.model_dump(), samples={"营业额": "100", "成本额": "20"})
    inspection.metrics[0].definition = "新口径"
    result = await service.inspect_rules(aid, sid, inspection)
    assert result["checks"][-1]["status"] == "受影响"
    assert Decimal(result["checks"][-1]["value"]) == 80
    body.tables["personnel_records"].update(company_key="", enabled=False)
    await service.save_draft(aid, sid, body)
    next_draft = await service.learn(aid, sid)
    assert not next_draft["tables"]["personnel_records"]["enabled"]
    assert len(next_draft["editions"]) == 1
    trial = Trial(question="2026年毛利率", revision=next_draft["revision"])
    assert "75%" in (await runtime.trial(uid, aid, sid, trial))["answer"]
    body.revision = trial.revision
    with pytest.raises(ValueError):
        await service.publish(aid, sid, body)
    assert "75%" in (await runtime.dispatch(uid, aid, "2026年毛利率", "data"))["answer"]


@pytest.mark.asyncio
async def test_suggestions_exclude_credentials_and_unobserved_fields(monkeypatch):
    draft = {"tables": {"sales": {"label": "订单", "fields": {"amt": {"type": "INT", "label": "金额", "comment": "内部注释"}}, "secret": "private"}}}

    async def fake(payload):
        assert "private" not in str(payload) and "内部注释" not in str(payload)
        return '{"fields":{"amt":{"label":"订单金额","enabled":true,"company_key":"amt"},"extra":{"label":"其他"}},"metrics":[{"name":"销售额","field":"amt","table":"sales"}]}'

    monkeypatch.setattr(learning, "_invoke", fake)
    result = await learning.advise(draft, Advice(table="sales", revision=1))
    assert list(result["fields"]) == ["amt"]
    assert not set(result["fields"]["amt"]).intersection({"enabled", "company_key"})
    assert result["metrics"][0]["name"] == "销售额"


@pytest.mark.asyncio
async def test_hr_employee_snapshots_bonus_and_salary_permissions(hr_data, monkeypatch):
    users, _, sf = await fixtures.setup(hr_data)
    admin, other = users["admin"], users["branch"]
    aid = "hr"
    sid = (await service.save_source(aid, Source(name="薪资统计", kind="database", connection="system-hr")))["id"]
    async with sf.begin() as db:
        await db.execute(user_business_roles.insert().values(user_id=admin, role_id="payroll"))
        from sinopharm.persistence.organization.personnel import personnel_records

        history = dict((await db.execute(sa.select(personnel_records).where(personnel_records.c.psncode == "A"))).mappings().one())
        rid = history.pop("record_id")
        ids = [rid]
        for n in range(4):
            row = dict(history, psncode=f"PAY{n}", effstatus="无效", enddate=date(2026, 2, 1))
            inserted = await db.execute(personnel_records.insert().values(**row))
            ids.append(inserted.inserted_primary_key[0])
        # 一月工资按单据关联的历史任职与部门取数，即使该记录现在已离职。
        left = await db.scalar(sa.text("select record_id from personnel_records where psncode='E' and effstatus='有效'"))
        ids.append(left)
        amounts = []
        for record_id in ids:
            slips = list(simulate_salary(record_id, "专员"))
            january = list(slips[0])
            for col in (7, 9, 18):
                january[col] += 1
            amounts.append(january[9])
            future_bonus = list(slips[-1])
            future_bonus[1] = 202712
            future_regular = list(slips[-2])
            future_regular[1] = 202712
            sample = [january, slips[-2], slips[-1], future_regular] + ([future_bonus] if record_id == rid else [])
            await db.execute(payroll_records.insert(), [dict(zip(payroll_records.c.keys(), row, strict=True)) for row in sample])
        # 八月只有一位员工，必须抑制，即使存在更多月份的工资单。
        august = list(simulate_salary(rid, "专员"))[7]
        await db.execute(payroll_records.insert().values(**dict(zip(payroll_records.c.keys(), august, strict=True))))
    d = await service.learn(aid, sid)
    for tab, cols in {"payroll_records": ["gross", "pay_month", "pay_kind"], "personnel_records": ["begindate", "psncode", "trnsevent"]}.items():
        d["tables"][tab]["enabled"] = True
        for k in cols:
            d["tables"][tab]["fields"][k]["enabled"] = True
    for edge in d["relations"]:
        edge["enabled"] = edge["left"] == "payroll_records" and edge["column"] == "record_id"
    pay = dict(table="payroll_records", field="gross", time_key="pay_month", unit="元")
    staff = dict(table="personnel_records", field="psncode", operation="去重数", unit="人", time_key="begindate")
    body = Knowledge(
        **{k: d[k] for k in ("tables", "relations", "revision")},
        metrics=[
            dict(**pay, name="常规工资", filters=[dict(field="pay_kind", value="regular")]),
            dict(**pay, name="年终奖合计", filters=[dict(field="pay_kind", value="bonus")]),
            dict(**pay, name="应发金额", operation="合计"),
            dict(**pay, name="常规平均工资", operation="平均值", filters=[dict(field="pay_kind", value="regular")]),
            dict(**staff, name="期末在职人数", time_mode="期末在职"),
            dict(**staff, name="离职人数", time_mode="变动事件", filters=[dict(field="trnsevent", value="4")]),
            dict(name="总应发", formula="[常规工资]+[年终奖合计]", unit="元"),
        ],
    )
    await service.publish(aid, sid, body)
    await fixtures.grant_resources(sf, aid, sid, [admin, other], ["payroll_records", "personnel_records"])
    from sqlalchemy.dialects import postgresql

    from app.gateway.applications import analysis, metric_read, metrics, periods
    from sinopharm.tools.hr_database import HRDatabaseQuery, MetricRequest

    async def ask(month, name, who=admin, **options):
        return await metric_read.read(who, aid, MetricRequest(metrics=[name], period_start=month, period_end=month, **options))

    with pytest.raises(PermissionError):
        await ask(202612, "总应发", who=other, company_code="61003")
    with pytest.raises(ValueError):
        HRDatabaseQuery(action="payroll")
    real_graph = metrics.Graph
    built = []

    def counted_graph(items):
        built.append(items)
        return real_graph(items)

    with monkeypatch.context() as patch:
        patch.setattr(metrics, "Graph", counted_graph)
        sources = await metric_read.describe(admin, aid, source=sid)
    assert len(built) == 1
    assert "常规工资" in {m["name"] for row in sources["sources"] for m in row["metrics"]}
    # 敏感工资单元先校验完整法人范围，再检查聚合口径。
    with pytest.raises(PermissionError, match="完整法人"):
        await ask(202612, "总应发")
    actual = await ask(202612, "总应发", company_code="61003")
    assert actual["simulated"] and len(actual["values"]) == 1
    proof = actual["provenance"]
    assert proof["source_id"] == sid and proof["source_revision"] >= 1
    assert proof["metrics"][0]["name"] == "总应发"
    assert proof["request_batch"] in actual["values"][0]["id"]
    assert "secret" not in proof and "config" not in proof
    assert (await ask(202608, "常规工资", company_code="61003"))["error"]
    # 一笔低于阈值的奖金会隐藏包含它的工资总额，防止两个可见合计相减。
    assert (await ask(202712, "应发金额", company_code="61003"))["error"]
    assert (await ask(202712, "年终奖合计", company_code="61003"))["error"]
    expected = Decimal(sum(amounts)) / 100
    actual = await ask(202601, "常规工资", company_code="61003")
    assert Decimal(actual["values"][0]["value"]) == expected
    actual = await ask(202601, "常规平均工资", company_code="61003")
    assert Decimal(actual["values"][0]["value"]) == expected / len(amounts)
    # 编译 PostgreSQL 时也只在数据库里聚合整数分。
    async with sf() as db:
        row, plan, scope = await metric_read.select_plan(db, admin, aid, MetricRequest(metrics=["常规平均工资"], company_code="61003", period_start=202601, period_end=202601))
    metric = metrics.Graph(row["published"]["metrics"]).items["常规平均工资"]
    statement, cents = analysis.statement(row, metric, periods.Period(202601, 202602), plan.group, None, scope, None)
    pg = str(statement.compile(dialect=postgresql.dialect()))
    assert cents and "sum(payroll_records.gross)" in pg and "count(payroll_records.gross)" in pg and " / " not in pg
    assert (await ask(202612, "期末在职人数", company_code="61003"))["values"][0]["value"] == "1"
    assert (await ask(202608, "期末在职人数", company_code="61003"))["values"][0]["value"] == "3"
    assert (await ask(202609, "离职人数", company_code="61003"))["values"][0]["value"] == "1"
