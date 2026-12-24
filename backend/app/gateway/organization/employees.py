"""员工名册的输入校验、组织校验和事务审计。"""

import re
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.gateway.organization.controls import audit
from sinopharm.persistence.organization.catalog import OrganizationCatalogRepository
from sinopharm.persistence.organization.employees import employee_query, employees


class EmployeeForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    employee_no: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    company_id: UUID
    department_id: UUID
    position: str | None = Field(default=None, max_length=128)
    mobile: str | None = Field(default=None, max_length=32)
    email: EmailStr | None = Field(default=None, max_length=254)

    @field_validator("position", "mobile", "email", mode="before")
    @classmethod
    def empty_to_null(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("mobile")
    @classmethod
    def check_mobile(cls, value: str | None) -> str | None:
        # 保留国际区号，空格和短横线仅用于输入时分隔。
        if value is None:
            return None
        number = value.replace(" ", "").replace("-", "")
        if not re.fullmatch(r"\+?[0-9]{7,15}", number):
            raise ValueError("手机号应为 7 至 15 位数字，可带国际区号")
        return number


class EmployeeUpdate(EmployeeForm):
    revision: int = Field(ge=1)


class EmployeeRecord(BaseModel):
    id: str
    employee_no: str
    name: str
    company_id: str
    company_name: str
    company_code: str
    department_id: str
    department_name: str
    department_code: str
    position: str | None
    mobile: str | None
    email: str | None
    revision: int


class EmployeePage(BaseModel):
    items: list[EmployeeRecord]
    next_offset: int | None


async def _raise_write_conflict(session: AsyncSession, key: str) -> None:
    # 只在条件写入失败时查询原因，避免用先读后写的方式判断版本。
    if await session.scalar(select(employees.c.id).where(employees.c.id == key)) is None:
        raise HTTPException(404, "员工档案不存在")
    raise HTTPException(409, "员工档案已更新，请刷新后再操作")


async def save_employee(repository: OrganizationCatalogRepository, form: EmployeeForm, *, actor_id: UUID, employee_id: UUID | None = None) -> EmployeeRecord:
    values = form.model_dump(mode="json", exclude={"revision"})
    key = str(employee_id or uuid4())
    col = employees.c
    async with repository.write() as tx:
        # 组织维护与员工写入共用一把事务锁，避免校验期间组织被停用或删除。
        company = await tx.unit(values["company_id"])
        department = await tx.unit(values["department_id"])
        if not (company and company.kind == "company" and company.active):
            raise HTTPException(422, "请选择有效公司")
        if not (department and department.kind == "department" and department.active and department.company_id == company.id):
            raise HTTPException(422, "请选择有效部门及其所属公司")

        if employee_id is None:
            statement = employees.insert().values(id=key, **values)
            action = "新增员工"
        else:
            if not isinstance(form, EmployeeUpdate):
                raise HTTPException(422, "修改时必须提供档案版本")
            statement = employees.update().where(col.id == key, col.revision == form.revision).values(**values, revision=col.revision + 1)
            action = "修改员工"

        # 先提示重复工号，数据库唯一约束保证其他写入路径也不能重复建档。
        if await tx.session.scalar(select(col.id).where(col.employee_no == values["employee_no"], col.id != key)):
            raise HTTPException(409, "工号已存在，请核对后重试")
        try:
            result = await tx.session.execute(statement)
        except IntegrityError:
            raise HTTPException(409, "工号或所属组织发生冲突，请刷新后重试") from None
        if employee_id is not None and result.rowcount != 1:
            await _raise_write_conflict(tx.session, key)
        # 员工档案与审计一同提交，审计仅保留操作人、动作和档案主键。
        await audit(tx.session, action, key, actor_id=actor_id)
        row = (await tx.session.execute(employee_query().where(col.id == key))).mappings().one()
        return EmployeeRecord.model_validate(row)


async def delete_employee(repository: OrganizationCatalogRepository, employee_id: UUID, revision: int, *, actor_id: UUID) -> None:
    key = str(employee_id)
    col = employees.c
    async with repository.write() as tx:
        result = await tx.session.execute(employees.delete().where(col.id == key, col.revision == revision))
        if result.rowcount != 1:
            await _raise_write_conflict(tx.session, key)
        await audit(tx.session, "删除员工", key, actor_id=actor_id)
