"""验证血缘仅查询所属来源，并识别字段与联合指标。"""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from test_intelligence_suite import hr_data as hr_fixture
from test_intelligence_suite import prepare

from app.gateway.applications import federation, glossary, lineage_view
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.studio import assets

hr_data = hr_fixture


@pytest.mark.asyncio
async def test_scoped_column_and_joint_lineage(hr_data, monkeypatch):
    uid, home, other, sid, sf, rule, _ = await prepare(hr_data, monkeypatch)
    page = await lineage_view.read(other, sid, "", "", 0, None)
    assert {"table": "rows", "column": "orders"} in page["fields"]
    direct = await lineage_view.read(other, sid, "rows", "orders", 0, page["revision"])
    assert any(row["label"] == "有效单量" and row["certainty"] == "确定" for row in direct["rows"])
    nodes = {node["id"]: node for node in direct["nodes"]}
    edge = next(edge for edge in direct["edges"] if nodes[edge["target"]]["label"] == "有效单量")
    assert edge["kind"] == "field_input"
    assert edge["certainty"] == "exact"
    assert nodes[edge["source"]]["kind"] == "field"
    assert nodes[edge["target"]]["destination"]["source"] == sid
    assert nodes[edge["target"]]["destination"]["app"] == other
    role = next(edge for edge in direct["edges"] if edge["kind"] == "role_impact")
    assert role["purposes"] == ["aggregate", "group"]
    assert nodes[role["target"]]["kind"] == "role"
    pending = await federation.save(home, rule)
    await federation.publish(home, pending["id"], pending["revision"])
    # 其他应用的联合指标不会在当前目录中泄漏。
    assert all(row["label"] != "每单营业额" for row in (await lineage_view.read(other, sid, "rows", "orders", 0, None))["rows"])
    own_sid = rule.parts[0].source_id
    columns = await lineage_view.read(home, own_sid, "", "", 0, None)
    for key in columns["fields"]:
        result = await lineage_view.read(home, own_sid, **key, offset=0, revision=None)
        if any(row["kind"] == "联合指标" and row["label"] == "每单营业额" for row in result["rows"]):
            break
    else:
        pytest.fail("没有定位到本应用联合指标依赖")
    with pytest.raises(HTTPException) as exc:
        await lineage_view.read(home, sid, "", "", 0, None)
    assert exc.value.status_code == 404

    term = await glossary.save(uid, glossary.Edit(domain="订单", name="有效单量", definition="经过业务审核的交易次数。"))
    published_term = await glossary.change(uid, term["id"], term["revision"], "publish")
    async with sf.begin() as db:
        row = await lineage_view.service.source_row(db, other, sid)
        published = row["published"]
        published["tables"]["rows"]["fields"]["orders"]["glossary_ref"] = {"term_id": term["id"], "version": published_term["revision"]}
        live = published["metrics"][0]
        published["metrics"] = [
            live,
            dict(name="折算单量", formula="[有效单量]*2"),
            dict(name="合计单量", formula="[有效单量]+[折算单量]"),
        ]
        draft = {
            **row["draft"],
            "metrics": [{**live, "unit": "笔"}],
            "editions": [{"version": 2, "metrics": published["metrics"]}, {"version": 1, "metrics": [{**live, "unit": "个"}]}],
        }
        await db.execute(app_sources.update().where(app_sources.c.id == sid).values(published=published, draft=draft))
    graph = await lineage_view.read(other, sid, "rows", "orders", 0, None)
    connected = {node["id"]: node["label"] for node in graph["nodes"]}
    assert {(connected[edge["source"]], connected[edge["target"]]) for edge in graph["edges"] if edge["kind"] == "formula_input"} == {
        ("有效单量", "折算单量"),
        ("有效单量", "合计单量"),
        ("折算单量", "合计单量"),
    }
    glossary_edge = next(edge for edge in graph["edges"] if edge["kind"] == "glossary_reference")
    assert glossary_edge["status"] == "有效"
    editions = [node for node in graph["nodes"] if node["kind"] == "metric"]
    assert {node["stage"] for node in editions} == {"historical", "published", "draft"}
    assert len({node["resource_id"] for node in editions}) == 1
    await glossary.change(uid, term["id"], published_term["revision"], "disable")
    refreshed = await lineage_view.read(other, sid, "rows", "orders", 0, None)
    historical_edge = next(edge for edge in refreshed["edges"] if edge["kind"] == "glossary_reference")
    assert historical_edge["source"] == glossary_edge["source"]
    assert historical_edge["version"] != glossary_edge["version"] and historical_edge["status"] == "待复核"


