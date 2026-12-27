import errno
import json
import stat
import threading
import time
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from _router_auth_helpers import make_authed_test_app
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.gateway.auth.models import User
from app.gateway.deps import get_config
from app.gateway.routers import skills as skills_router
from app.gateway.routers import uploads as uploads_router
from sinopharm.config.authorization_config import AuthorizationConfig
from sinopharm.skills.security_static_scanner import StaticScannerError
from sinopharm.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage
from sinopharm.skills.types import Skill


def _make_admin_user() -> User:
    from uuid import uuid4

    return User(email="admin-test@example.com", password_hash="x", system_role="admin", id=uuid4())


def _make_member_user() -> User:
    from uuid import uuid4

    return User(email="member-test@example.com", password_hash="x", system_role="user", id=uuid4())


def _skill_content(name: str, description: str = "Demo skill") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n"


async def _async_scan(decision: str, reason: str):
    from sinopharm.skills.security_scanner import ScanResult

    return ScanResult(decision=decision, reason=reason)


def _make_skill(name: str, *, enabled: bool) -> Skill:
    skill_dir = Path(f"/tmp/{name}")
    return Skill(
        name=name,
        description=f"Description for {name}",
        license="MIT",
        skill_dir=skill_dir,
        skill_file=skill_dir / "SKILL.md",
        relative_path=Path(name),
        category="public",
        enabled=enabled,
    )


def _make_test_app(config, *, user_factory=None, bind_current_user: bool = False) -> FastAPI:
    # 列出/ 详细路径读取 config.authorization.fail_closed,
    # 即使授权被禁用( mirroring
    # list_models )。 许多测试在此构建最小的
    # SimpleNamespace 配置。 回填真正的被禁用形状，
    # 一次就让每个测试都练习未过滤的路径， 而不是在缺失属性上崩溃。
    if not hasattr(config, "authorization"):
        config.authorization = AuthorizationConfig(enabled=False)
    # bind_current_user = True 是使路由
    # 真实 get_effective_user_id 解决了分站
    # 用户，因此一个测试可以将两个请求作为两个不同的用户来驱动。
    app = make_authed_test_app(user_factory=user_factory or (lambda: _make_admin_user().model_copy(update={"id": "default"})), bind_current_user=bind_current_user)

    # 本组夹具将个人目录固定为 default，会话账号必须与该目录对应。
    @app.middleware("http")
    async def admin_session(request, call_next):
        request.state.auth_source = "session"
        return await call_next(request)

    app.state.config = config  # 用于任何启动样式的读取
    app.dependency_overrides[get_config] = lambda: config
    app.include_router(skills_router.router)
    return app


def _make_skill_archive(tmp_path: Path, name: str, content: str | None = None) -> Path:
    archive = tmp_path / f"{name}.skill"
    skill_content = content or _skill_content(name)
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"{name}/SKILL.md", skill_content)
    return archive


def _make_skill_archive_bytes(name: str, content: str | None = None) -> bytes:
    buffer = BytesIO()
    skill_content = content or _skill_content(name)
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(f"{name}/SKILL.md", skill_content)
        zf.writestr(f"{name}/references/guide.md", "# Guide\n")
    return buffer.getvalue()


def _user_custom_dir(base_dir: Path, user_id: str = "default") -> Path:
    """Helper to locate the per-user custom skills dir for test assertions."""
    return base_dir / "users" / user_id / "skills" / "custom"


def test_install_skill_archive_runs_security_scan(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    (skills_root / "custom").mkdir(parents=True)
    archive = _make_skill_archive(tmp_path, "archive-skill")
    scan_calls = []
    refresh_calls = []

    async def _scan(content, *, executable, location, app_config=None, static_findings=None):
        from sinopharm.skills.security_scanner import ScanResult

        scan_calls.append({"content": content, "executable": executable, "location": location})
        return ScanResult(decision="allow", reason="ok")

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    from sinopharm.config.paths import Paths

    paths = Paths(base_dir=tmp_path)
    # 猴帕克路径 BEFORE 正在构建 UserScopedSkillStorage, 因为 _init_调用 get_paths () 来解决_user_custom_root.
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: paths)
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    # 使用 UserScopedSkillStorage 所以安装到用户级目录
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr(skills_router, "resolve_thread_virtual_path", lambda thread_id, path: archive)
    # 替换 _get_user_skill_storage，让它返回测试存储。
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr("sinopharm.skills.installer.scan_skill_content", _scan)
    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")

    app = _make_test_app(config)

    with TestClient(app) as client:
        response = client.post("/api/skills/install", json={"thread_id": "thread-1", "path": "mnt/user-data/outputs/archive-skill.skill"})

    assert response.status_code == 200
    assert response.json()["skill_name"] == "archive-skill"
    # UserScopedSkillStorage 安装到用户级目录
    user_custom = _user_custom_dir(tmp_path, "default")
    assert (user_custom / "archive-skill" / "SKILL.md").exists()
    assert scan_calls == [
        {
            "content": _skill_content("archive-skill"),
            "executable": False,
            "location": "archive-skill/SKILL.md",
        }
    ]
    assert refresh_calls == [("refresh", "default")]


def test_upload_skill_archive_installs_without_thread_workspace(monkeypatch, tmp_path):
    installed_paths: list[Path] = []
    refresh_calls: list[str] = []

    class _Storage:
        async def ainstall_skill_from_archive(self, archive_path: Path) -> dict:
            installed_paths.append(archive_path)
            assert archive_path.name.endswith(".skill")
            assert archive_path.read_bytes() == b"skill archive bytes"
            return {
                "success": True,
                "skill_name": "uploaded-skill",
                "message": "Skill installed successfully",
            }

    async def _refresh(user_id: str) -> None:
        refresh_calls.append(user_id)

    config = SimpleNamespace()
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: _Storage())
    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")

    app = _make_test_app(config)
    with TestClient(app) as client:
        response = client.post(
            "/api/skills/install/upload",
            files={
                "archive": (
                    "uploaded-skill.skill",
                    b"skill archive bytes",
                    "application/octet-stream",
                )
            },
        )

    assert response.status_code == 200
    assert response.json()["skill_name"] == "uploaded-skill"
    assert refresh_calls == ["default"]
    assert len(installed_paths) == 1
    assert not installed_paths[0].exists()


def test_upload_skill_archive_rejects_non_skill_extension(monkeypatch):
    install_called = False

    class _Storage:
        async def ainstall_skill_from_archive(self, archive_path: Path) -> dict:
            nonlocal install_called
            install_called = True
            return {}

    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: _Storage())
    app = _make_test_app(SimpleNamespace())

    with TestClient(app) as client:
        response = client.post(
            "/api/skills/install/upload",
            files={"archive": ("not-a-skill.zip", b"zip bytes", "application/zip")},
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "Skill archive filename must end with .skill"
    assert install_called is False


def test_upload_skill_archive_keeps_multipart_openapi_contract():
    app = _make_test_app(SimpleNamespace())

    operation = app.openapi()["paths"]["/api/skills/install/upload"]["post"]
    request_body = operation["requestBody"]
    archive_schema = request_body["content"]["multipart/form-data"]["schema"]

    assert request_body["required"] is True
    assert archive_schema["required"] == ["archive"]
    assert archive_schema["properties"]["archive"] == {"type": "string", "format": "binary"}


def test_upload_skill_archive_rejects_oversized_payload(monkeypatch):
    install_called = False
    copy_called = False

    class _Storage:
        async def ainstall_skill_from_archive(self, archive_path: Path) -> dict:
            nonlocal install_called
            install_called = True
            return {}

    monkeypatch.setattr(skills_router, "_MAX_SKILL_ARCHIVE_UPLOAD_BYTES", 3)
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: _Storage())

    def _unexpected_copy(source):
        nonlocal copy_called
        copy_called = True
        raise AssertionError("oversized upload reached the post-parse copy")

    monkeypatch.setattr(skills_router, "_copy_uploaded_skill_archive", _unexpected_copy)
    app = _make_test_app(SimpleNamespace())

    with TestClient(app) as client:
        response = client.post(
            "/api/skills/install/upload",
            files={"archive": ("demo.skill", b"four", "application/octet-stream")},
        )

    assert response.status_code == 413
    assert "upload limit" in response.json()["detail"]
    assert install_called is False
    assert copy_called is False


@pytest.mark.asyncio
async def test_bounded_skill_archive_stream_rejects_declared_oversize_before_read(monkeypatch):
    stream_read = False

    class _Request:
        headers = {"content-length": "5"}

        async def stream(self):
            nonlocal stream_read
            stream_read = True
            yield b"never-read"

    monkeypatch.setattr(skills_router, "_MAX_SKILL_ARCHIVE_UPLOAD_BYTES", 3)
    monkeypatch.setattr(skills_router, "_MAX_SKILL_ARCHIVE_MULTIPART_OVERHEAD_BYTES", 1)
    stream = skills_router._bounded_skill_archive_request_stream(_Request())

    with pytest.raises(skills_router._SkillArchiveUploadTooLargeError):
        await anext(stream)

    assert stream_read is False


@pytest.mark.asyncio
async def test_bounded_skill_archive_stream_rejects_chunked_oversize(monkeypatch):
    class _Request:
        headers = {}

        async def stream(self):
            yield b"123"
            yield b"45"

    monkeypatch.setattr(skills_router, "_MAX_SKILL_ARCHIVE_UPLOAD_BYTES", 3)
    monkeypatch.setattr(skills_router, "_MAX_SKILL_ARCHIVE_MULTIPART_OVERHEAD_BYTES", 1)
    stream = skills_router._bounded_skill_archive_request_stream(_Request())

    assert await anext(stream) == b"123"
    with pytest.raises(skills_router._SkillArchiveUploadTooLargeError):
        await anext(stream)


