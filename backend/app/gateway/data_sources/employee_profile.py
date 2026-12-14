"""在公司和人员权限过滤后的有效主职中，按登录账号绑定的记录读取本人信息。"""

from datetime import date
from decimal import Decimal

from sqlalchemy import distinct, func, select

from deerflow.persistence.organization.business import employee_accounts
from deerflow.persistence.organization.payroll import payroll_records


def completed_years(start: date | None, today: date) -> int | None:
    """只计已经到达的周年，空日期和未来日期不能换算为零年。"""
    if not start or start > today:
        return None
    return today.year - start.year - ((today.month, today.day) < (start.month, start.day))


# 分组白名单同时限定查询列和输出列。记录主键、出生日期等内部计算字段不直接返回。
_GROUPS = {
    "identity": {"psnname": "姓名", "psncode": "人员编码", "company_name": "所属公司", "department_name": "所在部门"},
    "job": {"postname": "岗位", "jobname": "职级", "statename": "在岗状态", "ismainjob": "任职性质", "jobadress": "任职地点"},
    "education": {"education": "最高学历", "degree": "最高学位", "school": "毕业院校", "major": "专业"},
    "service": {"joinworkdate": "首次参加工作日期"},
}


async def read_employee_profile(connection, records, uid, section: str, today: date, month: int | None) -> dict:
    p = records.c
    b = employee_accounts.c
    # 调用处已复核原公司并过滤当前有效主职，同公司换岗后继续按人员编码定位。
    bound = records.join(employee_accounts, b.psncode == p.psncode)
    groups = list(_GROUPS) if section == "overview" else [section]
    columns = {key: label for group in groups for key, label in _GROUPS.get(group, {}).items()}
    if section == "identity":
        columns = {"psnname": "姓名", "company_name": "所属公司", "department_name": "所在部门", "postname": "岗位"}
    if section == "code":
        columns = {"psncode": "人员编码"}
    fields = [p[key] for key in columns]
    if section == "age":
        fields.append(p.birthdate)
    if section == "team":
        fields.extend([p.department_name, p.department_id, p.company_id])
    stmt = select(p.record_id, *fields).select_from(bound).where(b.user_id == uid)
    me = (await connection.execute(stmt)).mappings().one_or_none()
    if me is None:
        return {"error": "当前账号没有可用的本人档案，请联系管理员核对员工绑定、有效主职和公司权限。"}

    result = {label: me[key] for key, label in columns.items()}
    if "service" in groups:
        years = completed_years(me["joinworkdate"], today)
        result["工龄"] = f"{years} 年" if years is not None else None
    if section == "age":
        age = completed_years(me["birthdate"], today)
        result["年龄"] = f"{age} 周岁" if age is not None else None
    if section == "entry":
        return {"error": "当前档案没有本公司入职日期。首次参加工作日期用于计算工龄，任职记录生效日期也不能代替入职日期。"}
    if section == "team":
        # 复用同一授权快照，排除本人，不能用同名部门或重名员工做关联。
        count = await connection.scalar(select(func.count(distinct(p.psncode))).where(p.company_id == me["company_id"], p.department_id == me["department_id"], p.record_id != me["record_id"]))
        result = {"所在部门": me["department_name"], "同部门在职同事（不含本人）": f"{count} 人", "部门有效主职总人数（含本人）": f"{count + 1} 人"}
    if section == "pay":
        # 仅供已校验薪资角色的本人月度查询。没有接受其他员工标识的参数，不向模型提供工资行。
        from app.gateway.data_sources.payroll import dataset_name

        source = dataset_name()
        salary = payroll_records.c
        query = select(salary.pay_kind, salary.gross, salary.net).where(salary.record_id == me["record_id"], salary.pay_month == month).order_by(salary.pay_kind.desc())
        amounts = (await connection.execute(query)).all()
        if not amounts:
            return {"error": f"{month} 没有本人的{source}记录。"}
        result = {f"{source}月份": str(month)}
        for kind, gross, net in amounts:
            label = "年终奖" if kind == "bonus" else "常规工资"
            result[label] = f"应发 {Decimal(gross) / 100:,.2f} 元，实发 {Decimal(net) / 100:,.2f} 元"
    return {"my_profile": result, "as_of": today.isoformat()}
