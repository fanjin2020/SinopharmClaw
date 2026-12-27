"""按语义分批，显式提交才调用模型。任务和批次独立持久化，刷新页面不丢已完成建议。"""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.gateway.organization.result_scope import digest
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.evolution import batches, jobs
from sinopharm.persistence.governance import as_utc

from . import catalog, learning, profile_policy
from .advice import normalize_advice
from .contracts import Advice, Name, Strict
from .service import conflict, database, source_row


class RequestBody(Strict):
    table: Name
    columns: list[Name] = Field(min_length=1, max_length=1500)
    revision: int
    instruction: str = Field("", max_length=600)
    names: list[Name] = Field(default_factory=list, max_length=256)
    job: str = Field("", max_length=36)
    position: int | None = Field(None, ge=0, le=1499)
    retry: bool = False
    cores: list[Name] = Field(default_factory=list, max_length=4)
    consent: bool = False
    semantic: bool = False
    include_profile_hints: bool = False
    resume_snapshot: bool = False
    fill_columns: list[Name] = Field(default_factory=list, max_length=24)
    fill_token: str = Field("", max_length=64)


def cluster(table, keys):
    def category(k):
        name = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", k) + " " + (table["fields"][k].get("label") or "")
        # 先排除审计时间和标识。candidate 等单词中的 date 不能作为业务日期。
        if re.search(r"(?:^|_)(?:create|update|modify|delete)(?:d)?(?:_|time|date|at|$)|audit|version|修改时间|日志", name, re.I):
            return "技术字段待核实"
        for title, pattern in [
            ("期间", r"(?<![a-z])(?:month|date|period|year|ym|begindate|enddate|birthdate|joinworkdate)(?![a-z])|年度|日期|时间|月份"),
            ("组织", "dept|org|company|公司|部门|组织"),
            ("人员", "employee|person|psn|员工|人员"),
            ("金额", "pay|amount|cost|费用|金额|工资|成本"),
        ]:
            if re.search(pattern, name, re.I):
                return title
        return "其他"

    buckets = {}
    for k in sorted(keys):
        buckets.setdefault(category(k), []).append(k)
    return [(name, items[i : i + 24]) for name, items in buckets.items() for i in range(0, len(items), 24)]


async def current(db, aid, sid, body):
    row = await source_row(db, aid, sid)
    table = (row["draft"] or {}).get("tables", {}).get(body.table)
    if not table or row["revision"] != body.revision or not row["enabled"]:
        conflict()
    if not set(body.columns + body.cores) <= table["fields"].keys() or len(set(body.columns)) != len(body.columns):
        raise ValueError("字段重复或已经变化。")
    # 指标定义只在本地检查，不把公式、常量和未选列追加到外发请求。
    return {**table, "_metrics": row["draft"].get("metrics") or []}, row


def semantic_groups(keys, vectors):
    """全表搜索每列最相近的 16 个邻居，再合并容量允许且仍相似的分组。"""
    import numpy as np

    names = sorted(keys)
    x = np.asarray([vectors[k] for k in names], dtype=np.float32)
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    if not np.isfinite(x).all() or (norms <= 0).any():
        raise ValueError("列向量无效")
    x /= norms
    similarities = x @ x.T
    np.fill_diagonal(similarities, -1)
    neighbors = np.argsort(-similarities, axis=1, kind="stable")[:, :16]
    edges = sorted((-float(similarities[i, j]), i, int(j)) for i, row in enumerate(neighbors) for j in row if similarities[i, j] > 0)
    membership = list(range(len(names)))
    groups = {i: [i] for i in membership}
    sums = x.copy()
    for _, i, j in edges:
        left, right = membership[i], membership[j]
        if left == right or len(groups[left]) + len(groups[right]) > 24 or float(sums[left] @ sums[right]) <= 0:
            continue
        if left > right:
            left, right = right, left
        merged = groups.pop(right)
        for idx in merged:
            membership[idx] = left
        groups[left].extend(merged)
        sums[left] += sums[right]
    grouped = sorted(sorted(names[i] for i in group) for group in groups.values())
    return [(f"语义组{i}", group) for i, group in enumerate(grouped, 1)]