def test_uploaded_skill_archive_installs_sandbox_readable_tree(monkeypatch, tmp_path):
    home = tmp_path / "home"
    skills_root = tmp_path / "skills"
    skills_root.mkdir()
    refresh_calls = []

    async def _scan(*args, **kwargs):
        from sinopharm.skills.security_scanner import ScanResult

        return ScanResult(decision="allow", reason="ok")

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    from sinopharm.config.paths import Paths

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
        uploads=SimpleNamespace(auto_convert_documents=False),
    )
    provider = SimpleNamespace(uses_thread_data_mounts=True)

    # 猴帕克道 BEFORE 建造 UserScopedSkillStorage
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    monkeypatch.setenv("SINOPHARM_HOME", str(home))
    monkeypatch.setattr(uploads_router, "get_sandbox_provider", lambda: provider)
    monkeypatch.setattr("sinopharm.skills.installer.scan_skill_content", _scan)
    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)

    # Use UserScopedSkillStorage
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")

    app = make_authed_test_app(user_factory=_make_admin_user)
    app.state.config = config
    app.dependency_overrides[get_config] = lambda: config
    app.include_router(uploads_router.router)
    app.include_router(skills_router.router)

    thread_id = "thread-uploaded-skill"
    archive_bytes = _make_skill_archive_bytes("uploaded-skill")

    with TestClient(app) as client:
        upload_response = client.post(
            f"/api/threads/{thread_id}/uploads",
            files=[("files", ("uploaded-skill.skill", archive_bytes, "application/octet-stream"))],
        )
        assert upload_response.status_code == 200
        uploaded_file = upload_response.json()["files"][0]
        uploaded_path = Path(uploaded_file["path"])
        assert uploaded_path.is_file()

        install_response = client.post("/api/skills/install", json={"thread_id": thread_id, "path": uploaded_file["virtual_path"]})

    assert install_response.status_code == 200
    assert install_response.json()["skill_name"] == "uploaded-skill"
    installed_dir = _user_custom_dir(tmp_path, "default") / "uploaded-skill"
    nested_dir = installed_dir / "references"
    assert stat.S_IMODE(installed_dir.stat().st_mode) & 0o055 == 0o055
    assert stat.S_IMODE(nested_dir.stat().st_mode) & 0o055 == 0o055
    assert stat.S_IMODE((installed_dir / "SKILL.md").stat().st_mode) & 0o044 == 0o044
    assert stat.S_IMODE((nested_dir / "guide.md").stat().st_mode) & 0o044 == 0o044
    assert refresh_calls == [("refresh", "default")]


