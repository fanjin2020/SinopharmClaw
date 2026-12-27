"""只读接口学习。解析文档不联网，联网取数只使用管理员已保存的固定来源。"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from time import monotonic
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool

from app.gateway.applications import catalog, execute, query_budget
from app.gateway.applications.api_transport import client_for


def translate(row, scope):
    """配置了异构编码时使用完整映射。映射缺项不能回退到同名编码。"""
    # 通用来源只发布了公司键，不能把一个部门的权限扩展到同一公司的其他部门。
    if (
        row["config"].get("connection") != "system-hr"
        and row.get("_partial_companies", set()).intersection(scope)
        and not (row.get("kind") == "database" and row.get("_department_map") and any(t.get("enabled") and t.get("dept_key") for t in (row.get("published") or {}).get("tables", {}).values()))
    ):
        raise ValueError("该来源只支持公司级过滤，当前部门授权无法安全匹配，请配置部门级数据源")
    mapping = row["config"].get("company_map")
    if not mapping:
        return scope
    if any(code not in mapping for code in scope.values()):
        raise ValueError("授权范围内存在未映射公司，请先完善来源的公司编码映射")
    return {uid: mapping[code] for uid, code in scope.items()}


def parse_spec(doc):
    """支持 OpenAPI 3 和 Swagger 2 的 JSON 本地引用与嵌套数组，不跟随文档中的外部链接。"""
    if not isinstance(doc, dict) or not str(doc.get("openapi", doc.get("swagger", ""))).startswith(("2.", "3.")):
        raise ValueError("请提供 OpenAPI 3 或 Swagger 2 的 JSON 文档")

    def resolve(node):
        seen = set()
        while isinstance(node, dict) and "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen or len(seen) > 20:
                raise ValueError("文档含外部引用或循环引用")
            seen.add(ref)
            node = doc
            for part in ref[2:].split("/"):
                node = node.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(node, dict) else None
        return node if isinstance(node, dict) else {}

    budget = 3000

    def arrays(node, path=""):
        nonlocal budget
        budget -= 1
        if budget < 0:
            raise ValueError("接口结构过于复杂，请精简文档")
        node = resolve(node)
        if node.get("type") == "array":
            yield path, resolve(node.get("items")).get("properties", {})
        elif path.count(".") < 6:
            for key, value in node.get("properties", {}).items():
                yield from arrays(value, (path + "." if path else "") + key)

    out = []
    for route, verbs in doc.get("paths", {}).items():
        for method in ("get", "post"):
            op = verbs.get(method)
            if not op:
                continue
            replies = op.get("responses", {})
            reply = resolve(replies.get("200") or replies.get("2XX") or replies.get("default"))
            schema = reply.get("content", {}).get("application/json", {}).get("schema", reply.get("schema", {}))
            params = [resolve(p) for p in [*verbs.get("parameters", []), *op.get("parameters", [])]]
            body = resolve(op.get("requestBody", {})).get("content", {}).get("application/json", {}).get("schema", {})
            parameters = [str(p["name"])[:64] for p in params if p.get("in") == "query" and p.get("name")]
            parameters.extend(resolve(body).get("properties", {}))
            for path, properties in arrays(schema):
                cols = {}
                for key, item in properties.items():
                    col = resolve(item)
                    if col.get("type") in ("array", "object"):
                        continue
                    cols[key] = dict(label=str(col.get("description") or col.get("title") or key)[:100], type=col.get("type", "string"))
                if not cols:
                    continue
                if len(cols) > 512 or len(out) >= 200:
                    raise ValueError("文档过大，请按业务域导入")
                org = next((k for k in ("company_code", "companyCode", "org_code", "orgCode", "company_id", "org") if k in cols), "")
                value = next((k for k, v in cols.items() if k != org and v["type"] in ("number", "integer")), "")
                out.append(dict(route=route, method=method.upper(), title=str(op.get("summary") or route)[:120], path=path, parameters=parameters[:100], company_field=org, value_field=value, columns=cols))
    if not out:
        raise ValueError("未找到含结构化记录数组的查询响应")
    return out


async def _token(row):
    cfg = row["config"]
    if not cfg.get("token_path"):
        return None
    target = urlsplit(cfg["url"])._replace(path=cfg["token_path"], query="", fragment="").geturl()
    client = await run_in_threadpool(client_for, row, headers={"Accept-Encoding": "identity"})
    async with client:
        key = await catalog.credential(row)
        if not key:
            raise ValueError("OAuth 客户端密钥未配置")
        async with client.stream("POST", target, data={"grant_type": "client_credentials", "client_id": cfg["client_id"], "client_secret": key}) as reply:
            reply.raise_for_status()
            if reply.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("令牌服务须返回未压缩内容")
            raw = bytearray()
            async for chunk in reply.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 65536:
                    raise ValueError("令牌响应过大")
    token = json.loads(raw).get("access_token")
    if not isinstance(token, str) or not token or len(token) > 8192:
        raise ValueError("未获取有效访问令牌")
    return token


def _path(payload, path):
    for key in path.split(".") if path else ():
        payload = payload.get(key) if isinstance(payload, dict) else None
    return payload


def _unique(pairs):
    # 同一条记录出现多个组织编码或金额键时，不能让解析器静默覆盖第一个值。
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("接口返回了重复字段")
    return record


def _number(raw):
    value = Decimal(raw)
    if not value.is_finite() or abs(value.adjusted()) > 40 or len(value.as_tuple().digits) > 38:
        raise ValueError("接口数值超出有效精度")
    return value


def _rows(cfg, payload):
    cursor = _path(payload, cfg.get("path"))
    org = cfg["company_field"]
    if not isinstance(cursor, list) or any(not isinstance(x, dict) or not isinstance(x.get(org), (str, int)) or isinstance(x[org], bool) or not str(x[org]).strip() for x in cursor):
        raise ValueError("接口数组或公司编码不完整")
    return cursor


def _key_part(value) -> str:
    # 将同一编号的整数和字符串视为同一键，空值和浮点数不能证明记录身份。
    if type(value) not in (str, int) or not str(value).strip():
        raise ValueError("接口记录唯一键或快照标识缺失，请核对分页配置")
    return str(value).strip()


async def fetch_rows(row):
    async with query_budget.budget.admit(row, "api.scan") as lease:
        lease.connected()
        return await _fetch_rows(row)


async def _fetch_rows(row):
    cfg = row["config"]
    token = await _token(row)
    paging = bool(cfg.get("page_param"))
    rows = []
    total = None
    seen: set[tuple[str, ...]] = set()
    keys = cfg.get("record_keys") or ["id"]
    snapshot = None
    size = 0
    for page in range(1, 101):
        kwargs = {"access_token": token} if token else {}
        if paging:
            kwargs["params"] = {cfg["page_param"]: page, cfg["size_param"]: cfg["page_size"]}
        start = monotonic()
        try:
            text = await execute._fetch(row, **kwargs)
        finally:
            query_budget.record_read(start)
        size += len(text.encode("utf8"))
        if size > 16_000_000:
            raise ValueError("接口响应总量过大，请使用汇总端点")
        data = json.loads(text, parse_float=_number, parse_constant=_number, object_pairs_hook=_unique)
        batch = _rows(cfg, data)
        root = data if isinstance(data, dict) else {}
        info = _path(root, cfg.get("total_field") or "total")
        parent = _path(root, (cfg.get("path") or "").rpartition(".")[0])
        page_headers = (root, parent) if isinstance(parent, dict) and parent is not root else (root,)
        if info is None and (paging or cfg.get("total_field")):
            raise ValueError("分页接口必须提供总记录数")
        if info is not None:
            if not str(info).isdigit() or int(info) > 100000 or total is not None and total != int(info):
                raise ValueError("接口分页记录总数无效或已变化")
            total = int(info)
        if paging:
            if len(batch) > cfg["page_size"]:
                raise ValueError("接口返回的记录数超过页大小")
            if cfg.get("page_field") and _key_part(_path(root, cfg["page_field"])) != str(page):
                raise ValueError("响应页码与请求不一致，已停止统计")
            if cfg.get("snapshot_field"):
                version = _key_part(_path(root, cfg["snapshot_field"]))
                if snapshot is not None and snapshot != version:
                    raise ValueError("接口快照已变化，已停止统计")
                snapshot = version
            # 总记录数相同也可能出现缺行和重行，不能去重后把残缺数据当成全量。
            for item in batch:
                key = tuple(_key_part(item.get(column)) for column in keys)
                if key in seen:
                    raise ValueError("接口分页记录唯一键重复，已停止统计")
                seen.add(key)
        rows.extend(batch)
        if len(rows) > 100000:
            raise ValueError("接口超过记录上限")
        if total is None or len(rows) == total:
            if any(h.get("has_more") or h.get("hasMore") or h.get("next") for h in page_headers):
                raise ValueError("接口分页尚未完整")
            return rows
        if not paging or not batch or len(rows) > total or any(h.get("has_more") is False or h.get("hasMore") is False for h in page_headers):
            raise ValueError("分页结果不完整，已停止统计")
    raise ValueError("接口超过一百页，未使用部分结果")


def describe(row, records):
    if not records:
        raise ValueError("接口没有可学习的记录，保留原有版本")
    old = row.get("draft") or {}
    previous = old.get("tables", {}).get("rows", {})
    fields = {}
    kinds = {}
    for record in records:
        for k, value in record.items():
            if len(k) > 128 or k in ("__proto__", "prototype", "constructor") or not k.strip():
                raise ValueError("接口字段名无效")
            seen = kinds.setdefault(k, set())
            if len(kinds) > 512:
                raise ValueError("单个接口超过 512 个字段，请拆分响应")
            if value is not None:
                seen.add("OBJECT" if isinstance(value, (list, dict)) else "NUMBER" if type(value) in (int, float, Decimal) else "TEXT" if isinstance(value, str) else "BOOL")
    for k, types in kinds.items():
        if "OBJECT" in types:
            continue
        prev = previous.get("fields", {}).get(k, {})
        dtype = next(iter(types)) if len(types) == 1 else "MIXED" if types else prev.get("type", "UNKNOWN")
        fields[k] = dict(type=dtype, numeric=dtype == "NUMBER", unique=False, label=row["config"].get("api_labels", {}).get(k, k), aliases="", enabled=False)
        if prev.get("type") == dtype:
            fields[k].update(prev)
    if row["config"]["company_field"] not in fields:
        raise ValueError("缺少公司编码")
    table = dict(label=previous.get("label", row["name"]), company_key=row["config"]["company_field"], mode="code", enabled=previous.get("enabled", False), fields=fields)
    keep = {k: old[k] for k in ("metrics", "derived_dimensions", "editions", "saved_at") if k in old}
    return dict(tables={"rows": table}, relations=[], scanned_at=datetime.now(UTC).isoformat(), **keep)
