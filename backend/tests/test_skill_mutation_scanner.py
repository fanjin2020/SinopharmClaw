from unittest.mock import AsyncMock

import pytest

from sinopharm.config.app_config import AppConfig
from sinopharm.skills.mutations.assets import PackageFile, PackageSnapshot
from sinopharm.skills.security_scanner import ScanResult

CONTENT = b"---\nname: example\ndescription: Fine\n---\nHelpful instructions.\n"


def configuration(enabled=True):
    return AppConfig.model_validate({"sandbox": {"use": "sinopharm.sandbox.local:LocalSandboxProvider"}, "skill_scan": {"enabled": enabled}, "skill_evolution": {"security_fail_closed": False}})


@pytest.mark.asyncio
async def test_host_check_never_treats_disabled_scanner_as_allow(monkeypatch):
    from sinopharm.skills.mutations.scanner import CandidateScanner

    model = AsyncMock(return_value=ScanResult("allow", "fine"))
    monkeypatch.setattr("sinopharm.skills.mutations.scanner.scan_skill_content", model)
    result = await CandidateScanner(lambda: configuration(False)).scan(PackageSnapshot((PackageFile("SKILL.md", CONTENT, False),)), "example")
    assert result.decision == "unavailable"
    model.assert_not_called()


@pytest.mark.asyncio
async def test_host_scan_covers_support_files_and_forces_fail_closed(monkeypatch):
    from sinopharm.skills.mutations.scanner import CandidateScanner

    model = AsyncMock(return_value=ScanResult("allow", "fine"))
    monkeypatch.setattr("sinopharm.skills.mutations.scanner.scan_skill_content", model)
    scanner = CandidateScanner(configuration)
    package = PackageSnapshot((PackageFile("SKILL.md", CONTENT, False), PackageFile("references/help.md", b"Supporting advice", False)))
    result = await scanner.scan(package, "example")
    assert result.decision == "allow"
    assert result.policy_version == await scanner.policy_version()
    assert model.await_count == 2
    assert all(call.kwargs["app_config"].skill_evolution.security_fail_closed for call in model.await_args_list)


@pytest.mark.asyncio
async def test_static_block_prevents_model_scan(monkeypatch):
    from sinopharm.skills.mutations.scanner import CandidateScanner

    model = AsyncMock(return_value=ScanResult("allow", "fine"))
    monkeypatch.setattr("sinopharm.skills.mutations.scanner.scan_skill_content", model)
    package = PackageSnapshot((PackageFile("SKILL.md", CONTENT, False), PackageFile("scripts/run.py", b"eval(input())", True)))
    result = await CandidateScanner(configuration).scan(package, "example")
    assert result.decision == "reject"
    model.assert_not_called()


@pytest.mark.asyncio
async def test_scanner_resource_limit_is_not_partial_approval(monkeypatch):
    from sinopharm.skills.mutations.scanner import CandidateScanner

    model = AsyncMock(return_value=ScanResult("allow", "fine"))
    monkeypatch.setattr("sinopharm.skills.mutations.scanner.scan_skill_content", model)
    package = PackageSnapshot((PackageFile("SKILL.md", CONTENT, False), PackageFile("notes.txt", b"x" * (128 * 1024 + 1), False)))
    result = await CandidateScanner(configuration).scan(package, "example")
    assert result.decision == "unavailable"
    model.assert_not_called()


@pytest.mark.asyncio
async def test_host_scan_timeout_propagates_without_authoritative_verdict(monkeypatch):
    from sinopharm.skills.mutations.scanner import CandidateScanner

    monkeypatch.setattr("sinopharm.skills.mutations.scanner.CHECK_TIMEOUT_SECONDS", 0)
    with pytest.raises(TimeoutError):
        await CandidateScanner(configuration).scan(PackageSnapshot((PackageFile("SKILL.md", CONTENT, False),)), "example")