def test_install_skill_archive_security_scan_block_returns_400(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    (skills_root / "custom").mkdir(parents=True)
    archive = _make_skill_archive(tmp_path, "blocked-skill")
    refresh_calls = []

    async def _scan(*args, **kwargs):
        from sinopharm.skills.security_scanner import ScanResult

        return ScanResult(decision="block", reason="prompt injection")

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    from sinopharm.config.paths import Paths

    # 猴帕克道 BEFORE 建造 UserScopedSkillStorage
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr(skills_router, "resolve_thread_virtual_path", lambda thread_id, path: archive)
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr("sinopharm.skills.installer.scan_skill_content", _scan)
    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")

    app = _make_test_app(config)

    with TestClient(app) as client:
        response = client.post("/api/skills/install", json={"thread_id": "thread-1", "path": "mnt/user-data/outputs/blocked-skill.skill"})

    assert response.status_code == 400
    assert "Security scan blocked skill 'blocked-skill': prompt injection" in response.json()["detail"]
    assert not (_user_custom_dir(tmp_path, "default") / "blocked-skill").exists()
    assert refresh_calls == []


def test_install_skill_archive_static_scan_block_returns_findings(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    (skills_root / "custom").mkdir(parents=True)
    archive = _make_skill_archive(
        tmp_path,
        "static-blocked-skill",
        "---\nname: static-blocked-skill\ndescription: Static blocked skill\n---\n\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAtestonlytestonlytestonly\n-----END RSA PRIVATE KEY-----\n",
    )
    refresh_calls = []
    llm_calls = []

    async def _scan(*args, **kwargs):
        from sinopharm.skills.security_scanner import ScanResult

        llm_calls.append({"args": args, "kwargs": kwargs})
        return ScanResult(decision="allow", reason="ok")

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    from sinopharm.skills.storage.local_skill_storage import LocalSkillStorage

    storage = LocalSkillStorage(host_path=str(skills_root))
    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr(skills_router, "resolve_thread_virtual_path", lambda thread_id, path: archive)
    monkeypatch.setattr(skills_router, "get_or_new_user_skill_storage", lambda user_id, **kw: storage)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")
    monkeypatch.setattr("sinopharm.skills.installer.scan_skill_content", _scan)
    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)

    app = _make_test_app(config)

    with TestClient(app) as client:
        response = client.post("/api/skills/install", json={"thread_id": "thread-1", "path": "mnt/user-data/outputs/static-blocked-skill.skill"})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["skill_name"] == "static-blocked-skill"
    assert detail["findings"][0]["rule_id"] == "secret-private-key"
    assert llm_calls == []
    assert refresh_calls == []
    assert not (skills_root / "custom" / "static-blocked-skill").exists()


def test_custom_skills_router_lifecycle(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    # 创建用户级自定义目录的技能
    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "SKILL.md").write_text(_skill_content("demo-skill"), encoding="utf-8")

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", lambda *args, **kwargs: _async_scan("allow", "ok"))
    refresh_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")

    app = _make_test_app(config)

    with TestClient(app) as client:
        response = client.get("/api/skills/custom")
        assert response.status_code == 200
        assert response.json()["skills"][0]["name"] == "demo-skill"

        get_response = client.get("/api/skills/custom/demo-skill")
        assert get_response.status_code == 200
        assert "# demo-skill" in get_response.json()["content"]

        update_response = client.put(
            "/api/skills/custom/demo-skill",
            json={"content": _skill_content("demo-skill", "Edited skill")},
        )
        assert update_response.status_code == 200
        assert update_response.json()["description"] == "Edited skill"
        assert stat.S_IMODE((custom_dir / "SKILL.md").stat().st_mode) & 0o044 == 0o044

        history_response = client.get("/api/skills/custom/demo-skill/history")
        assert history_response.status_code == 200
        assert history_response.json()["history"][-1]["action"] == "human_edit"

        snapshot = history_response.json()
        assert "no-store" in history_response.headers["cache-control"]
        assert snapshot["current_content"] == _skill_content("demo-skill", "Edited skill")
        choice = {"history_index": 0, "expected_revision": snapshot["revision"]}
        rollback_response = client.post("/api/skills/custom/demo-skill/rollback", json=choice)
        assert rollback_response.status_code == 200
        assert rollback_response.json()["description"] == "Demo skill"
        assert "no-store" in rollback_response.headers["cache-control"]
        restored = client.get("/api/skills/custom/demo-skill/history").json()
        assert restored["current_content"] == _skill_content("demo-skill")
        assert restored["history"][1]["prev_content"] == snapshot["current_content"]
        assert restored["history"][1]["new_content"] == restored["current_content"]
        assert restored["history"][1]["scanner"]["decision"] == "allow"
        assert restored["history"][1]["rollback_from_ts"] == snapshot["history"][0]["ts"]
        assert client.post("/api/skills/custom/demo-skill/rollback", json=choice).status_code == 409
        assert stat.S_IMODE((custom_dir / "SKILL.md").stat().st_mode) & 0o044 == 0o044
        assert refresh_calls == [("refresh", "default"), ("refresh", "default")]


def test_custom_skill_update_static_scan_failure_blocks_edit_before_llm(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    custom_dir = _user_custom_dir(tmp_path, "default") / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    original_content = _skill_content("demo-skill")
    (custom_dir / "SKILL.md").write_text(original_content, encoding="utf-8")
    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    refresh_calls = []
    llm_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    async def _scan(*args, **kwargs):
        llm_calls.append({"args": args, "kwargs": kwargs})
        return await _async_scan("allow", "ok")

    def _broken_static_scan(skill_dir, *, skill_name=None, app_config=None):
        raise StaticScannerError("native scanner unavailable")

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", _scan)
    monkeypatch.setattr("app.gateway.routers.skills.enforce_static_scan", _broken_static_scan)

    app = _make_test_app(config)

    with TestClient(app) as client:
        response = client.put(
            "/api/skills/custom/demo-skill",
            json={"content": _skill_content("demo-skill", "Edited skill")},
        )

    assert response.status_code == 400
    assert "Static security scan failed" in response.json()["detail"]
    assert "native scanner unavailable" in response.json()["detail"]
    assert llm_calls == []
    assert refresh_calls == []
    assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == original_content


def test_custom_skill_update_rejects_blank_description_before_write(monkeypatch, tmp_path):
    """A blank description must be rejected at the write gate, not after the file is committed.

    The loader drops a skill whose description is blank, so letting the edit
    through would overwrite a working SKILL.md with content that no longer
    loads -- the skill would vanish from every consumer.
    """
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    custom_dir = _user_custom_dir(tmp_path, "default") / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    original_content = _skill_content("demo-skill")
    (custom_dir / "SKILL.md").write_text(original_content, encoding="utf-8")
    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    refresh_calls = []
    scan_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    async def _scan(*args, **kwargs):
        scan_calls.append({"args": args, "kwargs": kwargs})
        return await _async_scan("allow", "ok")

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", _scan)

    app = _make_test_app(config)

    with TestClient(app) as client:
        response = client.put(
            "/api/skills/custom/demo-skill",
            json={"content": "---\nname: demo-skill\ndescription: ''\n---\n\n# demo-skill\n"},
        )

    assert response.status_code == 400
    assert "empty" in response.json()["detail"].lower()
    assert scan_calls == []
    assert refresh_calls == []
    assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == original_content


@pytest.mark.parametrize("failure", ["during_scan", "write_audit"])
def test_custom_skill_restore_preserves_newer_or_unaudited_content(monkeypatch, tmp_path, failure):
    config = _patch_demo_custom_skill_config(monkeypatch, tmp_path)
    storage = UserScopedSkillStorage("default", host_path=str(tmp_path / "skills"))
    path = storage.get_custom_skill_file("demo-skill")
    current = _skill_content("demo-skill", "Current").replace("\n", "\r\n")
    newer = _skill_content("demo-skill", "Newer")
    path.write_bytes(current.encode())
    storage.append_history("demo-skill", {"action": "human_edit", "file_path": "SKILL.md", "prev_content": _skill_content("demo-skill")})
    storage.append_history("demo-skill", {"action": "edit", "file_path": "notes.md", "prev_content": _skill_content("demo-skill", "Attachment")})

    async def scan(*args, **kwargs):
        if failure == "during_scan":
            path.write_bytes(newer.encode())
        return await _async_scan("allow", "ok")

    def fail_append(*args, **kwargs):
        raise OSError("audit unavailable")

    monkeypatch.setattr(skills_router, "scan_skill_content", scan)
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr(storage, "append_history", fail_append)
    with TestClient(_make_test_app(config)) as client:
        base = "/api/skills/custom/demo-skill"
        preview = client.get(base + "/history").json()
        assert "prev_content" not in preview["history"][1]
        assert client.post(base + "/rollback", json={"history_index": 1}).status_code == 400
        result = client.post(base + "/rollback", json={"history_index": 0, "expected_revision": preview["revision"]})
        assert result.status_code == (409 if failure == "during_scan" else 500)
        assert path.read_bytes() == (newer if failure == "during_scan" else current).encode()


def test_custom_skill_rollback_blocked_by_scanner(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    original_content = _skill_content("demo-skill")
    edited_content = _skill_content("demo-skill", "Edited skill")
    (custom_dir / "SKILL.md").write_text(edited_content, encoding="utf-8")

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    # 直接为回滚测试写入历史文件
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    history_file = storage.get_skill_history_file("demo-skill")
    history_file.parent.mkdir(parents=True, exist_ok=True)
    history_file.write_text(
        '{"action":"human_edit","prev_content":' + json.dumps(original_content) + ',"new_content":' + json.dumps(edited_content) + "}\n",
        encoding="utf-8",
    )

    async def _refresh(user_id: str):
        return None

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")

    async def _scan(*args, **kwargs):
        from sinopharm.skills.security_scanner import ScanResult

        return ScanResult(decision="block", reason="unsafe rollback")

    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", _scan)

    app = _make_test_app(config)

    with TestClient(app) as client:
        rollback_response = client.post("/api/skills/custom/demo-skill/rollback", json={"history_index": -1})
        assert rollback_response.status_code == 400
        assert "unsafe rollback" in rollback_response.json()["detail"]

        history_response = client.get("/api/skills/custom/demo-skill/history")
        assert history_response.status_code == 200
        assert history_response.json()["history"][-1]["scanner"]["decision"] == "block"


def test_custom_skill_rollback_rejects_blank_description_before_write(monkeypatch, tmp_path):
    """Rolling back to a history entry whose stored content has a blank
    description must be refused at the gate, not committed.

    The loader drops a skill whose description is blank, so restoring such an
    entry would overwrite a working SKILL.md with content that never loads
    again. This pins the status-code contract for the rollback path: it must
    return 400 (validation) rather than the old destructive 404, and the
    on-disk file must be left untouched.
    """
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    current_content = _skill_content("demo-skill", "Edited skill")
    (custom_dir / "SKILL.md").write_text(current_content, encoding="utf-8")
    # 之前的版本，其描述为空字符串。
    blank_content = "---\nname: demo-skill\ndescription: ''\n---\n\n# demo-skill\n"

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    # 反转目标是 prev_content,所以把空白的修订版存放在那里。
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    history_file = storage.get_skill_history_file("demo-skill")
    history_file.parent.mkdir(parents=True, exist_ok=True)
    history_file.write_text(
        '{"action":"human_edit","prev_content":' + json.dumps(blank_content) + ',"new_content":' + json.dumps(current_content) + "}\n",
        encoding="utf-8",
    )

    refresh_calls = []
    scan_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    async def _scan(*args, **kwargs):
        scan_calls.append({"args": args, "kwargs": kwargs})
        return await _async_scan("allow", "ok")

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", _scan)

    app = _make_test_app(config)

    with TestClient(app) as client:
        rollback_response = client.post("/api/skills/custom/demo-skill/rollback", json={"history_index": -1})

    assert rollback_response.status_code == 400
    assert "Description cannot be empty" in rollback_response.json()["detail"]
    # 门在扫描器之前和任何写入之前运行，所以当前
    # 文件没有被激活而没有被触发的即时缓存刷新。
    assert scan_calls == []
    assert refresh_calls == []
    assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == current_content


def test_custom_skill_delete_preserves_history_and_allows_restore(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    original_content = _skill_content("demo-skill")
    (custom_dir / "SKILL.md").write_text(original_content, encoding="utf-8")

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", lambda *args, **kwargs: _async_scan("allow", "ok"))
    refresh_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")

    app = _make_test_app(config)

    with TestClient(app) as client:
        delete_response = client.delete("/api/skills/custom/demo-skill")
        assert delete_response.status_code == 200
        assert not (custom_dir / "SKILL.md").exists()

        history_response = client.get("/api/skills/custom/demo-skill/history")
        assert history_response.status_code == 200
        assert history_response.json()["history"][-1]["action"] == "human_delete"

        rollback_response = client.post("/api/skills/custom/demo-skill/rollback", json={"history_index": -1})
        assert rollback_response.status_code == 200
        assert rollback_response.json()["description"] == "Demo skill"
        assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == original_content
        assert refresh_calls == [("refresh", "default"), ("refresh", "default")]


def _patch_demo_custom_skill_config(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    from sinopharm.config.paths import Paths

    custom_dir = _user_custom_dir(tmp_path, "default") / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "SKILL.md").write_text(_skill_content("demo-skill"), encoding="utf-8")

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: tmp_path / "skills", container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")
    return config


def _make_demo_custom_skill_app(monkeypatch, tmp_path: Path, *, user_factory=None) -> FastAPI:
    return _make_test_app(_patch_demo_custom_skill_config(monkeypatch, tmp_path), user_factory=user_factory)


@pytest.mark.parametrize(
    ("skill_name", "detail"),
    [
        ("Bad_Name", "hyphen-case"),
        ("a" * 65, "64 characters or fewer"),
    ],
)
def test_custom_skill_history_rejects_invalid_name(monkeypatch, tmp_path, caplog, skill_name, detail):
    """An invalid name is a 400 like delete and rollback, not a logged 500."""
    import logging

    app = _make_demo_custom_skill_app(monkeypatch, tmp_path)

    with TestClient(app) as client, caplog.at_level(logging.ERROR, logger=skills_router.__name__):
        response = client.get(f"/api/skills/custom/{skill_name}/history")

    assert response.status_code == 400
    assert detail in response.json()["detail"]
    assert "Failed to read history" not in caplog.text


def test_custom_skill_delete_rejects_invalid_name_before_mutation_tail(monkeypatch, tmp_path, caplog):
    """A malformed name is a 400 the drained delete tail never sees, so nothing is logged."""
    import logging

    app = _make_demo_custom_skill_app(monkeypatch, tmp_path)

    with TestClient(app) as client, caplog.at_level(logging.ERROR, logger=skills_router.__name__):
        response = client.delete("/api/skills/custom/Bad_Name")

    assert response.status_code == 400
    assert "hyphen-case" in response.json()["detail"]
    assert caplog.records == []


@pytest.mark.parametrize(
    "history_bytes",
    [
        pytest.param(b"{not json\n", id="malformed-json"),
        pytest.param(b'{"action": "human_edit", "prev_content": "\xff"}\n', id="non-utf8"),
    ],
)
@pytest.mark.parametrize(
    ("method", "path", "body", "detail"),
    [
        ("GET", "/api/skills/custom/demo-skill/history", None, "Failed to read history:"),
        ("POST", "/api/skills/custom/demo-skill/rollback", {"history_index": -1}, "Failed to roll back custom skill:"),
    ],
)
def test_custom_skill_corrupt_history_record_stays_server_error(monkeypatch, tmp_path, method, path, body, detail, history_bytes):
    """Only the name maps to 400: a corrupt history file (JSONDecodeError and UnicodeDecodeError are ValueErrors too) is a server fault."""
    app = _make_demo_custom_skill_app(monkeypatch, tmp_path)
    history_file = _user_custom_dir(tmp_path, "default") / ".history" / "demo-skill.jsonl"
    history_file.parent.mkdir(parents=True, exist_ok=True)
    history_file.write_bytes(history_bytes)

    with TestClient(app) as client:
        response = client.request(method, path, json=body)

    assert response.status_code == 500
    assert response.json()["detail"].startswith(detail)


@pytest.mark.parametrize(
    ("path", "detail"),
    [
        ("/api/skills", "Failed to load skills."),
        ("/api/skills/custom", "Failed to list custom skills."),
        ("/api/skills/demo-skill", "Failed to get skill."),
    ],
)
def test_member_skill_reads_keep_load_error_text_out_of_500(monkeypatch, tmp_path, caplog, path, detail):
    """Any signed-in user reaches these reads, so a load failure's host path stays in the server log."""
    import logging

    extensions_config = tmp_path / "extensions_config.json"
    extensions_config.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("SINOPHARM_EXTENSIONS_CONFIG_PATH", str(extensions_config))
    app = _make_demo_custom_skill_app(monkeypatch, tmp_path, user_factory=_make_member_user)

    with TestClient(app) as client, caplog.at_level(logging.ERROR, logger=skills_router.__name__):
        response = client.get(path)

    assert response.status_code == 500
    assert response.json() == {"detail": detail}
    assert str(extensions_config) in caplog.text


@pytest.mark.parametrize(
    "path",
    [
        "/api/skills",
        "/api/skills/custom",
        "/api/skills/demo-skill",
        "/api/capabilities/installations/skills",
    ],
)
def test_gateway_skill_reads_keep_load_error_text_out_of_500(monkeypatch, tmp_path, path):
    """Drive the real Gateway app: capability discovery has no handler of its own, so its 500 body is TraceMiddleware's fixed fallback until a handler for the raised class or a changed fallback echoes the exception."""
    import app.gateway.app as app_module
    from sinopharm.extensions import reset_loaded_extensions, reset_runtime_diagnostics

    extensions_config = tmp_path / "extensions_config.json"
    extensions_config.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("SINOPHARM_EXTENSIONS_CONFIG_PATH", str(extensions_config))
    monkeypatch.setenv("SINOPHARM_AUTH_DISABLED", "1")
    config = _patch_demo_custom_skill_config(monkeypatch, tmp_path)
    config.authorization = AuthorizationConfig(enabled=False)

    def _no_config_yaml():
        raise FileNotFoundError("config.yaml")

    # create_app ()只读出从 config.yaml 的插件列表。 保留本地的， 不让测试中看到。
    monkeypatch.setattr(app_module, "get_app_config", _no_config_yaml)
    try:
        gateway = app_module.create_app()
        gateway.dependency_overrides[get_config] = lambda: config
        response = TestClient(gateway, raise_server_exceptions=False).get(path)
    finally:
        reset_loaded_extensions()
        reset_runtime_diagnostics()

    assert response.status_code == 500
    assert str(tmp_path) not in response.text


def test_custom_skill_delete_continues_when_history_write_is_readonly(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "SKILL.md").write_text(_skill_content("demo-skill"), encoding="utf-8")
    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    refresh_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    def _readonly_history(*args, **kwargs):
        raise OSError(errno.EROFS, "Read-only file system", str(user_custom / ".history"))

    monkeypatch.setattr("sinopharm.skills.storage.user_scoped_skill_storage.UserScopedSkillStorage.append_history", _readonly_history)
    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")

    app = _make_test_app(config)

    with TestClient(app) as client:
        delete_response = client.delete("/api/skills/custom/demo-skill")

    assert delete_response.status_code == 200
    assert delete_response.json() == {"success": True}
    assert not custom_dir.exists()
    assert refresh_calls == [("refresh", "default")]


def test_custom_skill_delete_fails_when_skill_dir_removal_fails(monkeypatch, tmp_path):
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "SKILL.md").write_text(_skill_content("demo-skill"), encoding="utf-8")
    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    refresh_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    def _fail_rmtree(*args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied", str(custom_dir))

    monkeypatch.setattr("sinopharm.skills.storage.local_skill_storage.shutil.rmtree", _fail_rmtree)
    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")

    app = _make_test_app(config)

    with TestClient(app) as client:
        delete_response = client.delete("/api/skills/custom/demo-skill")

    assert delete_response.status_code == 500
    assert "Failed to delete custom skill" in delete_response.json()["detail"]
    assert custom_dir.exists()
    assert refresh_calls == []


def test_update_skill_refreshes_prompt_cache_before_return(monkeypatch, tmp_path):
    config_path = tmp_path / "extensions_config.json"
    enabled_state = {"value": True}
    refresh_calls = []
    per_user_writes: list[tuple[str, bool]] = []

    def _load_skills(*, enabled_only: bool):
        # 使用 a CUSTOM 技能， 路由器可以使用每个用户的缓存无效分
        # 支 PUBLIC 技能， 通过
        # ``clear_skills_system_prompt_cache`` 为所有用户清除缓存 —— 见
        # ``test_public_skill_toggle_clears_all_users_cache``).
        skill = Skill(
            name="demo-skill",
            description="Description for demo-skill",
            license="MIT",
            skill_dir=Path("/tmp/demo-skill"),
            skill_file=Path("/tmp/demo-skill/SKILL.md"),
            relative_path=Path("demo-skill"),
            category="custom",
            enabled=enabled_state["value"],
        )
        if enabled_only and not skill.enabled:
            return []
        return [skill]

    def _set_skill_enabled_state(name: str, enabled: bool) -> None:
        per_user_writes.append((name, enabled))
        enabled_state["value"] = enabled

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    # 模拟存储必须是 UserScopedSkillStorage 实例，所以路由器
    # 取取了每个用户 ``set_skill_enabled_state`` 分支。
    # 我们补上存储模块上的符号，因为路由器的功能从那里懒惰地导
    # 入 ``UserScopedSkillStorage``.
    from sinopharm.skills.storage import user_scoped_skill_storage as uss_module

    class _FakeUserScopedStorage:
        def __init__(self, *args, **kwargs) -> None:
            self._load = _load_skills
            self._write = _set_skill_enabled_state

        def load_skills(self, *, enabled_only: bool = False):
            return self._load(enabled_only=enabled_only)

        def set_skill_enabled_state(self, name: str, enabled: bool) -> None:
            self._write(name, enabled)

    monkeypatch.setattr(uss_module, "UserScopedSkillStorage", _FakeUserScopedStorage)
    # 路由器还用它导入的符号调用
    # ``isinstance(storage, UserScopedSkillStorage)``;
    # 将符号在存储模块上按住， 这样异位检查就可以接受我们模拟。
    monkeypatch.setattr("sinopharm.skills.storage.user_scoped_skill_storage.UserScopedSkillStorage", _FakeUserScopedStorage)
    mock_storage = _FakeUserScopedStorage()
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: mock_storage)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")
    monkeypatch.setattr("app.gateway.routers.skills.reload_extensions_config", lambda: None)
    monkeypatch.setattr(skills_router.ExtensionsConfig, "resolve_config_path", staticmethod(lambda config_path=None: config_path))
    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)

    app = _make_test_app(SimpleNamespace())

    with TestClient(app) as client:
        response = client.put("/api/skills/demo-skill", json={"enabled": False})

    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert refresh_calls == [("refresh", "default")]
    # CUSTOM 技能写给每个用户状态(不是 extensions_config.json.
    assert per_user_writes == [("demo-skill", False)]
    assert not config_path.exists() or json.loads(config_path.read_text(encoding="utf-8")) == {"mcpServers": {}, "skills": {}}


def test_public_skill_toggle_clears_all_users_cache(monkeypatch, tmp_path):
    """P2-5: toggling a PUBLIC skill must invalidate the prompt cache for
    every user, because PUBLIC state lives in the global
    ``extensions_config.json`` and a per-user ``refresh_*`` call would
    leave the other users' cached enabled state stale.
    """
    config_path = tmp_path / "extensions_config.json"
    config_path.write_text(json.dumps({"mcpServers": {}, "skills": {"public-skill": {"enabled": True}}}), encoding="utf-8")
    clear_calls = []
    refresh_calls = []
    load_calls = {"n": 0}

    def _load_skills(*, enabled_only: bool):
        from sinopharm.config.extensions_config import ExtensionsConfig
        from sinopharm.skills.types import Skill

        # 路由器在切换后重新装入， 因此反应反映了
        # 新状态。 因此， 第二次呼叫读取了
        # PUBLIC 分支刚刚重写过的上盘 JSON。
        load_calls["n"] += 1
        if load_calls["n"] >= 2:
            on_disk = ExtensionsConfig.from_file(config_path)
            current_enabled = on_disk.skills["public-skill"].enabled
        else:
            current_enabled = True

        skill = Skill(
            name="public-skill",
            description="Description for public-skill",
            license="MIT",
            skill_dir=Path("/tmp/public-skill"),
            skill_file=Path("/tmp/public-skill/SKILL.md"),
            relative_path=Path("public-skill"),
            category="public",
            enabled=current_enabled,
        )
        if enabled_only and not skill.enabled:
            return []
        return [skill]

    def _clear():
        clear_calls.append("clear")

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: SimpleNamespace(load_skills=_load_skills))
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")
    # ``resolve_config_path()`` 在路
    # 由器内部没有加格来被叫来去发现写在何处。将其指向临时文件。
    monkeypatch.setattr(skills_router.ExtensionsConfig, "resolve_config_path", staticmethod(lambda config_path=None: config_path if config_path is not None else config_path))

    # 将静态方法重新设置为在无正弦调用时实际默认为
    # config_path. ``staticmethod`` 是一
    # 个描述符，所以我们用一个总是返回测试路径的可调符来包接。
    def _resolve(_config_path=None):
        return config_path

    monkeypatch.setattr(skills_router.ExtensionsConfig, "resolve_config_path", staticmethod(_resolve))
    monkeypatch.setattr("app.gateway.routers.skills.reload_extensions_config", lambda: None)
    monkeypatch.setattr("app.gateway.routers.skills.clear_skills_system_prompt_cache", _clear)
    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)

    app = _make_test_app(SimpleNamespace())

    with TestClient(app) as client:
        response = client.put("/api/skills/public-skill", json={"enabled": False})

    assert response.status_code == 200, response.text
    assert response.json()["enabled"] is False
    # PUBLIC 技能必须打出全局缓存清空分行，而不是每个用户刷新。
    assert clear_calls == ["clear"]
    assert refresh_calls == []
    # 全球状态文件必须反映切换。
    persisted = json.loads(config_path.read_text(encoding="utf-8"))
    assert persisted["skills"]["public-skill"]["enabled"] is False


