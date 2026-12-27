"""后端保存和执行应用配置的统一校验规则。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator, model_serializer, model_validator

from app.data_targets import normalize_host
from sinopharm.persistence.agents.audience import AudienceDelta, AudiencePatch

from .derived_dimensions import DerivedDimension

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Keys = Annotated[list[Name], Field(max_length=100)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Recipients(Strict):
    user_ids: list[UUID]
    company_ids: list[UUID]


class FiscalCalendar(Strict):
    start_month: int = Field(ge=1, le=12, strict=True)
    effective_month: int = Field(ge=190001, le=219912, strict=True)

    @field_validator("effective_month")
    @classmethod
    def actual_month(cls, value):
        if not 1 <= value % 100 <= 12:
            raise ValueError("财历生效年月无效")
        return value


class Application(Strict):
    name: Name
    description: str = Field("", max_length=1000)
    keywords: Keys = []
    enabled: bool = True
    revision: int = 0
    user_ids: list[UUID] = []
    company_ids: list[UUID] = []
    agents: dict[str, bool] = {}
    selections: dict[str, Recipients | AudiencePatch] = {}
    delta: AudienceDelta | None = None
    fiscal_calendars: list[FiscalCalendar] | None = Field(None, max_length=64)


EXTERNAL_DATABASES = frozenset({"postgresql", "oracle", "mysql", "dameng", "vastbase"})


_INTERNAL = {"information_schema", "mysql", "sys", "performance_schema", "system", "sysaux", "xdb", "outln", "dbsnmp", "mdsys", "ctxsys", "ords_metadata"}


def business_schema(name):
    return bool(name and name == name.strip() and len(name) <= 63 and name.lower() not in _INTERNAL and not name.lower().startswith(("pg_", "sys$", "apex_")))


class SourceGovernance(Strict):
    closing_cache_enabled: bool = False
    shadow_regression_enabled: bool = False
    query_max_concurrency: int | None = Field(None, ge=1, le=32)
    query_execution_ms: int | None = Field(None, ge=1000, le=120_000)


class Source(Strict):
    impact_stamp: str | None = Field(default=None, min_length=64, max_length=64)
    name: Name
    kind: Literal["database", "web", "api"]
    connection: str = ""
    keywords: Keys = []
    enabled: bool = True
    revision: int = 0
    governance: SourceGovernance | None = None
    url: str = Field("", max_length=2000)
    secret: SecretStr | None = Field(None, max_length=2048)
    clear_secret: bool = False
    path: str = Field("", max_length=256)
    company_field: str = Field("", max_length=128)
    value_field: str = Field("", max_length=128)
    group_field: str = Field("", max_length=128)
    record_keys: list[Name] = Field(default_factory=list, max_length=8)
    snapshot_field: str = Field("", max_length=128)
    page_field: str = Field("", max_length=128)
    total_field: str = Field("", max_length=128)
    company_map: dict[Name, Name] = Field(default_factory=dict, max_length=5000)
    api_labels: dict[Name, Name] = Field(default_factory=dict, max_length=512)
    method: Literal["GET", "POST"] = "GET"
    readonly_post: bool = False
    page_param: str = Field("", max_length=64, pattern=r"^[A-Za-z0-9_]*$")
    size_param: str = Field("", max_length=64, pattern=r"^[A-Za-z0-9_]*$")
    page_size: int = Field(500, ge=1, le=5000)
    client_id: str = Field("", max_length=128)
    token_path: str = Field("", max_length=256, pattern=r"^(/[-a-zA-Z0-9_/]+)?$")
    host: str = Field("", max_length=255, pattern=r"^[A-Za-z0-9:._-]*$")
    port: int = Field(5432, ge=1, le=65535)
    username: str = Field("", max_length=255)
    database: str = Field("", max_length=255)
    db_schema: str = Field("public", max_length=63)
    tables: list[Name] = Field(default_factory=list, max_length=128)

    @field_validator("host", mode="before")
    @classmethod
    def parse_host(cls, value):
        if isinstance(value, str):
            value = value.strip()
        return normalize_host(value) if value else value

    @model_validator(mode="after")
    def validate_source(self):
        if len(set(self.company_map.values())) != len(self.company_map):
            raise ValueError("外部公司编码映射必须一一对应")
        if self.company_map and (self.kind == "web" or self.connection == "system-hr"):
            raise ValueError("编码映射仅适用于外部库和接口")
        if self.kind != "database" and self.connection:
            raise ValueError("非数据库来源不能指定数据库连接")
        if len(set(self.record_keys)) != len(self.record_keys):
            raise ValueError("记录唯一键不能重复")
        if (self.record_keys or self.snapshot_field or self.page_field) and not self.page_param:
            raise ValueError("分页校验字段仅用于分页接口")
        if self.kind != "api" and (self.method != "GET" or self.page_param or self.size_param or self.token_path or self.client_id):
            raise ValueError("只有 API 可以配置调用参数")
        if self.kind == "database":
            if not self.connection:
                raise ValueError("请选择数据库类型或已登记连接")
            if self.connection == "dameng":
                self.database = self.db_schema
            if self.connection == "mysql":
                self.db_schema = self.database
            if self.connection in EXTERNAL_DATABASES and not all([self.host, self.username, self.database, self.db_schema]):
                raise ValueError("请填写数据库主机、只读账号、数据库和模式")
            if self.connection in EXTERNAL_DATABASES and not business_schema(self.db_schema):
                raise ValueError("请选择业务模式，系统模式不开放学习")
        else:
            import httpx

            try:
                url = httpx.URL(self.url)
            except httpx.InvalidURL:
                raise ValueError("网址无效") from None
            if url.scheme != "https" or not url.host or url.userinfo or url.fragment or url.query:
                raise ValueError("请输入不含凭据、查询串和锚点的固定 HTTPS 地址")
            if not self.keywords:
                raise ValueError("网页和接口必须配置问答关键词")
            if self.kind == "api" and not self.company_field:
                raise ValueError("API 必须指定公司编码字段")
            if self.method == "POST" and not self.readonly_post:
                raise ValueError("使用 POST 前请确认这是只读查询接口")
            if bool(self.page_param) != bool(self.size_param) or (self.page_param and self.page_param == self.size_param):
                raise ValueError("页码与页大小参数须成对填写且不能重名")
            if bool(self.token_path) != bool(self.client_id) or self.token_path.startswith("//"):
                raise ValueError("请填写同一主机的令牌路径和客户端标识")
            if self.kind == "web" and (self.secret or self.company_field):
                raise ValueError("网页仅用于应用全体获授权人员可读的公共资料")
        return self


class Criterion(Strict):
    field: Name
    op: Literal["=", "!=", ">", "<", ">=", "<="] = "="
    value: Annotated[str, StringConstraints(min_length=1, max_length=120)]


class AggregationPolicy(Strict):
    time: Literal["禁止", "可加", "重算", "期末", "月均"] = "禁止"
    organization: Literal["禁止", "可加", "重算"] = "禁止"
    organization_basis: str = Field("", max_length=500)


class MetricUnits(Strict):
    storage: Name
    display: Name
    precision: int = Field(2, ge=0, le=8, strict=True)


class GlossaryRef(Strict):
    term_id: str = Field(max_length=36)
    version: int = Field(gt=0, strict=True)

    @field_validator("term_id")
    @classmethod
    def canonical_id(cls, value):
        return str(UUID(value))


class GlossaryRules(Strict):
    population: str = Field("", max_length=100)
    grain: str = Field("", max_length=100)
    aggregation: Literal["", "合计", "平均值", "去重数", "记录数", "非空数", "最大值", "最小值", "分布"] = ""
    dedup_key_type: str = Field("", max_length=100)
    time_additivity: Literal["", "可加", "半可加", "不可加"] = ""
    dimension: str = Field("", max_length=100)
    code_system: str = Field("", max_length=100)
    calendar: str = Field("", max_length=100)
    cardinality: Literal["", "一对一", "多对一", "多对多"] = ""
    leading_zero: Literal["", "保留", "不保留"] = ""
    validity: str = Field("", max_length=100)
    usage_scope: str = Field("", max_length=100)


class Metric(Strict):
    """基础指标仅引用字典内的字段，复合指标仅引用同一来源内的指标。"""

    name: Name
    aliases: str = Field("", max_length=300)
    unit: str = Field("", max_length=30)
    definition: str = Field("", max_length=500)
    table: str = Field("", max_length=255)
    field: str = Field("", max_length=255)
    operation: Literal["合计", "平均值", "去重数", "记录数", "非空数", "最大值", "最小值"] = "合计"
    time_key: str = Field("", max_length=255)
    time_mode: Literal["自动", "日期", "年月", "期末在职", "期初在职", "变动事件"] = "自动"
    filters: list[Criterion] = Field(default_factory=list, max_length=8)
    formula: str = Field("", max_length=500)
    aggregation: AggregationPolicy | None = None
    units: MetricUnits | None = None
    route: str = Field("", max_length=64)
    glossary_ref: GlossaryRef | None = None
    glossary_rules: GlossaryRules | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        for key in ("aggregation", "units", "glossary_ref", "glossary_rules"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class ReviewWorkspace(Strict):
    """仅记录审核位置和结论，不保存模型原文、提示词或数据样本。"""

    table: str = Field(max_length=255)
    decisions: dict[str, dict[str, Literal["local", "model", "manual", "ignored"]]] = Field(default_factory=dict)


class Knowledge(Strict):
    impact_stamp: str | None = Field(default=None, min_length=64, max_length=64)
    shadow_report_id: UUID | None = None
    workspace: ReviewWorkspace | None = None
    revision: int
    tables: dict
    relations: list[dict] = Field(max_length=2048)
    metrics: list[Metric] | None = Field(None, max_length=256)
    derived_dimensions: list[DerivedDimension] | None = Field(None, max_length=32)


class Advice(Strict):
    revision: int
    table: Name
    columns: list[str] | None = Field(default=None, min_length=1, max_length=24)
    offset: int = Field(0, ge=0)
    instruction: str = Field("", max_length=600)
    names: list[Name] = Field(default_factory=list, max_length=256)


class Trial(Strict):
    revision: int
    question: Annotated[str, StringConstraints(min_length=1, max_length=300)]


class Inspection(Knowledge):
    samples: dict[Name, Annotated[str, StringConstraints(pattern=r"^-?\d{1,16}(?:\.\d{1,8})?$")]] = Field(default_factory=dict, max_length=256)


class Version(Strict):
    revision: int


class Removal(Version):
    impact_stamp: str | None = Field(default=None, min_length=64, max_length=64)


class DatabaseTarget(Strict):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535, strict=True)
    revision: int = Field(ge=0, strict=True)
    enabled: bool = Field(strict=True)


class BrowseDatabase(Strict):
    db_schema: str | None = Field(None, min_length=1, max_length=63)


class TableSelection(BrowseDatabase):
    impact_stamp: str | None = Field(default=None, min_length=64, max_length=64)
    revision: int = Field(ge=1)
    tables: list[Name] = Field(min_length=1, max_length=128)
