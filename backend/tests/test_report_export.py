"""验证单条回答的导出范围、中文文件与危险表格内容。"""

import html
import io
import zipfile

import pytest

from app.gateway.report_export import render_report

SAMPLE = """# 九月人力资源报告

## 核心结论

**总人数 1,200 人**，按有效主职统计。

| 指标 | 数量 |
| --- | ---: |
| 期初 | 1,230 |
| =1+1 | −30 |

- 待核验差额 6 人。
"""


@pytest.mark.parametrize("kind", ["pdf", "docx", "xlsx"])
def test_report_files_are_real_documents(kind):
    payload = render_report(SAMPLE, kind)
    if kind == "pdf":
        assert payload.startswith(b"%PDF-") and b"%%EOF" in payload
        return
    with zipfile.ZipFile(io.BytesIO(payload)) as file:
        assert file.testzip() is None
        xml = file.read("word/document.xml" if kind == "docx" else "xl/worksheets/sheet1.xml").decode()
        xml = html.unescape(xml)
        assert "1,230" in xml and "待核验差额" in xml
        if kind == "xlsx":
            assert "<f>" not in xml and "=1+1" in xml


def test_report_size_bound_and_invalid_format():
    for text, kind in [("", "pdf"), ("字" * 250001, "docx"), ("报告", "text")]:
        with pytest.raises(ValueError):
            render_report(text, kind)