def test_public_skill_toggle_creates_missing_extensions_config_at_project_root(monkeypatch, tmp_path):
    from sinopharm.config.extensions_config import ExtensionsConfig

    # 工作目录的母不是工程根:新文件必须先在分
    # 辨率外观上登陆，而不是在 cwd 上登陆。
    backend_dir = tmp_path / "runtime" / "backend"
    backend_dir.mkdir(parents=True)
    monkeypatch.chdir(backend_dir)
    monkeypatch.setenv("SINOPHARM_PROJECT_ROOT", str(tmp_path))
    config_path = tmp_path / "extensions_config.json"

    def _load_skills(*, enabled_only: bool):
        enabled = True
        if config_path.exists():
            enabled = json.loads(config_path.read_text(encoding="utf-8"))["skills"]["public-skill"]["enabled"]
        skill = _make_skill("public-skill", enabled=enabled)
        return [] if enabled_only and not enabled else [skill]

    storage = SimpleNamespace(load_skills=_load_skills)
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda _config: storage)
    monkeypatch.setattr(skills_router, "get_extensions_config", lambda: ExtensionsConfig())

    def _resolve_config_path(explicit_path=None):
        if explicit_path is None:
            return None
        path = Path(explicit_path)
        if not path.exists():
            raise FileNotFoundError(path)
        return path

    monkeypatch.setattr(skills_router.ExtensionsConfig, "resolve_config_path", staticmethod(_resolve_config_path))
    monkeypatch.setattr(skills_router, "reload_extensions_config", lambda: None)
    monkeypatch.setattr(skills_router, "clear_skills_system_prompt_cache", lambda: None)

    with TestClient(_make_test_app(SimpleNamespace())) as client:
        response = client.put("/api/skills/public-skill", json={"enabled": False})

    assert response.status_code == 200, response.text
    assert response.json()["enabled"] is False
    # 只有技能状态被种子。缓存模型永远不会被
    # 序列化，因为其 $VAR 值已经解决。
    assert json.loads(config_path.read_text(encoding="utf-8")) == {
        "skills": {"public-skill": {"enabled": False}},
    }
    assert not (backend_dir.parent / "extensions_config.json").exists()


