"""组织来源字段定义。

字段名、类型和长度与组织字段字典一致，网关校验和维护表单使用同一份定义。
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SourceField:
    name: str
    label: str
    source_type: str
    length: int | None = None
    group: str = "detail"
    required: bool = False
    identity: bool = False


COMPANY_FIELDS = (
    SourceField("id", "来源记录 ID", "INT", group="source"),
    SourceField("company", "公司三字码", "VARCHAR2", 255, group="basic"),
    SourceField("spg_org_num", "组织机构五字码", "VARCHAR2", 255, group="basic", required=True, identity=True),
    SourceField("setid", "集合ID", "VARCHAR2", 255, group="basic"),
    SourceField("descr", "公司名称", "VARCHAR2", 255, group="basic", required=True),
    SourceField("descrshort", "公司简称", "VARCHAR2", 255, group="basic"),
    SourceField("eff_status", "生效状态(A有效，其他无效)", "VARCHAR2", 255, group="basic", required=True),
    SourceField("country", "国家编码", "VARCHAR2", 255),
    SourceField("location", "地区编码", "VARCHAR2", 255),
    SourceField("phone", "办公电话", "VARCHAR2", 255),
    SourceField("phone1", "传真", "VARCHAR2", 255),
    SourceField("postal", "邮编(无值 默认为空格)", "VARCHAR2", 255),
    SourceField("spg_reg_addr", "注册地址", "VARCHAR2", 255),
    SourceField("spg_legal", "法定代表人", "VARCHAR2", 255),
    SourceField("spg_comp_sort", "集团内公司排序", "VARCHAR2", 255),
    SourceField("spg_org_parent", "上级公司五字码", "VARCHAR2", 255, group="basic"),
    SourceField("sp_ifc_field01", "公司层级", "VARCHAR2", 255),
    SourceField("sp_ifc_field02", "社会统一信用代码", "VARCHAR2", 255),
    SourceField("sp_ifc_field03", "预留字段 03", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field04", "预留字段 04", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field05", "预留字段 05", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field06", "预留字段 06", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field07", "预留字段 07", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field08", "预留字段 08", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field09", "预留字段 09", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field10", "预留字段 10", "VARCHAR2", 255, group="extension"),
    SourceField("lastupddttm", "来源更新时间", "TIMESTAMP", group="source"),
    SourceField("action_type", "来源处理状态", "VARCHAR2", 255, group="source"),
    SourceField("pubts", "来源时间戳", "TIMESTAMP", group="source"),
)

DEPARTMENT_FIELDS = (
    SourceField("id", "来源记录 ID", "INT", group="source"),
    SourceField("deptid", "部门ID", "VARCHAR2", 255, group="basic", required=True, identity=True),
    SourceField("descr", "部门名称", "VARCHAR2", 1000, group="basic", required=True),
    SourceField("setid", "集合ID", "VARCHAR2", 255, group="basic", identity=True),
    SourceField("company", "公司三字码", "VARCHAR2", 255, group="basic"),
    SourceField("spg_org_num", "所属公司五字码", "VARCHAR2", 100, group="basic", required=True, identity=True),
    SourceField("eff_status", "生效状态(A有效L无效)", "VARCHAR2", 255, group="basic", required=True),
    SourceField("spg_dept_class", "部门类别", "VARCHAR2", 255, group="basic"),
    SourceField("parent_node_name", "上级部门 ID", "VARCHAR2", 255, group="basic"),
    SourceField("descr2", "部门排序", "VARCHAR2", 1000),
    SourceField("descr100", "最后更新时间（来源文本）", "VARCHAR2", 255, group="source"),
    SourceField("manager_id", "部门负责人", "VARCHAR2", 255),
    SourceField("hps_chrg_ldr_id", "分管领导", "NUMBER", 0),
    SourceField("location", "地区ID", "VARCHAR2", 255),
    SourceField("spg_dept_flag", "是否已确认", "VARCHAR2", 255),
    SourceField("sp_ifc_field01", "部门层级", "VARCHAR2", 255),
    SourceField("sp_ifc_field02", "预留字段 02", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field03", "预留字段 03", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field04", "预留字段 04", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field05", "预留字段 05", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field06", "预留字段 06", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field07", "预留字段 07", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field08", "预留字段 08", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field09", "预留字段 09", "VARCHAR2", 255, group="extension"),
    SourceField("sp_ifc_field10", "预留字段 10", "VARCHAR2", 255, group="extension"),
    SourceField("lastupddttm", "来源更新时间", "TIMESTAMP", group="source"),
    SourceField("action_type", "来源处理状态", "VARCHAR2", 1, group="source"),
    SourceField("pubts", "来源时间戳", "TIMESTAMP", group="source"),
)

SOURCE_FIELDS = {"company": COMPANY_FIELDS, "department": DEPARTMENT_FIELDS}
