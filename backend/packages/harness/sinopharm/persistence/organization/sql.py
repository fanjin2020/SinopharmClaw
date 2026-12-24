"""组织节点的原子导入和分支查询。"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass

from sqlalchemy import Table, or_, select, text
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from sinopharm.persistence.organization.model import OrganizationKind, OrganizationUnitRow

# PostgreSQL 使用事务级锁让同一组织树的批次依次发布。
_ORGANIZATION_IMPORT_LOCK = 0x4F52475F494D5054


@dataclass(frozen=True, slots=True)
class OrganizationUnit:
    id: str
    kind: OrganizationKind
    code: str
    name: str
    set_id: str | None
    parent_id: str | None
    company_id: str | None
    active: bool


def organization_insert(session: AsyncSession, table: Table):
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        return sqlite_insert(table)
    if dialect == "postgresql":
        return postgres_insert(table)
    raise RuntimeError(f"组织写入不支持数据库方言 {dialect}")


async def lock_organization_writes(session: AsyncSession, *, read_before_write: bool = True) -> None:
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _ORGANIZATION_IMPORT_LOCK})
    elif dialect == "sqlite" and read_before_write:
        await session.execute(text("BEGIN IMMEDIATE"))


async def persist_units(session: AsyncSession, units: Sequence[OrganizationUnit]) -> None:
    if not units:
        return
    table = OrganizationUnitRow.__table__
    insert = organization_insert(session, table)
    statement = insert.on_conflict_do_update(
        index_elements=[table.c.id],
        set_={
            "name": insert.excluded.name,
            "parent_id": insert.excluded.parent_id,
            "active": insert.excluded.active,
        },
    )
    await session.execute(statement, [asdict(unit) for unit in units])


class OrganizationRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def import_units(self, units: Sequence[OrganizationUnit]) -> None:
        """按上级先于下级的顺序发布一批组织节点。"""
        async with self._sessions.begin() as session:
            await lock_organization_writes(session, read_before_write=False)
            await persist_units(session, units)

    async def list_children(self, parent_id: str | None, offset: int, limit: int, *, departments_only: bool = False) -> list[tuple[OrganizationUnitRow, bool]]:
        unit = OrganizationUnitRow
        child = aliased(unit)
        children = select(child.id).where(child.parent_id == unit.id)
        branch = unit.parent_id == parent_id
        if departments_only:
            # 部门根在旧存储中指向所属法人。法人只作归属，不能通过其 ID 展开权限树。
            parent = aliased(unit)
            parent_is_department = select(parent.id).where(parent.id == unit.parent_id, parent.kind == "department").exists()
            branch = (unit.kind == "department") & ((branch & parent_is_department) if parent_id else ~parent_is_department)
            children = children.where(child.kind == "department")
        statement = select(unit, children.exists()).where(branch).order_by(unit.kind, unit.name, unit.id).offset(offset).limit(limit)
        async with self._sessions() as session:
            return [(row, expandable) for row, expandable in (await session.execute(statement)).tuples()]

    async def list_directory(self, kind: OrganizationKind, query: str, offset: int, limit: int, *, department_id: str | None = None) -> list[RowMapping]:
        """按类型查组织名录，并返回列表展示所需的上级和所属公司名称。"""
        unit = OrganizationUnitRow
        parent = aliased(unit)
        company = aliased(unit)
        statement = (
            select(
                unit.id,
                unit.code,
                unit.name,
                unit.set_id,
                unit.active,
                parent.name.label("parent_name"),
                company.name.label("company_name"),
            )
            .select_from(unit)
            .outerjoin(parent, parent.id == unit.parent_id)
            .outerjoin(company, company.id == unit.company_id)
            .where(unit.kind == kind)
        )
        if department_id:
            # 选中一个部门后，公司管理定位所属法人；部门管理展示本节点与直属下级。
            chosen = aliased(unit)
            pick = select(chosen.company_id if kind == "company" else chosen.id).where(chosen.id == department_id, chosen.kind == "department")
            statement = statement.where(unit.id.in_(pick) if kind == "company" else or_(unit.id.in_(pick), unit.parent_id.in_(pick)))
        if query:
            search_fields = (unit.name, unit.code, company.name, company.code) if kind == "department" else (unit.name, unit.code)
            statement = statement.where(or_(*(field.icontains(query, autoescape=True) for field in search_fields)))
        statement = statement.order_by(unit.name, unit.code, unit.id).offset(offset).limit(limit)
        async with self._sessions() as session:
            return list((await session.execute(statement)).mappings())
