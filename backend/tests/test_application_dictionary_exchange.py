from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.gateway.applications.dictionary_exchange import export_dictionary, preview_dictionary

TABLES = {"staff": {"fields": {"dept": {"label": "部门", "definition": "=原样文本", "enabled": True}}}}


def edited(change):
    book = load_workbook(BytesIO(export_dictionary("a", "s", 4, TABLES)))
    change(book["字段字典"])
    result = BytesIO()
    book.save(result)
    return result.getvalue()


def test_round_trip_and_metadata_changes():
    data = export_dictionary("a", "s", 4, TABLES)
    sheet = load_workbook(BytesIO(data))["字段字典"]
    assert sheet["D2"].value == "=原样文本" and sheet["D2"].data_type == "s"
    assert preview_dictionary(data, "a", "s", 4, TABLES) == []
    changed = edited(lambda sheet: setattr(sheet["C2"], "value", "部门名称"))
    assert preview_dictionary(changed, "a", "s", 4, TABLES) == [{"table": "staff", "key": "dept", "values": {"label": "部门名称"}}]
    assert TABLES["staff"]["fields"]["dept"]["enabled"]
    with pytest.raises(ValueError, match="版本"):
        preview_dictionary(data, "a", "s", 5, TABLES)


@pytest.mark.parametrize(("column", "value", "error"), [("B2", "unknown", "未知"), ("D2", "=1+1", "公式")])
def test_reject_unknown_fields_and_formulas(column, value, error):
    data = edited(lambda sheet: setattr(sheet[column], "value", value))
    with pytest.raises(ValueError, match=error):
        preview_dictionary(data, "a", "s", 4, TABLES)
