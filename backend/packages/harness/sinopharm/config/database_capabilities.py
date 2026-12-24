"""数据库智能体的调度选项，只能收窄当前账号与已绑定工具的能力。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ReportFormat = Literal["pdf", "docx", "xlsx"]


class DatabaseCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    auto_route: bool = True
    general_chat: bool = True
    data_query: bool = True
    skill_guidance: bool = True
    report_history: bool = True
    export_formats: list[ReportFormat] = Field(default_factory=lambda: ["pdf", "docx", "xlsx"], max_length=3)
