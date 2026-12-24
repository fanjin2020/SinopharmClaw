"""工单页面批量核验目录。写入审核或发布时，在自己的事务中重新读取。"""

from dataclasses import dataclass
from itertools import batched

import sqlalchemy as sa

from app.gateway.applications import federation
from app.gateway.organization.result_scope import digest
from sinopharm.persistence.applications import app_sources
from sinopharm.persistence.intelligence import joint_rules
from sinopharm.persistence.studio import assets as registry

from . import assets, delivery
from .access import deny
from .contracts import Asset, Blueprint


@dataclass
class Directory:
    definitions: dict
    sources: dict
    joints: dict
    references: list

    def label(self, asset_id, version):
        record = self.definitions.get((asset_id, version))
        return record["definition"]["name"] if record else "已失效"

    def verify(self, body):
        delivery.check_references(self.references, Blueprint.model_validate(body))
        for step in body["steps"]:
            data = self.definitions.get((step["asset_id"], step["version"]))
            if not data or not data["enabled"]:
                deny()
            meta = data["mapping"]
            spec = Asset(**data["definition"], **{key: meta[key] for key in ("source_id", "metric", "joint_id", "person_key") if key in meta})
            if spec.joint_id:
                fresh = assets.joint_mapping(self.joints.get(spec.joint_id))
            else:
                row = self.sources.get(spec.source_id)
                fresh = assets.source_mapping(row, spec)
                # 旧资产的签名口径保持可验证。
                if "groups" not in meta and "groups" in fresh:
                    fresh.pop("groups")
                    fresh.update(signature=federation.signature(row["published"]), contract=federation.published_stamp(row))
                if "revision" in meta and "contract" in fresh:
                    if not assets.matches_source(meta, row):
                        assets.stale()
                    fresh.pop("contract")
                    fresh["revision"] = meta["revision"]
            if digest(fresh) != data["signature"]:
                assets.stale()


async def load(db, app, bodies):
    definitions, sources, joints = {}, {}, {}
    keys = sorted({(s["asset_id"], s["version"]) for body in bodies for s in body["steps"]})
    for batch in batched(keys, 400):
        pair = sa.tuple_(registry.c.asset_id, registry.c.version)
        rows = await db.execute(sa.select(registry).where(registry.c.app_id == app, pair.in_(batch)))
        definitions.update(((row["asset_id"], row["version"]), row) for row in rows.mappings())
    mappings = [row["mapping"] for row in definitions.values() if row["enabled"]]
    # 仅载入版本核验需要的字段，避开连接凭据和草稿。
    for table, key, out in ((app_sources, "source_id", sources), (joint_rules, "joint_id", joints)):
        ids = sorted({item[key] for item in mappings if key in item})
        cols = [col for col in table.c if col.name not in ("secret", "draft")]
        for batch in batched(ids, 900):
            rows = await db.execute(sa.select(*cols).where(table.c.app_id == app, table.c.id.in_(batch)))
            out.update((row["id"], row) for row in rows.mappings())
    refs = await delivery.directory(db, app) if any(body.get("references") for body in bodies) else []
    return Directory(definitions, sources, joints, refs)
