"""按实际账号和智能体权限，提供目录及已发布指标的受控读取。"""

import asyncio
import logging
from time import monotonic

import httpx
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from sinopharm.tools.hr_database import HRDatabaseQuery

logger = logging.getLogger(__name__)


def prepare_reader(agent_reference: str, user_id: str, thread_id: str | None, *, resolve, provider):
    from app.gateway.applications import experiences, metric_read
    from app.gateway.applications.runtime import NO_APP, check_skill_access, hr_sources
    from app.gateway.data_sources.query import query_hr_database
    from app.gateway.dispatching.runtime import enabled_skills
    from app.gateway.operations import window
    from app.gateway.organization.controls import audit
    from app.gateway.organization.result_scope import authorize_history, record_sources

    async def read(query):
        account = await provider().get_user(user_id)
        if account is None or account.disabled:
            return {"error": "当前账号无法查询业务数据"}
        started = monotonic()
        aid = None
        source_id = None
        try:
            query = HRDatabaseQuery.model_validate(query.model_dump())
            agent = await resolve(assistant_id=agent_reference, user_id=user_id)
            if agent is None or not agent.database_capabilities.data_query:
                raise PermissionError("当前智能体未获准查询")
            aid = getattr(agent, "_application_id", None)
            selection = getattr(read, "dispatch_selection", None)
            selected = read.skill_names
            skill = getattr(selection, "skill", None)
            if skill and (selection.app != aid or skill not in (agent.skills or ())):
                raise PermissionError("当前技能授权已变化")
            if thread_id:
                await authorize_history(thread_id, user_id, run_id=read.run_id, required=True)
            if query.action == "metric":
                if not thread_id or not read.run_id:
                    raise PermissionError("本次运行尚未建立业务授权")
                if not selected or not agent.database_capabilities.skill_guidance or not set(selected) <= set(agent.skills or ()):
                    raise PermissionError("当前会话未绑定业务技能")
                owner = getattr(agent, "_assigned_owner_id", None) or user_id
                if not set(selected) <= set(await asyncio.to_thread(enabled_skills, owner, account)):
                    raise PermissionError("业务技能已停用")

                async def record(db, sid):
                    await audit(db, "技能取数完成", read.run_id, actor_id=user_id, app_id=aid, source_id=sid)
                    await record_sources(db, read.run_id, user_id, aid, [(aid, sid)], reference=agent_reference, skills=selected)

                result = await metric_read.read(user_id, aid, query, record=record)
            elif query.action in {"schema", "sources"}:
                result = await metric_read.describe(user_id, aid, query.source)
            else:
                sources = await hr_sources(user_id, aid)
                if not sources:
                    raise PermissionError("当前智能体未获准访问组织目录")
                result = await query_hr_database(user_id, sources, query)
            if thread_id:
                await authorize_history(thread_id, user_id, run_id=read.run_id, required=True)
            source_id = (result.get("source") or {}).get("id")
        except (PermissionError, HTTPException):
            result = {"error": "当前账号、来源或指标版本未通过权限校验，请按当前授权重新提问"}
        except ValueError as exc:
            result = {"error": str(exc) if type(exc) is ValueError else "查询条件无效，请核对已发布指标与期间"}
        except TimeoutError:
            result = {"error": "已发布指标查询超时，请缩小期间或检查连接", "error_code": "query_timeout"}
        except (SQLAlchemyError, httpx.HTTPError, OSError, ImportError) as exc:
            logger.warning("业务技能取数失败，类型=%s", type(exc).__name__)
            result = {"error": "业务来源不可用，请稍后重试或联系管理员"}
        if thread_id and read.run_id and aid and query.action == "metric":
            code = "timeout" if result.get("error_code") == "query_timeout" else "read_error" if result.get("error") else "ok"
            labels = dict.fromkeys(v["metric"] for v in result.get("values", ()))
            context = {"source": source_id or "", "metric": "、".join(labels)}
            await experiences.observe(user_id, aid, {"query_context": context}, int((monotonic() - started) * 1000), run_id=read.run_id, outcome=code)
        return result

    async def route(text, kind):
        try:
            agent = await resolve(assistant_id=agent_reference, user_id=user_id)
        except HTTPException:
            return {"deny": NO_APP}
        if not agent or not agent.database_capabilities.data_query:
            return {"deny": "智能体已关闭数据查询。"}
        aid = getattr(agent, "_application_id", None)
        result = await check_skill_access(user_id, aid, text, kind)
        if read.run_id and aid and result and result.get("deny"):
            await experiences.observe(user_id, aid, {}, 0, run_id=read.run_id, outcome="denied")
        return result

    def authorize_skills(names):
        read.skill_names = tuple(dict.fromkeys(names))

    read.skill_names = ()
    read.authorize_skills = authorize_skills
    read.observe_verification = window.verification
    read.run_id = None
    read.application_route = route
    return read