def test_public_skill_toggle_rebuilds_projection_before_response(monkeypatch, tmp_path):
    from sinopharm.config.extensions_config import ExtensionsConfig, SkillStateConfig, reset_extensions_config, set_extensions_config
    from sinopharm.config.paths import Paths
    from sinopharm.skills.projection import rebuild_skill_projections

    skills_root = tmp_path / "skills"
    skill_file = skills_root / "public" / "public-skill" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text(_skill_content("public-skill"), encoding="utf-8")
    (skills_root / "custom").mkdir()
    config_path = tmp_path / "extensions_config.json"
    config_path.write_text(
        json.dumps(
            {
                "mcpServers": {},
                "skills": {
                    "public-skill": {"enabled": True},
                    "untouched-skill": {"enabled": False},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SINOPHARM_EXTENSIONS_CONFIG_PATH", str(config_path))

    paths = Paths(base_dir=tmp_path)
    config = SimpleNamespace(
        skills=SimpleNamespace(
            get_skills_path=lambda: skills_root,
            container_path="/mnt/skills",
            use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage",
        ),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: paths)
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")
    monkeypatch.setattr(skills_router, "clear_skills_system_prompt_cache", lambda: None)
    # 模拟另一名后台任务在这位后台任务缓存了更旧的快照后更新了文件。 公众切换必须在读取修改- 写入之前从磁盘上重新装入跨进程投影锁。
    set_extensions_config(ExtensionsConfig(skills={"public-skill": SkillStateConfig(enabled=True)}))

    storage = UserScopedSkillStorage("default", host_path=str(skills_root), app_config=config)
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda _config: storage)
    projected = rebuild_skill_projections(storage)
    assert (projected.public / "public-skill" / "SKILL.md").is_file()

    try:
        with TestClient(_make_test_app(config)) as client:
            response = client.put("/api/skills/public-skill", json={"enabled": False})

        assert response.status_code == 200, response.text
        assert response.json()["enabled"] is False
        assert not (projected.public / "public-skill").exists()
        persisted = json.loads(config_path.read_text(encoding="utf-8"))
        assert persisted["skills"]["untouched-skill"] == {"enabled": False}
    finally:
        reset_extensions_config()


class TestMultiUserSkillIsolation:
    """End-to-end integration tests verifying per-user skill isolation
    through the HTTP router → _get_user_skill_storage → filesystem chain.

    These tests simulate two distinct users (alice and bob) calling the
    same API endpoints and verify that each user's skills are completely
    isolated: alice cannot see/edit/delete bob's skills and vice versa.
    """

    @staticmethod
    def _setup_two_user_env(monkeypatch, tmp_path, skills_root):
        """Shared setup: patch paths and create two UserScopedSkillStorage instances."""
        from sinopharm.config.paths import Paths

        monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
        monkeypatch.setattr("sinopharm.config.paths._paths", None)

        alice_storage = UserScopedSkillStorage("alice", host_path=str(skills_root))
        bob_storage = UserScopedSkillStorage("bob", host_path=str(skills_root))

        config = SimpleNamespace(
            skills=SimpleNamespace(
                get_skills_path=lambda: skills_root,
                container_path="/mnt/skills",
                use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage",
            ),
            skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
            # list_skills 读作
            # config.authorization.fail_closed,即使授权被禁用
            # (mirroring list_models );给假
            # 的被禁用外形，所以隔离路径(不是提供方过滤)仍然被行使。
            authorization=AuthorizationConfig(enabled=False),
        )
        return alice_storage, bob_storage, config

    def test_alice_skill_not_visible_to_bob_via_list_api(self, monkeypatch, tmp_path):
        """Alice installs a skill; Bob's /api/skills listing does not include it."""
        skills_root = tmp_path / "skills"
        skills_root.mkdir()
        alice_storage, bob_storage, config = self._setup_two_user_env(monkeypatch, tmp_path, skills_root)

        # 爱丽丝直接在她的用户目录中创造技能
        alice_custom = _user_custom_dir(tmp_path, "alice")
        skill_dir = alice_custom / "alice-secret-skill"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(_skill_content("alice-secret-skill"), encoding="utf-8")

        # 爱丽丝的上市包括她的技能
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: alice_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "alice")
        alice_app = _make_test_app(config)

        with TestClient(alice_app) as client:
            alice_response = client.get("/api/skills")
            alice_skills = alice_response.json()["skills"]
            alice_custom_skills = [s for s in alice_skills if s["category"] == "custom"]
            assert len(alice_custom_skills) == 1
            assert alice_custom_skills[0]["name"] == "alice-secret-skill"

        # Bob的上市量 NOT 包括了Alice的技巧
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: bob_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "bob")
        bob_app = _make_test_app(config)

        with TestClient(bob_app) as client:
            bob_response = client.get("/api/skills")
            bob_skills = bob_response.json()["skills"]
            bob_custom_skills = [s for s in bob_skills if s["category"] == "custom"]
            assert len(bob_custom_skills) == 0

    def test_bob_cannot_read_alice_skill_via_get_api(self, monkeypatch, tmp_path):
        """Bob cannot GET /api/skills/custom/alice-secret-skill — 404."""
        skills_root = tmp_path / "skills"
        skills_root.mkdir()
        alice_storage, _, config = self._setup_two_user_env(monkeypatch, tmp_path, skills_root)

        alice_custom = _user_custom_dir(tmp_path, "alice")
        skill_dir = alice_custom / "alice-secret-skill"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(_skill_content("alice-secret-skill"), encoding="utf-8")

        # 模拟 Bob 请求的背景
        bob_storage = UserScopedSkillStorage("bob", host_path=str(skills_root))
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: bob_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "bob")
        bob_app = _make_test_app(config)

        with TestClient(bob_app) as client:
            bob_get_response = client.get("/api/skills/custom/alice-secret-skill")
            assert bob_get_response.status_code == 404

        # 爱丽丝还能读到
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: alice_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "alice")
        alice_app = _make_test_app(config)

        with TestClient(alice_app) as client:
            alice_get_response = client.get("/api/skills/custom/alice-secret-skill")
            assert alice_get_response.status_code == 200
            assert "# alice-secret-skill" in alice_get_response.json()["content"]

    def test_bob_cannot_delete_alice_skill(self, monkeypatch, tmp_path):
        """Bob cannot DELETE /api/skills/custom/alice-secret-skill — 404."""
        skills_root = tmp_path / "skills"
        skills_root.mkdir()
        alice_storage, _, config = self._setup_two_user_env(monkeypatch, tmp_path, skills_root)

        alice_custom = _user_custom_dir(tmp_path, "alice")
        skill_dir = alice_custom / "alice-secret-skill"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(_skill_content("alice-secret-skill"), encoding="utf-8")

        bob_storage = UserScopedSkillStorage("bob", host_path=str(skills_root))
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: bob_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "bob")
        monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", lambda uid: None)
        bob_app = _make_test_app(config)

        with TestClient(bob_app) as client:
            bob_delete_response = client.delete("/api/skills/custom/alice-secret-skill")
            assert bob_delete_response.status_code == 404

        # 爱丽丝的技巧文件还存在
        assert (skill_dir / "SKILL.md").exists()

    def test_alice_cannot_edit_bob_skill_via_update_api(self, monkeypatch, tmp_path):
        """Alice cannot PUT /api/skills/custom/bob-skill — 404."""
        skills_root = tmp_path / "skills"
        skills_root.mkdir()
        _, bob_storage, config = self._setup_two_user_env(monkeypatch, tmp_path, skills_root)

        bob_custom = _user_custom_dir(tmp_path, "bob")
        skill_dir = bob_custom / "bob-priv-skill"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(_skill_content("bob-priv-skill"), encoding="utf-8")

        alice_storage = UserScopedSkillStorage("alice", host_path=str(skills_root))
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: alice_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "alice")
        monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", lambda *a, **kw: _async_scan("allow", "ok"))
        monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", lambda uid: None)
        alice_app = _make_test_app(config)

        with TestClient(alice_app) as client:
            alice_update_response = client.put(
                "/api/skills/custom/bob-priv-skill",
                json={"content": _skill_content("bob-priv-skill", "Hacked by alice")},
            )
            assert alice_update_response.status_code == 404

        # 鲍勃的技巧内容没有变化
        assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == _skill_content("bob-priv-skill")

    def test_two_users_install_same_skill_name_independently(self, monkeypatch, tmp_path):
        """Both users install a skill named 'my-workflow' — they are stored separately."""
        skills_root = tmp_path / "skills"
        skills_root.mkdir()
        alice_storage, bob_storage, config = self._setup_two_user_env(monkeypatch, tmp_path, skills_root)

        # 两个用户都用同名但内容不同的技能创建
        alice_custom = _user_custom_dir(tmp_path, "alice")
        alice_dir = alice_custom / "my-workflow"
        alice_dir.mkdir(parents=True, exist_ok=True)
        (alice_dir / "SKILL.md").write_text(_skill_content("my-workflow", "Alice's version"), encoding="utf-8")

        bob_custom = _user_custom_dir(tmp_path, "bob")
        bob_dir = bob_custom / "my-workflow"
        bob_dir.mkdir(parents=True, exist_ok=True)
        (bob_dir / "SKILL.md").write_text(_skill_content("my-workflow", "Bob's version"), encoding="utf-8")

        # 爱丽丝看到她的版本
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: alice_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "alice")
        alice_app = _make_test_app(config)

        with TestClient(alice_app) as client:
            alice_skills = client.get("/api/skills").json()["skills"]
            alice_custom_skills = [s for s in alice_skills if s["category"] == "custom"]
            assert len(alice_custom_skills) == 1
            assert alice_custom_skills[0]["name"] == "my-workflow"

            alice_content = client.get("/api/skills/custom/my-workflow").json()["content"]
            assert "Alice's version" in alice_content

        # 鲍勃看到自己的版本
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: bob_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "bob")
        bob_app = _make_test_app(config)

        with TestClient(bob_app) as client:
            bob_skills = client.get("/api/skills").json()["skills"]
            bob_custom_skills = [s for s in bob_skills if s["category"] == "custom"]
            assert len(bob_custom_skills) == 1
            assert bob_custom_skills[0]["name"] == "my-workflow"

            bob_content = client.get("/api/skills/custom/my-workflow").json()["content"]
            assert "Bob's version" in bob_content

    def test_skill_response_includes_editable_field(self, monkeypatch, tmp_path):
        """SkillResponse.editable is true for CUSTOM, false for PUBLIC and LEGACY."""
        skills_root = tmp_path / "skills"
        skills_root.mkdir()

        # 创造公共技能
        public_dir = skills_root / "public" / "deep-research"
        public_dir.mkdir(parents=True, exist_ok=True)
        (public_dir / "SKILL.md").write_text(_skill_content("deep-research", "Built-in skill"), encoding="utf-8")

        # 为没有每个用户目录的用户创建全局自定义技能 LEGACY 回退
        global_custom_dir = skills_root / "custom" / "legacy-shared-skill"
        global_custom_dir.mkdir(parents=True, exist_ok=True)
        (global_custom_dir / "SKILL.md").write_text(_skill_content("legacy-shared-skill", "Legacy shared skill"), encoding="utf-8")

        # 创建用户自定义技能
        from sinopharm.config.paths import Paths

        monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
        monkeypatch.setattr("sinopharm.config.paths._paths", None)

        alice_storage = UserScopedSkillStorage("alice", host_path=str(skills_root))
        alice_custom = _user_custom_dir(tmp_path, "alice")
        alice_dir = alice_custom / "alice-custom-skill"
        alice_dir.mkdir(parents=True, exist_ok=True)
        (alice_dir / "SKILL.md").write_text(_skill_content("alice-custom-skill"), encoding="utf-8")

        config = SimpleNamespace(
            skills=SimpleNamespace(
                get_skills_path=lambda: skills_root,
                container_path="/mnt/skills",
                use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage",
            ),
            skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
            # 与_setup_two_user_env相同的外形笔记: list_skills 即使禁用时也是 config.authorization.fail_closed.
            authorization=AuthorizationConfig(enabled=False),
        )
        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: alice_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "alice")
        monkeypatch.setattr("app.gateway.routers.skills.reload_extensions_config", lambda: None)

        app = _make_test_app(config)

        with TestClient(app) as client:
            response = client.get("/api/skills")
            skills = response.json()["skills"]

            # PUBLIC 技能:可编辑= false
            public_skill = next(s for s in skills if s["name"] == "deep-research")
            assert public_skill["category"] == "public"
            assert public_skill["editable"] is False

            # CUSTOM 技能:可编辑= true
            custom_skill = next(s for s in skills if s["name"] == "alice-custom-skill")
            assert custom_skill["category"] == "custom"
            assert custom_skill["editable"] is True

    def test_toggle_enabled_accepted_for_custom_skill(self, monkeypatch, tmp_path):
        """PUT /api/skills/<custom-skill> with {enabled: false} returns 200.

        All skill categories (public, custom, legacy) can be toggled via
        extensions_config.  CUSTOM skills default to enabled, but users may
        disable them temporarily without deleting.
        """
        skills_root = tmp_path / "skills"
        skills_root.mkdir()

        from sinopharm.config.paths import Paths

        monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
        monkeypatch.setattr("sinopharm.config.paths._paths", None)

        alice_storage = UserScopedSkillStorage("alice", host_path=str(skills_root))
        alice_custom = _user_custom_dir(tmp_path, "alice")
        alice_dir = alice_custom / "alice-custom-skill"
        alice_dir.mkdir(parents=True, exist_ok=True)
        (alice_dir / "SKILL.md").write_text(_skill_content("alice-custom-skill"), encoding="utf-8")

        config = SimpleNamespace(
            skills=SimpleNamespace(
                get_skills_path=lambda: skills_root,
                container_path="/mnt/skills",
                use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage",
            ),
            skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
        )

        async def _noop_async(user_id: str) -> None:
            pass

        monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: alice_storage)
        monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "alice")
        monkeypatch.setattr("app.gateway.routers.skills.reload_extensions_config", lambda: None)
        monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _noop_async)

        app = _make_test_app(config)

        with TestClient(app) as client:
            response = client.put("/api/skills/alice-custom-skill", json={"enabled": False})
            assert response.status_code == 200
            assert response.json()["enabled"] is False


