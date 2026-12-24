"""Real SQLite, host assembly, evidence, projection and public-only consumer."""

import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from sinopharm_extension_api import ExtensionData, ExtensionRuntimeDeps, HostPolicySnapshot
from sinopharm_extension_api.host_capabilities import HostCapabilityError
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from sinopharm.config.database_config import DatabaseConfig
from sinopharm.config.paths import Paths
from sinopharm.extensions.host_capabilities import HostCapabilities
from sinopharm.extensions.loader import ExtensionSpec
from sinopharm.persistence.base import Base
from sinopharm.persistence.run import RunRepository
from sinopharm.persistence.run.model import RunRow
from sinopharm.persistence.user.model import UserRow
from sinopharm.runtime.events.store.db import DbRunEventStore
from sinopharm.skills.mutations.scanner import CandidateScanner, ScanVerdict
from sinopharm.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage


@pytest.mark.asyncio
async def test_public_consumer_end_to_end_and_plugin_removed_restart(tmp_path, monkeypatch):
    monkeypatch.setattr("sinopharm.config.paths._paths", Paths(base_dir=tmp_path / "home"))
    storage = UserScopedSkillStorage("owner", host_path=str(tmp_path / "skills"))
    root = storage.get_custom_skill_dir("example")
    root.mkdir(parents=True)
    content = "---\nname: example\ndescription: A sample skill\n---\nOriginal body.\n"
    (root / "SKILL.md").write_text(content, encoding="utf-8")
    database = DatabaseConfig(backend="sqlite", sqlite_dir=str(tmp_path))
    engine = create_engine(database.app_sync_sqlalchemy_url)
    Base.metadata.create_all(engine)
    engine.dispose()
    async_engine = create_async_engine(database.app_sqlalchemy_url)
    sf = async_sessionmaker(async_engine, expire_on_commit=False)
    async with sf.begin() as session:
        session.add(UserRow(id="owner", email="owner@example.test"))
        session.add(RunRow(run_id="run", thread_id="thread", user_id="owner", status="success", evidence_seal_state="sealed", evidence_agent_id="lead_agent", evidence_origin="interactive", evidence_upper_seq=0, evidence_event_count=0))

    async def scan(self, package, name):
        assert name == "example"
        assert package.main_content.startswith("---")
        return ScanVerdict("allow", "CHECK_PASSED", "test-policy")

    async def policy(self):
        return "test-policy"

    monkeypatch.setattr(CandidateScanner, "scan", scan)
    monkeypatch.setattr(CandidateScanner, "policy_version", policy)
    monkeypatch.setattr(CandidateScanner, "policy_version_sync", lambda _: "test-policy")
    spec = ExtensionSpec(
        use="fixture:install",
        name="fixture",
        host_access={
            "evidence": {"owners": ["owner"]},
            "skill_mutations": {"owners": ["owner"], "operations": ["stage", "check", "commit", "revert"], "trigger_agents": ["lead_agent"], "target_skills": ["example"], "topology": "single_host_local"},
        },
    )
    config = SimpleNamespace(database=database, plugins=[spec])
    host = HostCapabilities(config, RunRepository(sf), DbRunEventStore(sf), root=tmp_path, storage_factory=lambda _: storage)
    try:
        # 非 POSIX 主机必须明确拒绝自动发布，不能修改原文件或把能力授予插件。
        if os.name != "posix":
            with pytest.raises(HostCapabilityError, match="UNSUPPORTED_TOPOLOGY"):
                await host.start()
            assert not host.bindings
            assert (root / "SKILL.md").read_text(encoding="utf-8") == content
            return
        await host.start()
        evidence, mutations = host.bindings[spec.use]
        deps = ExtensionRuntimeDeps(app_store=ExtensionData("fixture"), policy=HostPolicySnapshot(), completed_run_evidence=evidence, skill_mutations=mutations)
        module_spec = importlib.util.spec_from_file_location("external_consumer", Path(__file__).parent / "fixtures" / "skill_evolution_consumer.py")
        consumer = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(consumer)
        operation, reverted = await consumer.exercise(deps, thread_id="thread", run_id="run", name="example")
        assert (operation.views, reverted.views) == ("READY", "READY")
        assert (root / "SKILL.md").read_text(encoding="utf-8") == content
        await host.close()
        assert not host.bindings
        config.plugins = []
        host = HostCapabilities(config, RunRepository(sf), DbRunEventStore(sf), root=tmp_path, storage_factory=lambda _: storage)
        await host.start()
        assert host.bindings == {}
        assert "owner" in host.runtime.owners
        assert host.recovery.get_operation(reverted.operation_id).publication == "APPLIED"
    finally:
        await host.close()
        await async_engine.dispose()
