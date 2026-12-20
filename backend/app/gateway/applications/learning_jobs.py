"""按语义分批，显式提交才调用模型。任务和批次独立持久化，刷新页面不丢已完成建议。"""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import Field

from app.gateway.organization.result_scope import digest
from deerflow.persistence.evolution import batches, jobs

from . import learning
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


def cluster(table, keys):
    def category(k):
        name = k + " " + table["fields"][k].get("label", "")
        for title, pattern in [
            ("期间", "month|date|period|年度|日期|时间|月份"),
            ("组织", "dept|org|company|公司|部门|组织"),
            ("人员", "employee|person|psn|员工|人员"),
            ("技术字段待核实", "created|updated|audit|version|修改时间|日志"),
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
    return {**table, "_metrics": row["draft"].get("metrics") or []}


def semantic_groups(keys, vectors):
    """平均余弦相似度凝聚。先检查容量，按固定字段顺序处理并列，限定单次矩阵的大小。"""
    import heapq

    import numpy as np

    ordered = sorted(keys)
    groups = []
    # 按稳定顺序分块防止宽表构造百万条 Python 候选边。
    for start in range(0, len(ordered), 240):
        names = ordered[start : start + 240]
        x = np.asarray([vectors[k] for k in names], dtype=float)
        norms = np.linalg.norm(x, axis=1, keepdims=True)
        if not np.isfinite(x).all() or (norms <= 0).any():
            raise ValueError("列向量无效")
        x = x / norms
        clusters = {i: ([k], x[i]) for i, k in enumerate(names)}
        matrix = x @ x.T
        queue = [(-float(matrix[i, j]), i, j) for i in range(len(names)) for j in range(i + 1, len(names))]
        heapq.heapify(queue)
        serial = len(names)
        while queue:
            neg, i, j = heapq.heappop(queue)
            # 无正相关的剩余小簇保持分离，不得为填满容量强行合并。
            if neg >= 0:
                break
            if i not in clusters or j not in clusters:
                continue
            a, u = clusters[i]
            b, v = clusters[j]
            if len(a) + len(b) > 24:
                continue
            del clusters[i], clusters[j]
            center = (len(a) * u + len(b) * v) / (len(a) + len(b))
            for k, (other, w) in clusters.items():
                if len(a) + len(b) + len(other) <= 24:
                    heapq.heappush(queue, (-float(center @ w), k, serial))
            clusters[serial] = (a + b, center)
            serial += 1
        groups.extend(sorted(sorted(ks) for ks, _ in clusters.values()))
    return [(f"语义组{i}", ks) for i, ks in enumerate(groups, 1)]


def model_revision(semantic):
    from pathlib import Path

    from app.enterprise.router_v3.experimental import experiment_dir
    from deerflow.config import get_app_config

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

        vectors = {}
        for key in sorted(body.columns):
            field = table["fields"][key]
            vec = embedder.encode(key + " " + field.get("label", ""), root=experimental.experiment_dir())
            if not vec:
                break
            vectors[key] = vec
        if len(vectors) == len(body.columns):
            return semantic_groups(body.columns, vectors), "semantic"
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
            "learning-v3",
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


async def run(aid, sid, uid, body):
    sf = database.require_session_factory()
    model = await asyncio.to_thread(model_revision, body.semantic)
    # 仅在首次规划时计算本地语义向量，期间不占用数据库事务。
    prepared = None
    if body.semantic and not body.job and body.position is None:
        async with sf() as db:
            metadata = await current(db, aid, sid, body)
        prepared = await asyncio.to_thread(plan_groups, metadata, body)
    async with sf.begin() as db:
        table = await current(db, aid, sid, body)
        if len(set(body.cores)) != len(body.cores):
            raise ValueError("共享上下文的字段重复。")
        fp = fingerprint(aid, sid, uid, body, table, model)
        job = (await db.execute(sa.select(jobs).where(jobs.c.actor == uid, jobs.c.app_id == aid, jobs.c.source_id == sid, jobs.c.fingerprint == fp).order_by(jobs.c.created_at.desc()).limit(1))).mappings().first()
        if not job:
            if body.job or body.position is not None:
                conflict()
            groups, method = prepared or (cluster(table, body.columns), "rules")
            plan = dict(
                method=method,
                review=plan_review(table, groups, body),
                metric_review=metric_review(table, groups, body),
                model_revision=model,
                keys=body.cores,
                groups=[n for n, _ in groups],
                grain=[k for k in table.get("keys", {}) if k in body.columns],
            )
            # 并发创建由主键约束裁决，避免生成两组可单独计费的任务。
            task = fp[:36]
            try:
                await db.execute(jobs.insert().values(id=task, app_id=aid, source_id=sid, actor=uid, table_name=body.table, revision=body.revision, status="planned", fingerprint=fp, plan=plan))
            except sa.exc.IntegrityError:
                raise HTTPException(409, "相同学习任务已创建，请再次恢复。") from None
            await db.execute(batches.insert(), [dict(app_id=aid, job_id=task, position=i, status="ready", lease="", columns=keys, result={}) for i, (_, keys) in enumerate(groups)])
        else:
            task, plan = job["id"], job["plan"]
            if body.job and body.job != task:
                conflict()
        batch_rows = (await db.execute(sa.select(batches).where(batches.c.job_id == task).order_by(batches.c.position))).mappings().all()
        if body.position is None:
            return dict(job=task, plan=plan, batches=[dict(position=r["position"], columns=r["columns"], status=r["status"], result=r["result"] if r["status"] == "done" else None) for r in batch_rows])
        if not body.consent or body.job != task or body.position >= len(batch_rows):
            conflict()
        target = batch_rows[body.position]
        if target["status"] == "done":
            return target["result"]
        now = datetime.now(UTC)
        if target["status"] == "running" and target["started"].replace(tzinfo=UTC) > now - timedelta(minutes=2):
            raise HTTPException(409, "本批次仍在分析，请稍后恢复。")
        if target["status"] != "ready" and not body.retry:
            raise HTTPException(409, "上次响应未确认，重新调用可能产生费用。")
        lease = str(uuid4())
        where = sa.and_(batches.c.id == target["id"], batches.c.lease == target["lease"], batches.c.status == target["status"])
        if not (await db.execute(batches.update().where(where).values(status="running", lease=lease, started=now))).rowcount:
            conflict()
        await db.execute(jobs.update().where(jobs.c.id == task).values(status="running"))
    keys = target["columns"]
    payload = dict(
        table=body.table,
        columns={k: table["fields"][k]["type"] for k in keys},
        instruction=body.instruction,
        metrics=body.names,
        context=dict(group=plan["groups"][body.position], keys={k: table["fields"][k]["type"] for k in body.cores}, unique=plan["grain"]),
    )
    reservation = sa.and_(batches.c.id == target["id"], batches.c.lease == lease, batches.c.status == "running")
    try:
        async with asyncio.timeout(55):
            raw = await learning._invoke(payload)
        advice = Advice(revision=body.revision, table=body.table, columns=keys, names=body.names)
        result = normalize_advice(raw, advice, table, keys, core=body.cores)
        result["usage"] = getattr(raw, "usage", None)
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
    return result


async def recommend(aid, sid, body):
    from app.enterprise.router_v3 import embedder, experimental

    async with database.require_session_factory()() as db:
        table = await current(db, aid, sid, body)
    query = body.instruction.strip()
    if not query:
        raise ValueError("请说明要分析的业务主题。")

    def score():
        vector = embedder.encode(query, root=experimental.experiment_dir())
        output = []
        for k in body.columns:
            item = table["fields"][k]
            if item.get("sensitive") or k in (table.get("company_key"), table.get("dept_key")):
                continue
            names = [k, item.get("label", ""), *re.split("[,，、 ]", item.get("aliases", ""))]
            match = any(len(v) > 1 and v.casefold() in query.casefold() for v in names)
            sim = embedder.similarity(vector, embedder.encode(" ".join(names), root=experimental.experiment_dir())) if vector and not match else 0
            if match or sim >= 0.68:
                output.append((1 if match else sim, k, "词典" if match else "语义相似"))
        return dict(suggestions=[dict(key=k, reason=reason) for _, k, reason in sorted(output, reverse=True)[:24]], semantic=bool(vector))

    return await asyncio.to_thread(score)
