"""读取和维护自定义智能体的账号授权。"""

from collections.abc import Collection
from itertools import batched

from sqlalchemy import delete, insert, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from sinopharm.config.agents_config import ASSIGNED_AGENT_PREFIX, AgentConfig
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.agents.audience import AudienceDelta
from sinopharm.persistence.agents.base import parse_agent_config
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import agent_departments, app_agents, applications, member_apps
from sinopharm.persistence.organization.access import active_department, department_ids
from sinopharm.persistence.organization.model import OrganizationUnitRow
from sinopharm.persistence.user.model import UserRow


class InvalidGrantAccounts(ValueError):
    """分配名单包含无法关联的账号。"""


class AgentGrantStore:
    def __init__(self, sessions: sessionmaker[Session]):
        self._sessions = sessions

    @staticmethod
    def _for_recipient(statement, user_id: str):
        # 公司仅决定使用资格。应用成员资格在外层，不能被单独分配绕过。
        scope = department_ids(user_id)
        direct = select(agent_account_grants.c.agent_id).where(agent_account_grants.c.user_id == user_id)
        company = select(agent_departments.c.agent_id).where(agent_departments.c.department_unit_id.in_(scope))
        link = app_agents.c
        return (
            statement.add_columns(link.app_id)
            .select_from(AgentRow)
            .outerjoin(app_agents, link.agent_id == AgentRow.id)
            .where(
                AgentRow.user_id != user_id,
                select(UserRow.id).where(UserRow.id == user_id, UserRow.disabled.is_(False)).exists(),
                or_(link.app_id.is_(None), link.app_id.in_(member_apps(user_id, scope))),
                or_(link.all_members.is_(True), AgentRow.id.in_(direct), AgentRow.id.in_(company)),
            )
        )

    def owner_apps(self, user_id: str) -> dict[str, str | None]:
        """返回已纳入应用的智能体。即使是创建人，也不能越过应用成员名单运行。"""
        rows = select(AgentRow.name, app_agents.c.app_id, app_agents.c.app_id.in_(member_apps(user_id))).join(app_agents, app_agents.c.agent_id == AgentRow.id).where(AgentRow.user_id == user_id)
        with self._sessions() as session:
            return {name: app if allowed else None for name, app, allowed in session.execute(rows)}

    def application_names(self, user_id: str, app_ids: Collection[str]) -> dict[str, str]:
        """仅补充已授权智能体所属的应用名称，不公开其他应用或创建人信息。"""
        if not app_ids:
            return {}
        rows = select(applications.c.id, applications.c.name).where(applications.c.id.in_(app_ids), applications.c.id.in_(member_apps(user_id)))
        with self._sessions() as session:
            return dict(session.execute(rows).tuples().all())

    @staticmethod
    def for_app(config: AgentConfig, app_id: str | None):
        if not app_id:
            return config
        # 只在当前运行的内存副本中附加应用，不把可伪造的客户端选项当作授权。
        config = config.model_copy(update={"database_source_ids": ["app:" + app_id]})
        config._application_id = app_id
        return config

    @staticmethod
    def _assigned_config(row) -> AgentConfig:
        config = parse_agent_config(row.config or {}, row.name)
        assigned = config.model_copy(update={"name": ASSIGNED_AGENT_PREFIX + row.id, "display_name": config.display_name or row.name[:80]})
        # 列表和详情用同一个授权来源，创建者标识只留在服务端的私有属性中。
        assigned._assigned_owner_id = row.user_id
        return AgentGrantStore.for_app(assigned, row.app_id)

    def list_assigned(self, user_id: str) -> list[AgentConfig]:
        statement = self._for_recipient(select(AgentRow.id, AgentRow.name, AgentRow.config, AgentRow.user_id), user_id).order_by(AgentRow.name, AgentRow.id)
        with self._sessions() as session:
            return [self._assigned_config(row) for row in session.execute(statement)]

    def definition(self, agent_id: str, user_id: str) -> tuple[AgentConfig, str | None] | None:
        statement = self._for_recipient(select(AgentRow.id, AgentRow.name, AgentRow.config, AgentRow.soul, AgentRow.user_id), user_id).where(AgentRow.id == agent_id)
        with self._sessions() as session:
            row = session.execute(statement).one_or_none()
        if row is None:
            return None
        return self._assigned_config(row), row.soul or None

    @staticmethod
    def _owned_agent(session: Session, owner_id: str, name: str, *, lock: bool = False) -> str:
        statement = select(AgentRow.id).where(AgentRow.user_id == owner_id, AgentRow.name == name.lower())
        if lock:
            statement = statement.with_for_update()
        agent_id = session.scalar(statement)
        if agent_id is None:
            raise FileNotFoundError("找不到当前账号创建的智能体")
        return agent_id

    def selection(self, owner_id: str, name: str):
        with self._sessions() as session:
            aid = self._owned_agent(session, owner_id, name)
            companies = list(session.scalars(select(agent_departments.c.department_unit_id).where(agent_departments.c.agent_id == aid).order_by(agent_departments.c.department_unit_id)))
            users = list(session.scalars(select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == aid).order_by(agent_account_grants.c.user_id)))
            mode = session.scalar(select(app_agents.c.all_members).where(app_agents.c.agent_id == aid))
            return {"user_ids": users, "company_ids": companies or None, "all_members": mode}

    def recipients(self, owner_id: str, name: str) -> list[str]:
        with self._sessions() as session:
            agent_id = self._owned_agent(session, owner_id, name)
            recipients = select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == agent_id).order_by(agent_account_grants.c.user_id)
            return list(session.scalars(recipients))

    def replace_recipients(self, owner_id: str, name: str, user_ids: Collection[str], companies: Collection[str] | None = None, all_members: bool | None = None, *, delta: AudienceDelta | None = None) -> list[str]:
        recipients = sorted(set(user_ids) - {owner_id})
        with self._sessions.begin() as session:
            # 先锁定写事务或智能体行，让同一智能体的授权变更依次提交。
            if session.get_bind().dialect.name == "sqlite":
                session.execute(text("BEGIN IMMEDIATE"))
            agent_id = self._owned_agent(session, owner_id, name, lock=True)
            if all_members is not None:
                change = session.execute(app_agents.update().where(app_agents.c.agent_id == agent_id).values(all_members=all_members))
                if change.rowcount != 1:
                    raise InvalidGrantAccounts("请先在系统应用管理中关联智能体")
            session.execute(applications.update().where(applications.c.id == select(app_agents.c.app_id).where(app_agents.c.agent_id == agent_id).scalar_subquery()).values(revision=applications.c.revision + 1))
            if delta is not None:
                recipients, _ = self.apply_delta(session, agent_id, owner_id, delta)
            else:
                self.write_lists(session, agent_id, recipients, companies)
        return recipients

    @staticmethod
    def apply_delta(session: Session, agent_id, owner, delta):
        try:
            return delta.apply(session, agent_id, agent_account_grants, agent_departments, owner=owner)
        except ValueError as exc:
            raise InvalidGrantAccounts(str(exc)) from None

    @staticmethod
    def write_lists(session: Session, agent_id: str, recipients, companies):
        """两处管理员入口使用相同的名单校验，在调用方事务中整体提交。"""
        if companies is not None:
            targets = sorted(set(companies))
            for batch in batched(targets, 500):
                if set(session.scalars(select(OrganizationUnitRow.id).where(OrganizationUnitRow.id.in_(batch), active_department(OrganizationUnitRow.__table__)))) != set(batch):
                    raise InvalidGrantAccounts("存在已停用或无效的部门")
            session.execute(delete(agent_departments).where(agent_departments.c.agent_id == agent_id))
            if targets:
                session.execute(insert(agent_departments), [{"agent_id": agent_id, "department_unit_id": key} for key in targets])
        for batch in batched(recipients, 500):
            if set(session.scalars(select(UserRow.id).where(UserRow.id.in_(batch)))) != set(batch):
                raise InvalidGrantAccounts("分配名单中存在已删除的账号，请刷新后重试")
        session.execute(delete(agent_account_grants).where(agent_account_grants.c.agent_id == agent_id))
        if recipients:
            session.execute(insert(agent_account_grants), [{"agent_id": agent_id, "user_id": user_id} for user_id in recipients])
