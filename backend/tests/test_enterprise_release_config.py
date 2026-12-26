"""发布前检查默认分支的持续集成范围和各运行模式的隔离。"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from runpy import run_path

import pytest
import yaml
from support.compose import COMPOSE_COMMAND, requires_docker_compose

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"


def test_retired_environment_names_stay_in_migration_contexts():
    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("环境变量迁移检查需要 Git 工作树")
    allowed = {
        "CHANGELOG.md",
        "CHANGELOG_zh.md",
        "README.md",
        "backend/app/production_policy.py",
        "backend/packages/harness/sinopharm/persistence/migrations/versions/0044_channel_runtime_configs.py",
        "backend/packages/harness/sinopharm/persistence/migrations/versions/0047_mcp_oauth_tokens.py",
        "backend/tests/test_enterprise_release_config.py",
        "backend/tests/test_helm_credentials_key.py",
        "backend/tests/test_production_policy.py",
        "deploy/helm/sinopharm/templates/secret-app.yaml",
        "scripts/deploy.sh",
    }
    result = subprocess.run(
        ["git", "grep", "-Ilz", "-F", "DEER_FLOW_"],
        cwd=ROOT,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode in {0, 1}, result.stderr.decode(errors="replace")
    matches = set(result.stdout.decode().split("\0")) - {""}
    assert matches <= allowed, f"仍有文件使用旧环境变量前缀：{sorted(matches - allowed)}"


def load(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.mark.parametrize("workflow", ["frontend-unit-tests", "e2e-tests", "backend-blocking-io-tests", "extension-package-check", "replay-e2e", "skill-review-ci"])
def test_product_branch_keeps_checks(workflow):
    path = f".github/workflows/{workflow}.yml"
    events = load(ROOT / path)["on"]
    assert {"main", "sinopharm"} <= set(events["push"]["branches"])
    assert "pull_request" in events
    if "paths" in events["push"]:
        assert path in events["push"]["paths"]


def test_default_compose_never_requires_cluster_credentials():
    for filename in ["docker-compose.yaml", "docker-compose.production.yaml"]:
        raw = (DOCKER / filename).read_text(encoding="utf-8")
        assert set(load(DOCKER / filename)["services"]) == {"redis", "frontend", "gateway", "nginx"}
        assert ".kube/config" not in raw
        assert "SC_PROVISIONER_IMAGE" not in raw
        assert "SC_SANDBOX_IMAGE" not in raw
    opt_in = load(DOCKER / "docker-compose.provisioner.yaml")["services"]["provisioner"]
    mount = opt_in["volumes"][0]
    assert mount["read_only"] == "true" and mount["bind"]["create_host_path"] == "false"
    assert "SC_KUBECONFIG_FILE" in mount["source"]
    release = load(DOCKER / "docker-compose.production.provisioner.yaml")["services"]["provisioner"]
    assert "SC_PROVISIONER_IMAGE:?" in release["image"]
    assert "SC_SANDBOX_IMAGE:?" in release["environment"]["SANDBOX_IMAGE"]


def test_runtime_images_are_minimal_and_dood_is_opt_in():
    backend = (ROOT / "backend/Dockerfile").read_text(encoding="utf-8")
    assert "COPY --from=docker:cli" not in backend.split(" AS runtime")[-1].split("FROM runtime AS dood")[0]
    assert "FROM runtime AS dood" in backend and backend.rfind("FROM runtime AS prod") > backend.rfind("COPY --from=docker:cli")
    assert load(DOCKER / "docker-compose.dood.yaml")["services"]["gateway"]["build"]["target"] == "${SC_DOCKER_GATEWAY_TARGET:-dood}"
    frontend = (ROOT / "frontend/Dockerfile").read_text(encoding="utf-8")
    assert "NEXT_CONFIG_BUILD_OUTPUT=standalone" in frontend
    for artifact in (".next/standalone", ".next/static", "public"):
        assert f"COPY --from=builder /app/frontend/{artifact}" in frontend
    assert 'CMD ["node", "server.js"]' in frontend


@requires_docker_compose
def test_render_production_compose_with_and_without_kubernetes(tmp_path):
    # 仅在隔离目录中渲染配置，不连接容器守护进程，也不读取项目环境文件。
    # 沿用仓库的版本检测，避免同时装有旧独立版时误用不支持 JSON 输出的命令。
    verify = run_path(str(ROOT / "deploy/verify_release.py"))["verify"]
    filenames = ["docker-compose.yaml", "docker-compose.production.yaml", "docker-compose.provisioner.yaml", "docker-compose.production.provisioner.yaml"]
    folder = tmp_path / "docker"
    folder.mkdir()
    dm = "docker-compose.dm-tls.yaml"
    for name in [*filenames, dm]:
        shutil.copyfile(DOCKER / name, folder / name)
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP") if k in os.environ}
    env.update(
        HOME=str(tmp_path),
        SC_REDIS_PASSWORD_FILE=str(tmp_path / "cache-secret"),
        SINOPHARM_HOME=str(tmp_path / "state"),
        SINOPHARM_CONFIG_PATH=str(tmp_path / "config.yaml"),
        SINOPHARM_EXTENSIONS_CONFIG_PATH=str(tmp_path / "extensions.json"),
        SC_DATA_TARGETS='{"hr":["[2001:db8::1]:5432"]}',
    )
    digest = "example.invalid/image@sha256:" + "a" * 64
    base = {"redis", "nginx", "gateway", "frontend"}
    for service in base:
        env[f"SC_{service.upper()}_IMAGE"] = digest

    def render(names):
        flags = [arg for name in names for arg in ("-f", name)]
        return subprocess.run([*COMPOSE_COMMAND, *flags, "config", "--format", "json"], cwd=folder, env=env, capture_output=True, timeout=30)

    result = render(filenames[:2])
    assert result.returncode == 0, result.stderr
    project = json.loads(result.stdout)
    assert set(project["services"]) == base
    assert not verify(project)
    for name in base:
        service = project["services"][name]
        assert service["user"].split(":")[0] != "0"
        assert "ALL" in service["cap_drop"]
        assert "no-new-privileges:true" in service["security_opt"]
    for name in ("redis", "gateway"):
        bound = project["services"][name].pop("secrets")
        assert verify(project)
        project["services"][name]["secrets"] = bound
    assert "REDISCLI_AUTH" in str(project["services"]["redis"]["healthcheck"])
    assert "--requirepass" not in str(project["services"]["redis"]["command"])
    assert "/run/secrets/sc_redis_password" in str(project["services"]["gateway"]["entrypoint"])
    assert "sc_redis_password" in project["secrets"]
    project["services"]["gateway"]["environment"]["SC_DATA_TARGETS"] = '{"hr":["[not-an-ip]:5432"]}'
    assert verify(project)
    assert render(filenames).returncode != 0
    env["SC_DM_TLS_VERIFIED"] = "1"
    assert verify(json.loads(render(filenames[:2]).stdout))
    env["SC_DM_CERT_DIR"] = str(tmp_path / "certs")
    dm_render = render([*filenames[:2], dm])
    assert dm_render.returncode == 0, dm_render.stderr
    dm_project = json.loads(dm_render.stdout)
    assert not verify(dm_project)
    dm_service = dm_project["services"]["gateway"]
    mount = next(v for v in dm_service["volumes"] if v["target"] == "/run/sc/dm-certs")
    mount["read_only"] = False
    assert verify(dm_project)
    env.pop("SC_DM_TLS_VERIFIED")
    env.update(SC_PROVISIONER_IMAGE=digest, SC_SANDBOX_IMAGE=digest, SC_KUBECONFIG_FILE=str(tmp_path / "cluster.conf"))
    result = render(filenames)
    assert result.returncode == 0, result.stderr
    project = json.loads(result.stdout)
    assert set(project["services"]) == base | {"provisioner"}
    assert not verify(project)
    provisioner = project["services"]["provisioner"]
    assert provisioner["volumes"][0]["read_only"]
    assert provisioner["environment"]["KUBECONFIG_PATH"] == provisioner["volumes"][0]["target"]
    assert not provisioner["volumes"][0]["target"].startswith("/root/")
    assert provisioner["user"] == "1000:1000"
    provisioner["environment"]["LARK_CLI_INIT_IMAGE"] = "example.invalid/cli:latest"
    assert verify(project)
    provisioner["environment"]["LARK_CLI_INIT_IMAGE"] = digest
    assert not verify(project)
    provisioner["environment"]["SANDBOX_IMAGE"] = "example.invalid/image:latest"
    assert verify(project)


def test_production_proxy_rejects_private_routes():
    proxy = (DOCKER / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    policy = (DOCKER / "nginx" / "production-boundary.conf").read_text(encoding="utf-8")
    assert "include /etc/nginx/sc-boundary/*.conf" in proxy
    for route in ("/docs", "/redoc", "/openapi.json", "/api/sandboxes"):
        assert f"location = {route} {{ return 404; }}" in policy
        assert f"location ^~ {route}/ {{ return 404; }}" in policy
    assert all("/zh/docs" not in line for line in policy.splitlines() if line.startswith("location "))
    production = load(DOCKER / "docker-compose.production.yaml")["services"]
    assert "production-boundary.conf" in str(production["nginx"]["volumes"])
    assert "/tmp/nginx.conf" in str(production["nginx"]["command"])
