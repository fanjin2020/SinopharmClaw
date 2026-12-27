"""验证内置技能的可恢复删除和自定义技能的加密生命周期。"""

import pytest


def storage_for(tmp_path, monkeypatch, owner):
    from sinopharm.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage

    monkeypatch.setenv("SINOPHARM_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("sinopharm.config.paths._paths", None)
    return UserScopedSkillStorage(owner, host_path=str(tmp_path / "public-skills"))


def test_private_document_and_lock(tmp_path, monkeypatch):
    from sinopharm.skills.storage.vault import lock_skill, locked_names, read_document, unlock_skill

    a = storage_for(tmp_path, monkeypatch, "owner")
    b = storage_for(tmp_path, monkeypatch, "reader")
    folder = a.get_custom_skill_dir("my-hr")
    folder.mkdir(parents=True)
    path = folder / "SKILL.md"
    content = "---\nname: my-hr\ndescription: 我的技能\n---\n仅由创建者保管的正文"
    path.write_text(content, encoding="utf-8")
    (folder / "ref.md").write_text("配套资料", encoding="utf-8")
    history = a.get_skill_history_file("my-hr")
    history.parent.mkdir(exist_ok=True)
    history.write_bytes(b"history")
    assert read_document(a, "my-hr", "custom") == content
    with pytest.raises(FileNotFoundError):
        read_document(b, "my-hr", "custom")
    lock_skill(a, "my-hr", "Independent passphrase")
    assert not path.exists() and not history.exists()
    assert locked_names(a) == ["my-hr"] and not locked_names(b)
    assert not any(x.name == "my-hr" for x in a.load_skills(enabled_only=True))
    with pytest.raises(FileNotFoundError):
        unlock_skill(b, "my-hr", "Independent passphrase")
    with pytest.raises(ValueError):
        unlock_skill(a, "my-hr", "Incorrect passphrase")
    assert not path.exists() and locked_names(a) == ["my-hr"]
    assert unlock_skill(a, "my-hr", "Independent passphrase", view_only=True) == content
    assert not path.exists()
    unlock_skill(a, "my-hr", "Independent passphrase")
    assert path.read_text("utf8") == content and history.read_bytes() == b"history"
    assert (folder / "ref.md").read_text("utf8") == "配套资料"


def test_library_removed_state_respected(tmp_path, monkeypatch):
    from sinopharm.config.extensions_config import ExtensionsConfig
    from sinopharm.skills.storage.local_skill_storage import LocalSkillStorage
    from sinopharm.skills.storage.vault import read_document

    storage = LocalSkillStorage(host_path=str(tmp_path), container_path="/mnt/skills")
    folder = tmp_path / "public" / "test-salary"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: test-salary\ndescription: 模拟薪资\n---\n月薪", encoding="utf8")
    config = ExtensionsConfig(skills={"test-salary": {"removed": True, "enabled": True}})
    monkeypatch.setattr(ExtensionsConfig, "from_file", lambda: config)
    assert not storage.load_skills(enabled_only=False)
    assert not config.is_skill_enabled("test-salary", "public")
    with pytest.raises(FileNotFoundError):
        read_document(storage, "test-salary", "public")
    config.skills["test-salary"].removed = False
    assert read_document(storage, "test-salary", "public").endswith("月薪")


def test_library_api_owner_only_and_recovery(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from _router_auth_helpers import make_authed_test_app
    from fastapi.testclient import TestClient

    from app.gateway.auth.models import User
    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
    from app.gateway.deps import get_config
    from app.gateway.routers import skills
    from sinopharm.config.authorization_config import AuthorizationConfig

    user = User(id=uuid4(), email="owner@example.com", system_role="admin", password_hash="x")
    storage = storage_for(tmp_path, monkeypatch, str(user.id))
    monkeypatch.setenv("SINOPHARM_EXTENSIONS_CONFIG_PATH", str(tmp_path / "extensions_config.json"))
    (tmp_path / "extensions_config.json").write_text("{}")
    public = storage.get_skills_root_path() / "public" / "report"
    public.mkdir(parents=True)
    (public / "SKILL.md").write_text("---\nname: report\ndescription: 报告\n---\n公开模板", encoding="utf8")
    folder = storage.get_custom_skill_dir("personal")
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: personal\ndescription: 本人模板\n---\n正文", encoding="utf8")
    app = make_authed_test_app(user_factory=lambda: user)

    @app.middleware("http")
    async def session(request, call_next):
        request.state.auth_source = AUTH_SOURCE_SESSION
        return await call_next(request)

    async def reset(uid):
        pass

    app.include_router(skills.router)
    app.dependency_overrides[get_config] = lambda: SimpleNamespace(authorization=AuthorizationConfig())
    monkeypatch.setattr(skills, "_get_user_skill_storage", lambda config: storage)
    monkeypatch.setattr(skills, "_publish_skills_cache_reset", reset)
    client = TestClient(app)
    base = "/api/skills"
    assert client.get(base + "/library").json()["builtins"][0]["name"] == "report"
    assert client.get(base + "/document/report?category=public").json()["content"].endswith("公开模板")
    assert client.delete(base + "/library/report").status_code == 200
    assert client.get(base + "/document/report?category=public").status_code == 404
    assert client.get(base + "/library").json()["builtins"][0]["removed"]
    assert client.post(base + "/library/report").status_code == 200
    storage.append_history("personal", {"action": "human_edit", "file_path": "SKILL.md", "prev_content": "历史正文"})
    history = base + "/custom/personal/history"
    rollback = base + "/custom/personal/rollback"
    assert client.get(history).json()["history"][0]["prev_content"] == "历史正文"
    user.system_role = "user"
    assert client.get(history).status_code == 403
    assert client.post(rollback, json={}).status_code == 403
    user.system_role = "admin"
    with monkeypatch.context() as denied:
        provider = SimpleNamespace(filter_resources=lambda *args: [])
        denied.setattr(skills, "resolve_skill_authorization", lambda *args, **kwargs: (provider, object()))
        assert client.get(history).status_code == 404
        assert client.post(rollback, json={}).status_code == 404
    key = {"password": "Test123456-Private"}
    assert client.post(base + "/vault/personal/lock", json=key).status_code == 200
    assert client.get(base + "/document/personal?category=custom").status_code == 404
    result = client.post(base + "/vault/personal/view", json=key)
    assert result.json()["content"].endswith("正文")
    assert "no-store" in result.headers["cache-control"]
    # 一次性解密查看不授予历史访问权。即使残留同名历史，也不能绕过加密。
    storage.append_history("personal", {"action": "human_delete", "prev_content": "残留明文"})
    assert client.get(history).status_code == 404
    assert client.post(rollback, json={}).status_code == 404
    assert not storage.get_custom_skill_file("personal").exists()
    storage.get_skill_history_file("personal").unlink()
    assert client.post(base + "/vault/personal/restore", json=key).status_code == 200
    assert client.get(history).json()["history"][0]["prev_content"] == "历史正文"
    user.system_role = "user"
    assert client.delete(base + "/library/report").status_code == 403
    storage = storage_for(tmp_path, monkeypatch, str(uuid4()))
    assert client.post(base + "/vault/personal/view", json=key).status_code == 403
    user.system_role = "admin"
    assert client.get(history).status_code == 403
    assert client.post(rollback, json={}).status_code == 403
