"""History ordering for independent Gateway processes sharing a skills root."""

import asyncio
import json
import multiprocessing
from types import SimpleNamespace

import pytest


def _content(description: str) -> str:
    return f"---\nname: demo-skill\ndescription: {description}\n---\n\n# Demo\n"


def _mutate_in_process(base_dir, action, content, gate_phase, ready, start, attempted, parked, release, done):
    # 使用创建，不是叉:每个后台任务都有自己的锁登记和储存。
    from app.gateway.routers import skills as router
    from sinopharm.config.authorization_config import AuthorizationConfig
    from sinopharm.config.paths import Paths
    from sinopharm.skills.security_scanner import ScanResult
    from sinopharm.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage

    config = SimpleNamespace(
        authorization=AuthorizationConfig(),
        skills=SimpleNamespace(get_skills_path=lambda: base_dir / "skills", container_path="/mnt/skills"),
        skill_evolution=SimpleNamespace(enabled=True, moderation_model_name=None),
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sinopharm.config.get_app_config", lambda: config)
        patch.setattr("sinopharm.config.paths.get_paths", lambda: Paths(base_dir=base_dir))
        patch.setattr("sinopharm.config.paths._paths", None)
        storage = UserScopedSkillStorage("default", host_path=str(base_dir / "skills"))
        patch.setattr(router, "_get_user_skill_storage", lambda cfg: storage)
        patch.setattr(router, "get_effective_user_id", lambda: "default")

        async def scan(*args, **kwargs):
            return ScanResult(decision="allow", reason="offline test")

        async def static_scan(*args, **kwargs):
            return []

        async def refresh(*args, **kwargs):
            pass

        patch.setattr(router, "scan_skill_content", scan)
        patch.setattr(router, "_scan_static_skill_markdown_or_raise", static_scan)
        patch.setattr(router, "refresh_user_skills_system_prompt_cache_async", refresh)
        patch.setattr(router, "_publish_skills_cache_reset", refresh)
        original_lock = router._custom_skill_mutation_lock

        def observed_lock(storage):
            attempted.set()
            return original_lock(storage)

        patch.setattr(router, "_custom_skill_mutation_lock", observed_lock)
        if gate_phase:
            method = "write_custom_skill" if gate_phase == "write" else "append_history"
            original = getattr(UserScopedSkillStorage, method)

            def gated(self, *args, **kwargs):
                parked.set()
                assert release.wait(30), "parent did not release the parked mutation"
                return original(self, *args, **kwargs)

            patch.setattr(UserScopedSkillStorage, method, gated)

        request = SimpleNamespace(state=SimpleNamespace(auth_source="session", user=SimpleNamespace(id="default", system_role="admin")))
        ready.set()
        assert start.wait(30), "parent did not start the mutation"
        if action == "edit":
            asyncio.run(router.update_custom_skill("demo-skill", router.CustomSkillUpdateRequest(content=content), request, config))
        else:
            asyncio.run(router.rollback_custom_skill("demo-skill", router.SkillRollbackRequest(history_index=0), request, config))
        done.set()


@pytest.mark.parametrize("action", ["edit", "rollback"])
@pytest.mark.parametrize("gate_phase", ["write", "history"])
def test_custom_skill_history_serializes_independent_processes(tmp_path, action, gate_phase):
    """A peer must wait through both the predecessor read and history append."""
    custom_root = tmp_path / "users" / "default" / "skills" / "custom"
    skill_file = custom_root / "demo-skill" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    initial, restored, edited, concurrent = (_content(label) for label in ("Initial", "Restored", "Edited", "Concurrent"))
    # 回滚历史保留原始换行符，样本也要逐字节对应预期内容。
    skill_file.write_text(initial, encoding="utf-8", newline="")
    history_file = custom_root / ".history" / "demo-skill.jsonl"
    history_file.parent.mkdir()
    prior = [{"action": "human_edit", "prev_content": restored, "new_content": initial}] if action == "rollback" else []
    history_file.write_text("".join(json.dumps(entry) + "\n" for entry in prior), encoding="utf-8")

    context = multiprocessing.get_context("spawn")
    parked, release = context.Event(), context.Event()
    workers = []
    starts, ready_events, attempted_events, done_events = [], [], [], []
    for worker_action, worker_content, phase in [(action, edited, gate_phase), ("edit", concurrent, None)]:
        ready, start, attempted, done = (context.Event() for _ in range(4))
        workers.append(context.Process(target=_mutate_in_process, args=(tmp_path, worker_action, worker_content, phase, ready, start, attempted, parked, release, done)))
        ready_events.append(ready)
        starts.append(start)
        attempted_events.append(attempted)
        done_events.append(done)

    try:
        for worker in workers:
            worker.start()
        for ready in ready_events:
            assert ready.wait(30), "worker did not initialize"
        starts[0].set()
        assert parked.wait(10), "first mutation did not reach the gate"
        starts[1].set()
        assert attempted_events[1].wait(10), "peer did not reach the mutation lock"
        assert not done_events[1].wait(2), "peer mutated the skill inside the first process's critical section"
        release.set()
        for worker in workers:
            worker.join(30)
            assert worker.exitcode == 0
        assert all(done.is_set() for done in done_events)
    finally:
        release.set()
        for start in starts:
            start.set()
        for worker in workers:
            if worker.pid is not None:
                worker.join(10)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(10)
                worker.close()

    entries = [json.loads(line) for line in history_file.read_text(encoding="utf-8").splitlines()]
    first_content = edited if action == "edit" else restored
    assert len(entries) == len(prior) + 2
    assert entries[len(prior)]["action"] == ("human_edit" if action == "edit" else "rollback")
    assert entries[len(prior)]["prev_content"] == initial
    assert entries[len(prior)]["new_content"] == first_content
    assert entries[-1]["prev_content"] == first_content
    assert entries[-1]["new_content"] == concurrent
    assert skill_file.read_text(encoding="utf-8") == concurrent
