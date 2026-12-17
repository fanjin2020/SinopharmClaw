"""工坊只接受声明式规则。业务作者不接触物理列、连接或可执行脚本。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[\w.-]+$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^<>\r\n\x00]+$")]
Month = Annotated[str, StringConstraints(pattern=r"^(19|20)\d{2}-(0[1-9]|1[012])$")]
Operation = Literal["author", "review", "publish"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Asset(Strict):
    name: Label
    meaning: str = Field(min_length=2, max_length=500)
    source_id: Key | None = None
    metric: Label | None = None
    joint_id: Key | None = None
    groups: list[Label] = Field(default_factory=lambda: ["公司"], max_length=12)
    allow_export: bool = False
    person_key: Key | None = None
    minimum_people: int = Field(default=1, ge=1, le=10000)
    closed_through: Month | None = None

    @model_validator(mode="after")
    def unique_mapping(self):
        if bool(self.joint_id) == bool(self.source_id) or bool(self.source_id) != bool(self.metric):
            raise ValueError("必须指定一个已发布的来源指标或联合指标")
        if self.joint_id and (set(self.groups) - {"公司"} or self.minimum_people > 1 or self.person_key):
            raise ValueError("联合口径仅可按公司对齐，不能推测跨源人员键")
        return self


class Step(Strict):
    asset_id: Key
    version: int = Field(ge=1)
    group: str = Field(default="", max_length=80)
    chart: Literal["table", "bar", "pie"] = "table"


class Case(Strict):
    month: Month
    expected: Literal["available", "empty", "pending"] = "available"


class Reference(Strict):
    dataset: Key
    document: Key
    edition: Label
    valid_from: Month
    valid_until: Month
    companies: list[Key] = Field(default_factory=list, max_length=1500)


class Blueprint(Strict):
    title: Label
    purpose: str = Field(min_length=2, max_length=600)
    steps: list[Step] = Field(min_length=1, max_length=6)
    questions: list[Label] = Field(default_factory=list, max_length=8)
    rules: list[Label] = Field(default_factory=list, max_length=10)
    cases: list[Case] = Field(default_factory=list, max_length=5)
    references: list[Reference] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def check(self):
        if len(set(s.asset_id for s in self.steps)) != len(self.steps):
            raise ValueError("同一资产仅能选一个口径与分组，避免由总计反推受限组")
        if len(set(c.month for c in self.cases)) != len(self.cases) or any(r.valid_from > r.valid_until for r in self.references):
            raise ValueError("回归期间重复或制度有效期倒置")
        return self


class Trial(Strict):
    month: Month
    companies: list[Key] = Field(default_factory=list, max_length=1500)
    mode: Literal["live", "synthetic"] = "live"
    perspective: Literal["self", "company", "group", "denied"] = "self"

    @model_validator(mode="after")
    def check(self):
        if self.mode == "live" and self.perspective != "self":
            raise ValueError("切换身份仅可用于合成预览")
        return self


class Save(Strict):
    body: Blueprint
    draft_id: Key | None = None
    revision: int = Field(default=0, ge=0)


class Apply(Strict):
    revision: int = Field(ge=1)
    agent_id: Key
    ticket: Key
    automatic: bool = False


class Decision(Strict):
    action: Literal["approve", "reject", "publish", "disable", "rollback"]
    reason: str = Field(min_length=2, max_length=500)
    epoch: int = Field(ge=0, default=0)


class Interview(Strict):
    message: str = Field(min_length=1, max_length=1000)
    current: Blueprint | None = None


class Grant(Strict):
    actions: list[Operation] = Field(max_length=3)


class Download(Strict):
    trial: Trial
    proof: Key
    format: Literal["docx", "xlsx", "pdf"]
