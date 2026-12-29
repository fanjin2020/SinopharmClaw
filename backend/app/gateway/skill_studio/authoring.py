"""访谈只产生可编辑建议。模型、草稿和候选都不代替执行前的授权复核。"""

import re
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import ValidationError

from app.gateway.applications import catalog
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.studio import assets as registry

from . import access, assets, workflow
from .authoring_model import DraftSuggestion as DraftSuggestion
from .authoring_model import advise, enrich_options, model_gate, rank_candidates
from .authoring_model import parse_suggestion as parse_suggestion
from .contracts import Blueprint, Editing, Trial
from .interview_intent import Clarify, adjust_steps, parse_intent, resolve_targets, trial_restrictions
from .interview_intent import _fuzzy_candidates as _fuzzy_candidates
from .interview_sync import synchronize, text_conflicts


async def registry_view(db, app):
    from app.gateway.dispatching.runtime import source_kind

    choices = []
    sources = {}
    joints = {}
    columns = [c for c in app_sources.c if c.name not in ("secret", "draft")]
    for row in (await db.execute(sa.select(*columns).where(app_sources.c.app_id == app, app_sources.c.enabled.is_(True)))).mappings():
        if not row["published"] or source_kind(row) not in ("database", "api") or not catalog.fresh_enough(row):
            continue
        sources[row["id"]] = row
        for item in row["published"].get("metrics", []):
            choices.append(dict(source_id=row["id"], metric=item["name"], name=item["name"], source=row["name"], unit=item.get("unit", ""), meaning=item.get("definition", "")))
    for row in (await db.execute(sa.select(joint_rules).where(joint_rules.c.app_id == app, joint_rules.c.published.is_not(None)))).mappings():
        core = row["published"]["rule"]
        joints[row["id"]] = assets.joint_mapping(row)
        choices.append(dict(joint_id=row["id"], name=core["name"], unit=core["unit"], source="跨源联合指标"))
    history = []
    for row in (await db.execute(sa.select(registry).where(registry.c.app_id == app).order_by(registry.c.created_at.desc()))).mappings():
        meta = row["mapping"]
        source = sources.get(meta.get("source_id"))
        # 联合指标与单源指标都按登记时的口径签名检查，不能由同名版本接替。
        if "joint_id" in meta:
            stale = joints.get(meta["joint_id"]) != meta
        else:
            stale = not source or not assets.matches_source(meta, source)
        history.append({**assets.public(row), "person_key": meta.get("person_key"), "stale": stale, "source_id": meta.get("source_id"), "metric": meta.get("metric"), "joint_id": meta.get("joint_id")})
    return {"choices": choices, "history": history, "roles": await access.roles(db, app)}


