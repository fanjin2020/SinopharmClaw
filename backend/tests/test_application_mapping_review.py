"""映射自检不因不同法人使用相同部门编码而拒绝，也不复用其他法人的权限。"""

from app.gateway.applications.mapping_review import inspect_scope, organization_grants


def test_department_mapping_is_checked_per_company():
    source = {"config": {"company_map": {"C1": "X1", "C2": "X2"}}}
    scope = {"group1": "C1"}
    departments = {"group1": [("d1", "D"), ("d2", "E")], "group2": [("d3", "D")]}
    configuration = ("ledger", [], "code", "company", "dept", {"d1": "A", "d2": "B", "d3": "A"})
    assert not inspect_scope(source, scope, departments, {"group1"}, configuration)
    assert "未映射" in inspect_scope(source, scope, departments, {"group1"}, (*configuration[:-1], {"d1": "A"}))
    assert "重复部门" in inspect_scope(source, scope, departments, {"group1"}, (*configuration[:-1], {"d1": "A", "d2": "a"}))


def test_mapping_probe_requires_real_field_permissions():
    configuration = ("ledger", [], "code", "company", "department", {})
    row = {
        "published": {"tables": {"ledger": {"fields": {"company": {"enabled": True}}}}, "relations": []},
        "permissions": {"ledger"},
        "columns": {("ledger", "company"): {"aggregate"}},
    }
    assert organization_grants(row, "ledger", configuration, set())
    assert not organization_grants(row, "ledger", configuration, {"one"})
    row["published"]["tables"]["ledger"]["fields"]["company"]["sensitive"] = True
    assert not organization_grants(row, "ledger", configuration, set())
