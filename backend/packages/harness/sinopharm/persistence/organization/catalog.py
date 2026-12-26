"""在同一事务中维护组织节点和来源字段。"""

from collections import defaultdict
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from itertools import batched

from sqlalchemy import bindparam, delete, or_, select, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from sinopharm.persistence.organization.details import DETAIL_TABLES, company_details, department_details
from sinopharm.persistence.organization.employees import department_options, employee_query, employees
from sinopharm.persistence.organization.fields import SOURCE_FIELDS
from sinopharm.persistence.organization.model import OrganizationKind, OrganizationUnitRow
from sinopharm.persistence.organization.sql import OrganizationRepository, OrganizationUnit, lock_organization_writes, organization_insert, persist_units

SourceValue = str | int | None


@dataclass(frozen=True, slots=True)
class OrganizationRecord:
    unit: OrganizationUnit
    fields: dict[str, SourceValue]


class CatalogTransaction:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def unit(self, unit_id: str) -> OrganizationUnitRow | None:
        return await self.session.get(OrganizationUnitRow, unit_id)

    async def company_node_parent(self, code: str, set_id: str | None) -> str | None:
        """跨公司挂接只认同集合中唯一的部门表公司节点，禁止按名称推测父级。"""
        unit = OrganizationUnitRow
        detail = department_details.c
        stmt = select(unit.id).join(department_details, detail.unit_id == unit.id).where(unit.kind == "department", unit.code == code, unit.set_id == set_id, detail.spg_dept_class == "公司")
        matches = (await self.session.scalars(stmt.limit(2))).all()
        return matches[0] if len(matches) == 1 else None

    async def company_codes(self, unit_ids: set[str]) -> dict[str, str | None]:
        """在组织写事务内分批读取本次增量导入需要保留的公司三字码。"""
        codes = {}
        for batch in batched(unit_ids, 500):
            statement = select(company_details.c.unit_id, company_details.c.company).where(company_details.c.unit_id.in_(batch))
            codes.update((await self.session.execute(statement)).tuples().all())
        return codes

    async def record(self, kind: OrganizationKind, unit_id: str) -> dict[str, SourceValue] | None:
        unit = OrganizationUnitRow
        parent, company = aliased(unit), aliased(unit)
        table = DETAIL_TABLES[kind]
        statement = (
            select(unit.name, unit.active, unit.code, unit.set_id, parent.kind, parent.code, company.code, *table.c)
            .select_from(unit)
            .outerjoin(parent, parent.id == unit.parent_id)
            .outerjoin(company, company.id == unit.company_id)
            .outerjoin(table, table.c.unit_id == unit.id)
            .where(unit.kind == kind, unit.id == unit_id)
        )
        row = (await self.session.execute(statement)).first()
        if row is None:
            return None
        name, active, code, set_id, parent_kind, parent_code, company_code = row[:7]
        fields = {field.name: row._mapping[table.c[field.name]] for field in SOURCE_FIELDS[kind]}
        # 历史节点可能只有树上的字段，关系以统一组织树为准。
        fields["descr"] = name
        fields["eff_status"] = "A" if active else (fields["eff_status"] if fields["eff_status"] not in {None, "A"} else "L")
        if kind == "company":
            fields.update(spg_org_num=code, spg_org_parent=parent_code)
        else:
            fields.update(spg_org_num=company_code, deptid=code, setid=set_id, parent_node_name=parent_code if parent_kind == "department" else None)
        return fields

    async def contains_ancestor(self, parent_id: str, node_id: str) -> bool:
        unit = OrganizationUnitRow
        ancestors = select(unit.id, unit.parent_id).where(unit.id == parent_id).cte(recursive=True)
        ancestors = ancestors.union(select(unit.id, unit.parent_id).join(ancestors, unit.id == ancestors.c.parent_id))
        return (await self.session.scalar(select(ancestors.c.id).where(ancestors.c.id == node_id).limit(1))) is not None

    async def has_dependents(self, unit_id: str) -> bool:
        unit = OrganizationUnitRow
        return (await self.session.scalar(select(unit.id).where(or_(unit.parent_id == unit_id, unit.company_id == unit_id)).limit(1))) is not None

    async def has_employees(self, unit_id: str) -> bool:
        col = employees.c
        stmt = select(col.id).where(or_(col.department_id == unit_id, col.company_id == unit_id)).limit(1)
        return await self.session.scalar(stmt) is not None

    async def remove(self, kind: OrganizationKind, unit_id: str) -> None:
        table = DETAIL_TABLES[kind]
        await self.session.execute(delete(table).where(table.c.unit_id == unit_id))
        await self.session.execute(delete(OrganizationUnitRow).where(OrganizationUnitRow.id == unit_id))

    async def persist(self, records: Sequence[OrganizationRecord]) -> None:
        await persist_units(self.session, [record.unit for record in records])
        groups: dict[tuple[OrganizationKind, tuple[str, ...]], list[dict[str, SourceValue]]] = defaultdict(list)
        company_codes = []
        for record in records:
            fields = record.fields
            groups[(record.unit.kind, tuple(sorted(fields)))].append({"unit_id": record.unit.id, **fields})
            if record.unit.kind == "company" and fields.get("company"):
                company_codes.append({"owning_id": record.unit.id, "short_code": fields["company"]})
        for (kind, keys), values in groups.items():
            table = DETAIL_TABLES[kind]
            insert = organization_insert(self.session, table)
            await self.session.execute(insert.on_conflict_do_update(index_elements=[table.c.unit_id], set_={key: insert.excluded[key] for key in keys}), values)
        if company_codes:
            # 三字码由公司维护，更新已记录该编码的所属部门。
            members = select(OrganizationUnitRow.id).where(OrganizationUnitRow.company_id == bindparam("owning_id"))
            update_codes = update(department_details).where(department_details.c.unit_id.in_(members), department_details.c.company != bindparam("short_code")).values(company=bindparam("short_code"))
            await self.session.execute(update_codes, company_codes)


