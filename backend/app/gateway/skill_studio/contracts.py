"""工坊只接受声明式规则。业务作者不接触物理列、连接或可执行脚本。"""

from collections.abc import Iterable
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
    require_balance: bool = False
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
    chart: Literal["table", "bar", "pie", "trend", "diverging", "stacked", "dual"] = "table"
    ranking: Literal["", "top", "bottom"] = ""
    limit: int = Field(default=10, ge=1, le=80)
    distribution: bool = False
    # 老蓝图不写入关闭值，保持既有签名和审批记录可重放。
    diagnostics: bool = Field(False, exclude_if=lambda value: not value)
    factor_asset: Key | None = None
    method: Literal["midpoint", "lmdi"] = "midpoint"


Outcome = Literal["available", "empty", "pending", "mixed"]


def summarize_states(states: Iterable[str]) -> Outcome:
    kinds = set(states)
    if kinds == {"value"}:
        return "available"
    if kinds == {"pending"}:
        return "pending"
    if kinds <= {"unavailable", "undefined"}:
        return "empty"
    return "mixed"


class ExpectedState(Strict):
    asset_id: Key
    # 蓝图和审批快照不携带组名、金额、基准原文。
    group_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: Literal["value", "pending", "unavailable", "undefined"]


class Case(Strict):
    month: Month
    expected: Outcome = "available"
    # 不给旧版案例补字段，以便按原有蓝图签名复核。
    states: list[ExpectedState] = Field(default_factory=list, max_length=2000, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def check_states(self):
        if self.expected == "mixed" and not self.states:
            raise ValueError("混合结果必须按指标和分组保存预期，请按回归口径重新试算。")
        if self.states:
            if len({(s.asset_id, s.group_key) for s in self.states}) != len(self.states):
                raise ValueError("同一指标和分组只能有一个预期状态。")
            if summarize_states(s.state for s in self.states) != self.expected:
                raise ValueError("回归预期与逐组状态不一致。")
        return self


class Condition(Strict):
    clause: Label
    asset_id: Key
    unit: Label
    op: Literal["gt", "lt", "ge", "le"]
    threshold: str = Field(pattern=r"^-?[0-9]{1,22}(?:\.[0-9]{1,10})?$")


class Reference(Strict):
    condition: Condition | None = None
    dataset: Key
    document: Key
    edition: Label
    valid_from: Month
    valid_until: Month
    companies: list[Key] = Field(default_factory=list, max_length=1500)


class Editing(Strict):
    """仅访谈接受未完成的标题、目的或空步骤。已有选择仍要逐项校验。"""

    title: Label | Literal[""] = ""
    purpose: str = Field(default="", max_length=600)
    steps: list[Step] = Field(default_factory=list, max_length=6)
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


class Blueprint(Editing):
    title: Label
    purpose: str = Field(min_length=2, max_length=600)
    steps: list[Step] = Field(min_length=1, max_length=6)


class Trial(Strict):
    month: Month
    end_month: Month | None = None
    comparison: Literal["", "同比", "环比"] = ""
    companies: list[Key] = Field(default_factory=list, max_length=1500)
    mode: Literal["live", "synthetic"] = "live"
    perspective: Literal["self", "company", "group", "denied"] = "self"

    @model_validator(mode="after")
    def check(self):
        if self.end_month:
            start, end = [int(x[:4]) * 12 + int(x[5:]) for x in (self.month, self.end_month)]
            if not 0 <= end - start < 12:
                raise ValueError("统计区间应按时间递增，最多十二个月。")
        if self.comparison and self.month[:4] == "1900":
            raise ValueError("比较月份超出支持范围。")
        if self.mode == "live" and self.perspective != "self":
            raise ValueError("切换身份仅可用于合成预览")
        return self


class Baseline(Strict):
    """对账值仅供本次试跑，避免写入蓝图、调度样本、模型提示和审批日志。"""

    month: Month
    asset_id: Key
    group: str = Field(default="", max_length=200)
    unit: str = Field(max_length=80)
    amount: str = Field(pattern=r"^-?[0-9]{1,22}(?:\.[0-9]{1,10})?$")
    tolerance: str = Field(default="0", pattern=r"^[0-9]{1,10}(?:\.[0-9]{1,10})?$")
    basis: Label


class Preview(Trial):
    baselines: list[Baseline] = Field(default_factory=list, max_length=2000)
    regression: bool = False

    @model_validator(mode="after")
    def check_regression(self):
        if self.regression and (self.mode != "live" or self.end_month or self.comparison or self.companies):
            raise ValueError("回归试算只支持本人全部授权公司的单月数据，不含对比。")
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
    action: Literal["approve", "reject", "publish", "disable", "revoke", "rollback"]
    reason: str = Field(min_length=2, max_length=500)
    epoch: int = Field(ge=0, default=0)


class Selection(Strict):
    asset_id: Key
    version: int = Field(ge=1, strict=True)


class Interview(Strict):
    message: str = Field(min_length=1, max_length=1000)
    current: Blueprint | None = None
    editing: Editing | None = None
    selections: list[Selection] = Field(default_factory=list, max_length=6)
    scope: Literal["draft", "trial"] = "draft"
    manual_fields: list[Literal["title", "purpose", "steps", "rules", "questions"]] = Field(default_factory=list, max_length=5)
    draft_id: Key | None = None
    revision: int = Field(default=0, ge=0)
    comparison: Literal["", "同比", "环比"] | None = None

    @model_validator(mode="after")
    def check_context(self):
        if self.editing is not None and self.current is not None:
            raise ValueError("请选择完整草稿或未完成的编辑内容。")
        if bool(self.draft_id) != bool(self.revision):
            raise ValueError("请提供本人草稿编号和当前修订号。")
        if len({s.asset_id for s in self.selections}) != len(self.selections):
            raise ValueError("同一指标一次只能选择一个版本。")
        return self


class Grant(Strict):
    actions: list[Operation] = Field(max_length=3)
    expected: list[Operation] | None = Field(default=None, max_length=3)


class Download(Strict):
    trial: Trial
    proof: Key
    format: Literal["docx", "xlsx", "pdf", "html"]
