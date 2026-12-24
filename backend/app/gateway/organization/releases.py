"""智能体发布管理。草稿不改线上指令，发布和回退不恢复旧授权。"""

import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.organization.controls import audit, operator
from sinopharm.persistence.agents.access_model import agent_account_grants
from sinopharm.persistence.applications import agent_departments, app_agents
from sinopharm.persistence.governance import versions


async def audience(db, key):
    link = (await db.execute(sa.select(app_agents.c.app_id, app_agents.c.all_members).where(app_agents.c.agent_id == key))).first()
    from sinopharm.persistence.applications import applications

    app_revision = await db.scalar(sa.select(applications.c.revision).where(applications.c.id == link.app_id)) if link else None
    return dict(
        app=link.app_id if link else None,
        app_revision=app_revision,
        all_members=bool(link and link.all_members),
        users=sorted(await db.scalars(sa.select(agent_account_grants.c.user_id).where(agent_account_grants.c.agent_id == key))),
        companies=sorted(await db.scalars(sa.select(agent_departments.c.department_unit_id).where(agent_departments.c.agent_id == key))),
    )


def snapshot(row):
    return {"settings": {k: row.config.get(k) for k in ("display_name", "description", "database_follow_up_context") if k in row.config}, "soul": row.soul or "", "skills": row.config.get("skills"), "tools": row.config.get("tool_groups")}


async def archive(db, row, status, state=None):
    data = state or snapshot(row)
    data["audience"] = await audience(db, row.id)
    await db.execute(versions.insert().values(agent_id=row.id, actor=operator.get(), status=status, base_version=row.updated_at.isoformat(), snapshot=data))
    await audit(db, "智能体" + status, row.id, app_id=data["audience"]["app"])


async def publish(db, row, change, *, draft=False):
    if draft:
        await archive(db, row, "待审核", change)
        return
    await archive(db, row, "历史版本")
    # 历史版本只能恢复文案和对话设置，新近变更的技能、工具、受众不回退。
    config = dict(row.config)
    for k in ("display_name", "description", "database_follow_up_context"):
        config.pop(k, None)
    row.config = {**config, **change["settings"]}
    row.soul = change["soul"]
    await db.flush()
    await archive(db, row, "已发布")


async def apply_version(db, row, key):
    v = (await db.execute(sa.select(versions).where(versions.c.id == key, versions.c.agent_id == row.id).with_for_update())).mappings().first()
    if not v or v["status"] not in ("待审核", "历史版本", "已发布"):
        raise HTTPException(409, "版本已失效")
    if v["status"] == "待审核":
        if v["base_version"] != row.updated_at.isoformat() or v["snapshot"].get("audience") != await audience(db, row.id):
            raise HTTPException(409, "草稿对应的线上版本或受众已变化，请重新提交")
        await db.execute(versions.update().where(versions.c.id == key).values(status="已批准"))
    await publish(db, row, v["snapshot"])
