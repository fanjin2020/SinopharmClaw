"""验证草稿隔离、模型建议的信任范围和人力跨表指标的实际结果。"""

from decimal import Decimal

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
import test_semantic_analysis as business

from app.gateway.applications import learning, runtime, service
from app.gateway.applications.contracts import Advice, Inspection, Knowledge, Source, Trial
from deerflow.persistence.organization.business import user_business_roles
from deerflow.persistence.organization.payroll import payroll_records, simulate_salary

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
async def test_hr_employee_snapshots_bonus_and_salary_permissions(hr_data):
    users, _, sf = await fixtures.setup(hr_data)
    admin, other = users["admin"], users["branch"]
    aid = "hr"
    sid = (await service.save_source(aid, Source(name="薪资统计", kind="database", connection="system-hr")))["id"]
    async with sf.begin() as db:
        await db.execute(user_business_roles.insert().values(user_id=admin, role_id="payroll"))
        rid = await db.scalar(sa.text("select record_id from personnel_records where psncode='A'"))
        slips = list(simulate_salary(rid, "专员"))
        await db.execute(payroll_records.insert(), [dict(zip(payroll_records.c.keys(), s, strict=True)) for s in slips])
        # 一月已发工资的老员工九月离职。按单据任职归属入账，不能因当前无效从历史薪酬中消失。
        left = await db.scalar(sa.text("select record_id from personnel_records where psncode='E' and effstatus='有效'"))
        earlier = next(iter(simulate_salary(left, "主管")))
        await db.execute(payroll_records.insert().values(**dict(zip(payroll_records.c.keys(), earlier, strict=True))))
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
            dict(**staff, name="期末在职人数", time_mode="期末在职"),
            dict(**staff, name="离职人数", time_mode="变动事件", filters=[dict(field="trnsevent", value="4")]),
            dict(name="总应发", formula="[常规工资]+[年终奖合计]", unit="元"),
        ],
    )
    await service.publish(aid, sid, body)
    await fixtures.grant_resources(sf, aid, sid, [admin, other], ["payroll_records", "personnel_records"])
    assert "deny" in await runtime.dispatch(other, aid, "202612总应发", "data")

    async def ask(text):
        return (await runtime.dispatch(admin, aid, text, "data"))["answer"]

    actual = await ask("2026年12月总应发")
    assert f"{sum(s[9] for s in slips[-2:]) / 100:,.2f}".rstrip("0").rstrip(".") + "元" in actual
    assert "1人" in await ask("61003 2026年12月期末在职人数")
    assert "3人" in await ask("61003 2026年8月期末在职人数")
    assert "1人" in await ask("61003 2026年9月离职人数")
    expected = Decimal(slips[0][9] + earlier[9]) / 100
    assert f"{expected:,.2f}".rstrip("0").rstrip(".") + "元" in await ask("2026年1月常规工资")
