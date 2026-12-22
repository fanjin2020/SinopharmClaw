"""验证术语草稿、发布快照、领域隔离和停用。"""

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from test_intelligence_suite import hr_data as hr_data

from app.gateway.applications import glossary


@pytest.mark.asyncio
async def test_enterprise_glossary_versions_and_domains(hr_data):
    original = glossary.Edit(domain="财务", name="核算月", definition="凭证所属会计月", unit="月")
    key = (await glossary.save("owner", original))["id"]
    with pytest.raises(HTTPException) as pending:
        await glossary.reference(key, 1)
    assert pending.value.status_code == 409

    assert (await glossary.change("reviewer", key, 1, "publish"))["revision"] == 2
    assert (await glossary.reference(key, 2))["definition"] == original.definition
    with pytest.raises(IntegrityError):
        await glossary.save("owner", original)
    assert (await glossary.save("owner", original.model_copy(update={"domain": "人事"})))["id"] != key

    changed = original.model_copy(update={"revision": 2, "definition": "月末结账月份"})
    await glossary.save("owner", changed, key)
    assert (await glossary.reference(key, 2))["definition"] == original.definition
    with pytest.raises(HTTPException) as stale:
        await glossary.change("reviewer", key, 2, "publish")
    assert stale.value.status_code == 409

    await glossary.change("reviewer", key, 3, "publish")
    await glossary.change("reviewer", key, 4, "disable")
    with pytest.raises(HTTPException) as disabled:
        await glossary.reference(key, 4)
    assert disabled.value.status_code == 409
    item = next(row for row in (await glossary.listing())["items"] if row["id"] == key)
    assert item["owner_id"] == "owner"
    assert [version["version"] for version in item["history"]] == [4, 2]
