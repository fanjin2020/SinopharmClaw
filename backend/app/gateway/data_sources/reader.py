"""将运行时取数与智能体调度绑定到经网关确认的账号。"""

from fastapi import HTTPException


def prepare_reader(agent_reference: str, user_id: str, thread_id: str | None, *, resolve, provider):
    """为实际使用账号绑定查询，并在每次取数前复核账号和智能体。"""
    from app.gateway.data_sources.query import query_hr_database

    async def read(query):
        account = await provider().get_user(user_id)
        if account is None or account.disabled:
            return {"error": "当前账号无法查询人力数据"}
        try:
            agent = await resolve(assistant_id=agent_reference, user_id=user_id)
        except HTTPException:
            return {"error": "当前账号已无权使用该智能体"}
        options = getattr(agent, "database_capabilities", None)
        if options is not None and not options.data_query:
            return {"error": "当前智能体已关闭数据查询"}
        from app.gateway.applications.runtime import hr_sources

        aid = getattr(agent, "_application_id", None)
        sources = await hr_sources(user_id, aid)
        if not sources:
            return {"error": "当前智能体未获授权使用此应用的人力查询，请检查应用归属、成员和角色。"}
        from time import monotonic

        started = monotonic()
        result = await query_hr_database(user_id, sources, query)
        if thread_id:
            from app.gateway.organization.result_scope import authorize_history

            try:
                await authorize_history(thread_id, user_id, run_id=read.run_id, required=True)
                source_id = (result.get("source") or {}).get("id")
                if read.run_id and source_id and not result.get("error"):
                    from app.gateway.data_sources import database
                    from app.gateway.organization.controls import audit
                    from app.gateway.organization.result_scope import record_sources

                    async with database.require_session_factory().begin() as db:
                        await audit(db, "人力取数完成", read.run_id, actor_id=user_id, app_id=aid, source_id=source_id)
                        await record_sources(db, read.run_id, user_id, aid, [(aid, source_id)])
            except HTTPException:
                return {"error": "查询期间权限已变化，请新建会话重试。"}
        if read.run_id and thread_id and aid:
            from app.gateway.applications.experiences import observe

            # 只记录真实工具调用的结果类别，结构探测和无来源回执不视为取数成功。
            if result.get("error") or source_id and getattr(query, "action", None) not in {"schema", "sources", None}:
                code = "timeout" if result.get("error_code") == "query_timeout" else "read_error" if result.get("error") else "empty" if result.get("rows") == [] else "ok"
                await observe(user_id, aid, {"query_context": {"source": source_id or ""}}, int((monotonic() - started) * 1000), run_id=read.run_id, outcome=code)
        return result

    async def route(text, kind):
        from app.gateway.applications.runtime import NO_APP, check_skill_access

        try:
            agent = await resolve(assistant_id=agent_reference, user_id=user_id)
        except HTTPException:
            return {"deny": NO_APP}
        if not agent or not agent.database_capabilities.data_query:
            return {"deny": "智能体已关闭数据查询。"}
        aid = getattr(agent, "_application_id", None)
        result = await check_skill_access(user_id, aid, text, kind)
        if read.run_id and aid and result and result.get("deny"):
            from app.gateway.applications.experiences import observe

            await observe(user_id, aid, {}, 0, run_id=read.run_id, outcome="denied")
        return result

    from app.gateway.operations import window

    read.observe_verification = window.verification
    read.run_id = None
    read.application_route = route
    return read
