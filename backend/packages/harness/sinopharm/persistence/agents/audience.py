"""名单差异只影响显式选中的账号和部门，保存时校验当前资格。"""

from itertools import batched
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, insert, select

from sinopharm.persistence.organization.access import active_department
from sinopharm.persistence.organization.model import OrganizationUnitRow
from sinopharm.persistence.user.model import UserRow


class AudienceDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    add_users: list[UUID] = Field(default_factory=list, max_length=100000)
    remove_users: list[UUID] = Field(default_factory=list, max_length=100000)
    add_departments: list[UUID] = Field(default_factory=list, max_length=100000)
    remove_departments: list[UUID] = Field(default_factory=list, max_length=100000)

    def apply(self, session, key, users, departments, *, owner=None):
        """调用方先锁定所属应用或智能体。同一批内对重复项去重并拒绝相反操作。"""
        result = []
        for table, target, added, removed, source, active in [
            (users, users.c.user_id, self.add_users, self.remove_users, UserRow.id, UserRow.disabled.is_(False)),
            (departments, departments.c.department_unit_id, self.add_departments, self.remove_departments, OrganizationUnitRow.id, active_department(OrganizationUnitRow.__table__)),
        ]:
            parent = table.c.agent_id if "agent_id" in table.c else table.c.app_id
            add, remove = {str(v) for v in added}, {str(v) for v in removed}
            if add & remove or (owner and owner in add):
                raise ValueError("名单增减冲突或包含智能体创建人")
            scope = parent == key
            for group in batched(sorted(remove), 400):
                session.execute(delete(table).where(scope, target.in_(group)))
            for group in batched(sorted(add), 400):
                valid = set(session.scalars(select(source).where(source.in_(group), active).with_for_update()))
                if valid != set(group):
                    raise ValueError("所选账号或部门已失效，请刷新后重试")
                existing = set(session.scalars(select(target).where(scope, target.in_(group))))
                if valid - existing:
                    session.execute(insert(table), [{parent.name: key, target.name: v} for v in sorted(valid - existing)])
            result.append(sorted(session.scalars(select(target).where(scope))))
        return tuple(result)


class AudiencePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delta: AudienceDelta