def _make_drain_test_config(skills_root: Path) -> SimpleNamespace:
    return SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )


@pytest.mark.asyncio
async def test_update_custom_skill_drains_mutation_tail_across_cancellation(monkeypatch, tmp_path):
    """A cancelled edit still settles the write/history/cache tail before unwinding."""
    import asyncio
    import threading

    skills_root = tmp_path / "skills"
    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "SKILL.md").write_text(_skill_content("demo-skill"), encoding="utf-8")

    from sinopharm.config.paths import Paths

    config = _make_drain_test_config(skills_root)
    # 补丁路径 BEFORE 正在构建 UserScopedSkillStorage: __init_调用 get_paths () 解决用户自定义根。
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")
    monkeypatch.setattr(skills_router, "scan_skill_content", lambda *args, **kwargs: _async_scan("allow", "ok"))

    async def _no_static_findings(*args, **kwargs):
        return []

    monkeypatch.setattr(skills_router, "_scan_static_skill_markdown_or_raise", _no_static_findings)

    refresh_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(user_id)

    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)

    started = threading.Event()
    release = threading.Event()
    original_write = UserScopedSkillStorage.write_custom_skill

    def _blocked_write(self, name, relative_path, content):
        started.set()
        assert release.wait(timeout=5)
        return original_write(self, name, relative_path, content)

    monkeypatch.setattr(UserScopedSkillStorage, "write_custom_skill", _blocked_write)

    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(system_role="admin")))
    body = skills_router.CustomSkillUpdateRequest(content=_skill_content("demo-skill", "Edited skill"))

    task = asyncio.create_task(skills_router.update_custom_skill("demo-skill", body, request, config))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()

        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == body.content
    history = storage.read_history("demo-skill")
    assert history[-1]["action"] == "human_edit"
    assert history[-1]["new_content"] == body.content
    assert refresh_calls == ["default"]


@pytest.mark.asyncio
async def test_delete_custom_skill_drains_mutation_tail_across_cancellation(monkeypatch, tmp_path):
    """A cancelled delete still settles the removal and the cache refresh before unwinding."""
    import asyncio
    import threading

    skills_root = tmp_path / "skills"
    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "SKILL.md").write_text(_skill_content("demo-skill"), encoding="utf-8")

    from sinopharm.config.paths import Paths

    config = _make_drain_test_config(skills_root)
    # 补丁路径 BEFORE 正在构建 UserScopedSkillStorage: __init_调用 get_paths () 解决用户自定义根。
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")

    refresh_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(user_id)

    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)

    started = threading.Event()
    release = threading.Event()
    original_delete = UserScopedSkillStorage.delete_custom_skill

    def _blocked_delete(self, name, *, history_meta=None):
        started.set()
        assert release.wait(timeout=5)
        return original_delete(self, name, history_meta=history_meta)

    monkeypatch.setattr(UserScopedSkillStorage, "delete_custom_skill", _blocked_delete)

    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(system_role="admin")))

    task = asyncio.create_task(skills_router.delete_custom_skill("demo-skill", request, config))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()

        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert not custom_dir.exists()
    assert refresh_calls == ["default"]


