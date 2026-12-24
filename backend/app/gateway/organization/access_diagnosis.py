"""仅以当前授权和已发布元数据编译测试账号的计划。"""

from typing import Literal

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.gateway.applications import catalog, federation, joint_preview, metric_read, metrics, runtime
from app.gateway.organization.controls import audit
from app.gateway.organization.result_scope import digest
from app.gateway.skill_studio import assets, release
from app.gateway.skill_studio.contracts import Blueprint, Trial
from sinopharm.persistence.agents.grants import AgentGrantStore
from sinopharm.persistence.agents.model import AgentRow
from sinopharm.persistence.applications import app_agents, app_sources, applications, member_apps
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.organization.access import department_ids
from sinopharm.persistence.organization.business import business_roles, employee_accounts
from sinopharm.persistence.organization.employment import employment_ok
from sinopharm.persistence.organization.model import OrganizationUnitRow as Unit
from sinopharm.persistence.studio import bindings, reviews, versions
from sinopharm.persistence.user.model import UserRow
from sinopharm.tools.hr_database import MetricRequest


class CheckTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: str = Field(min_length=1, max_length=100)
    agent: str = Field(min_length=1, max_length=100)


class MetricCheck(CheckTarget):
    kind: Literal["metric"]
    source: str = Field(min_length=1, max_length=100)
    query: MetricRequest


class JointCheck(CheckTarget):
    kind: Literal["joint"]
    joint: str = Field(min_length=1, max_length=100)
    query: joint_preview.Preview


class SkillCheck(CheckTarget):
    kind: Literal["skill"]
    skill: str = Field(min_length=1, max_length=100)
    trial: Trial


def agent_rows(app):
    return sa.select(AgentRow.id, AgentRow.name, AgentRow.config, AgentRow.user_id).join(app_agents, app_agents.c.agent_id == AgentRow.id).where(app_agents.c.app_id == app)


def skill_rows(app, agent):
    return (
        sa.select(bindings.c.draft_id, versions.c.body, versions.c.revision, bindings.c.epoch)
        .join(reviews, reviews.c.id == bindings.c.review_id)
        .join(versions, versions.c.id == reviews.c.version_id)
        .where(
            bindings.c.app_id == app,
            bindings.c.agent_id == agent,
            bindings.c.enabled.is_(True),
            bindings.c.revoked.is_(False),
            reviews.c.app_id == app,
            reviews.c.agent_id == agent,
            reviews.c.draft_id == bindings.c.draft_id,
            reviews.c.status == "published",
        )
    )


async def options(db, uid, app, agent):
    if not await db.scalar(sa.select(UserRow.id).where(UserRow.id == uid)):
        raise HTTPException(404, "账号不存在")
    output = {"applications": [], "agents": [], "metrics": [], "joints": [], "skills": []}
    if not app:
        output["applications"] = [dict(id=key, name=name) for key, name in await db.execute(sa.select(applications.c.id, applications.c.name).order_by(applications.c.name, applications.c.id))]
        return output
    output["agents"] = [dict(id=key, name=(config or {}).get("display_name") or name) for key, name, config, _ in await db.execute(agent_rows(app).order_by(AgentRow.name, AgentRow.id))]
    source_rows = sa.select(app_sources.c.id, app_sources.c.name, app_sources.c.published).where(app_sources.c.app_id == app, app_sources.c.kind.in_(("database", "api"))).order_by(app_sources.c.name, app_sources.c.id)
    output["metrics"] = [dict(source=key, label=label, name=metric["name"]) for key, label, published in await db.execute(source_rows) for metric in (published or {}).get("metrics", [])]
    joint_rows = sa.select(joint_rules.c.id, joint_rules.c.published).where(joint_rules.c.app_id == app).order_by(joint_rules.c.name, joint_rules.c.id)
    output["joints"] = [dict(id=key, name=published["rule"]["name"]) for key, published in await db.execute(joint_rows) if published]
    if agent:
        output["skills"] = [dict(id=key, name=body["title"], revision=revision) for key, body, revision, _ in await db.execute(skill_rows(app, agent))]
    return output


def source_metadata(row, plan):
    """仅回传计划相关表的授权列，不回传字段值、连接配置或凭据。"""
    pub = row["published"]
    graph = metrics.Graph(pub["metrics"])
    relevant = set()
    for key in plan.required:
        metric = graph.items[key]
        _, edges = catalog.scope_path(pub["tables"], pub["relations"], metric.table, metric.route)
        relevant.update((metric.table, *(edge["right"] for edge in edges)))
        if dimension := plan.dimensions[key]:
            relevant.add(dimension[0])
    fields = [
        dict(table=table, column=pub["tables"][table]["fields"][field]["label"], actions=sorted(actions))
        for (table, field), actions in sorted(row["columns"].items())
        if table in relevant and actions and pub["tables"][table]["fields"].get(field, {}).get("enabled")
    ]
    return dict(name=row["name"], version=federation.published_stamp(row)[:16], tables=sorted(relevant), fields=fields)


