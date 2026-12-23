"""升级时保留既有工坊绑定，让实际计算口径变化重新进入审批。"""

from copy import deepcopy

from app.gateway.applications import federation, lineage
from app.gateway.organization.result_scope import digest


def test_glossary_annotation_does_not_change_existing_skill_signature():
    field = {"enabled": True, "type": "INTEGER", "numeric": True}
    metric = {
        "name": "月度交易数",
        "unit": "笔",
        "definition": "",
        "table": "ledger",
        "field": "quantity",
        "operation": "合计",
        "time_key": "month",
        "time_mode": "自动",
        "filters": [],
        "formula": "",
        "route": "",
    }
    dictionary = {
        "origin_version": "legacy-approved",
        "tables": {"ledger": {"enabled": True, "company_key": "company", "mode": "code", "fields": {"quantity": field, "month": field}}},
        "relations": [],
        "metrics": [{**metric, "aliases": ""}],
    }
    # 用升级前的具体输入固定同一个已审资产的凭据计算。
    old = digest(
        [
            "legacy-approved",
            [["ledger", [], "company", "code", None, None]],
            {"ledger.quantity": field, "ledger.month": field},
            [metric],
        ]
    )
    assert lineage.signature_for(dictionary, "月度交易数") == old
    current = deepcopy(dictionary)
    current["derived_dimensions"] = []
    current["metrics"][0]["glossary_ref"] = {"term_id": "12341234-1234-4234-9234-123412341234", "version": 1}
    assert lineage.signature_for(current, "月度交易数") == old
    assert federation.signature(current) == federation.signature(dictionary)
    current["metrics"][0]["aggregation"] = {"time": "可加", "organization": "禁止"}
    assert lineage.signature_for(current, "月度交易数") != old
