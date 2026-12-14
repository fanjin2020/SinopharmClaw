"""运行仓储的最小用量快照依赖，供单独建表的 SQL 契约测试使用。"""

from deerflow.persistence.organization.administration import usage
from deerflow.persistence.organization.business import employee_accounts
from deerflow.persistence.organization.details import company_details, department_details
from deerflow.persistence.organization.model import OrganizationUnitRow
from deerflow.persistence.organization.personnel import personnel_records
from deerflow.persistence.user.model import UserRow

# 真实运行与计费用量共用事务。测试库也必须具备这些表，不能在业务层跳过落账。
SNAPSHOT_TABLES = (UserRow.__table__, OrganizationUnitRow.__table__, company_details, department_details, personnel_records, employee_accounts, usage)