def model_revision(semantic):
    from pathlib import Path

    from app.enterprise.router_v3.experimental import experiment_dir
    from sinopharm.config import get_app_config

    try:
        selected = get_app_config().models[0]
        version = [selected.name, getattr(selected, "model", ""), getattr(selected, "uses", "")]
    except (ValueError, IndexError, FileNotFoundError, AttributeError, KeyError):
        version = ["unconfigured"]
    if semantic and (location := experiment_dir()):
        for file in ("tokenizer.json", "model_int8.onnx"):
            try:
                st = (Path(location) / file).stat()
                version.extend([str(location), st.st_size, st.st_mtime_ns])
            except OSError:
                version.append("missing")
    return digest(version)


def plan_groups(table, body):
    if body.semantic:
        from app.enterprise.router_v3 import embedder, experimental

        ordered = sorted(body.columns)
        labels = [key + " " + (table["fields"][key].get("label") or "") for key in ordered]
        vectors = embedder.encode_many(labels, root=experimental.experiment_dir())
        if vectors and len(vectors) == len(ordered):
            return semantic_groups(ordered, dict(zip(ordered, vectors, strict=True))), "semantic"
    return cluster(table, body.columns), "rules"


def plan_review(table, groups, body):
    positions = {k: i for i, (_, keys) in enumerate(groups) for k in keys}
    if set(positions) != set(body.columns) or sum(len(keys) for _, keys in groups) != len(positions):
        raise ValueError("学习分批有重复或遗漏，未发起调用。")
    return sorted(k for k, pos in positions.items() if (dep := table["fields"][k].get("time_key")) and dep not in body.cores and positions.get(dep) != pos)


def metric_review(table, groups, body):
    """复用发布时的公式解析器，在本地核对基础列、时间列、筛选列和跨表引用。"""
    from .metrics import Graph

    try:
        graph = Graph(table.get("_metrics", []))
    except ValueError:
        return ["指标草稿存在冲突或未知引用，请先在指标中心核对公式"]
    selected = set(body.columns)
    shared = set(body.cores)
    positions = {k: i for i, (_, keys) in enumerate(groups) for k in keys}
    notes = []
    for name in graph.items:
        used = set()
        external = False
        for key in graph.leaves(name):
            m = graph.items[key]
            if m.table != body.table:
                external = True
                continue
            used.update([m.field, m.time_key, *(entry.field for entry in m.filters)])
        used.discard("")
        if not used & selected:
            continue
        missing = used - selected - shared
        if missing or external or len({positions[k] for k in (used & selected) - shared}) > 1:
            reasons = []
            if missing:
                reasons.append("未覆盖 " + "、".join(sorted(missing)))
            if external:
                reasons.append("涉及其他表")
            if len({positions[k] for k in (used & selected) - shared}) > 1:
                reasons.append("基础列分布在不同批次")
            notes.append(name + "（" + "，".join(reasons) + "）")
    return notes


def fingerprint(aid, sid, uid, body, table, model=""):
    return digest(
        [
            "learning-profile-v1" if body.include_profile_hints else "learning-v3",
            table.get("_metrics", []),
            body.semantic,
            model,
            aid,
            sid,
            uid,
            body.table,
            body.revision,
            sorted(body.columns),
            body.cores,
            body.instruction,
            body.names,
            table.get("keys"),
            table.get("composite_keys"),
            [(k, f["type"], f.get("time_key"), f.get("label")) for k, f in sorted(table["fields"].items())],
        ]
    )


async def profile_snapshot(db, source, body, table):
    """只固定允许发给模型的粗粒度文案。原始画像、样本值和分布不写入任务。"""
    hints = {}
    if body.include_profile_hints and source["kind"] == "database":
        allowed = [k for k in sorted(body.columns) if not learning.SENSITIVE.search(k + " " + table["fields"][k].get("label", ""))]
        for start in range(0, len(allowed), 400):
            hints.update(await profile_policy.model_hints(db, source, body.table, table, allowed[start : start + 400]))
    return hints


def snapshot_batch(snapshot, keys):
    return {k: snapshot[k] for k in keys if k in snapshot}


def batch_view(row):
    # 补学中断后原批次的有效建议仍然可见，未返回项才能再次提交。
    result = row["result"] or None
    token = digest([row["job_id"], row["position"], row["lease"]]) if result else ""
    return dict(position=row["position"], columns=row["columns"], status=row["status"], result=result, fill_token=token)