@pytest.mark.asyncio
async def test_update_custom_skill_logs_failed_drained_mutation_after_cancellation(monkeypatch, tmp_path, caplog):
    """A cancelled-then-failed mutation tail is logged with its exception type only."""
    import asyncio
    import logging
    import threading

    skills_root = tmp_path / "skills"
    custom_dir = _user_custom_dir(tmp_path, "default") / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    original_content = _skill_content("demo-skill")
    (custom_dir / "SKILL.md").write_text(original_content, encoding="utf-8")

    from sinopharm.config.paths import Paths

    config = _make_drain_test_config(skills_root)
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")
    monkeypatch.setattr(skills_router, "scan_skill_content", lambda *args, **kwargs: _async_scan("allow", "ok"))

    async def _no_static_findings(*args, **kwargs):
        return []

    monkeypatch.setattr(skills_router, "_scan_static_skill_markdown_or_raise", _no_static_findings)

    async def _refresh(user_id: str):
        pass

    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)

    started = threading.Event()
    release = threading.Event()
    marker = "skill-content-must-not-leak"

    def _failing_write(self, name, relative_path, content):
        started.set()
        assert release.wait(timeout=5)
        raise OSError(f"simulated storage failure with {marker}")

    monkeypatch.setattr(UserScopedSkillStorage, "write_custom_skill", _failing_write)

    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(system_role="admin")))
    body = skills_router.CustomSkillUpdateRequest(content=_skill_content("demo-skill", "Edited skill"))

    task = asyncio.create_task(skills_router.update_custom_skill("demo-skill", body, request, config))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)

        release.set()
        with caplog.at_level(logging.ERROR, logger=skills_router.__name__):
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert original_content == (custom_dir / "SKILL.md").read_text(encoding="utf-8")
    assert "Skills edit failed inside the drained mutation tail (OSError)" in caplog.text
    assert marker not in caplog.text


@pytest.mark.asyncio
async def test_update_skill_drains_state_write_and_cache_refresh_across_cancellation(monkeypatch, tmp_path):
    """A cancelled enable/disable still settles the state write and cache refresh."""
    import asyncio
    import threading

    enabled_state = {"value": True}
    state_writes: list[tuple[str, bool]] = []
    refresh_calls = []

    def _load_skills(*, enabled_only: bool):
        skill = Skill(
            name="demo-skill",
            description="Description for demo-skill",
            license="MIT",
            skill_dir=Path("/tmp/demo-skill"),
            skill_file=Path("/tmp/demo-skill/SKILL.md"),
            relative_path=Path("demo-skill"),
            category="custom",
            enabled=enabled_state["value"],
        )
        if enabled_only and not skill.enabled:
            return []
        return [skill]

    started = threading.Event()
    release = threading.Event()

    def _set_skill_enabled_state(name: str, enabled: bool) -> None:
        started.set()
        assert release.wait(timeout=5)
        state_writes.append((name, enabled))
        enabled_state["value"] = enabled

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    from sinopharm.skills.storage import user_scoped_skill_storage as uss_module

    class _FakeUserScopedStorage:
        def load_skills(self, *, enabled_only: bool = False):
            return _load_skills(enabled_only=enabled_only)

        def set_skill_enabled_state(self, name: str, enabled: bool) -> None:
            _set_skill_enabled_state(name, enabled)

    monkeypatch.setattr(uss_module, "UserScopedSkillStorage", _FakeUserScopedStorage)
    monkeypatch.setattr("sinopharm.skills.storage.user_scoped_skill_storage.UserScopedSkillStorage", _FakeUserScopedStorage)
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: _FakeUserScopedStorage())
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")
    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)

    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(system_role="admin")))
    body = skills_router.SkillUpdateRequest(enabled=False)

    task = asyncio.create_task(skills_router.update_skill("demo-skill", body, request, SimpleNamespace()))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()

        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert state_writes == [("demo-skill", False)]
    assert refresh_calls == [("refresh", "default")]


@pytest.mark.asyncio
async def test_install_skill_archive_drains_install_and_cache_refresh_across_cancellation(monkeypatch, tmp_path):
    """A cancelled install still settles the package install and the cache refresh."""
    import asyncio
    import threading

    skills_root = tmp_path / "skills"
    archive = _make_skill_archive(tmp_path, "install-skill")

    from sinopharm.config.paths import Paths

    config = _make_drain_test_config(skills_root)
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    monkeypatch.setattr(skills_router, "_get_user_skill_storage", lambda cfg: storage)
    monkeypatch.setattr(skills_router, "get_effective_user_id", lambda: "default")

    async def _scan(content, *, executable, location, app_config=None, static_findings=None):
        from sinopharm.skills.security_scanner import ScanResult

        return ScanResult(decision="allow", reason="ok")

    monkeypatch.setattr("sinopharm.skills.installer.scan_skill_content", _scan)

    refresh_calls = []

    async def _refresh(user_id: str):
        refresh_calls.append(("refresh", user_id))

    monkeypatch.setattr(skills_router, "refresh_user_skills_system_prompt_cache_async", _refresh)

    started = threading.Event()
    release = threading.Event()
    original_install = UserScopedSkillStorage.ainstall_skill_from_archive

    async def _blocked_install(self, path):
        started.set()
        assert await asyncio.to_thread(release.wait, 5)
        return await original_install(self, path)

    monkeypatch.setattr(UserScopedSkillStorage, "ainstall_skill_from_archive", _blocked_install)

    task = asyncio.create_task(skills_router._install_skill_archive(archive, config))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()

        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert _user_custom_dir(tmp_path, "default").joinpath("install-skill").exists()
    assert refresh_calls == [("refresh", "default")]