class OrganizationCatalogRepository(OrganizationRepository):
    async def employee_departments(self, *, q="", parent_id=None, offset=0, limit=None) -> list[RowMapping]:
        # 按部门分页。检索命中后再沿本表父链找祖先，避免同名部门脱离组织上下文。
        stmt = department_options()
        node = OrganizationUnitRow
        if parent_id is not None:
            stmt = stmt.where(node.parent_id == parent_id if parent_id else node.parent_id.is_(None))
        if q:
            stmt = stmt.where(or_(node.name.contains(q, autoescape=True), node.code.contains(q, autoescape=True)))
        async with self._sessions() as session:
            rows = list((await session.execute(stmt.offset(offset).limit(limit))).mappings())
            if not q or not rows:
                return rows
            ids = {r.id for r in rows}
            parents = {r.parent_id for r in rows if r.parent_id} - ids
            while parents:
                extra = list((await session.execute(department_options().where(node.id.in_(parents)))).mappings())
                rows.extend(extra)
                ids.update(r.id for r in extra)
                parents = {r.parent_id for r in extra if r.parent_id} - ids
            return rows

    async def list_employees(self, query: str, offset: int, limit: int, *, company_id: str | None, department_id: str | None) -> list[RowMapping]:
        stmt = employee_query(query, company_id=company_id, department_id=department_id).order_by(employees.c.employee_no, employees.c.id)
        async with self._sessions() as session:
            return list((await session.execute(stmt.offset(offset).limit(limit))).mappings())

    async def employee(self, employee_id: str) -> RowMapping | None:
        async with self._sessions() as session:
            return (await session.execute(employee_query().where(employees.c.id == employee_id))).mappings().one_or_none()

    async def record(self, kind: OrganizationKind, unit_id: str) -> dict[str, SourceValue] | None:
        async with self._sessions() as session:
            return await CatalogTransaction(session).record(kind, unit_id)

    @asynccontextmanager
    async def write(self) -> AsyncIterator[CatalogTransaction]:
        async with self._sessions.begin() as session:
            await lock_organization_writes(session)
            yield CatalogTransaction(session)
