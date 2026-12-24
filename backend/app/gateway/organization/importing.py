"""把来源公司和部门记录映射为可安全发布的组织树。"""

import json
from collections import defaultdict
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, Field

from app.gateway.organization.schema import SourceCompany, SourceDepartment
from sinopharm.persistence.organization.catalog import CatalogTransaction, OrganizationRecord
from sinopharm.persistence.organization.sql import OrganizationUnit


class OrganizationImport(BaseModel):
    companies: list[SourceCompany] = Field(min_length=1)
    departments: list[SourceDepartment] = Field(default_factory=list)


class OrganizationImportError(ValueError):
    """组织批次中的标识、状态或上下级关系无效。"""


def _unit_id(*source_key: str) -> str:
    # 来源标识固定时，重复导入、改名和移动到同公司内其他上级均沿用此 ID。
    return str(uuid5(NAMESPACE_URL, json.dumps(("sinopharmclaw", "organization", *source_key))))


def company_record(company: SourceCompany) -> OrganizationRecord:
    code, parent = company.spg_org_num, company.spg_org_parent
    unit = OrganizationUnit(
        id=_unit_id("company", code),
        kind="company",
        code=code,
        name=company.descr,
        set_id=None,
        parent_id=_unit_id("company", parent) if parent else None,
        company_id=None,
        active=company.eff_status == "A",
    )
    return OrganizationRecord(unit, company.model_dump(mode="json", exclude_unset=True))


def department_record(department: SourceDepartment) -> OrganizationRecord:
    company_code, set_id, code = department.spg_org_num, department.setid or "", department.deptid
    if department.eff_status not in {"A", "L"}:
        raise OrganizationImportError(f"部门 {company_code}/{code} 的生效状态须为 A 或 L")
    company_id = _unit_id("company", company_code)
    parent_code = department.parent_node_name
    unit = OrganizationUnit(
        id=_unit_id("department", company_code, set_id, code),
        kind="department",
        code=code,
        name=department.descr,
        set_id=set_id or None,
        parent_id=_unit_id("department", company_code, set_id, parent_code) if parent_code else company_id,
        company_id=company_id,
        active=department.eff_status == "A",
    )
    return OrganizationRecord(unit, department.model_dump(mode="json", exclude_unset=True))


def validate_company_code(department: SourceDepartment, owning_code: str | None) -> None:
    if department.company and owning_code and department.company != owning_code:
        raise OrganizationImportError(f"部门 {department.spg_org_num}/{department.deptid} 所填的公司三字码与所属公司不一致")


def prepare_import_records(batch: OrganizationImport) -> list[OrganizationRecord]:
    companies: dict[str, SourceCompany] = {}
    for company in batch.companies:
        if company.spg_org_num in companies:
            raise OrganizationImportError(f"公司五字码重复：{company.spg_org_num}")
        companies[company.spg_org_num] = company

    departments: dict[tuple[str, str, str], SourceDepartment] = {}
    for department in batch.departments:
        key = (department.spg_org_num, department.setid or "", department.deptid)
        if key in departments:
            raise OrganizationImportError(f"同一公司和集合内的部门编码重复：{department.spg_org_num}/{department.deptid}")
        departments[key] = department

    records: dict[str, OrganizationRecord] = {}
    for code, company in companies.items():
        parent = company.spg_org_parent
        if parent and parent not in companies:
            raise OrganizationImportError(f"公司 {code} 的上级公司 {parent} 未出现在导入批次中")
        record = company_record(company)
        records[record.unit.id] = record

    # 同公司同集合的上级优先。跨公司仅允许部门表中的“公司”节点相连，不读取法人上下级。
    company_nodes = defaultdict(list)
    for (company_code, set_id, code), department in departments.items():
        if department.spg_dept_class == "公司":
            company_nodes[set_id, code].append(department)

    for (company_code, set_id, code), department in departments.items():
        company = companies.get(company_code)
        if company is None:
            raise OrganizationImportError(f"部门 {code} 的所属公司 {company_code} 未出现在导入批次中")
        validate_company_code(department, company.company)
        record = department_record(department)
        parent = department.parent_node_name
        if parent and (company_code, set_id, parent) not in departments:
            candidates = company_nodes[set_id, parent]
            if department.spg_dept_class != "公司" or len(candidates) != 1:
                raise OrganizationImportError(f"部门 {company_code}/{code} 的上级 {parent} 未出现在该公司和集合中，或跨公司上级不唯一")
            record = replace(record, unit=replace(record.unit, parent_id=department_record(candidates[0]).unit.id))
        records[record.unit.id] = record

    tree = TopologicalSorter({unit_id: (record.unit.parent_id,) if record.unit.parent_id else () for unit_id, record in records.items()})
    try:
        return [records[unit_id] for unit_id in tree.static_order()]
    except CycleError:
        raise OrganizationImportError("组织上下级关系存在循环，请检查公司及部门的上级编码") from None


async def validate_retained_company_codes(catalog: CatalogTransaction, records: list[OrganizationRecord]) -> None:
    """批次中未提交的三字码会沿用旧值，部门必须与该值一致。显式清空的公司不沿用旧值。"""
    retained = {record.unit.id for record in records if record.unit.kind == "company" and "company" not in record.fields}
    departments = [record for record in records if record.unit.company_id in retained and record.fields.get("company")]
    codes = await catalog.company_codes({record.unit.company_id for record in departments if record.unit.company_id})
    for department in departments:
        code = codes.get(department.unit.company_id)
        if code and code != department.fields["company"]:
            raise OrganizationImportError(f"部门 {department.unit.code} 所填的公司三字码与所属公司不一致")


def prepare_import(batch: OrganizationImport) -> list[OrganizationUnit]:
    return [record.unit for record in prepare_import_records(batch)]
