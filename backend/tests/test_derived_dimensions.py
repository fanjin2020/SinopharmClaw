"""核对派生维度的边界、双适配执行及当前角色授权。"""

from copy import deepcopy
from decimal import Decimal

import pytest
import sqlalchemy as sa
from pydantic import TypeAdapter, ValidationError

from app.gateway.applications import analysis, api_metrics, derived_dimensions, lineage, metrics, periods, planner

RULE = TypeAdapter(derived_dimensions.DerivedDimension)


def rule():
    return dict(
        kind="numeric",
        name="金额分类",
        table="rows",
        field="value",
        unit="元",
        buckets=[dict(label="少", upper="0"), dict(label="中", lower="0", upper="10"), dict(label="多", lower="10", upper="20")],
        null_label="空",
        default_label="其余",
    )


def source(kind, item, minimum=1):
    numeric = item["kind"] == "numeric"
    facts = metrics.Metric(name="记录总数", table="rows", field="amount", operation="记录数", time_key="month")
    pub = {
        "tables": {
            "rows": {
                "enabled": True,
                "company_key": "company",
                "mode": "code",
                "fields": {
                    name: dict(label=name, aliases="", type=dtype, numeric=dtype in ("NUMBER", "INTEGER"), enabled=True, **metadata)
                    for name, dtype, metadata in [
                        ("company", "TEXT", {}),
                        ("amount", "INTEGER", {}),
                        ("month", "INTEGER", {}),
                        ("value", ("NUMBER" if kind == "api" else "INTEGER") if numeric else "TEXT", {"minimum": minimum, "unit": "元"}),
                    ]
                },
            }
        },
        "relations": [],
        "metrics": [facts.model_dump()],
        "derived_dimensions": [item],
    }
    return {
        "kind": kind,
        "config": {"connection": "sqlite", "company_field": "company"},
        "published": pub,
        "permissions": {"rows"},
        "columns": {
            ("rows", "amount"): {"aggregate", "export"},
            ("rows", "month"): {"aggregate", "export"},
            ("rows", "value"): {"group", "export"},
        },
    }, facts


def test_bucket_contract_rejects_overlap_units_types_and_oversized_inputs():
    with pytest.raises(ValidationError, match="不得重叠"):
        RULE.validate_python({**rule(), "buckets": [{"label": "一", "upper": "5"}, {"label": "二", "lower": "4"}]})
    with pytest.raises(ValidationError, match="至少有一个边界"):
        RULE.validate_python({**rule(), "buckets": [{"label": "一"}]})
    with pytest.raises(ValidationError, match="互不重复"):
        RULE.validate_python({**rule(), "null_label": "多"})
    with pytest.raises(ValidationError):
        RULE.validate_python({**rule(), "buckets": rule()["buckets"] * 8})
    with pytest.raises(ValidationError):
        RULE.validate_python({**rule(), "buckets": [{"label": "一", "lower": "1e40"}]})
    with pytest.raises(ValidationError):
        RULE.validate_python({**rule(), "sql": "SELECT 1"})
    row, _ = source("api", rule())
    pub = row["published"]
    with pytest.raises(ValueError, match="单位"):
        derived_dimensions.validate(pub, [RULE.validate_python({**rule(), "unit": "万元"})], "api")
    with pytest.raises(ValueError, match="重名"):
        derived_dimensions.validate(pub, [RULE.validate_python({**rule(), "name": "value"})], "api")
    with pytest.raises(ValueError, match="适配器"):
        derived_dimensions.validate(pub, [RULE.validate_python(rule())], "mysql")
    with pytest.raises(ValueError, match="精确数值"):
        pub["tables"]["rows"]["fields"]["value"]["type"] = "FLOAT"
        derived_dimensions.validate(pub, [RULE.validate_python(rule())], "postgresql")


def test_dependency_rights_and_disclosure_follow_the_physical_field():
    row, _ = source("api", rule())
    month = periods.Period(202601, 202602)
    plan, _ = planner.build(row, ("记录总数",), month, fixed_group="金额分类")
    assert plan.export
    row["columns"]["rows", "value"].remove("export")
    assert not planner.build(row, ("记录总数",), month, fixed_group="金额分类")[0].export
    row["columns"]["rows", "value"].remove("group")
    with pytest.raises(PermissionError):
        planner.build(row, ("记录总数",), month, fixed_group="金额分类")
    row["columns"]["rows", "value"].add("group")
    pub = row["published"]
    changed = deepcopy(pub)
    changed["derived_dimensions"][0]["buckets"][0]["label"] = "低"
    assert lineage.signature_for(changed, "记录总数", groups=["金额分类"]) != lineage.signature_for(pub, "记录总数", groups=["金额分类"])
    assert ("rows.value", "dimension:金额分类", "dimension") in lineage.dependency_graph(pub)
    assert not lineage.suspend(pub, ({("rows", "value")}, []))["derived_dimensions"]
    pub["tables"]["rows"]["fields"]["value"]["sensitive"] = True
    with pytest.raises(PermissionError, match="敏感"):
        planner.build(row, ("记录总数",), month, fixed_group="金额分类")