async def latest(db, source, uid):
    """仅取本人、当前来源版本下每张表最后操作的任务。摘要不带学习说明、画像正文及模型回答。"""
    if not source["enabled"] or not source["draft"]:
        return {}
    c = jobs.c
    rank = sa.func.row_number().over(partition_by=c.table_name, order_by=(c.updated_at.desc(), c.id.desc())).label("rank")
    owned = sa.select(c.id, rank).where(c.actor == uid, c.app_id == source["app_id"], c.source_id == source["id"], c.revision == source["revision"]).subquery()
    query = sa.select(c.id, c.table_name, c.plan).where(c.id.in_(sa.select(owned.c.id).where(owned.c.rank == 1)))
    summaries = {}
    for job, name, plan in await db.execute(query):
        summaries[job] = dict(
            job=job,
            table=name,
            columns=[],
            cores=plan["keys"],
            semantic=plan.get("semantic", plan["method"] == "semantic"),
            include_profile_hints="profile_snapshot" in plan,
            has_instruction=plan.get("has_instruction", False),
            completed=0,
            total=0,
            suggested=0,
            missing=0,
            failed=0,
        )
    if summaries:
        query = sa.select(batches).where(batches.c.job_id.in_(list(summaries))).order_by(batches.c.position)
        for row in (await db.execute(query)).mappings():
            summary = summaries[row["job_id"]]
            summary["total"] += 1
            summary["columns"].extend(row["columns"])
            count = len(set(row["columns"]) & row["result"].get("fields", {}).keys())
            summary["completed"] += int(bool(row["result"]))
            summary["suggested"] += count
            if row["status"] == "review":
                summary["failed"] += len(row["columns"]) - count
            elif row["status"] == "done":
                summary["missing"] += len(row["columns"]) - count
    return {item["table"]: item for item in summaries.values()}


def merge_advice(previous, extra, columns):
    """合并同批次的补学结果；旧建议与用量都保留，不累加已失效的缺列提示。"""
    fields = {**extra["fields"], **previous["fields"]}
    metrics = {}
    for item in [*previous["metrics"], *extra["metrics"]]:
        metrics.setdefault(item["name"].casefold(), item)
    warnings = list(dict.fromkeys(w for w in [*previous["warnings"], *extra["warnings"]] if not w.startswith("本次解释了")))
    if len(fields) < len(columns):
        warnings.append(f"本次解释了 {len(fields)}/{len(columns)} 个字段，未返回的字段仍可手动填写。")
    old, new = previous.get("usage") or {}, extra.get("usage") or {}
    usage = {k: old[k] + new[k] for k in old.keys() & new.keys() if isinstance(old[k], int) and isinstance(new[k], int)}
    return {**previous, "fields": fields, "metrics": list(metrics.values()), "warnings": warnings, "usage": usage or None}


