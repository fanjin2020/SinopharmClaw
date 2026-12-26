"""检查项目是否新增 Pillow 数学表达式入口。修复版验证前保留此约束和独立依赖审计。"""

import ast
from pathlib import Path

MODULES = {"PIL.ImageMath", "PIL._imagingmath"}


def check_source(source: str) -> list[int]:
    """识别普通导入、别名和常量模块名。动态计算的路径仍需人工审核。"""
    nodes = list(ast.walk(ast.parse(source)))
    packages = {alias.asname or "PIL" for node in nodes if isinstance(node, ast.Import) for alias in node.names if alias.name == "PIL"}
    loaders = {"__import__", "import_module"}
    loaders.update(alias.asname or alias.name for node in nodes if isinstance(node, ast.ImportFrom) and node.module == "importlib" for alias in node.names if alias.name == "import_module")
    found = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            blocked = any(name.name in MODULES for name in node.names)
        elif isinstance(node, ast.ImportFrom):
            blocked = not node.level and (node.module in MODULES or (node.module == "PIL" and any(name.name == "*" or f"PIL.{name.name}" in MODULES for name in node.names)))
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            blocked = node.value.id in packages and f"PIL.{node.attr}" in MODULES
        elif isinstance(node, ast.Call) and node.args:
            loader = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            blocked = loader in loaders and isinstance(node.args[0], ast.Constant) and node.args[0].value in MODULES
        else:
            continue
        if blocked:
            found.add(node.lineno)
    return sorted(found)


def violations(root: Path):
    """仅遍历代码和随项目交付的技能，跳过构建目录和本地依赖。"""
    for folder in ("backend/app", "backend/packages", "backend/scripts", "skills", "scripts"):
        for path in (root / folder).rglob("*.py"):
            if any(part in {".venv", "node_modules", "build", "dist"} for part in path.relative_to(root).parts):
                continue
            source = path.read_text(encoding="utf-8-sig")
            if "PIL" in source:
                for line in check_source(source):
                    yield f"{path.relative_to(root)}:{line}"


if __name__ == "__main__":
    errors = list(violations(Path(__file__).resolve().parents[2]))
    if errors:
        raise SystemExit("禁止使用未经修复的 Pillow 数学接口，参见 GHSA-rr9w-vmjp-9cg9\n" + "\n".join(errors))
