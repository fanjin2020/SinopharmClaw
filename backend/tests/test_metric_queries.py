"""外部库使用测试连接，其余步骤从真实元数据反射、授权、编译一直走到聊天答案。"""

from contextlib import asynccontextmanager

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures

from app.gateway.applications import catalog, runtime, service
from app.gateway.applications.contracts import Application, Knowledge, Source

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_dimension_join_company_consistency_and_comparison(hr_data, monkeypatch):
    users, _, sessions = await fixtures.setup(hr_data)
    uid = users["branch"]
    aid = (await service.save_app(Application(name="进销存", user_ids=[uid])))["id"]
    meta = sa.MetaData()
    shops = sa.Table("shops", meta, sa.Column("id", sa.Integer, primary_key=True), sa.Column("region", sa.String), sa.Column("company_code", sa.String))
    orders = sa.Table("orders", meta, sa.Column("shop_id", sa.Integer, sa.ForeignKey("shops.id")), sa.Column("amt", sa.Integer), sa.Column("ym", sa.Integer), sa.Column("company_code", sa.String), sa.Column("status", sa.String))
    async with sessions.begin() as db:
        await (await db.connection()).run_sync(meta.create_all)
        await db.execute(shops.insert(), [dict(id=i, region=region, company_code=code) for i, region, code in [(1, "北区", "61003"), (2, "南区", "61003"), (3, "不应出现", "61004")]])
        await db.execute(
            orders.insert(),
            [dict(shop_id=i, amt=a, ym=p, company_code="61003", status=state) for i, a, p, state in [(1, 100, 202501, "通过"), (1, 190, 202601, "通过"), (2, 16, 202601, "通过"), (2, 700, 202601, "作废"), (3, 999, 202601, "通过")]],
        )

    @asynccontextmanager
    async def source(row):
        async with sessions.begin() as db:
            yield await db.connection(), None

    monkeypatch.setattr(catalog, "connection", source)
    sid = (await service.save_source(aid, Source(name="订单库", kind="database", connection="mysql", host="example.invalid", database="demo", username="reader", secret="test", tables=["orders", "shops"])))["id"]
    d = await service.learn(aid, sid)
    for name, cols in {"shops": ["region"], "orders": ["amt", "ym", "status"]}.items():
        t = d["tables"][name]
        t["enabled"] = True
        for key in cols:
            t["fields"][key]["enabled"] = True
    d["tables"]["shops"]["fields"]["region"]["label"] = "大区"
    for edge in d["relations"]:
        edge["enabled"] = True
    m = dict(name="有效交易额", aliases="有效销售额", unit="元", table="orders", field="amt", time_key="ym", filters=[dict(field="status", value="通过")])
    await service.publish(aid, sid, Knowledge(**{k: d[k] for k in ("revision", "tables", "relations")}, metrics=[m]))
    await fixtures.grant_resources(sessions, aid, sid, [uid], ["orders", "shops"])

    async def ask(q):
        return (await runtime.dispatch(uid, aid, q, "data"))["answer"]

    answer = await ask("2026年1月按大区统计有效交易额同比")
    assert "北区" in answer and "90%" in answer and "南区" in answer
    assert "不应出现" not in answer and "999" not in answer and "700" not in answer
    assert "不允许跨期汇总" in await ask("2026年按大区统计有效销售额大于100元")
    threshold = await ask("2026年1月按大区统计有效销售额大于100元")
    assert "北区" in threshold and "南区" not in threshold
    assert "未使用全量" in await ask("2026年只看已付款有效交易额")
    from sinopharm.persistence.organization.role_scope import role_resources

    async with sessions.begin() as db:
        await db.execute(role_resources.delete().where(role_resources.c.source_id == sid, role_resources.c.table_key == "shops"))
    assert "deny" in await runtime.dispatch(uid, aid, "202601按大区有效交易额", "data")
