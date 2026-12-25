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
    missing_prefixes = [
        prefix
        for prefix in REQUIRED_ENTERPRISE_PREFIXES
        if not any(p == prefix or p.startswith(prefix + "/") for p in registered_paths)
    ]
    if missing_prefixes:
        raise ValueError(f"Missing required enterprise OpenAPI prefixes: {missing_prefixes}")

    return {"paths": len(paths), "operations": operation_count}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export and verify SinopharmClaw Gateway OpenAPI contract")
    parser.add_argument("--output", type=Path, default=None, help="Optional output path for deterministic openapi.json")
    parser.add_argument("--verify", action="store_true", help="Verify required enterprise domain prefixes and unique operationIds")
    args = parser.parse_args(argv)

    schema = build_openapi_schema()
    stats = verify_openapi_contract(schema) if (args.verify or args.output is None) else {
        "paths": len(schema.get("paths", {})),
        "operations": 0,
    }
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"OPENAPI_CONTRACT_OK paths={stats['paths']} operations={stats['operations']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
