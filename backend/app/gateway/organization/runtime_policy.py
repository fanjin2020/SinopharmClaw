"""企业运行策略。全局上限由系统管理员维护，分级管理员只能在上限内设置个人偏好。"""

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sinopharm.config.browser_run_preferences import BrowserRunPreferences
from sinopharm.persistence.organization.administration import system_policy
from sinopharm.persistence.user.preferences import UserPreferencesRepository

LIMITS = ("run_max_steps", "run_timeout_seconds")
GLOBAL = (*LIMITS, "chat_history_turns")


async def read_policy(sessions):
    async with sessions() as session:
        return dict((await session.execute(select(system_policy))).tuples().all())


async def effective_preferences(sessions, user):
    personal = await UserPreferencesRepository(sessions).get(str(user.id))
    policy = await read_policy(sessions)
    values = {"skill_context_kib": personal.get("skill_context_kib"), **policy}
    if getattr(user, "system_role", None) == "regional_admin":
        own = BrowserRunPreferences.from_stored(personal)
        for key in LIMITS:
            preference = getattr(own, key)
            if preference is not None:
                values[key] = min(policy.get(key, preference), preference)
    return BrowserRunPreferences.from_stored(values)


async def save_preferences(sessions, user, updates):
    role = getattr(user, "system_role", "user")
    protected = set(updates) & set(GLOBAL)
    if protected and role != "admin":
        if role != "regional_admin" or "chat_history_turns" in updates:
            raise HTTPException(403, "没有权限修改此运行策略")
        limits = await read_policy(sessions)
        for key in protected:
            if key in limits and updates[key] is not None and updates[key] > limits[key]:
                raise HTTPException(422, "个人运行限制不能超过系统上限")
    if role == "admin" and protected:
        async with sessions.begin() as session:
            insert = pg_insert if session.bind.dialect.name == "postgresql" else sqlite_insert
            for key in sorted(protected):
                value = updates.pop(key)
                if value is None:
                    await session.execute(delete(system_policy).where(system_policy.c.key == key))
                else:
                    stmt = insert(system_policy).values(key=key, value=value)
                    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": stmt.excluded.value}))
    if updates:
        await UserPreferencesRepository(sessions).patch(str(user.id), updates)
