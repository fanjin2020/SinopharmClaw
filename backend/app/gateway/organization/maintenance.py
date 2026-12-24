"""公司和部门的单条维护规则。"""

from dataclasses import replace

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from app.gateway.organization.controls import audit
from app.gateway.organization.importing import OrganizationImportError, company_record, department_record, validate_company_code
from app.gateway.organization.schema import SOURCE_MODELS
from sinopharm.persistence.organization.catalog import OrganizationCatalogRepository, SourceValue
from sinopharm.persistence.organization.fields import SOURCE_FIELDS
from sinopharm.persistence.organization.model import OrganizationKind


class OrganizationChangeError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _source_record(kind: OrganizationKind, fields: dict[str, object]):
    try:
        return SOURCE_MODELS[kind].model_validate(fields, extra="forbid")
    except ValidationError as exc:
        labels = {field.name: field.label for field in SOURCE_FIELDS[kind]}
        first = exc.errors(include_input=False, include_url=False)[0]
        field = str(first["loc"][0])
        label = labels.get(field, field)
        if first["type"] == "missing" or first["type"] == "string_too_short":
            raise OrganizationChangeError(422, f"请填写{label}（{field}）") from None
        if first["type"] == "string_too_long":
            limit = first["ctx"]["max_length"]
            raise OrganizationChangeError(422, f"{label}（{field}）不能超过 {limit} 个字符") from None
        if first["type"] == "extra_forbidden":
            raise OrganizationChangeError(422, f"{field} 不属于此类组织的来源字段") from None
        raise OrganizationChangeError(422, f"{label}（{field}）的格式有误") from None


async def save_record(
    repository: OrganizationCatalogRepository,
    kind: OrganizationKind,
    changes: dict[str, object],
    *,
    actor_id: str,
    unit_id: str | None = None,
) -> tuple[str, dict[str, SourceValue]]:
    async with repository.write() as catalog:
        current = await catalog.record(kind, unit_id) if unit_id else {}
        if current is None:
            raise OrganizationChangeError(404, "找不到该组织")
        source = _source_record(kind, {**current, **changes})
        try:
            record = company_record(source) if kind == "company" else department_record(source)
        except OrganizationImportError as exc:
            raise OrganizationChangeError(422, str(exc)) from None
        node = record.unit
        if unit_id and unit_id != node.id:
            raise OrganizationChangeError(409, "来源标识固定，修改名称或上级时请保留原组织编码")
        if not unit_id and await catalog.unit(node.id) is not None:
            raise OrganizationChangeError(409, "该来源编码对应的组织已存在")
        if node.company_id:
            company = await catalog.record("company", node.company_id)
            if company is None:
                raise OrganizationChangeError(422, f"找不到所属公司 {source.spg_org_num}")
            try:
                validate_company_code(source, company["company"])
            except OrganizationImportError as exc:
                raise OrganizationChangeError(422, str(exc)) from None
            if source.parent_node_name and source.spg_dept_class == "公司" and not await catalog.unit(node.parent_id):
                parent_id = await catalog.company_node_parent(source.parent_node_name, node.set_id)
                if parent_id:
                    node = replace(node, parent_id=parent_id)
                    record = replace(record, unit=node)
        if node.parent_id:
            if node.parent_id == node.id or await catalog.contains_ancestor(node.parent_id, node.id):
                raise OrganizationChangeError(422, "上级组织会造成循环，请选择其他上级")
            parent = await catalog.unit(node.parent_id)
            if parent is None:
                raise OrganizationChangeError(422, "找不到上级组织，请核对编码、所属公司和集合 ID")
        await catalog.persist([record])
        # 只记录变动字段名，避免将联系人、证件号等原始信息复制进日志。
        changed = sorted(key for key in changes if current.get(key) != record.fields.get(key))
        await audit(catalog.session, "修改组织" if unit_id else "新增组织", node.id, actor_id=actor_id, kind=kind, changed_fields=changed)
        return node.id, record.fields


async def delete_record(repository: OrganizationCatalogRepository, kind: OrganizationKind, unit_id: str, *, actor_id: str) -> None:
    try:
        async with repository.write() as catalog:
            unit = await catalog.unit(unit_id)
            if unit is None or unit.kind != kind:
                raise OrganizationChangeError(404, "找不到该组织")
            if await catalog.has_dependents(unit_id):
                raise OrganizationChangeError(409, "该组织还有下级或所属部门，请先处理这些组织")
            if await catalog.has_employees(unit_id):
                raise OrganizationChangeError(409, "该组织仍有员工档案，请先调整员工所属部门")
            await catalog.remove(kind, unit_id)
            await audit(catalog.session, "删除组织", unit_id, actor_id=actor_id, kind=kind)
    except IntegrityError:
        raise OrganizationChangeError(409, "该组织仍被其他记录引用") from None
