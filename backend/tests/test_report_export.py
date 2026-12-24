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
    from sinopharm.config.database_capabilities import DatabaseCapabilities
    from sinopharm.runtime import RunStatus
    from sinopharm.runtime.events.store.memory import MemoryRunEventStore

    store = MemoryRunEventStore()

    async def seed():
        await _put_message(store, "r1", "human", "question")
        await _put_message(store, "r2", "ai", "hidden", caller="middleware:title")
        await _put_message(store, "r3", "ai", "old")
        await _put_message(store, "r4", "ai", "other")
        import json

        from sinopharm.tools.hr_verification import evidence_bundle, statistics_ref

        tool = chart_evidence()
        answer = evidence_body(tool)
        proof = statistics_ref(evidence_bundle([tool]), answer)
        await store.put(thread_id="thread-1", run_id="r5", event_type="llm.tool.result", category="message", content={"type": "tool", "name": "query_hr_database", "id": "stats", "content": json.dumps(tool, ensure_ascii=False)}, metadata={})
        await store.put(
            thread_id="thread-1",
            run_id="r5",
            event_type="llm.ai.response",
            category="message",
            content={"type": "ai", "id": "target", "content": [{"type": "reasoning", "text": "内部步骤"}, {"type": "text", "text": "<think>思考</think>" + answer}], "additional_kwargs": {"statistics_ref": proof, "export_allowed": True}},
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
            assert "结构人数" in xml and not any(tag in xml for tag in ["other", "思考", "内部步骤"])
        pdf = get("target", "pdf")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
        with zipfile.ZipFile(io.BytesIO(get("target", "xlsx").content)) as z:
            assert any(name.startswith("xl/charts/") for name in z.namelist())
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


def chart_evidence():
    values = [dict(id="v-" + str(i), metric="结构人数", period="2026-12", group=group, unit="人", value=str(count)) for i, (group, count) in enumerate([("女", 7), ("男", 18), ("未填报", 2)])]
    lines = [f"[{value['id']}] {value['period']} {value['metric']} {value['group']} {value['value']}{value['unit']}" for value in values]
    return dict(source={"id": "system-hr"}, chart="pie", values=values, evidence={"lines": lines}, export_allowed=True)


def evidence_body(stats):
    return "# 人员结构报告\n\n" + "\n".join(stats["evidence"]["lines"][:2])


def test_office_charts_include_only_cited_evidence():
    from openpyxl import load_workbook

    from app.gateway.report_export import render_skill_report
    from sinopharm.tools.hr_verification import evidence_bundle

    tool = chart_evidence()
    proof = evidence_bundle([tool])
    body = evidence_body(tool)
    xlsx = render_skill_report(body, "xlsx", proof)
    wb = load_workbook(io.BytesIO(xlsx))
    sheet = wb["图表 1"]
    assert len(sheet._charts) == 1
    assert [sheet.cell(i, 2).value for i in (2, 3, 4)] == [7, 18, None]
    assert sheet["A2"].data_type == "s"
    assert render_skill_report(body, "pdf", proof).startswith(b"%PDF-")
    with zipfile.ZipFile(io.BytesIO(render_skill_report(body, "docx", proof))) as archive:
        assert archive.testzip() is None


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pdf"])
@pytest.mark.parametrize("body", ["本次统计共有99名员工。", "总人数为25人。另有99人。"])
def test_conflicting_report_never_becomes_a_file(kind, body):
    from app.gateway.report_export import render_skill_report
    from sinopharm.tools.hr_verification import evidence_bundle

    with pytest.raises(ValueError, match="证据不一致"):
        render_skill_report(body, kind, evidence_bundle([chart_evidence()]))
