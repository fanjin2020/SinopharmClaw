"""用字段字典校验组织导入及维护表单。"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import Field, StringConstraints, create_model

from sinopharm.persistence.organization.fields import COMPANY_FIELDS, DEPARTMENT_FIELDS, SourceField

_TRIMMED_KEYS = {"company", "spg_org_num", "spg_org_parent", "deptid", "setid", "parent_node_name", "descr", "eff_status"}


def _source_model(name: str, fields: tuple[SourceField, ...]):
    definitions = {}
    for field in fields:
        if field.source_type == "VARCHAR2":
            annotation = Annotated[
                str,
                StringConstraints(strip_whitespace=field.name in _TRIMMED_KEYS, min_length=1 if field.required else None, max_length=field.length),
            ]
        elif field.source_type == "INT":
            annotation = Annotated[int, Field(ge=-(2**63), le=2**63 - 1)]
        elif field.source_type == "NUMBER":
            annotation = Decimal
        else:
            annotation = datetime
        definitions[field.name] = (annotation, Field(title=field.label)) if field.required else (annotation | None, Field(default=None, title=field.label))
    return create_model(name, __module__=__name__, **definitions)


SourceCompany = _source_model("SourceCompany", COMPANY_FIELDS)
SourceDepartment = _source_model("SourceDepartment", DEPARTMENT_FIELDS)
SOURCE_MODELS = {"company": SourceCompany, "department": SourceDepartment}