def test_export_only_visible_answer_from_selected_thread(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi.testclient import TestClient
    from test_thread_messages_page import _make_app, _put_message

    from app.gateway import services
    from deerflow.config.database_capabilities import DatabaseCapabilities
    from deerflow.runtime import RunStatus
    from deerflow.runtime.events.store.memory import MemoryRunEventStore

    store = MemoryRunEventStore()

    async def seed():
        await _put_message(store, "r1", "human", "question")
        await _put_message(store, "r2", "ai", "hidden", caller="middleware:title")
        await _put_message(store, "r3", "ai", "old")
        await _put_message(store, "r4", "ai", "other")
        import json
        from datetime import date

        from app.gateway.data_sources.profile import GROUP_FIELDS, PersonnelProfile

        stats = PersonnelProfile(date(2026, 12, 12))
        stats.add([tuple(["分类"] * len(GROUP_FIELDS) + [date(1986, 12, 12), date(2010, 12, 12), date(2020, 1, 1), "c", "d", 1, 0])] * 23)
        tool = {"source": {"id": "system-hr"}, "as_of": "2026-12-12", "summary": {"headcount": 23}, "profile": stats.finish()}
        from deerflow.tools.hr_verification import statistics_ref

        proof = statistics_ref(tool, "总人数 23 人")
        await store.put(thread_id="thread-1", run_id="r5", event_type="llm.tool.result", category="message", content={"type": "tool", "name": "query_hr_database", "id": "stats", "content": json.dumps(tool, ensure_ascii=False)}, metadata={})
        await store.put(
            thread_id="thread-1",
            run_id="r5",
            event_type="llm.ai.response",
            category="message",
            content={"type": "ai", "id": "target", "content": [{"type": "reasoning", "text": "内部步骤"}, {"type": "text", "text": "<think>思考</think>总人数 23 人"}], "additional_kwargs": {"statistics_ref": proof, "has_profile": True}},
            metadata={"caller": "lead_agent"},
        )

    asyncio.run(seed())
    app = _make_app(store, superseded={"r3"})
    record = SimpleNamespace(thread_id="thread-1", user_id=None, assistant_id="hr", status=RunStatus.success)
    app.state.run_manager.get.return_value = record
    scoped = SimpleNamespace(database_source_ids=["system-hr"], database_capabilities=DatabaseCapabilities())
    monkeypatch.setattr(services, "_load_scope_agent_config", AsyncMock(return_value=scoped))
    with TestClient(app) as client:

        def get(mid, fmt="docx"):
            return client.get("/api/threads/thread-1/report", params={"message_id": mid, "format": fmt})

        for mid in ["question", "hidden", "old", "unknown"]:
            assert get(mid).status_code == 404
        response = get("target")
        assert response.status_code == 200, response.text[:60]
        assert "no-store" in response.headers["cache-control"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            xml = z.read("word/document.xml").decode()
            assert "总人数 23 人" in xml and not any(tag in xml for tag in ["other", "思考", "内部步骤"])
        import re

        def pages():
            pdf = get("target", "pdf")
            assert pdf.status_code == 200
            return len(re.findall(rb"/Type\s*/Page\b", pdf.content))

        assert pages() == 8

        def charts(fmt):
            with zipfile.ZipFile(io.BytesIO(get("target", fmt).content)) as archive:
                return any("/charts/" in name for name in archive.namelist())

        assert charts("docx") and charts("xlsx")
        scoped.database_source_ids = ["other"]
        for kind in ("pdf", "docx", "xlsx"):
            assert get("target", kind).status_code in (403, 409)
        scoped.database_source_ids = ["system-hr"]
        scoped.database_capabilities.data_query = False
        for kind in ("pdf", "docx", "xlsx"):
            assert get("target", kind).status_code in (403, 409)
        assert get("target", "bogus").status_code == 422
        scoped.database_capabilities.export_formats = []
        assert get("target").status_code == 403
        record.thread_id = "thread-2"
        assert get("target").status_code == 404


def test_visual_report_has_all_fields_and_bounded_groups():
    from datetime import date

    from app.gateway.data_sources.profile import GROUP_FIELDS, PersonnelProfile, compact
    from app.gateway.data_sources.query import PERSONNEL_FIELD_LABELS
    from app.gateway.report_charts import FIELD_PAGES, valid_profile

    assert set(PERSONNEL_FIELD_LABELS) == set(FIELD_PAGES)
    stats = PersonnelProfile(date(2026, 12, 12))
    stats.add([tuple(["单位"] * len(GROUP_FIELDS) + [date(1986, 12, 13), date(2020, 12, 13), date(2021, 1, 1), "c", "d", 1, 0])])
    result = stats.finish()
    assert valid_profile(result)
    assert result["groups"]["age"] == [["35–44 岁", 1]]
    assert result["groups"]["years"] == [["5–9 年", 1]]
    assert len(compact({str(i): i for i in range(1, 21)}, limit=5)) == 6
    assert sum(item[1] for item in compact({str(i): i for i in range(1, 21)}, limit=5)) == 210
    assert render_report("总人数1人", "pdf", profile=result).startswith(b"%PDF-")
    result["groups"]["sex"][0][1] = 2
    assert not valid_profile(result)


def test_profile_pdf_paginates_every_secondary_company_once(monkeypatch):
    from datetime import date

    from app.gateway.data_sources.profile import GROUP_FIELDS, PersonnelProfile
    from app.gateway.report_charts import ProfilePages

    stats = PersonnelProfile(date(2026, 12, 12))
    units = [f"二级单位{i:04d}" for i in range(1000)]
    data = []
    for unit in units:
        values = [unit if key == "un2name" else "汇总" for key in GROUP_FIELDS]
        data.append((*values, date(1985, 1, 1), date(2010, 1, 1), date(2020, 1, 1), unit, unit + "部门", 1, 0))
    stats.add(data)
    rendered = []
    original = ProfilePages.bars

    def capture(self, rows, *args, **kwargs):
        rendered.extend(label for label, _ in rows if label.startswith("二级单位"))
        return original(self, rows, *args, **kwargs)

    monkeypatch.setattr(ProfilePages, "bars", capture)
    assert render_report("总人数1000人", "pdf", profile=stats.finish()).startswith(b"%PDF-")
    assert rendered == units


def _office_profile():
    from datetime import date

    from app.gateway.data_sources.profile import GROUP_FIELDS, PersonnelProfile

    stats = PersonnelProfile(date(2026, 12, 12))
    for i in range(25):
        fields = {"sex": "男" if i < 18 else "女", "un2name": f"公司{i:02d}", "school": "=1+2", "degree": "学士" if i < 20 else "硕士"}
        stats.add([tuple([fields.get(key, "分类") for key in GROUP_FIELDS] + [date(1981 + i, 1, 1), date(2020, 1, 1), date(2022, 2, 2), str(i), "d" + str(i), 1, 0])])
    return stats.finish()


@pytest.mark.parametrize("fmt", ["docx", "xlsx"])
def test_office_charts_are_bound_to_verified_counts(fmt):
    from xml.etree.ElementTree import fromstring

    profile = _office_profile()
    raw = render_report("总人数25人。女性7人，男性18人。", fmt, profile=profile)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.testzip() is None
        charts = [n for n in archive.namelist() if "/charts/chart" in n and n.endswith(".xml")]
        assert len(charts) >= 8
        for name in charts:
            tree = fromstring(archive.read(name))
            values = tree.findall(".//{*}val/{*}numRef/{*}numCache/{*}pt/{*}v")
            assert sum(int(v.text) for v in values) == 25
            assert tree.find(".//{*}cat/{*}strRef/{*}f") is not None
        if fmt == "docx":
            books = [n for n in archive.namelist() if n.endswith(".xlsx")]
            assert len(books) == len(charts)
            assert len(fromstring(archive.read("word/document.xml")).findall(".//{*}chart")) == len(charts)
            assert "公司24" in archive.read("word/document.xml").decode()
        else:
            from openpyxl import load_workbook

            book = load_workbook(io.BytesIO(raw))
            assert book.active.title == "人力图表"
            assert len(book.active._charts) == len(charts)
            cells = [c for row in book["汇总数据"] for c in row]
            assert any(c.value == "公司24" for c in cells)
            assert any(c.value == "=1+2" and c.data_type == "s" for c in cells)
            assert all(c.data_type != "f" for c in cells)
    profile["total"] += 1
    with pytest.raises(ValueError, match="核验"):
        render_report(SAMPLE, fmt, profile=profile)


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pdf"])
@pytest.mark.parametrize("body", ["总人数约为99人。", "本次统计共有99名员工。", "总人数为25人，其中女性18人、男性7人。", "总人数为25人。另有99人。"])
def test_conflicting_report_never_becomes_a_file(kind, body):
    with pytest.raises(ValueError, match="核验"):
        render_report(body, kind, profile=_office_profile())
