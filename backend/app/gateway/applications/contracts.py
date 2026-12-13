"""后端保存和执行应用配置的统一校验规则。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Keys = Annotated[list[Name], Field(max_length=100)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Recipients(Strict):
    user_ids: list[UUID]
    company_ids: list[UUID]


class Application(Strict):
    name: Name
    description: str = Field("", max_length=1000)
    keywords: Keys = []
    enabled: bool = True
    revision: int = 0
    user_ids: list[UUID] = []
    company_ids: list[UUID] = []
    agents: dict[str, bool] = {}
    selections: dict[str, Recipients] = {}


EXTERNAL_DATABASES = frozenset({"postgresql", "oracle", "mysql", "dameng", "vastbase"})


class Source(Strict):
    name: Name
    kind: Literal["database", "web", "api"]
    connection: str = ""
    keywords: Keys = []
    enabled: bool = True
    revision: int = 0
    url: str = Field("", max_length=2000)
    secret: SecretStr | None = Field(None, max_length=2048)
    clear_secret: bool = False
    path: str = Field("", max_length=256)
    company_field: str = Field("", max_length=128)
    value_field: str = Field("", max_length=128)
    group_field: str = Field("", max_length=128)
    total_field: str = Field("", max_length=128)
    host: str = Field("", max_length=255, pattern=r"^[A-Za-z0-9:._-]*$")
    port: int = Field(5432, ge=1, le=65535)
    username: str = Field("", max_length=255)
    database: str = Field("", max_length=255)
    db_schema: str = Field("public", max_length=63)
    tables: list[Name] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def validate_source(self):
        if self.kind == "database":
            if not self.connection:
                raise ValueError("请选择数据库类型或已登记连接")
            if self.connection == "dameng":
                self.database = self.db_schema
            if self.connection == "mysql":
                self.db_schema = self.database
            if self.connection in EXTERNAL_DATABASES and not all([self.host, self.username, self.database, self.db_schema, self.tables]):
                raise ValueError("请填写数据库信息和准许学习的表或视图")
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
            if self.kind == "web" and (self.secret or self.company_field):
                raise ValueError("网页仅用于应用全体获授权人员可读的公共资料")
        return self


class Knowledge(Strict):
    revision: int
    tables: dict
    relations: list[dict] = Field(max_length=2048)


class Version(Strict):
    revision: int
