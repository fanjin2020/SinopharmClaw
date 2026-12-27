"""仅交换已登记字段的业务文本，导入预览不写入数据库。"""

from io import BytesIO
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook

LIMIT = 2 * 1024 * 1024
ROWS = 8192
COLUMNS = ("业务表", "物理列", "业务名称", "业务定义", "单位", "别名")
FIELDS = {"label": 100, "definition": 500, "unit": 30, "aliases": 300}


def export_dictionary(aid, sid, revision, tables):
    book = Workbook()
    meta = book.active
    meta.title = "版本信息"
    meta.append(["字段字典", aid, sid, revision])
    sheet = book.create_sheet("字段字典")
    sheet.append(COLUMNS)
    sheet.freeze_panes = "C2"
    row_number = 1
    for table, spec in tables.items():
        for key, field in spec["fields"].items():
            sheet.append([table, key, *(field.get(name) or "" for name in FIELDS)])
            # 显式写为文本，用户输入以等号开头时也不会成为公式。
            row_number += 1
            if row_number > ROWS + 1:
                raise ValueError("字段超过工作簿上限，请缩小来源选表范围")
            for cell in sheet[row_number]:
                cell.data_type = "s"
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def preview_dictionary(content, aid, sid, revision, tables):
    try:
        with ZipFile(BytesIO(content)) as archive:
            files = archive.infolist()
            if len(files) > 64 or sum(f.file_size for f in files) > 12 * LIMIT or any(f.flag_bits & 1 or "externallinks/" in f.filename.lower() or "vbaproject" in f.filename.lower() for f in files):
                raise ValueError("工作簿包含过大或不支持的内容")
        book = load_workbook(BytesIO(content), read_only=True, keep_links=False)
    except (BadZipFile, OSError, KeyError, TypeError, ValueError):
        raise ValueError("请上传未加密且不含宏或外部链接的有效 XLSX 工作簿") from None
    try:
        if book.sheetnames != ["版本信息", "字段字典"]:
            raise ValueError("请使用系统导出的字段字典模板")
        meta = next(book["版本信息"].iter_rows(min_row=1, max_row=1, max_col=4, values_only=True))
        if meta[:3] != ("字段字典", aid, sid):
            raise ValueError("工作簿的应用、来源或版本已变，请重新导出")
        sheet = book["字段字典"]
        # 不信任上传文件声明的工作表维度。
        sheet.reset_dimensions()
        rows = iter(sheet.iter_rows(max_row=ROWS + 2, max_col=len(COLUMNS) + 1))
        if tuple(cell.value for cell in next(rows, ())) != (*COLUMNS, None):
            raise ValueError("字段字典表头不匹配")
        seen = set()
        result = []
        conflicts = []
        for index, row in enumerate(rows, 2):
            if all(cell.value is None for cell in row):
                continue
            if index > ROWS + 1:
                raise ValueError("工作簿超过 8192 个字段")
            if row[-1].value is not None or any(cell.data_type == "f" for cell in row):
                raise ValueError(f"第 {index} 行包含额外列或公式")
            values = [cell.value for cell in row[:-1]]
            table, key, *content = values
            if meta[3] != revision:
                # 旧工作簿只报告差异，不产生任何可应用补丁。优先列出消失或改名的字段。
                if isinstance(table, str) and isinstance(key, str):
                    field = tables.get(table, {}).get("fields", {}).get(key)
                    if not field or any((value or "") != (field.get(name) or "") for name, value in zip(FIELDS, content, strict=True)):
                        conflicts.append((bool(field), f"{table[:100]}.{key[:100]}"))
                continue
            if not isinstance(table, str) or not isinstance(key, str) or key not in tables.get(table, {}).get("fields", {}):
                raise ValueError(f"第 {index} 行的业务表或物理列未知")
            if (table, key) in seen:
                raise ValueError(f"第 {index} 行重复指定同一字段")
            seen.add((table, key))
            field = tables[table]["fields"][key]
            changes = {}
            for (name, cap), value in zip(FIELDS.items(), content, strict=True):
                if value is None:
                    value = ""
                if not isinstance(value, str) or len(value) > cap:
                    raise ValueError(f"第 {index} 行含非文本或超长值")
                if name == "label" and not value.strip():
                    raise ValueError(f"第 {index} 行的业务名称不能为空")
                if value != (field.get(name) or ""):
                    changes[name] = value
            if changes:
                result.append({"table": table, "key": key, "values": changes})
        if meta[3] != revision:
            detail = "字段差异：" + "、".join(k for _, k in sorted(conflicts)[:8]) if conflicts else "请核对结构、配置及审核记录"
            raise ValueError(f"工作簿版本冲突，当前版本 {revision}。{detail}。请重新导出。")
        return result
    finally:
        book.close()
