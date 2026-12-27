"""从同一份已披露的合成回执独立核对各格式，不依赖前端简报模板。"""

import html
import io
import zipfile
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from fastapi import HTTPException

from app.gateway import report_export
from app.gateway.skill_studio import delivery
from sinopharm.tools.skill_plan import render_studio_report


def test_explicit_format_lists_never_grant_html():
    from app.gateway.skill_studio.release import studio_formats
    from sinopharm.config.database_capabilities import DatabaseCapabilities

    assert studio_formats(DatabaseCapabilities()) == ["pdf", "docx", "xlsx", "html"]
    for allowed in ([], ["pdf"], ["pdf", "docx", "xlsx"]):
        assert studio_formats(DatabaseCapabilities(export_formats=allowed)) == allowed


def snapshot():
    base = dict(id="s1.1", period="2026-01", label="销售额", group="甲", state="value", value="0", unit="元", version=7)
    cells = [
        base,
        dict(base, id="s1.2", period="2026-02", state="pending", value=None, pending_reason="所选范围内的来源尚未完成关账"),
        dict(base, id="s1.3", state="undefined", value=None, unit="%"),
        dict(base, id="s1.4", state="unavailable", value=None),
        dict(base, id="s1.5", kind="anomaly", method="mad-v1", evidence=["s1.1"], value="4.25", unit="修正 Z", threshold="3.5", sample_size=5, median="18", mad="2"),
    ]
    citations = [dict(title="制度<script>", page=2, clause="仅复核", review=["s1.1"])]
    return dict(cells=cells, charts=[], citations=citations, proof="0123456789abcdef" * 4, export_allowed=True)


def test_same_verified_content_in_chat_and_real_files(monkeypatch):
    result = snapshot()
    body = SimpleNamespace(title="销售汇总")
    receipt = dict(title=body.title, revision=3, verification_id=result["proof"][:16], references=result["citations"], blocks=[dict(step_id="s1", data=dict(cells=result["cells"]))])
    chat = render_studio_report(receipt, ["s1"])
    assert "0元" in chat
    with zipfile.ZipFile(io.BytesIO(delivery.render_evidence_report(chat, "xlsx", []))) as chat_file:
        xml = html.unescape(chat_file.read("xl/worksheets/sheet1.xml").decode())
        assert xml.count("<row ") >= len(result["cells"])
        assert "0元" in xml and "中位数 18" in xml
    documents = [chat]
    briefing = delivery.render(body, 3, result, "html")
    assert "<script>" not in briefing and ">0</td>" in briefing
    documents.append(html.unescape(briefing))
    for kind, path in (("xlsx", "xl/worksheets/sheet1.xml"), ("docx", "word/document.xml")):
        with zipfile.ZipFile(io.BytesIO(delivery.render(body, 3, result, kind))) as file:
            documents.append(html.unescape(file.read(path).decode()))
            assert ">0<" in documents[-1]
    # PDF 字形编码依赖宿主字体，核对实际排版输入并验证文件封装。
    original = report_export._pdf

    def inspect(blocks, output, images=()):
        documents.append(" ".join([b.text for b in blocks] + [v for b in blocks for row in b.rows or [] for v in row]))
        original(blocks, output, images)

    monkeypatch.setattr(report_export, "_pdf", inspect)
    assert delivery.render(body, 3, result, "pdf").startswith(b"%PDF")
    assert len(documents) == 5
    for text in documents:
        for part in ("销售汇总", "2026-01", "2026-02", "技能版本 V3", "V7", "0123456789abcdef", "待结账", "来源尚未完成", "不可计算", "无可披露数据", "修正 Z", "中位数 18", "阈值 3.5", "引用 s1.1", "仅复核"):
            assert part in text
        assert all(state not in text for state in ("pending", "unavailable", "undefined"))


def test_filename_uses_snapshot_and_rejects_paths():
    header = report_export.report_disposition("销售/额\r\n", "2026-01至2026-02", "xlsx")
    assert "销售-额-2026-01至2026-02.xlsx" in unquote(header)
    assert not any(c in unquote(header) for c in "/\r\n")


def test_filename_only_names_cited_evidence():
    stats = {
        "batches": [
            {
                "evidence": {"lines": ["未引用", "核验行"]},
                "values": [dict(period="2025-01", metric="未引用指标"), dict(period="2026-12", metric="收入")],
            }
        ]
    }
    header = unquote(report_export.answer_disposition("核验行", {}, stats, "pdf"))
    assert "收入-2026-12.pdf" in header and "2025" not in header and "未引用" not in header


@pytest.mark.asyncio
async def test_download_checks_format_before_and_after_render(monkeypatch):
    request = SimpleNamespace(trial=SimpleNamespace(mode="live"), proof=snapshot()["proof"], format="pdf")
    rendered = []
    monkeypatch.setattr(delivery, "render", lambda *_: rendered.append(True))
    for before, calls in (([], 0), (["pdf"], 1)):
        grants = iter([before, ["xlsx"]])

        async def refresh():
            return dict(snapshot(), export_formats=next(grants))

        with pytest.raises(HTTPException) as err:
            await delivery.download("user", "app", "draft", 3, SimpleNamespace(title="销售"), request, refresh)
        assert err.value.status_code == 403
        assert len(rendered) == calls