def test_graph_identity_versions_and_pagination():
    graph = lineage_view.DependencyGraph()
    left = graph.add("field", ["app", "source", "table", "column"], "1", "同名")
    right = graph.add("asset", ["app", "id-a"], "1", "同名")
    other = graph.add("asset", ["app", "id-b"], "1", "同名")
    history = graph.add("asset", ["app", "id-a"], "2", "改名")
    graph.connect(left, right, "source_asset", "possible")
    graph.connect(left, other, "source_asset", "possible")
    graph.connect(left, history, "source_asset", "possible")
    assert len({right.id, other.id, history.id}) == 3
    assert right.resource_id == history.resource_id != other.resource_id
    assert all(edge.certainty == "possible" for edge in graph.edges.values())
    assert len({edge.id for edge in graph.edges.values()}) == 2
    assert len({edge.version for edge in graph.edges.values()}) == 3


@pytest.mark.asyncio
async def test_versioned_page_rejects_downstream_changes(hr_data, monkeypatch):
    _, _, aid, sid, sf, _, _ = await prepare(hr_data, monkeypatch)
    identity = str(uuid4())
    async with sf.begin() as db:
        await db.execute(
            assets.insert(),
            [
                dict(
                    id=str(uuid4()),
                    app_id=aid,
                    asset_id=identity,
                    version=version,
                    definition={"name": "同名资产"},
                    mapping={"source_id": sid, "metric": "有效单量", "signature": "旧发布"},
                    signature="旧发布",
                    author="owner",
                    enabled=version != 1,
                )
                for version in (1, 2)
            ],
        )
    monkeypatch.setattr(lineage_view, "PAGE", 1)
    selected = {"aid": aid, "sid": sid, "table": "rows", "column": "orders", "revision": None}
    first = await lineage_view.read(**selected, offset=0)
    page = first
    versions_by_status = {}
    while page["next_offset"] is not None:
        page = await lineage_view.read(**selected, offset=page["next_offset"], snapshot=first["snapshot"])
        assert page["snapshot"] == first["snapshot"]
        edge = page["edges"][0]
        assert {edge["source"], edge["target"]} <= {node["id"] for node in page["nodes"]}
        if edge["kind"] == "source_asset":
            assert edge["certainty"] == "possible"
            versions_by_status[edge["status"]] = next(node for node in page["nodes"] if node["id"] == edge["target"])
    assert set(versions_by_status) == {"待复核", "已停用"}
    assert versions_by_status["已停用"]["resource_id"] == versions_by_status["待复核"]["resource_id"]
    assert versions_by_status["已停用"]["id"] != versions_by_status["待复核"]["id"]
    async with sf.begin() as db:
        await db.execute(assets.update().where(assets.c.app_id == aid, assets.c.asset_id == identity).values(enabled=False))
    with pytest.raises(HTTPException) as exc:
        await lineage_view.read(**selected, offset=1, snapshot=first["snapshot"])
    assert exc.value.status_code == 409
    async with sf.begin() as db:
        await db.execute(
            assets.insert(),
            [
                dict(
                    id=str(uuid4()), app_id=aid, asset_id=identity, version=version, definition={"name": "同名资产"}, mapping={"source_id": sid, "metric": "有效单量", "signature": "旧发布"}, signature="旧发布", author="owner", enabled=True
                )
                for version in range(3, 204)
            ],
        )
    monkeypatch.setattr(lineage_view, "PAGE", 40)
    limited = await lineage_view.read(**selected, offset=0)
    assert limited["truncated"] and len(limited["edges"]) == limited["next_offset"] == 40
    last_page = await lineage_view.read(**selected, offset=200, snapshot=limited["snapshot"])
    assert last_page["truncated"] and len(last_page["edges"]) == 2 and last_page["next_offset"] is None


@pytest.mark.asyncio
async def test_dirty_metric_cycle_has_warning_and_no_formula_edges(hr_data, monkeypatch):
    _, _, aid, sid, sf, _, _ = await prepare(hr_data, monkeypatch)
    async with sf.begin() as db:
        source = await lineage_view.service.source_row(db, aid, sid)
        pub = {**source["published"], "metrics": [dict(name="循环甲", formula="[循环乙]"), dict(name="循环乙", formula="[循环甲]")]}
        await db.execute(app_sources.update().where(app_sources.c.id == sid).values(published=pub))
    result = await lineage_view.read(aid, sid, "rows", "orders", 0, None)
    assert any("循环" in warning for warning in result["warnings"])
    assert all(edge["kind"] != "formula_input" for edge in result["edges"])
    assert any(edge["kind"] == "role_impact" for edge in result["edges"])