async def run(aid, sid, uid, body):
    if (body.fill_columns or body.fill_token) and not (body.job and body.position is not None and body.fill_columns and body.fill_token and body.consent):
        conflict()
    sf = database.require_session_factory()
    model = await asyncio.to_thread(model_revision, body.semantic)
    # 仅在首次规划时计算本地语义向量，期间不占用数据库事务。
    prepared = None
    if body.semantic and not body.job and body.position is None:
        async with sf() as db:
            metadata, _ = await current(db, aid, sid, body)
        prepared = await asyncio.to_thread(plan_groups, metadata, body)
    async with sf.begin() as db:
        table, source = await current(db, aid, sid, body)
        if len(set(body.cores)) != len(body.cores):
            raise ValueError("共享上下文的字段重复。")
        base = fingerprint(aid, sid, uid, body, table, model)
        snapshot = await profile_snapshot(db, source, body, table)
        fp = digest(["profile-v2", base, snapshot]) if body.include_profile_hints else base
        owned = sa.select(jobs).where(jobs.c.actor == uid, jobs.c.app_id == aid, jobs.c.source_id == sid, jobs.c.revision == body.revision, jobs.c.table_name == body.table)
        earlier = None
        if body.include_profile_hints and not body.job:
            earlier = (await db.execute(owned.where(jobs.c.plan["profile_base"].as_string() == base, jobs.c.fingerprint != fp).order_by(jobs.c.updated_at.desc(), jobs.c.id.desc()).limit(1))).mappings().first()
        if body.job and body.resume_snapshot and body.include_profile_hints:
            job = (await db.execute(owned.where(jobs.c.id == body.job))).mappings().first()
            if not job or job["plan"].get("profile_base") != base:
                conflict()
            snapshot = job["plan"]["profile_snapshot"]
        else:
            job = (await db.execute(owned.where(jobs.c.fingerprint == fp).order_by(jobs.c.created_at.desc()).limit(1))).mappings().first()
            if body.job and not job and body.include_profile_hints:
                raise HTTPException(409, "画像提示已变化，请重新打开学习任务并选择继续原任务或按最新画像重学。")
        if not job:
            if body.job or body.position is not None:
                conflict()
            groups, method = prepared or (cluster(table, body.columns), "rules")
            plan = dict(
                method=method,
                semantic=body.semantic,
                has_instruction=bool(body.instruction),
                review=plan_review(table, groups, body),
                metric_review=metric_review(table, groups, body),
                model_revision=model,
                keys=body.cores,
                groups=[n for n, _ in groups],
                grain=[k for k in table.get("keys", {}) if k in body.columns],
            )
            if body.include_profile_hints:
                plan.update(profile_base=base, profile_snapshot=snapshot)
            # 并发创建由主键约束裁决，避免生成两组可单独计费的任务。
            task = fp[:36]
            try:
                await db.execute(jobs.insert().values(id=task, app_id=aid, source_id=sid, actor=uid, table_name=body.table, revision=body.revision, status="planned", fingerprint=fp, plan=plan))
            except sa.exc.IntegrityError:
                raise HTTPException(409, "相同学习任务已创建，请再次恢复。") from None
            prior = {}
            if earlier:
                old = earlier["plan"]
                for r in (await db.execute(sa.select(batches).where(batches.c.job_id == earlier["id"], batches.c.status == "done"))).mappings():
                    cols = r["columns"]
                    if snapshot_batch(snapshot, cols) == snapshot_batch(old["profile_snapshot"], cols):
                        prior[(old["groups"][r["position"]], tuple(cols))] = r["result"]
            rows = []
            for i, (group, cols) in enumerate(groups):
                result = prior.get((group, tuple(cols)))
                rows.append(dict(app_id=aid, job_id=task, position=i, status="done" if result is not None else "ready", lease="", columns=cols, result=result or {}))
            await db.execute(batches.insert(), rows)
        else:
            task, plan = job["id"], job["plan"]
            if body.job and body.job != task:
                conflict()
        batch_rows = (await db.execute(sa.select(batches).where(batches.c.job_id == task).order_by(batches.c.position))).mappings().all()
        if body.position is None:
            public_plan = {k: v for k, v in plan.items() if k not in {"profile_base", "profile_snapshot"}}
            if earlier and any(b["status"] != "done" for b in batch_rows):
                public_plan["previous_job"] = earlier["id"]
            return dict(job=task, plan=public_plan, batches=[batch_view(r) for r in batch_rows])
        if not body.consent or body.job != task or body.position >= len(batch_rows):
            conflict()
        target = batch_rows[body.position]
        keys = target["columns"]
        if body.fill_columns:
            # 全任务指纹继续限定审核人和原计划，批次令牌阻止重复点击或旧页面再次计费。
            marks = source["draft"].get("workspace", {}).get("decisions", {}).get(body.table, {})
            missing = set(keys) - target["result"].get("fields", {}).keys() - marks.keys()
            if body.fill_token != batch_view(target)["fill_token"] or not set(body.fill_columns) <= missing or len(set(body.fill_columns)) != len(body.fill_columns):
                raise HTTPException(409, "漏列或审核状态已变化，请恢复原任务后重新确认。")
            keys = [k for k in keys if k in body.fill_columns]
        elif target["result"]:
            # 补学失败也不能退回整批重试。
            return {**target["result"], "fill_token": batch_view(target)["fill_token"]}
        now = datetime.now(UTC)
        if target["status"] == "running" and as_utc(target["started"]) > now - timedelta(minutes=2):
            raise HTTPException(409, "本批次仍在分析，请稍后恢复。")
        if target["status"] not in {"ready", "done"} and not body.retry:
            raise HTTPException(409, "上次响应未确认，重新调用可能产生费用。")
        hints = snapshot_batch(snapshot, keys)
        lease = str(uuid4())
        where = sa.and_(batches.c.id == target["id"], batches.c.lease == target["lease"], batches.c.status == target["status"])
        if not (await db.execute(batches.update().where(where).values(status="running", lease=lease, started=now))).rowcount:
            conflict()
        await db.execute(jobs.update().where(jobs.c.id == task).values(status="running"))
    payload = dict(
        table=body.table,
        columns={k: table["fields"][k]["type"] for k in keys},
        instruction=body.instruction,
        metrics=body.names,
        context=dict(group=plan["groups"][body.position], keys={k: table["fields"][k]["type"] for k in body.cores}, unique=plan["grain"]),
    )
    if hints:
        payload["context"]["profile_hints"] = hints
    reservation = sa.and_(batches.c.id == target["id"], batches.c.lease == lease, batches.c.status == "running")
    try:
        async with asyncio.timeout(55):
            from app.gateway.organization.model_meter import attribution

            with attribution(uid, aid, "分批学习"):
                raw = await learning._invoke(payload)
        advice = Advice(revision=body.revision, table=body.table, columns=keys, names=body.names)
        result = normalize_advice(raw, advice, table, keys, core=body.cores)
        result["usage"] = getattr(raw, "usage", None)
        if body.fill_columns:
            result = merge_advice(target["result"], result, target["columns"])
    except Exception as exc:
        async with sf.begin() as db:
            await db.execute(batches.update().where(reservation).values(status="review"))
            await db.execute(jobs.update().where(jobs.c.id == task).values(status="paused"))
        raise ValueError(learning._model_error(exc)) from None
    async with sf.begin() as db:
        await current(db, aid, sid, body)
        if not (await db.execute(batches.update().where(reservation).values(status="done", result=result))).rowcount:
            conflict()
        pending = await db.scalar(sa.select(batches.c.id).where(batches.c.job_id == task, batches.c.status != "done").limit(1))
        await db.execute(jobs.update().where(jobs.c.id == task).values(status="running" if pending else "done"))
    return {**result, "fill_token": digest([task, body.position, lease])}


