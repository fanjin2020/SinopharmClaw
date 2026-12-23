"""关账来源声明、受限采集和观测状态转换。"""

import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import sqlalchemy as sa
from pydantic import Field, StringConstraints, model_validator

from app.gateway.applications import api_catalog, catalog, execute, query_budget
from app.gateway.applications.contracts import Name, Strict
from app.gateway.applications.sql_bounds import in_batches

MAX_ROWS = 4096
MAX_AGE = timedelta(minutes=15)
PROBE_TIMEOUT = 15
Status = Literal["arrived", "open", "closed", "reopened", "corrected", "withdrawn"]
APIPath = Annotated[str, StringConstraints(max_length=250, pattern=r"^(/[-a-zA-Z0-9_]+)+$")]
Month = Annotated[int, Field(ge=190001, le=219912)]


class Fields(Strict):
    company: Name
    ledger: Name
    month: Name
    status: Name
    batch: Name
    changed_at: Name

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.model_dump().values())) != 6:
            raise ValueError("状态字段必须分别指定")
        return self


class Contract(Strict):
    enabled: bool = True
    scheduled: bool = False
    view: Name | None = None
    api_path: APIPath | None = None
    rows_path: Annotated[str, StringConstraints(max_length=250, pattern=r"^([a-zA-Z0-9_-]+(\.[a-zA-Z0-9_-]+)*)?$")] = ""
    fields: Fields
    states: dict[Name, Status] = Field(min_length=2, max_length=30)
    ledgers: dict[Name, list[Name]] = Field(min_length=1, max_length=100)
    from_month: Month

    @model_validator(mode="after")
    def check_scope(self):
        if bool(self.view) == bool(self.api_path):
            raise ValueError("请选择一种关账状态来源")
        if (self.view and self.rows_path) or self.from_month % 100 not in range(1, 13):
            raise ValueError("请核对来源路径和起始月份")
        if "closed" not in self.states.values() or not {"open", "reopened", "withdrawn"}.intersection(self.states.values()):
            raise ValueError("必须声明已关账状态和至少一种失效状态")
        if any(not ledgers or len(ledgers) != len(set(ledgers)) for ledgers in self.ledgers.values()) or sum(map(len, self.ledgers.values())) > 100:
            raise ValueError("组织账套不能为空、重复或多于一百项")
        return self


class Approval(Strict):
    source_revision: int = Field(ge=1)
    expected_revision: int = Field(ge=0)
    reviewer: UUID | None = None
    contract: Contract


class Confirmation(Strict):
    source_revision: int = Field(ge=1)
    config_revision: int = Field(ge=1)
    company: Name
    ledger: Name
    month: Month
    expected_revision: int = Field(ge=1)