async def skill_plan(db, uid, body, target):
    from app.gateway.skill_studio.compute import windows

    item = await release.resolve(db, uid, body.app, body.agent, body.skill)
    blueprint = Blueprint.model_validate(item["body"])
    plans, stamp = await assets.prepare(db, uid, body.app, blueprint.steps, body.trial)
    current, prior = windows(body.trial)
    await assets.check_report_periods(db, body.app, blueprint, current, False)
    for month in dict.fromkeys([*current, *prior.values()]):
        _, version = await assets.prepare(db, uid, body.app, blueprint.steps, Trial(month=month, companies=body.trial.companies))
        if version != stamp:
            raise PermissionError
    codes = set(plans[0].scope.values())
    if any(ref.companies and not codes.issubset(ref.companies) for ref in blueprint.references):
        raise PermissionError
    target["references"] = bool(blueprint.references)
    target["sources"] = [source_metadata(row, part) for read in plans for _, row, part in (read.plan.inputs if read.joint else [(None, read.row, read.plan)])]
    target["export_allowed"] = all(read.plan.export and read.info["allow_export"] for read in plans)


async def check(db, uid, body, output):
    account = (await db.execute(sa.select(UserRow.disabled).where(UserRow.id == uid))).first()
    if not account:
        return "account_missing"
    output["bound"] = bool(await db.scalar(sa.select(employee_accounts.c.user_id).where(employee_accounts.c.user_id == uid)))
    if account.disabled:
        return "account_disabled"
    if not await db.scalar(sa.select(employment_ok(uid))):
        return "employment_inactive"
    if not await db.scalar(member_apps(uid).where(applications.c.id == body.app)):
        return "application_denied"
    agent = (await db.execute(agent_rows(body.app).where(AgentRow.id == body.agent))).first()
    if not agent:
        return "agent_wrong_application"
    if agent.user_id != uid and not await db.scalar(AgentGrantStore._for_recipient(sa.select(AgentRow.id), uid).where(AgentRow.id == body.agent)):
        return "agent_denied"
    from sinopharm.persistence.agents.base import parse_agent_config

    try:
        capabilities = parse_agent_config(agent.config or {}, agent.name).database_capabilities
    except ValidationError:
        return "agent_config_invalid"
    if not capabilities.data_query or body.kind == "skill" and not capabilities.skill_guidance:
        return "agent_capability"
    policy = await runtime._policy(db, uid, body.app)
    if not policy:
        return "application_denied"
    roles, companies, sources = policy
    output["roles"] = list(await db.scalars(sa.select(business_roles.c.name).where(business_roles.c.id.in_(roles)).order_by(business_roles.c.name)))
    output["scope"] = [{"code": code, "name": name} for code, name in await db.execute(sa.select(Unit.code, Unit.name).where(Unit.id.in_(department_ids(uid))).order_by(Unit.code, Unit.name))]
    if not roles:
        return "role_denied"
    codes = [code for _, code, _ in companies]
    selected = body.trial.companies if body.kind == "skill" else [body.query.company_code] if body.query.company_code else []
    if not codes or any(codes.count(code) != 1 for code in selected):
        return "organization_denied"
    try:
        if body.kind == "metric":
            source = next((row for row in sources if row["id"] == body.source), None)
            if not source or not source["published"]:
                return "publication_unavailable"
            output["version"] = federation.published_stamp(source)[:16]
            if not catalog.fresh_enough(source):
                return "publication_unavailable"
            if not source["permissions"]:
                return "table_or_column_denied"
            row, plan, _ = await metric_read.select_plan(db, uid, body.app, body.query, body.source)
            output.update(sources=[source_metadata(row, plan)], export_allowed=plan.export)
        elif body.kind == "joint":
            published = await db.scalar(sa.select(joint_rules.c.published).where(joint_rules.c.id == body.joint, joint_rules.c.app_id == body.app))
            if not published:
                return "publication_unavailable"
            output["version"] = digest(published)[:16]
            _, plan, _ = await joint_preview.select_plan(db, uid, body.app, body.joint, body.query)
            output.update(sources=[source_metadata(row, part) for _, row, part in plan.inputs], export_allowed=plan.export)
        else:
            item = (await db.execute(skill_rows(body.app, body.agent).where(bindings.c.draft_id == body.skill))).first()
            if not item:
                return "publication_unavailable"
            output["version"] = f"V{item.revision} · {item.epoch}"
            if body.trial.mode != "live":
                return "plan_invalid"
            await skill_plan(db, uid, body, output)
    except PermissionError:
        return "table_or_column_denied"
    except HTTPException as exc:
        if exc.status_code not in (403, 409, 422):
            raise
        return {403: "skill_plan_denied", 409: "publication_unavailable", 422: "plan_invalid"}[exc.status_code]
    except (ValueError, KeyError):
        return "plan_invalid"
    formats = capabilities.export_formats if output["export_allowed"] else []
    output.update(export_formats=formats, export_allowed=bool(formats))
    return "plan_ready"


async def diagnose(db, actor_id, uid, body):
    output = {"result_availability": "not_evaluated"}
    outcome = await check(db, uid, body, output)
    resource = {"source_id": body.source, "metrics": body.query.metrics} if body.kind == "metric" else {f"{body.kind}_id": getattr(body, body.kind)}
    await audit(db, "权限诊断", uid, actor_id=actor_id, diagnosis=outcome, resource_kind=body.kind, app_id=body.app, agent_id=body.agent, **resource)
    return dict(output, outcome=outcome, executable=outcome == "plan_ready")