@pytest.mark.parametrize(
    ("item", "values", "expected"),
    [
        (rule(), [-1, 0, 9, 10, 20, None], {"少": 1, "中": 2, "多": 1, "空": 1, "其余": 1}),
        (
            dict(kind="enum", name="状态分类", table="rows", field="value", buckets=[dict(label="已审核", values=["O'Reilly", "Done"])], null_label="未知", default_label="其他"),
            ["O'Reilly", "Done", "done", "Done ", None],
            {"已审核": 2, "其他": 2, "未知": 1},
        ),
    ],
)
def test_database_and_api_classify_same_cases_using_parameterised_sql(item, values, expected):
    api, facts = source("api", item)
    sql, _ = source("database", item)
    month = periods.Period(202601, 202602)
    name = item["name"]
    apiplan, _ = planner.build(api, (facts.name,), month, fixed_group=name)
    sqlplan, _ = planner.build(sql, (facts.name,), month, fixed_group=name)
    entries = [dict(company="A", month=202601, value=v, amount=1) for v in values]
    api_result = api_metrics.aggregate([("A", entry) for entry in entries], api, facts, month, name, apiplan.dimensions[facts.name])
    assert api_result == {k: Decimal(v) for k, v in expected.items()}
    stmt, _ = analysis.statement(sql, facts, month, name, sqlplan.dimensions[facts.name], {"x": "A"}, None, driver="sqlite")
    assert "O'Reilly" not in str(stmt)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        # NOCASE 验证适配层按合同逐字符分桶，而非继承源列排序规则。
        conn.exec_driver_sql("CREATE TABLE rows (company TEXT, month INTEGER, amount INTEGER, value " + ("INTEGER" if item["kind"] == "numeric" else "TEXT COLLATE NOCASE") + ")")
        conn.execute(sa.text("INSERT INTO rows VALUES (:company, :month, :amount, :value)"), entries)
        rule_obj = sqlplan.dimensions[facts.name][3]
        actual = {rule_obj.labels[k]: v for k, v in conn.execute(stmt)}
        assert actual == expected
        assert derived_dimensions.ordered(actual, sqlplan.dimensions) == [label for label in rule_obj.labels if label in expected]


def test_threshold_blocks_disclosure_in_both_adapters():
    item = rule()
    api, facts = source("api", item, minimum=2)
    sql, _ = source("database", item, minimum=2)
    period = periods.Period(202601, 202602)
    name = item["name"]
    with pytest.raises(ValueError, match="受保护指标"):
        planner.build(api, (facts.name,), periods.Period(), fixed_group=name)
    dim = planner.dimension(api["published"], ["rows"], name)
    records = [("A", dict(company="A", month=202601, value=-2, amount=1))]
    with pytest.raises(PermissionError, match="受保护指标"):
        api_metrics.aggregate(records, api, facts, period, name, dim)
    with pytest.raises(PermissionError, match="受保护指标"):
        analysis.statement(sql, facts, period, name, dim, {"a": "A"}, None, driver="sqlite")


@pytest.mark.parametrize("kind", ["numeric", "enum"])
def test_postgresql_asyncpg_uses_one_bound_group_expression(kind):
    from sqlalchemy.dialects.postgresql.asyncpg import dialect

    item = (
        rule()
        if kind == "numeric"
        else dict(
            kind="enum",
            name="状态分类",
            table="rows",
            field="value",
            buckets=[dict(label="已审核", values=["Done'quoted"])],
            null_label="未知",
            default_label="其他",
        )
    )
    row, facts = source("database", item)
    row["config"]["connection"] = "postgresql"
    field = row["published"]["tables"]["rows"]["fields"]["value"]
    if kind == "numeric":
        field["type"] = "NUMERIC(16, 2)"
        item["buckets"][0]["upper"] = "-0.1"
    period = periods.Period(202601, 202602, rest="按" + item["name"] + "统计")
    plan, _ = planner.build(row, (facts.name,), period)
    stmt, _ = analysis.statement(row, facts, period, plan.group, plan.dimensions[facts.name], {"a": "A"}, None)
    compiled = stmt.compile(dialect=dialect(), compile_kwargs={"render_postcompile": True})
    assert compiled.string.count("CASE WHEN") == 1
    assert "GROUP BY 1" in compiled.string
    if kind == "enum":
        assert 'COLLATE "C"' in compiled.string
        assert "Done'quoted" not in compiled.string
        assert "Done'quoted" in compiled.params.values()
    else:
        assert Decimal("-0.1") in compiled.params.values()
        assert set(["NaN", "Infinity", "-Infinity"]).issubset(compiled.params.values())


def test_publish_validates_against_reviewed_dictionary_and_preserves_omitted_rules():
    from app.gateway.applications import contracts, service

    row, facts = source("api", rule())
    draft = deepcopy(row["published"])
    draft["tables"]["rows"]["label"] = "订单"
    row["draft"] = draft
    row["revision"] = 8
    body = contracts.Knowledge(revision=8, tables=draft["tables"], relations=[], metrics=[facts])
    published = service.reviewed(row, body)
    assert published["derived_dimensions"] == [RULE.validate_python(rule()).model_dump(mode="json")]
    assert draft["derived_dimensions"] == [rule()]
    updated_tables = deepcopy(body.tables)
    updated_tables["rows"]["fields"]["value"]["enabled"] = False
    with pytest.raises(ValueError, match="字段必须已启用"):
        service.reviewed(row, body.model_copy(update={"tables": updated_tables}))
    assert service.reviewed(row, body.model_copy(update={"derived_dimensions": []}))["derived_dimensions"] == []
