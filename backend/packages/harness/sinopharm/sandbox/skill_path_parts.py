"""识别虚拟路径内的技能目录名，不负责路径授权和主机目录解析。"""


def skill_name_from_relative_path(relative: str) -> str | None:
    """忽略重复分隔符。分类目录和集成提供方目录本身不代表一个技能。"""
    parts = [part for part in relative.split("/") if part]
    if not parts:
        return None
    if parts[0] in ("public", "custom", "legacy"):
        return parts[1] if len(parts) > 1 else None
    if parts[0] == "integrations":
        return parts[2] if len(parts) > 2 else None
    return parts[0]