def utcstamp(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def stamp_age(value, now):
    return now - datetime.fromisoformat(value) if value else timedelta.max


def check_source(source, spec):
    cfg = source["config"]
    if source["kind"] == "database" and cfg.get("connection") != "system-hr" and spec.view in cfg.get("tables", []):
        return
    if source["kind"] == "api" and spec.api_path and cfg.get("method", "GET") == "GET":
        return
    raise ValueError("请先登记已选中的外部数据库状态视图，或使用已批准的 GET 来源")


def external_codes(source, spec):
    mapping = source["config"].get("company_map") or {}
    if mapping and any(company not in mapping for company in spec.ledgers):
        raise ValueError("探针组织范围缺少一一对应的来源编码")
    codes = {mapping.get(company, company): company for company in spec.ledgers}
    if len(codes) != len(spec.ledgers):
        raise ValueError("探针组织编码重复")
    return codes


def _assert_view(conn, schema, spec):
    inspector = sa.inspect(conn)
    if spec.view not in inspector.get_view_names(schema=schema):
        raise ValueError("仅允许已批准的状态视图")
    actual = {column["name"] for column in inspector.get_columns(spec.view, schema=schema)}
    if not set(spec.fields.model_dump().values()).issubset(actual):
        raise ValueError("权威状态视图缺少已声明字段")


async def fetch(source, spec):
    check_source(source, spec)
    codes = external_codes(source, spec)
    fields = spec.fields.model_dump()
    if spec.view:
        async with catalog.connection(source) as (conn, schema):
            await conn.run_sync(_assert_view, schema, spec)
            view = sa.table(spec.view, *(sa.column(field) for field in fields.values()), schema=schema)
            company_column = sa.cast(view.c[spec.fields.company], sa.String(100))
            ledger_column = sa.cast(view.c[spec.fields.ledger], sa.String(100))
            scope = sa.or_(*(sa.and_(company_column == external, in_batches(ledger_column, spec.ledgers[company])) for external, company in codes.items()))
            stmt = (
                sa.select(*(view.c[field] for field in fields.values()))
                .where(
                    scope,
                    sa.cast(view.c[spec.fields.month], sa.String(6)) >= str(spec.from_month),
                )
                .limit(MAX_ROWS + 1)
            )
            records = (await conn.execute(stmt)).mappings().all()
    else:
        # 状态路径只能相对已授权的 HTTPS 源，由服务端固定为 GET，忽略原接口查询参数。
        url = urlsplit(source["config"]["url"])._replace(path=spec.api_path, query="", fragment="").geturl()
        status_source = {**source, "config": {**source["config"], "url": url, "method": "GET"}}
        async with query_budget.budget.admit(source, "closing.status") as lease:
            token = await api_catalog._token(status_source)
            lease.connected()
            raw = await execute._fetch(status_source, access_token=token)
        payload = json.loads(raw, object_pairs_hook=api_catalog._unique)
        records = api_catalog._path(payload, spec.rows_path)
        if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
            raise ValueError("状态接口没有返回预定义的记录数组")
    if len(records) > MAX_ROWS:
        raise ValueError("状态记录超过上限，请缩小探针覆盖范围")
    return normalize_snapshot(records, fields, codes, spec)


def _part(value):
    return str(value).strip() if type(value) in (int, str) else ""


def normalize_snapshot(records, fields, codes, spec):
    snapshot = {}
    for record in records:
        # 只认预先声明的组织、账套与状态字段。源中的事实行数与最大月份完全不参与判断。
        if fields["company"] not in record:
            raise ValueError("状态来源缺少组织编码")
        company = codes.get(_part(record[fields["company"]]))
        if company is None:
            continue
        if not set(fields.values()).issubset(record):
            raise ValueError("权威记录缺少状态字段")
        ledger, month, raw, batch, changed = (record[fields[key]] for key in ("ledger", "month", "status", "batch", "changed_at"))
        ledger, batch = _part(ledger), _part(batch)
        if not ledger or not batch or len(batch) > 100:
            raise ValueError("账套或关账批次缺失")
        if ledger not in spec.ledgers[company]:
            continue
        month = _part(month)
        if len(month) != 6 or not month.isascii() or not month.isdigit() or int(month) % 100 not in range(1, 13) or int(month) > 219912:
            raise ValueError("来源关账月份无效")
        month = int(month)
        if month < spec.from_month:
            continue
        state = spec.states.get(_part(raw))
        if not state or not isinstance(changed, (str, datetime)):
            raise ValueError("来源状态或状态时间未获批准")
        when = datetime.fromisoformat(changed) if isinstance(changed, str) else changed
        if when.tzinfo is None or when > datetime.now(UTC) + timedelta(minutes=5):
            raise ValueError("来源状态时间须包含时区且不得超前")
        key = (company, ledger, month)
        if key in snapshot:
            raise ValueError("组织、账套、月重复，无法选择唯一权威状态")
        snapshot[key] = (state, batch, utcstamp(when))
    return snapshot


def transition(prior, observed):
    """相同观测保留确认。时间倒退、撤回和更正均能使旧确认失效。"""
    if observed is None:
        return {"available": False, "confirmed_by": None} if prior and prior["available"] else None
    status, batch, changed_at = observed
    if prior:
        previous = prior["event_status"], prior["batch"], prior["changed_at"]
        if observed == previous and (prior["available"] or prior["status"] == "reopened"):
            return None
        if changed_at < prior["changed_at"] or (changed_at == prior["changed_at"] and observed != previous):
            return {"available": False, "confirmed_by": None, "status": "reopened"} if prior["available"] else None
    if status in {"withdrawn", "corrected", "reopened"} or (prior and prior["status"] in {"confirmed", "pending", "reopened"} and status != "closed"):
        view_state = "reopened"
    else:
        view_state = "pending" if status == "closed" else status
    return dict(event_status=status, status=view_state, batch=batch, changed_at=changed_at, available=True, confirmed_by=None)