def _default_preview_month(steps, allowed):
    closed = [allowed[(s.asset_id, s.version)].get("closed_through") for s in steps if (s.asset_id, s.version) in allowed]
    valid = sorted(m for m in closed if isinstance(m, str) and re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", m))
    if valid and len(valid) == len(steps):
        return valid[0]
    prev = (datetime.now(UTC) + timedelta(hours=8)).replace(day=1) - timedelta(days=1)
    return prev.strftime("%Y-%m")


def guided(body, options, old, message, comparison, *, scope="draft"):
    # 访谈不替用户选分母、填写基准或批准案例。
    data = body.model_dump()
    names = {"title": "标题", "purpose": "目的", "rules": "呈现规则", "questions": "示例问题", "steps": "指标与图表", "comparison": "试跑对比"}
    fields = [k for k in names if k in data and data[k] != old.get(k, [])]
    if comparison is not None:
        fields.append("comparison")
    changed = [names[k] for k in fields]
    selected = [options[s.asset_id, s.version] for s in body.steps]
    dates = {x.get("closed_through") for x in selected}
    cards = []
    if None in dates:
        cards.append("部分指标未声明结账月。请核实可用期间，不能把未来月份当成零。")
    if len(dates - {None}) > 1:
        cards.append("结账月不一致。共同已结账期间最晚到 " + min(dates - {None}) + "。")
    if re.search(r"人均|平均|占比|比率", message + body.purpose + body.title):
        cards.append("请确认分母是期末数、期间平均数还是去重数。只能选择审批通过的相应指标。")
    if not body.cases:
        cards.append("请选已结账月和缺数或未结账月，按独立台账填写预期结果。")
    elif scope == "draft" and fields:
        cards.append("回归预期未改动，请复测 " + "、".join(c.month for c in body.cases) + " 并重新核对独立基准。")
    if any(x.get("require_balance") for x in selected):
        cards.append("该口径要求逐组对账，请在本人试跑时提供独立基准。")
    if old and "questions" in fields:
        cards.append("修改后的示例问题用于调度前仍需审核。")
    if old and "steps" in fields:
        cards.append("请复核改动后的分组、图表和展示范围。")
    if scope == "trial":
        conflicts = {}
        summary = "只调整本次试跑的对比方式，保留草稿内容。"
    else:
        conflicts = text_conflicts(body, comparison)
        summary = ("拟修改" if old else "拟创建") + "　" + ("、".join(changed) or "无变更") + "。请核对后采纳。"
    return dict(
        proposal=data,
        mode="PATCH" if old else "DRAFT",
        changes=changed,
        changed_fields=fields,
        checks=cards,
        conflicts=list(conflicts.values()),
        conflict_fields=list(conflicts),
        comparison=comparison,
        message=summary,
    )


def _candidates(items):
    # 字典别名、物理字段和召回说明只在授权目录内部使用。
    return [dict(id=a["id"], version=a["version"], name=a["name"], meaning=a.get("meaning", ""), unit=a.get("unit", ""), groups=a["groups"], closed_through=a.get("closed_through")) for a in items]


def _response(request, reason, *, source="local", problem=None, unmet=(), candidates=(), can_request_metric=False, **result):
    if problem is not None:
        result.update(message=problem, unmet=[problem, *unmet])
    else:
        result["unmet"] = list(unmet)
    if candidates:
        result["candidates"] = _candidates(candidates)
    retryable = reason in {"MODEL_TIMEOUT", "MODEL_UNAVAILABLE", "MODEL_INVALID"}
    if retryable:
        result["message"] = "模型暂不可用，已按目录匹配。" + result["message"]
    result.update(scope=request.scope, revision=request.revision, source=source, reason=reason, retryable=retryable, can_request_metric=can_request_metric)
    return result


def local_suggestion(msg, old, current, options, allowed, *, selections=(), manual_fields=()):
    # 兼容原本地访谈调用；正式入口另行返回未满足项和明确的候选。
    current = current or (Editing.model_validate(old) if old else None)
    allowed = allowed or {(item["id"], item["version"]): item for item in options}
    intent = parse_intent(msg)
    names, _ = resolve_targets(msg, current, options, allowed, selections)
    steps = adjust_steps(msg, intent, current, allowed, names)
    return synchronize(current, steps, allowed, intent.comparison, manual_fields=manual_fields), intent.comparison


async def _context(db, uid, app, request, admin):
    await access.require(db, uid, app, "author", admin)
    if request.draft_id:
        return await workflow.owned(db, uid, app, request.draft_id, request.revision, latest=True)
    return None


def _trial_only(msg, request, current, intent, names):
    # 当前 Trial 只支持比较方式，拒绝把其他编辑意图伪装成“仅本次”。
    existing = {(s.asset_id, s.version) for s in current.steps} if current else set()
    other = any((a["id"], a["version"]) not in existing for a in names.values())
    if not existing or other or request.selections or intent.changes_steps(msg) or re.search(r"删除|移除|标题|规则|示例|目的|问题|图表|制度|用例", msg):
        raise Clarify("仅本次试跑只能调整比较方式，其他变更请选择更新草稿。")
    if intent.comparison is None:
        raise Clarify("请指定本次试跑做同比、环比或取消比较。")
    return Blueprint.model_validate(current.model_dump())


def _model_steps(suggestion, candidates, steps, intent, current):
    # 本地解析的显式选择、算子和范围优先；对未指定图表的新指标可接受模型的展示建议。
    retrieved = {(a["id"], a["version"]): a for a in candidates}
    suggested = {(s.asset_id, s.version): s for s in suggestion.steps or []}
    if any(k not in retrieved or s.group not in ["", *retrieved[k]["groups"]] for k, s in suggested.items()):
        return steps, "MODEL_REJECTED"
    if suggested and set(suggested) != {(s.asset_id, s.version) for s in steps}:
        return steps, "MODEL_REJECTED"
    if suggestion.comparison is not None and suggestion.comparison != intent.comparison:
        return steps, "MODEL_INVALID"
    if not suggested and suggestion.comparison is None:
        return steps, "MODEL_INVALID"
    locked = {s.asset_id for s in current.steps} if current else set()
    result = []
    for step in steps:
        candidate = suggested.get((step.asset_id, step.version), step)
        if not intent.chart and step.asset_id not in locked:
            step = step.model_copy(update={"chart": candidate.chart})
        if step != candidate:
            return steps, "MODEL_INVALID"
        result.append(candidate)
    return result, None


def _needs_model(msg, request, intent, names):
    if request.selections or re.search(r"去掉|移除|删除", msg):
        return False
    # 精确手选与单独变更图表无需模型。跨步骤或跨字段改动才请求辅助。
    if intent.chart and not (intent.comparison is not None or intent.rank or intent.decompose):
        return False
    return len(names) > 1 or intent.comparison is not None or intent.decompose or bool(re.search(r"原因|解释|建议|归因|异常", msg))


async def interview(uid, app, request, *, admin=False):
    async with access.session()() as db:
        saved = await _context(db, uid, app, request, admin)
        options = await enrich_options(db, app, await assets.listing(db, uid, app))
    reason = model_gate(uid, app) or "LOCAL_EXACT"
    if not options:
        return _response(request, "NO_CANDIDATES", problem="还没有你可以使用的已审核指标，请联系应用管理员。", can_request_metric=True)
    current = request.current or request.editing
    if not current and saved:
        current = Blueprint.model_validate(saved["body"])
    old = current.model_dump() if current else {}
    if not any(old.values()):
        current, old = None, {}
    msg = request.message.strip()
    if len(msg) < 2:
        return _response(request, reason, problem="请写明指标名称或本轮希望修改的内容。")
    allowed = {(a["id"], a["version"]): a for a in options}
    source = "local"
    missing = False
    unmet = []
    try:
        intent = parse_intent(msg)
        names, unmet = resolve_targets(msg, current, options, allowed, request.selections)
        missing = bool(unmet)
        unmet.extend(trial_restrictions(msg))
        if request.scope == "trial":
            if unmet:
                raise Clarify("本次试跑还有未设置的条件，请先核对。")
            body = _trial_only(msg, request, current, intent, names)
        else:
            if not names and intent.comparison is None and not intent.changes_steps(msg):
                raise Clarify("请说明要添加的指标或调整的内容，原有步骤已保留。", rank_candidates(msg, options, limit=6))
            steps = adjust_steps(msg, intent, current, allowed, names)
            if not unmet and _needs_model(msg, request, intent, names):
                candidates = rank_candidates(msg, options, old)
                result = await advise(uid, app, msg, old, candidates)
                reason = result.reason
                if result.suggestion:
                    if result.suggestion.clarification:
                        # 模型等待期间目录权限可能改变，不能回显调用前的候选快照。
                        return _response(request, None, source="model", problem=result.suggestion.clarification)
                    steps, reason = _model_steps(result.suggestion, candidates, steps, intent, current)
                    if reason is None:
                        source = "model"
                if reason == "MODEL_REJECTED":
                    return _response(request, reason, problem="模型建议中有不可用或与已选口径不符的内容，未替换任何指标，请重新选择。")
            body = synchronize(current, steps, allowed, intent.comparison, manual_fields=request.manual_fields)
    except ValueError as exc:
        message = "请补充具体指标或在卡片中调整本轮修改。" if isinstance(exc, ValidationError) else str(exc)
        if isinstance(exc, Clarify):
            return _response(request, reason, problem=message, unmet=unmet, candidates=exc.candidates, can_request_metric=missing or exc.missing)
        return _response(request, reason, problem=message, unmet=unmet, can_request_metric=missing)

    # 检索快照不能当作执行凭据。模型等待期间可能发生撤权、版本更新或草稿冲突。
    try:
        preview_month = _default_preview_month(body.steps, allowed)
        async with access.session()() as db:
            await _context(db, uid, app, request, admin)
            await assets.prepare(db, uid, app, body.steps, Trial(month=preview_month, comparison=intent.comparison if intent.comparison is not None else request.comparison or ""))
    except HTTPException as exc:
        if exc.status_code == 409 and request.draft_id:
            raise
        message = exc.detail if exc.status_code == 422 and isinstance(exc.detail, str) else "建议关联的指标口径或权限已变化，请刷新后重试。"
        return _response(request, reason, source=source, problem=message)
    except (ValueError, PermissionError, KeyError):
        return _response(request, reason, source=source, problem="建议关联的指标口径或权限已变化，请刷新后重试。")
    proposal = guided(body, allowed, old, msg, intent.comparison, scope=request.scope)
    return _response(request, reason, source=source, unmet=unmet, can_request_metric=missing, **proposal)
