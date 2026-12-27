"""按审批版本维护来源关账观测，仅发布已确认的组织、账套、月份水位。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
import sqlalchemy as sa
from fastapi import HTTPException

from app.gateway.applications import closing_contract as contract
from app.gateway.data_sources import database
from app.gateway.organization.controls import audit
from sinopharm.persistence.applications import app_sources, applications
from sinopharm.persistence.closing import closing_configs as configs
from sinopharm.persistence.closing import closing_periods as periods
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.studio import assets
from sinopharm.persistence.user.model import UserRow

logger = logging.getLogger(__name__)
MANUAL_INTERVAL = timedelta(seconds=30)
SCHEDULED_INTERVAL = timedelta(minutes=5)
LABELS = {
    "arrived": "已到数",
    "open": "开放期",
    "pending": "待确认",
    "confirmed": "已关账",
    "reopened": "重开",
}


def _conflict():
    return HTTPException(409, "关账状态或审批版本已变化，请刷新后重试")


async def _rows(db, aid, sid, *, lock=False):
    app_query = sa.select(applications.c.revision, applications.c.enabled).where(applications.c.id == aid)
    source_query = sa.select(app_sources).where(app_sources.c.id == sid, app_sources.c.app_id == aid)
    config_query = sa.select(configs).where(configs.c.source_id == sid)
    # 审批、探针和确认均按应用、来源、配置的次序加锁。
    if lock:
        app_query, source_query, config_query = (stmt.with_for_update() for stmt in (app_query, source_query, config_query))
    app = (await db.execute(app_query)).mappings().first()
    source = (await db.execute(source_query)).mappings().first()
    if not app or not source:
        raise HTTPException(404, "应用数据源不存在")
    config = (await db.execute(config_query)).mappings().first()
    return app, source, config


async def _active_reviewer(db, config):
    return bool(
        await db.scalar(
            sa.select(UserRow.id).where(
                UserRow.id == config["reviewer"],
                UserRow.disabled.is_(False),
                UserRow.system_role == "admin",
            )
        )
    )


def _current(config, app, source):
    return bool(config and config["contract"].get("enabled") and app["enabled"] and source["enabled"] and config["source_revision"] == source["revision"] and config["app_revision"] == app["revision"])


def _fresh(config, now):
    return bool(config["health"] == "ok" and config["observed_at"] >= config["started_at"] and contract.stamp_age(config["observed_at"], now) <= contract.MAX_AGE)


def _fence(app, source, config):
    live_app = (
        sa.select(applications.c.id)
        .where(
            applications.c.id == source["app_id"],
            applications.c.revision == app["revision"],
            applications.c.enabled.is_(True),
        )
        .exists()
    )
    live_source = (
        sa.select(app_sources.c.id)
        .where(
            app_sources.c.id == source["id"],
            app_sources.c.revision == source["revision"],
            app_sources.c.enabled.is_(True),
        )
        .exists()
    )
    live_owner = (
        sa.select(UserRow.id)
        .where(
            UserRow.id == config["reviewer"],
            UserRow.disabled.is_(False),
            UserRow.system_role == "admin",
        )
        .exists()
    )
    return sa.and_(configs.c.source_id == source["id"], configs.c.revision == config["revision"], live_app, live_source, live_owner)


def _key(sid, company, ledger, month):
    return sa.and_(periods.c.source_id == sid, periods.c.company == company, periods.c.ledger == ledger, periods.c.month == month)


async def _impact(db, aid, sid):
    # 工坊版本不可变。仅提示关联资产及版本，保留既有资产版本审批链。
    links = await db.execute(
        sa.select(joint_rules.c.id, joint_rules.c.published).where(
            joint_rules.c.app_id == aid,
            joint_rules.c.published.is_not(None),
        )
    )
    related = [key for key, published in links if sid in (published or {}).get("snapshots", {})]
    mapping = assets.c.mapping["source_id"].as_string() == sid
    if related:
        mapping = sa.or_(mapping, assets.c.mapping["joint_id"].as_string().in_(related))
    cols = (assets.c.asset_id, assets.c.version, assets.c.definition)
    query = (
        sa.select(*cols)
        .where(
            assets.c.app_id == aid,
            assets.c.enabled.is_(True),
            assets.c.mapping["source_id"].as_string() == sid,
        )
        .order_by(assets.c.asset_id, assets.c.version.desc())
        .limit(101)
    )
    candidates = (await db.execute(query)).all()
    return {
        "assets": [dict(id=key, version=version, name=body.get("name", key), closed_through=body.get("closed_through")) for key, version, body in candidates[:100]],
        "truncated": len(candidates) > 100,
    }


async def review(aid, sid, uid):
    async with database.require_session_factory()() as db:
        app, source, config = await _rows(db, aid, sid)
        current = _current(config, app, source) and await _active_reviewer(db, config)
        now = datetime.now(UTC)
        fresh = current and _fresh(config, now)
        items = []
        confirmed = {}
        if config:
            query = sa.select(periods).where(periods.c.source_id == sid).order_by(periods.c.month.desc(), periods.c.company, periods.c.ledger)
            for row in (await db.execute(query)).mappings():
                valid = fresh and row["available"]
                if valid and row["status"] == "confirmed":
                    confirmed.setdefault(row["month"], set()).add((row["company"], row["ledger"]))
                state = LABELS[row["status"]] if valid or (fresh and row["status"] == "reopened") else "完整性未知"
                items.append(
                    {
                        "company": row["company"],
                        "ledger": row["ledger"],
                        "month": row["month"],
                        "state": state,
                        "batch": row["batch"],
                        "changed_at": row["changed_at"],
                        "revision": row["revision"],
                        "can_confirm": bool(valid and row["status"] == "pending" and config["reviewer"] == uid),
                    }
                )
        approved_closed_through = None
        if confirmed:
            spec = config["contract"]
            expected = {(company, ledger) for company, ledgers in spec["ledgers"].items() for ledger in ledgers}
            for month in _months(spec["from_month"], max(confirmed), end_exclusive=False):
                if confirmed.get(month) != expected:
                    break
                approved_closed_through = month
        return {
            "source_revision": source["revision"],
            "approved_closed_through": approved_closed_through,
            "revision": config["revision"] if config else 0,
            "contract": config["contract"] if config else None,
            "reviewer": config["reviewer"] if config else None,
            "current": current,
            "fresh": fresh,
            "health": config["health"] if config else "unconfigured",
            "observed_at": config["observed_at"] if config else None,
            "items": items,
            "impact": await _impact(db, aid, sid),
            "tables": source["config"].get("tables", []) if source["kind"] == "database" else [],
        }


async def approve(aid, sid, uid, body):
    async with database.require_session_factory()() as db, db.begin():
        app, source, previous = await _rows(db, aid, sid, lock=True)
        if body.source_revision != source["revision"] or body.expected_revision != (previous["revision"] if previous else 0):
            raise _conflict()
        spec = body.contract
        reviewer = str(body.reviewer or uid)
        if not spec.enabled and not previous:
            raise ValueError("此来源尚未登记关账审批")
        if spec.enabled:
            contract.check_source(source, spec)
            contract.external_codes(source, spec)
            if not app["enabled"] or not source["enabled"]:
                raise ValueError("应用或来源已停用")
            if not await _active_reviewer(db, {"reviewer": reviewer}):
                raise ValueError("请指定已启用且可进入管理台的数据负责人账号")
        key = configs.c.source_id == sid
        values = dict(
            source_revision=source["revision"],
            app_revision=app["revision"],
            revision=body.expected_revision + 1,
            contract=spec.model_dump(),
            reviewer=reviewer,
            attempt=0,
            epoch=0,
            observed_at=None,
            health="unobserved",
            # 配置改动也不得绕过同一来源的访问间隔。
            started_at=previous["started_at"] if previous else None,
        )
        if previous:
            if not (await db.execute(configs.update().where(key, configs.c.revision == body.expected_revision).values(**values))).rowcount:
                raise _conflict()
            await db.execute(periods.delete().where(periods.c.source_id == sid))
        else:
            await db.execute(configs.insert().values(source_id=sid, **values))
        await audit(db, "审批关账状态来源" if spec.enabled else "撤回关账状态来源审批", sid, actor_id=uid, 应用=aid, 版本=values["revision"], 定时=spec.scheduled, 负责人=reviewer)
    return await review(aid, sid, uid)


async def probe(aid, sid, *, uid=None, expected_revision=None, source_revision=None):
    """采集事务在外部连接前释放，完成后按同一审批及尝试号原子写入。"""
    clock = datetime.now(UTC)
    async with database.require_session_factory()() as db, db.begin():
        app, source, config = await _rows(db, aid, sid, lock=True)
        if not _current(config, app, source) or not await _active_reviewer(db, config):
            if uid is None:
                return
            raise _conflict()
        spec = contract.Contract.model_validate(config["contract"])
        if uid is None:
            if not spec.scheduled:
                return
        elif expected_revision != config["revision"] or source_revision != source["revision"]:
            raise _conflict()
        interval = SCHEDULED_INTERVAL if uid is None else MANUAL_INTERVAL
        if contract.stamp_age(config["started_at"], clock) < interval:
            if uid is None:
                return
            raise HTTPException(429, "此来源探针刚运行，请稍后重新读取状态")
        attempt = config["attempt"] + 1
        gate = _fence(app, source, config)
        claimed = await db.execute(
            configs.update()
            .where(gate, configs.c.attempt == config["attempt"])
            .values(
                attempt=attempt,
                started_at=contract.utcstamp(clock),
            )
        )
        if not claimed.rowcount:
            if uid is None:
                return
            raise _conflict()
    try:
        async with asyncio.timeout(contract.PROBE_TIMEOUT):
            snapshot = await contract.fetch(source, spec)
        health = "ok"
    except (TimeoutError, httpx.TimeoutException, sa.exc.TimeoutError):
        snapshot, health = None, "timeout"
    except Exception as exc:
        # 来源错误可能含业务响应或凭据。只记录异常类型，响应保留固定状态。
        logger.warning("关账状态探针读取失败 (%s)", type(exc).__name__)
        snapshot, health = None, "unavailable"

    async with database.require_session_factory()() as db, db.begin():
        app, source, current = await _rows(db, aid, sid, lock=True)
        if not _current(current, app, source) or current["revision"] != config["revision"] or current["attempt"] != attempt or not await _active_reviewer(db, current):
            if uid is None:
                return
            raise _conflict()
        counts = {}
        if snapshot is not None:
            counts = await _record(db, sid, snapshot)
            if counts is None:
                counts, health = {}, "unavailable"
        updated = await db.execute(
            configs.update()
            .where(gate, configs.c.attempt == attempt)
            .values(
                health=health,
                observed_at=contract.utcstamp(datetime.now(UTC)),
                epoch=current["epoch"] + int(bool(counts) or health != current["health"]),
            )
        )
        if not updated.rowcount:
            raise _conflict()
        await audit(db, "运行关账状态探针", sid, actor_id=uid or "system", 应用=aid, 版本=current["revision"], 尝试=attempt, 健康=health, 状态变化=counts)
    if uid is not None:
        return await review(aid, sid, uid)


async def _record(db, sid, snapshot):
    rows = (await db.execute(sa.select(periods).where(periods.c.source_id == sid))).mappings()
    previous = {(r["company"], r["ledger"], r["month"]): r for r in rows}
    # 不因缺行或重复出现而回退代次。全量来源持续扩大时超过上限即撤下水位。
    if len(previous.keys() | snapshot.keys()) > contract.MAX_ROWS:
        return None
    counts = {}
    journal = []
    inserts, updates = [], []
    columns = ("event_status", "status", "batch", "changed_at", "revision", "available", "confirmed_by")
    for key in sorted(previous.keys() | snapshot.keys()):
        former = previous.get(key)
        values = contract.transition(former, snapshot.get(key))
        if values is None:
            continue
        company, ledger, month = key
        revision = former["revision"] + 1 if former else 1
        if former:
            fields = {name: values.get(name, former[name]) for name in columns}
            updates.append(dict(fields, revision=revision, key_company=company, key_ledger=ledger, key_month=month))
        else:
            inserts.append(dict(source_id=sid, company=company, ledger=ledger, month=month, revision=revision, **values))
        state = values.get("status", "unavailable") if values.get("available") else "unavailable"
        counts[state] = counts.get(state, 0) + 1
        journal.append(dict(组织=company, 账套=ledger, 月份=month, 旧状态=former["status"] if former else None, 状态=state, 代次=revision))
    if inserts:
        await db.execute(periods.insert(), inserts)
    if updates:
        key = _key(sid, *(sa.bindparam("key_" + part) for part in ("company", "ledger", "month")))
        await db.execute(periods.update().where(key).values(**{name: sa.bindparam(name) for name in columns}), updates)
    if journal:
        # 按组织、账套和期间保留更正与重开的代次；不写入原始响应或外库凭据。
        await audit(db, "关账观测代次变更", sid, actor_id="system", 变更=journal)
    return counts


async def confirm(aid, sid, uid, body):
    async with database.require_session_factory()() as db, db.begin():
        app, source, config = await _rows(db, aid, sid, lock=True)
        if not config or config["reviewer"] != uid or not await _active_reviewer(db, config):
            raise HTTPException(403, "仅登记的数据负责人可以确认关账状态")
        if not _current(config, app, source) or config["revision"] != body.config_revision or source["revision"] != body.source_revision or not _fresh(config, datetime.now(UTC)):
            raise _conflict()
        fenced = await db.execute(
            configs.update()
            .where(
                _fence(app, source, config),
                configs.c.attempt == config["attempt"],
                configs.c.epoch == config["epoch"],
            )
            .values(epoch=configs.c.epoch + 1)
        )
        if not fenced.rowcount:
            raise _conflict()
        key = _key(sid, body.company, body.ledger, body.month)
        changed = await db.execute(
            periods.update()
            .where(
                key,
                periods.c.revision == body.expected_revision,
                periods.c.available.is_(True),
                periods.c.status == "pending",
                periods.c.event_status == "closed",
            )
            .values(status="confirmed", confirmed_by=uid, revision=body.expected_revision + 1)
        )
        if not changed.rowcount:
            raise _conflict()
        await audit(db, "负责人确认关账", sid, actor_id=uid, 应用=aid, 组织=body.company, 账套=body.ledger, 期间=body.month, 审批版本=body.config_revision, 状态版本=body.expected_revision + 1)
    return await review(aid, sid, uid)


def _months(start, end, *, end_exclusive):
    if type(start) is not int or type(end) is not int or not 190001 <= start <= end <= 219912 or any(m % 100 not in range(1, 13) for m in (start, end)):
        return ()
    begin = start // 100 * 12 + start % 100 - 1
    stop = end // 100 * 12 + end % 100 - int(end_exclusive)
    return tuple(n // 12 * 100 + n % 12 + 1 for n in range(begin, stop))


async def read_watermark(db, source, company_codes, start, end, *, end_exclusive=False):
    """只读已授权查询范围的水位。调用方必须传实际查询的完整组织编码集合。"""
    incomplete = dict(complete=False, epoch=None, closed_through=None, status="完整性未知")
    months = _months(start, end, end_exclusive=end_exclusive)
    companies = set(company_codes) if not isinstance(company_codes, str) else set()
    if not companies or not months:
        return incomplete
    sid = source["id"]
    app, live, config = await _rows(db, source["app_id"], sid)
    if live["revision"] != source["revision"] or not _current(config, app, live) or not _fresh(config, datetime.now(UTC)) or not await _active_reviewer(db, config):
        return incomplete
    approved = config["contract"]["ledgers"]
    keys = {(company, ledger, month) for company in companies for ledger in approved.get(company, ()) for month in months}
    if not companies.issubset(approved) or not keys or len(keys) > contract.MAX_ROWS:
        return incomplete
    scoped = (
        sa.select(periods)
        .join(configs, configs.c.source_id == periods.c.source_id)
        .where(
            periods.c.source_id == sid,
            _fence(app, live, config),
            configs.c.epoch == config["epoch"],
            configs.c.attempt == config["attempt"],
            periods.c.company.in_(companies),
            periods.c.month.between(months[0], months[-1]),
        )
    )
    records = {(r["company"], r["ledger"], r["month"]): r for r in (await db.execute(scoped)).mappings()}
    present = {key: records[key] for key in keys if key in records and records[key]["available"]}
    closed = {key for key, row in present.items() if row["status"] == "confirmed"}
    if closed == keys:
        # 审批版本、健康代次和每个组织账套期间的观测版本共同构成数据代次。
        versions = ",".join(str(present[key]["revision"]) for key in sorted(keys))
        return dict(complete=True, epoch=f"{config['revision']}:{config['epoch']}:{versions}", closed_through=months[-1], status="已关账")
    labels = {row["status"] for row in present.values()}
    if any(records[key]["status"] == "reopened" for key in keys & records.keys()):
        return {**incomplete, "status": "重开"}
    if "pending" in labels:
        return {**incomplete, "status": "待确认"}
    if keys == present.keys() and "arrived" in labels and "open" not in labels:
        return {**incomplete, "status": "已到数"}
    if keys == present.keys() and "open" in labels:
        return {**incomplete, "status": "开放期"}
    return incomplete


async def studio_epochs(db, sources):
    """把适用来源的治理代次纳入工坊试跑、审批和结果复验。"""
    if not sources:
        return {}
    query = (
        sa.select(
            configs,
            applications.c.enabled.label("app_enabled"),
            applications.c.revision.label("live_app_revision"),
            app_sources.c.revision.label("live_source_revision"),
            app_sources.c.enabled.label("source_enabled"),
            UserRow.id.label("active_reviewer"),
        )
        .join(app_sources, app_sources.c.id == configs.c.source_id)
        .join(
            applications,
            applications.c.id == app_sources.c.app_id,
        )
        .outerjoin(
            UserRow,
            sa.and_(UserRow.id == configs.c.reviewer, UserRow.disabled.is_(False), UserRow.system_role == "admin"),
        )
        .where(configs.c.source_id.in_(sources))
    )
    now = datetime.now(UTC)
    return {
        row["source_id"]: (
            row["revision"],
            row["epoch"],
            bool(
                row["active_reviewer"]
                and _fresh(row, now)
                and _current(
                    row,
                    {"revision": row["live_app_revision"], "enabled": row["app_enabled"]},
                    {"revision": row["live_source_revision"], "enabled": row["source_enabled"]},
                )
            ),
        )
        for row in (await db.execute(query)).mappings()
    }


async def studio_confirmed_months(db, source_id, company_codes):
    """仅枚举本人全部组织及账套交集。实际读取仍由 studio_closed 逐月复核当前审批和新鲜度。"""
    companies = set(company_codes)
    spec = await db.scalar(sa.select(configs.c.contract).where(configs.c.source_id == source_id))
    if not spec or not companies or not companies.issubset(spec["ledgers"]):
        return set()
    approved = {(company, ledger) for company in companies for ledger in spec["ledgers"][company]}
    query = sa.select(periods.c.company, periods.c.ledger, periods.c.month).where(periods.c.source_id == source_id, periods.c.company.in_(companies), periods.c.available.is_(True), periods.c.status == "confirmed")
    counts = {}
    for company, ledger, key in await db.execute(query):
        if (company, ledger) in approved:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count == len(approved)}


async def studio_closed(db, sources, company_codes, month):
    configured = await studio_epochs(db, {row["id"] for row in sources})
    for row in sources:
        epoch = configured.get(row["id"])
        if epoch and (not epoch[2] or not (await read_watermark(db, row, company_codes, month, month))["complete"]):
            return False
    return True


async def watch_probes():
    """后台只轮询显式开启的审批。故障记录保持可见，分类读取保守降级。"""
    while True:
        try:
            factory = database.require_session_factory()
            async with factory() as db:
                query = (
                    sa.select(app_sources.c.app_id, app_sources.c.id)
                    .join(configs, configs.c.source_id == app_sources.c.id)
                    .where(
                        app_sources.c.enabled.is_(True),
                        configs.c.contract["enabled"].as_boolean().is_(True),
                        configs.c.contract["scheduled"].as_boolean().is_(True),
                    )
                    .order_by(configs.c.started_at.asc().nulls_first(), app_sources.c.id)
                )
                rows = (await db.execute(query)).all()
            for aid, sid in rows:
                try:
                    await probe(aid, sid)
                except Exception as exc:
                    logger.warning("未能提交定时关账探针 (%s)", type(exc).__name__)
        except Exception as exc:
            logger.warning("未能读取定时关账探针计划 (%s)", type(exc).__name__)
        await asyncio.sleep(60)
