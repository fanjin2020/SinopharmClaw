"""验证血缘仅查询所属来源，并识别字段与联合指标。"""

import pytest
from fastapi import HTTPException
from test_intelligence_suite import hr_data as hr_fixture
from test_intelligence_suite import prepare

from app.gateway.applications import federation, lineage_view

hr_data = hr_fixture


@pytest.mark.asyncio
async def test_scoped_column_and_joint_lineage(hr_data, monkeypatch):
    _, home, other, sid, _, rule, _ = await prepare(hr_data, monkeypatch)
    page = await lineage_view.read(other, sid, "", "", 0, None)
    assert {"table": "rows", "column": "orders"} in page["fields"]
    direct = await lineage_view.read(other, sid, "rows", "orders", 0, page["revision"])
    assert any(row["label"] == "有效单量" and row["certainty"] == "确定" for row in direct["rows"])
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