async def recommend(aid, sid, body):
    from app.enterprise.router_v3 import embedder, experimental

    async with database.require_session_factory()() as db:
        table, source = await current(db, aid, sid, body)
        published = await published_terms(db, source, body.table, table, body.columns)
    query = body.instruction.strip()
    if not query:
        raise ValueError("请说明要分析的业务主题。")

    def score():
        vector = embedder.encode(query, root=experimental.experiment_dir())
        output = []
        for k in body.columns:
            item = table["fields"][k]
            if profile_policy.restricted_field(k, item) or learning.SENSITIVE.search(k + " " + item.get("label", "")) or k in (table.get("company_key"), table.get("dept_key")):
                continue
            names = [k, learning.title(k), item.get("label", ""), *re.split("[,，、 ]", item.get("aliases", ""))]
            approved = published.get(k, ())
            match = any(len(v) > 1 and v.casefold() in query.casefold() for v in names)
            dictionary = any(len(v) > 1 and v.casefold() in query.casefold() for v in approved)
            sim = embedder.similarity(vector, embedder.encode(" ".join([*names, *approved]), root=experimental.experiment_dir())) if vector and not (match or dictionary) else 0
            if dictionary:
                output.append((1, k, "同应用已发布词典"))
                continue
            if match or sim >= 0.68:
                output.append((1 if match else sim, k, "词典" if match else "语义相似"))
        return dict(suggestions=[dict(key=k, reason=reason) for _, k, reason in sorted(output, reverse=True)[:24]], semantic=bool(vector))

    return await asyncio.to_thread(score)


async def published_terms(db, source, table_name, table, columns):
    """只在本地复用当前应用仍有效的已发布同表同字段术语。"""
    c = app_sources.c
    peers = (await db.execute(sa.select(c.published, c.kind, c.config).where(c.app_id == source["app_id"], c.id != source["id"], c.kind == source["kind"], c.enabled.is_(True), c.published.is_not(None)).order_by(c.id).limit(24))).mappings()
    candidates = {}
    for row in (source, *peers):
        if not catalog.fresh_enough(row):
            continue
        reviewed = (row["published"] or {}).get("tables", {}).get(table_name, {})
        if not reviewed.get("enabled"):
            continue
        for key in columns:
            previous = reviewed.get("fields", {}).get(key)
            if not previous or previous["type"] != table["fields"][key]["type"] or not previous.get("enabled") or profile_policy.restricted_field(key, previous) or learning.SENSITIVE.search(previous.get("label", "")):
                continue
            label = (previous.get("label") or "").strip()
            if label:
                candidates.setdefault(key, {}).setdefault(label, set()).update(filter(None, re.split(r"[,，、;；\s]+", previous.get("aliases") or "")))
    # 不同来源的业务名称冲突时保留待复核，不默认采用任意一份。
    return {key: tuple(sorted({label, *aliases}))[:12] for key, labels in candidates.items() if len(labels) == 1 for label, aliases in labels.items()}
