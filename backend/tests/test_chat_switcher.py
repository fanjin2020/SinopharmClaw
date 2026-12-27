"""工作台只使用当前成员可见的应用名。"""

from uuid import uuid4

import pytest
import sqlalchemy as sa
import test_business_apps as fixtures
from sqlalchemy.orm import sessionmaker

from app.gateway.applications import service
from app.gateway.applications.contracts import Application
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow

hr_data = fixtures.hr_data


@pytest.mark.asyncio
async def test_chat_switcher_app_labels_follow_membership(hr_data, tmp_path):
    users, _, sf = await fixtures.setup(hr_data)
    owner, recipient = users["admin"], users["branch"]
    aid = uuid4().hex
    async with sf.begin() as session:
        session.add(AgentRow(id=aid, name="test", user_id=owner, config={}))
    body = Application(name="运营系统", agents={aid: True}, user_ids=[owner, recipient])
    app = (await service.save_app(body))["id"]
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'hr.db'}")
    try:
        store = AgentGrantStore(sessionmaker(engine))
        assert store.application_names(recipient, [app]) == {app: "运营系统"}
        assert store.application_names(users["ungranted"], [app]) == {}
        body.revision = 1
        body.user_ids = [owner]
        await service.save_app(body, app)
        assert not store.application_names(recipient, [app])
        assert not store.definition(aid, recipient)
    finally:
        engine.dispose()