def _run_live_server(app) -> tuple[uvicorn.Server, threading.Thread, str]:
    """Serve the app on a real socket so two requests can run concurrently."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn test server did not start"
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, f"http://127.0.0.1:{port}"


def _gate_first_write(monkeypatch) -> tuple[threading.Event, threading.Event]:
    """Pause the first mutation inside its storage write, after its
    predecessor read and before the write lands, so the test can complete a
    second mutation inside the read -> write window."""
    first_write_entered = threading.Event()
    second_put_done = threading.Event()
    original_write = UserScopedSkillStorage.write_custom_skill

    def _gated_write(self, name, relative_path, content):
        if not first_write_entered.is_set():
            first_write_entered.set()
            # 当变异路径被序列化时，这个等出——第二
            # 次变异不能降落在第一个的临界部分内—
            # —而写出的过程是用一个仍然真实的前身。
            # 不进行序列化，门一有第二作 PUT 完全
            # 完成的测试信号就立即放出，使第一个入门的
            # prev_content Stale.
            second_put_done.wait(timeout=2)
        return original_write(self, name, relative_path, content)

    monkeypatch.setattr(UserScopedSkillStorage, "write_custom_skill", _gated_write)
    return first_write_entered, second_put_done


def test_custom_skill_update_history_survives_concurrent_put(monkeypatch, tmp_path):
    """A PUT completing between request A's predecessor read and A's write
    must still be recorded in history: A's entry may not claim it overwrote
    a revision that was already gone, and B's entry must record what it
    actually overwrote, so every overwritten revision stays reachable by
    rollback."""
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    initial_content = _skill_content("demo-skill")
    edited_content = _skill_content("demo-skill", "Edited skill")
    concurrent_content = _skill_content("demo-skill", "Concurrent edit")
    (custom_dir / "SKILL.md").write_text(initial_content, encoding="utf-8")

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    async def _refresh(user_id: str):
        return None

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", lambda *args, **kwargs: _async_scan("allow", "ok"))

    first_write_entered, second_put_done = _gate_first_write(monkeypatch)

    app = _make_test_app(config)
    server, server_thread, base_url = _run_live_server(app)
    try:
        with httpx.Client(base_url=base_url, timeout=30) as client_a, httpx.Client(base_url=base_url, timeout=30) as client_b:
            a_result: dict = {}

            def _request_a():
                a_result["response"] = client_a.put("/api/skills/custom/demo-skill", json={"content": edited_content})

            thread_a = threading.Thread(target=_request_a)
            thread_a.start()
            assert first_write_entered.wait(timeout=10), "request A never reached its write"
            b_response = client_b.put("/api/skills/custom/demo-skill", json={"content": concurrent_content})
            second_put_done.set()
            thread_a.join(timeout=30)
            assert a_result["response"].status_code == 200
            assert b_response.status_code == 200

            history_response = client_a.get("/api/skills/custom/demo-skill/history")
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)

    assert history_response.status_code == 200
    entries = history_response.json()["history"]
    assert [entry["action"] for entry in entries] == ["human_edit", "human_edit"]
    # 第一条目:从最初的修改中编辑出来的，实际上它过度了编剧。
    assert entries[0]["prev_content"] == initial_content
    assert entries[0]["new_content"] == edited_content
    # 二入:B在A后登陆并记录了A的修订
    # 为前作——链条可以保留回放，因此B
    # 通过从最新条目回放仍然可以被取出。
    assert entries[1]["prev_content"] == edited_content
    assert entries[1]["new_content"] == concurrent_content
    assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == concurrent_content


def test_custom_skill_rollback_history_survives_concurrent_put(monkeypatch, tmp_path):
    """Same contract as the edit path, for rollback: a concurrent PUT
    completing between the rollback's predecessor read and its restore write
    must end up recorded as the rollback's actually-overwritten content (or
    serialized after it), never silently dropped from the history chain."""
    skills_root = tmp_path / "skills"
    from sinopharm.config.paths import Paths

    user_custom = _user_custom_dir(tmp_path, "default")
    custom_dir = user_custom / "demo-skill"
    custom_dir.mkdir(parents=True, exist_ok=True)
    original_content = _skill_content("demo-skill")
    current_content = _skill_content("demo-skill", "Current skill")
    concurrent_content = _skill_content("demo-skill", "Concurrent edit")
    (custom_dir / "SKILL.md").write_text(current_content, encoding="utf-8", newline="")

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    async def _refresh(user_id: str):
        return None

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.get_effective_user_id", lambda: "default")
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", lambda *args, **kwargs: _async_scan("allow", "ok"))

    # 之前的一个 human_edit 条目，所以回滚有东西需要恢复。
    storage = UserScopedSkillStorage("default", host_path=str(skills_root))
    history_file = storage.get_skill_history_file("demo-skill")
    history_file.parent.mkdir(parents=True, exist_ok=True)
    history_file.write_text(
        '{"action":"human_edit","prev_content":' + json.dumps(original_content) + ',"new_content":' + json.dumps(current_content) + "}\n",
        encoding="utf-8",
    )

    first_write_entered, second_put_done = _gate_first_write(monkeypatch)

    app = _make_test_app(config)
    server, server_thread, base_url = _run_live_server(app)
    try:
        with httpx.Client(base_url=base_url, timeout=30) as client_a, httpx.Client(base_url=base_url, timeout=30) as client_b:
            a_result: dict = {}

            def _request_a():
                a_result["response"] = client_a.post("/api/skills/custom/demo-skill/rollback", json={"history_index": -1})

            thread_a = threading.Thread(target=_request_a)
            thread_a.start()
            assert first_write_entered.wait(timeout=10), "rollback never reached its write"
            b_response = client_b.put("/api/skills/custom/demo-skill", json={"content": concurrent_content})
            second_put_done.set()
            thread_a.join(timeout=30)
            assert a_result["response"].status_code == 200
            assert b_response.status_code == 200

            history_response = client_a.get("/api/skills/custom/demo-skill/history")
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)

    assert history_response.status_code == 200
    entries = history_response.json()["history"]
    assert [entry["action"] for entry in entries] == ["human_edit", "rollback", "human_edit"]
    # 倒转恢复了它实际上过度渲染的前作。
    assert entries[1]["prev_content"] == current_content
    assert entries[1]["new_content"] == original_content
    # 倒转后同步编辑并记录了恢复后的修
    # 订作为前作——链条可以继续回放。
    assert entries[2]["prev_content"] == original_content
    assert entries[2]["new_content"] == concurrent_content
    assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == concurrent_content


def _user_with_id(user_id: str) -> User:
    """An admin user with a fixed id, so its per-user skill root is predictable."""
    from uuid import UUID

    return User(email=f"{user_id}@example.com", password_hash="x", system_role="admin", id=UUID(user_id))


def _users_in_request_order(*users: User):
    """Hand one stub user to each request, in arrival order, then repeat the last."""
    remaining = list(users)

    def _factory() -> User:
        return remaining.pop(0) if remaining else users[-1]

    return _factory


def _gate_write_by_content(monkeypatch, gated_content: str, concurrent_content: str) -> tuple[threading.Event, threading.Event, threading.Event]:
    """Pause one mutation inside its storage write, after its predecessor read.

    The gated request stays there until the test releases it, so a second
    mutation either lands inside that window (its own user's lock) or cannot
    start at all (one lock shared by both users).
    """
    gated_write_entered = threading.Event()
    concurrent_write_entered = threading.Event()
    release_gated_write = threading.Event()
    original_write = UserScopedSkillStorage.write_custom_skill

    def _gated_write(self, name, relative_path, content):
        if content == gated_content:
            gated_write_entered.set()
            release_gated_write.wait(timeout=30)
        elif content == concurrent_content:
            concurrent_write_entered.set()
        return original_write(self, name, relative_path, content)

    monkeypatch.setattr(UserScopedSkillStorage, "write_custom_skill", _gated_write)
    return gated_write_entered, concurrent_write_entered, release_gated_write


def test_custom_skill_mutation_lock_is_scoped_to_the_owning_user(tmp_path, monkeypatch):
    """One mutation lock per owning-user storage root, not one per process.

    Every request (and every hot-reloaded config) builds its own storage object,
    so identity across instances is what keeps one user's mutations serialized;
    two users that own disjoint custom-skill trees must not share the lock that
    also spans write_custom_skill's whole projection rebuild.
    """
    from app.gateway.routers.skills import _custom_skill_mutation_lock
    from sinopharm.config.paths import Paths

    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    alice = UserScopedSkillStorage("alice", host_path=str(tmp_path / "skills"))
    alice_second_instance = UserScopedSkillStorage("alice", host_path=str(tmp_path / "skills"))
    bob = UserScopedSkillStorage("bob", host_path=str(tmp_path / "skills"))

    assert _custom_skill_mutation_lock(alice) is _custom_skill_mutation_lock(alice_second_instance)
    assert _custom_skill_mutation_lock(alice) is not _custom_skill_mutation_lock(bob)


def test_custom_skill_update_does_not_serialize_an_unrelated_user(monkeypatch, tmp_path):
    """One user's in-flight mutation must not block a different user's.

    The locked sequence wraps write_custom_skill, which rebuilds the user's
    skill projection and can therefore be slow (a large or linked package, a
    projection lock held elsewhere). With one process-wide lock, Alice's
    rebuild stalls Bob's edit of an unrelated skill; scoped to the owning
    user's storage, Bob's write reaches storage while Alice is still inside
    hers, and each user's own history chain stays intact.
    """
    skills_root = tmp_path / "skills"
    alice = _user_with_id("00000000-0000-4000-8000-0000000000a1")
    bob = _user_with_id("00000000-0000-4000-8000-0000000000b2")
    alice_custom = _user_custom_dir(tmp_path, str(alice.id)) / "demo-skill"
    bob_custom = _user_custom_dir(tmp_path, str(bob.id)) / "demo-skill"
    alice_custom.mkdir(parents=True, exist_ok=True)
    bob_custom.mkdir(parents=True, exist_ok=True)
    alice_initial = _skill_content("demo-skill")
    bob_initial = _skill_content("demo-skill", "Bob's own skill")
    alice_edited = _skill_content("demo-skill", "Edited by Alice")
    bob_edited = _skill_content("demo-skill", "Edited by Bob")
    (alice_custom / "SKILL.md").write_text(alice_initial, encoding="utf-8")
    (bob_custom / "SKILL.md").write_text(bob_initial, encoding="utf-8")

    from sinopharm.config.paths import Paths

    config = SimpleNamespace(
        skills=SimpleNamespace(get_skills_path=lambda: skills_root, container_path="/mnt/skills", use="sinopharm.skills.storage.local_skill_storage:LocalSkillStorage"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    monkeypatch.setattr("sinopharm.config.get_app_config", lambda: config)
    monkeypatch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=tmp_path))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)

    async def _refresh(user_id: str):
        return None

    monkeypatch.setattr("app.gateway.routers.skills.refresh_user_skills_system_prompt_cache_async", _refresh)
    monkeypatch.setattr("app.gateway.routers.skills.scan_skill_content", lambda *args, **kwargs: _async_scan("allow", "ok"))

    gated_write_entered, concurrent_write_entered, release_gated_write = _gate_write_by_content(monkeypatch, alice_edited, bob_edited)

    app = _make_test_app(config, user_factory=_users_in_request_order(alice, bob), bind_current_user=True)
    server, server_thread, base_url = _run_live_server(app)
    bob_progressed = False
    try:
        with httpx.Client(base_url=base_url, timeout=30) as client_a, httpx.Client(base_url=base_url, timeout=30) as client_b:
            a_result: dict = {}
            b_result: dict = {}

            def _request_a():
                a_result["response"] = client_a.put("/api/skills/custom/demo-skill", json={"content": alice_edited})

            def _request_b():
                b_result["response"] = client_b.put("/api/skills/custom/demo-skill", json={"content": bob_edited})

            thread_a = threading.Thread(target=_request_a)
            thread_a.start()
            assert gated_write_entered.wait(timeout=10), "Alice's edit never reached its write"

            thread_b = threading.Thread(target=_request_b)
            thread_b.start()
            # 爱丽丝停在她的变异体里面，鲍勃不能等她
            bob_progressed = concurrent_write_entered.wait(timeout=5)

            release_gated_write.set()
            thread_a.join(timeout=30)
            thread_b.join(timeout=30)
    finally:
        release_gated_write.set()
        server.should_exit = True
        server_thread.join(timeout=10)

    assert bob_progressed, "Bob's edit waited on Alice's in-flight mutation instead of its own user's lock"
    assert a_result["response"].status_code == 200
    assert b_result["response"].status_code == 200
    assert (alice_custom / "SKILL.md").read_text(encoding="utf-8") == alice_edited
    assert (bob_custom / "SKILL.md").read_text(encoding="utf-8") == bob_edited

    # 每个用户都保持自己的链:同时端
    # 的同源从未进入另一个用户的历史。
    alice_history = UserScopedSkillStorage(str(alice.id), host_path=str(skills_root)).read_history("demo-skill")
    bob_history = UserScopedSkillStorage(str(bob.id), host_path=str(skills_root)).read_history("demo-skill")
    assert [entry["prev_content"] for entry in alice_history] == [alice_initial]
    assert [entry["new_content"] for entry in alice_history] == [alice_edited]
    assert [entry["prev_content"] for entry in bob_history] == [bob_initial]
    assert [entry["new_content"] for entry in bob_history] == [bob_edited]
