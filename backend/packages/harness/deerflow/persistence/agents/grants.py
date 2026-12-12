"""读取和维护自定义智能体的账号授权。"""

from collections.abc import Collection
from itertools import batched

from sqlalchemy import delete, insert, select, text
from sqlalchemy.orm import Session, sessionmaker

from deerflow.config.agents_config import ASSIGNED_AGENT_PREFIX, AgentConfig
from deerflow.persistence.agents.access_model import agent_account_grants
from deerflow.persistence.agents.base import parse_agent_config
from deerflow.persistence.agents.model import AgentRow
from deerflow.persistence.user.model import UserRow


class InvalidGrantAccounts(ValueError):
    """分配名单包含无法关联的账号。"""


class AgentGrantStore:
    def __init__(self, sessions: sessionmaker[Session]):
        self._sessions = sessions

    @staticmethod
    def _for_recipient(statement, user_id: str):
        return statement.select_from(AgentRow).join(agent_account_grants, agent_account_grants.c.agent_id == AgentRow.id).join(UserRow, UserRow.id == agent_account_grants.c.user_id).where(UserRow.id == user_id, UserRow.disabled.is_(False))

    @staticmethod
    def _assigned_config(row) -> AgentConfig:
        config = parse_agent_config(row.config or {}, row.name)
        assigned = config.model_copy(update={"name": ASSIGNED_AGENT_PREFIX + row.id, "display_name": config.display_name or row.name[:80]})
        # 列表和详情用同一个授权来源，创建者标识只留在服务端的私有属性中。
        assigned._assigned_owner_id = row.user_id
        return assigned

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

    def recipients(self, owner_id: str, name: str) -> list[str]:
        with self._sessions() as session:
            agent_id = self._owned_agent(session, owner_id, name)
            recipients = select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == agent_id).order_by(agent_account_grants.c.user_id)
            return list(session.scalars(recipients))

    def replace_recipients(self, owner_id: str, name: str, user_ids: Collection[str]) -> list[str]:
        recipients = sorted(set(user_ids) - {owner_id})
        with self._sessions.begin() as session:
            # 先锁定写事务或智能体行，让同一智能体的授权变更依次提交。
            if session.get_bind().dialect.name == "sqlite":
                session.execute(text("BEGIN IMMEDIATE"))
            agent_id = self._owned_agent(session, owner_id, name, lock=True)
            for batch in batched(recipients, 500):
                if set(session.scalars(select(UserRow.id).where(UserRow.id.in_(batch)))) != set(batch):
                    raise InvalidGrantAccounts("分配名单中存在已删除的账号，请刷新后重试")
            session.execute(delete(agent_account_grants).where(agent_account_grants.c.agent_id == agent_id))
            if recipients:
                session.execute(insert(agent_account_grants), [{"agent_id": agent_id, "user_id": user_id} for user_id in recipients])
        return recipients
