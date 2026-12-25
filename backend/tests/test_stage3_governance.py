"""Stage 3 governance tests: domain router registry, OpenAPI 3.1 contract verification, and module split line-count guards."""

from __future__ import annotations

from pathlib import Path

from app.gateway.routers.registry import ROUTER_DOMAIN_GROUPS
from scripts.export_openapi import build_openapi_schema, verify_openapi_contract

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_router_registry_groups_cover_all_six_domains() -> None:
    domain_names = [name for name, _ in ROUTER_DOMAIN_GROUPS]
    assert domain_names == [
        "platform_and_models",
        "organization_and_identity",
        "applications_and_data_governance",
        "capabilities_studio_and_dispatch",
        "threads_projects_and_runs",
        "messaging_channels",
    ]
    total_routers = sum(len(routers) for _, routers in ROUTER_DOMAIN_GROUPS)
    assert total_routers >= 50


def test_openapi_contract_export_and_enterprise_prefixes() -> None:
    schema = build_openapi_schema()
    stats = verify_openapi_contract(schema)
    assert stats["paths"] >= 100
    assert stats["operations"] >= 150


def test_split_frontend_dispatch_console_stays_modular() -> None:
    routing_dir = REPO_ROOT / "frontend" / "src" / "components" / "workspace" / "administration" / "routing"
    console_lines = (routing_dir / "console.tsx").read_text(encoding="utf-8").splitlines()
    assert len(console_lines) < 350
    for subfile in ("preview-panel.tsx", "batch-preview-panel.tsx", "events-panel.tsx"):
        assert (routing_dir / subfile).is_file()


def test_gateway_services_streaming_extracted_and_openapi_ts_in_sync() -> None:
    from scripts.export_openapi import render_typescript_contract

    streaming_file = REPO_ROOT / "backend" / "app" / "gateway" / "run_streaming.py"
    assert streaming_file.is_file()
    services_lines = (REPO_ROOT / "backend" / "app" / "gateway" / "services.py").read_text(encoding="utf-8").splitlines()
    assert len(services_lines) < 2450

    contract_file = REPO_ROOT / "frontend" / "src" / "core" / "api" / "openapi-contract.ts"
    assert contract_file.is_file()
    assert contract_file.read_text(encoding="utf-8") == render_typescript_contract(build_openapi_schema())
