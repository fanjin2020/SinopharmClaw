"""登录身份属于当前会话，智能体创建者及历史消息不能决定回答中的员工。"""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelResponse
from langchain_core.messages import AIMessage

from deerflow.utils.messages import get_original_user_content_text, is_real_user_message


def identity_intent(question: str) -> str | None:
    # 只接管独立的身份提问，复合统计、引用、翻译和其他员工查询仍由原调度处理。
    text = re.sub(r"[\s，,？！!?。.]", "", question.strip().lower())
    text = re.sub(r"^(?:你好|请问|麻烦|请|想知道|你能不能告诉我|你能告诉我|能否告诉我|告诉我|说一下|说说)+", "", text)
    text = re.sub(r"(?:呢|吗|呀|啊|嘛|(?<!什)么)$", "", text)
    if re.fullmatch(r"(?:你|您)(?:到底|究竟)?(?:是谁|的?身份是(?:谁|什么)|叫(?:什么|啥)(?:名字)?|的?(?:姓名|名字)是(?:什么|啥))|介绍(?:一下)?你自己|whoareyou", text):
        return "assistant"
    if re.fullmatch(
        r"(?:我|本人|当前登录(?:的)?(?:人|员工|用户|账号)|登录用户)(?:到底|究竟)?(?:是谁|的?身份是(?:谁|什么)|叫(?:什么|啥)(?:名字)?|的?(?:姓名|名字)是(?:什么|啥)|"
        r"(?:属于|在哪|在|是|所属|的所属|的)?(?:哪|哪个|哪家|什么)?(?:个)?(?:公司|单位|部门)(?:的|名称|是什么)?|的?公司是哪家)|whoami",
        text,
    ):
        return "self"
    return None


def identity_reply(intent, profile):
    intro = "我是国药云智的智能助手。" if intent == "assistant" else ""
    if not profile:
        return intro + "当前登录账号没有可用的员工绑定，请联系管理员核对账号和在职记录。"
    name, company, department = profile
    return intro + f"您是{name}，所属公司为{company}" + (f"，所在部门为{department}" if department else "") + "。"


class AccountIdentityMiddleware(AgentMiddleware):
    def __init__(self, user_id: str, *, reader=None, database_agent: bool = False):
        self.user_id = user_id
        self._reader = reader
        self._database_agent = database_agent

    async def awrap_model_call(self, request, handler):
        question = next((m for m in reversed(request.messages) if is_real_user_message(m)), None)
        if question is None:
            return await handler(request)
        text = get_original_user_content_text(question.content, question.additional_kwargs)
        intent = identity_intent(text)
        if not intent:
            if not self._database_agent and not question.additional_kwargs.get("referenced_message_contexts"):
                from deerflow.tools.employee_questions import personal_question

                if personal_question(text, [], datetime.now(ZoneInfo("Asia/Shanghai")).date()):
                    return ModelResponse(result=[AIMessage(content="本会话没有本人档案查询能力。请切换到已绑定系统人力库的智能体，再查询您的个人信息。")])
            return await handler(request)
        # 已授权的人力智能体可以在本人身份答复中带上岗位。基础登录身份不以拥有业务角色为前提。
        if intent == "self" and self._reader and request.tools:
            from deerflow.tools.hr_database import HRDatabaseQuery

            data = await self._reader(HRDatabaseQuery(action="my_profile", section="identity"))
            if fields := data.get("my_profile"):
                reply = identity_reply(intent, (fields["姓名"], fields["所属公司"], fields["所在部门"]))
                if fields.get("岗位"):
                    reply = reply.rstrip("。") + f"，岗位为{fields['岗位']}。"
                return ModelResponse(result=[AIMessage(content=reply)])

        from deerflow.persistence.engine import get_session_factory
        from deerflow.persistence.organization.administration import account_profile

        sessions = get_session_factory()
        profile = None
        if sessions and self.user_id:
            async with sessions() as session:
                row = (await session.execute(account_profile(self.user_id))).mappings().first()
                today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
                if row and not row["disabled"] and row["active"] and row["employee_name"] and row["effstatus"] == "有效" and row["ismainjob"] == "主职" and row["begindate"] <= today and (not row["enddate"] or row["enddate"] >= today):
                    profile = (row["employee_name"], row["company_name"], row["deptname"])
        return ModelResponse(result=[AIMessage(content=identity_reply(intent, profile))])
