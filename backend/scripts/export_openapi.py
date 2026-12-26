#!/usr/bin/env python3
"""导出并校验网关 OpenAPI 3.1 契约，支持与前端核心接口前缀对齐检查。

用法：
  uv run python scripts/export_openapi.py --verify
  uv run python scripts/export_openapi.py --output ../frontend/openapi.generated.json --verify
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

REQUIRED_ENTERPRISE_PREFIXES: tuple[str, ...] = (
    "/api/v1/auth",
    "/api/v1/admin/organization",
    "/api/v1/admin/applications",
    "/api/v1/admin/system",
    "/api/v1/admin/dispatch",
    "/api/v1/skill-studio",
    "/health",
    "/health/ready",
)


def build_openapi_schema() -> dict[str, Any]:
    from app.gateway.app import create_app

    gateway_app = create_app()
    return gateway_app.openapi()


def verify_openapi_contract(schema: dict[str, Any]) -> dict[str, int]:
    """校验 OpenAPI 契约完整性：无空路径、无重复 operationId、关键企业域前缀齐全。"""
    paths = schema.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise ValueError("OpenAPI schema contains no paths")

    operation_ids: dict[str, str] = {}
    operation_count = 0
    for path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, spec in methods.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete", "options", "head"}:
                continue
            operation_count += 1
            if isinstance(spec, dict) and (op_id := spec.get("operationId")):
                key = str(op_id)
                location = f"{method.upper()} {path}"
                if key in operation_ids:
                    raise ValueError(f"Duplicate OpenAPI operationId {key!r}: {operation_ids[key]} vs {location}")
                operation_ids[key] = location

    registered_paths = tuple(paths.keys())
    missing_prefixes = [prefix for prefix in REQUIRED_ENTERPRISE_PREFIXES if not any(p == prefix or p.startswith(prefix + "/") for p in registered_paths)]
    if missing_prefixes:
        raise ValueError(f"Missing required enterprise OpenAPI prefixes: {missing_prefixes}")

    return {"paths": len(paths), "operations": operation_count}


def render_typescript_contract(schema: dict[str, Any]) -> str:
    """生成零外部依赖的确定性前端 TypeScript 路由契约声明文件。"""
    paths = schema.get("paths") or {}
    lines: list[str] = [
        "/* eslint-disable */",
        "// 由 backend/scripts/export_openapi.py 自动生成，请勿手工编辑。",
        "// 更新命令：make openapi-types；CI 漂移校验：make openapi-check",
        "",
        "export interface GatewayRouteOperation {",
        "  readonly methods: readonly string[];",
        "  readonly operationIds: readonly string[];",
        "}",
        "",
        "export const GATEWAY_OPENAPI_PATHS = {",
    ]
    for path in sorted(paths):
        methods_map = paths[path]
        if not isinstance(methods_map, dict):
            continue
        methods: list[str] = []
        op_ids: list[str] = []
        for method in sorted(methods_map):
            if method.lower() not in {"get", "post", "put", "patch", "delete", "options", "head"}:
                continue
            methods.append(method.upper())
            spec = methods_map[method]
            if isinstance(spec, dict) and spec.get("operationId"):
                op_ids.append(str(spec["operationId"]))
        if not methods:
            continue
        methods_literal = ", ".join(json.dumps(m) for m in methods)
        ops_literal = ", ".join(json.dumps(o) for o in op_ids)
        # 与前端 80 列排版保持一致，长路径及操作编号分行，CI 可逐字核对生成结果。
        key = f"  {json.dumps(path)}:"
        compact = f"{key} {{ methods: [{methods_literal}], operationIds: [{ops_literal}] }},"
        if len(compact) <= 80:
            lines.append(compact)
            continue
        indent = "  "
        if len(key) + 2 > 80:
            indent += "  "
            lines.extend((key, indent + "{"))
        else:
            lines.append(key + " {")
        lines.append(f"{indent}  methods: [{methods_literal}],")
        label = f"{indent}  operationIds: ["
        if len(label) + len(ops_literal) + 2 <= 80:
            lines.append(f"{label}{ops_literal}],")
        else:
            lines.append(label)
            lines.extend(f"{indent}    {json.dumps(op_id)}," for op_id in op_ids)
            lines.append(indent + "  ],")
        lines.append(indent + "},")
    lines.extend(
        [
            "} as const satisfies Record<string, GatewayRouteOperation>;",
            "",
            "export type GatewayApiPath = keyof typeof GATEWAY_OPENAPI_PATHS;",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export and verify SinopharmClaw Gateway OpenAPI contract")
    parser.add_argument("--output", type=Path, default=None, help="Optional output path for deterministic openapi.json")
    parser.add_argument("--ts-output", type=Path, default=None, help="Optional output path for generated TypeScript route contract")
    parser.add_argument("--check-ts", type=Path, default=None, help="Fail if the generated TypeScript route contract drifts from the file on disk")
    parser.add_argument("--verify", action="store_true", help="Verify required enterprise domain prefixes and unique operationIds")
    args = parser.parse_args(argv)

    schema = build_openapi_schema()
    stats = verify_openapi_contract(schema) if (args.verify or (args.output is None and args.ts_output is None and args.check_ts is None)) else {"paths": len(schema.get("paths", {})), "operations": 0}
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.ts_output is not None or args.check_ts is not None:
        rendered_ts = render_typescript_contract(schema)
        if args.ts_output is not None:
            args.ts_output.parent.mkdir(parents=True, exist_ok=True)
            args.ts_output.write_text(rendered_ts, encoding="utf-8", newline="\n")
        if args.check_ts is not None:
            if not args.check_ts.is_file():
                raise FileNotFoundError(f"OpenAPI TypeScript contract not found: {args.check_ts}")
            existing = args.check_ts.read_text(encoding="utf-8")
            if existing != rendered_ts:
                raise ValueError(f"OpenAPI TypeScript contract drift detected at {args.check_ts}; run `make openapi-types` to regenerate.")
    print(f"OPENAPI_CONTRACT_OK paths={stats['paths']} operations={stats['operations']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
