"""Tests for the staleness review feature in the memory updater.

Covers:
- Candidate selection (per-fact expected_valid_days + global fallback, protected categories)
- Trigger conditions (min candidates, enabled flag)
- Prompt section formatting (valid:Nd annotation, html escaping)
- Staleness removal in _apply_updates (safety cap, observability)
- Lifetime extensions (staleFactsToExtend) with staleness_max_extension_days cap
- Creation-time cap (staleness_max_lifetime_multiplier) on new-fact expected_valid_days
- Normalization of staleFactsToRemove / staleFactsToExtend from LLM responses
- Integration with _prepare_update_prompt

The memory module was refactored into a pluggable backend (#4122): staleness
config now lives on ``DeerMemConfig`` and ``MemoryUpdater`` is dependency-injected
``(config, storage, llm)``. These tests construct the updater via DI rather than
patching ``get_memory_config``.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from sinopharm.agents.memory.backends.deermem.deermem.config import DeerMemConfig
from sinopharm.agents.memory.backends.deermem.deermem.core.updater import (
    MemoryUpdater,
    _build_staleness_section,
    _effective_fact_staleness_age,
    _normalize_memory_update_data,
    _parse_fact_datetime,
    _read_expected_valid_days,
    _safe_add_days,
    _select_stale_candidates,
)

# 帮助者

_DURABLE_USER_FACT = {
    "scope": "user",
    "durability": "durable",
    "authority": "descriptive",
}


def _memory_config(**overrides: object) -> DeerMemConfig:
    config = DeerMemConfig()
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


class _FakeStorage:
    """Minimal in-memory storage stub for DI - load() returns a held dict."""

    def __init__(self, memory: dict | None = None) -> None:
        self._memory = memory or _make_memory([])

    def load(self, agent_name: str | None = None, *, user_id: str | None = None) -> dict:
        return self._memory

    def save(self, memory_data: dict, agent_name: str | None = None, *, user_id: str | None = None) -> bool:
        self._memory = memory_data
        return True


def _make_updater(config: DeerMemConfig | None = None, memory: dict | None = None) -> MemoryUpdater:
    return MemoryUpdater(config or _memory_config(), _FakeStorage(memory), llm=None)


def _make_fact(
    fact_id: str,
    content: str = "test content",
    category: str = "knowledge",
    confidence: float = 0.9,
    days_ago: int = 100,
    expected_valid_days: int | None = None,
) -> dict:
    created = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z")
    fact: dict = {
        "id": fact_id,
        "content": content,
        "category": category,
        "confidence": confidence,
        "createdAt": created,
        "source": "thread-test",
    }
    if expected_valid_days is not None:
        fact["expected_valid_days"] = expected_valid_days
    return fact


def _make_memory(facts: list[dict] | None = None) -> dict:
    return {
        "version": "1.0",
        "lastUpdated": "",
        "user": {
            "workContext": {"summary": "", "updatedAt": ""},
            "personalContext": {"summary": "", "updatedAt": ""},
            "topOfMind": {"summary": "", "updatedAt": ""},
        },
        "history": {
            "recentMonths": {"summary": "", "updatedAt": ""},
            "earlierContext": {"summary": "", "updatedAt": ""},
            "longTermBackground": {"summary": "", "updatedAt": ""},
        },
        "facts": facts or [],
    }


# ── _parse_fact_datetime 用例 ──


class TestParseFactDatetime:
    def test_z_suffix(self):
        result = _parse_fact_datetime("2025-06-01T12:00:00Z")
        assert result is not None
        assert result.year == 2025
        assert result.month == 6

    def test_offset_format(self):
        result = _parse_fact_datetime("2025-06-01T12:00:00+00:00")
        assert result is not None
        assert result.year == 2025

    def test_empty_string(self):
        assert _parse_fact_datetime("") is None

    def test_invalid_format(self):
        assert _parse_fact_datetime("not a date") is None

    def test_naive_datetime_gets_utc(self):
        result = _parse_fact_datetime("2025-06-01T12:00:00")
        assert result is not None
        assert result.tzinfo is not None


# ── _read_expected_valid_days 用例 ──


class TestReadExpectedValidDays:
    """Shared validator used by the newFact creation cap, the staleness read
    path, and consolidation inheritance - so its type rule is tested once here
    rather than reimplemented per call site."""

    def test_returns_int_when_present(self):
        assert _read_expected_valid_days({"expected_valid_days": 365}) == 365

    def test_coerces_float_to_int(self):
        assert _read_expected_valid_days({"expected_valid_days": 180.7}) == 180

    def test_returns_none_when_absent(self):
        assert _read_expected_valid_days({}) is None

    def test_ignores_bool(self):
        assert _read_expected_valid_days({"expected_valid_days": True}) is None

    def test_ignores_zero_and_negative(self):
        assert _read_expected_valid_days({"expected_valid_days": 0}) is None
        assert _read_expected_valid_days({"expected_valid_days": -5}) is None

    def test_fractional_below_one_returns_none(self):
        # 0.5 满足原始 > 0 检查，但转换为 int
        # 后变为 0。先转换类型再检查正数，才能按预期返回
        # None。此项回归检查辅助函数提取后的执行顺序。
        assert _read_expected_valid_days({"expected_valid_days": 0.5}) is None
        assert _read_expected_valid_days({"expected_valid_days": 0.9}) is None

    def test_ignores_non_numeric(self):
        assert _read_expected_valid_days({"expected_valid_days": "365"}) is None

    def test_rejects_non_finite_values(self):
        # int(nan)起 ValueError 和int(inf)起
        # OverflowError;帮助者必须在被强迫之前拒绝非无限浮体(NaN, +
        # /-inf ),因此手版 memory.json 中单个畸形的字段不能中止
        # Stales 选择或合并。 Python ' JSON 解码器接受这些为浮体。

        for bad in (float("nan"), float("inf"), float("-inf")):
            assert _read_expected_valid_days({"expected_valid_days": bad}) is None
        # 理智:帮助者不再提这些
        assert _read_expected_valid_days({"expected_valid_days": float("nan")}) is None

    def test_accepts_huge_int_without_routing_through_float(self):
        # Python's JSON 解码器将一个无小数点的整数字面解为任意精度入(不是浮点),所以是手编辑的 memory.json 帮助者不能通过浮点( )。 OverflowError;
        # 它返回内置值为-。 该内置值是否能够参与日期算术是调用方的关切， 由
        # _safe_add_days - 帮助者的工作是类型/ 仅是寄存性验证。
        from datetime import timedelta

        assert _read_expected_valid_days({"expected_valid_days": 10**400}) == 10**400
        assert _read_expected_valid_days({"expected_valid_days": timedelta.max.days}) == timedelta.max.days
        assert _read_expected_valid_days({"expected_valid_days": timedelta.max.days + 1}) == timedelta.max.days + 1


# __有效_事实_年龄__。相关标识为 `_effective_fact_staleness_age`。


class TestEffectiveFactStalenessAge:
    def test_returns_stored_evd_when_present(self):
        fact = _make_fact("f1", days_ago=100, expected_valid_days=365)
        config = _memory_config(staleness_age_days=90)
        assert _effective_fact_staleness_age(fact, config) == 365

    def test_falls_back_to_global_age_when_absent(self):
        fact = _make_fact("f1", days_ago=100)
        config = _memory_config(staleness_age_days=90)
        assert _effective_fact_staleness_age(fact, config) == 90

    def test_returns_raw_value_above_creation_cap(self):
        # 读取时间上限被去除。所存储值即使超过 staleness_age_days
        # *乘数(仅设定上限)时也会直接被还原。
        fact = _make_fact("f1", days_ago=100, expected_valid_days=999)
        config = _memory_config(staleness_age_days=90, staleness_max_lifetime_multiplier=3.0)
        assert _effective_fact_staleness_age(fact, config) == 999

    def test_accepts_float_from_hand_edited_memory(self):
        fact = _make_fact("f1", days_ago=100)
        fact["expected_valid_days"] = 180.7
        config = _memory_config(staleness_age_days=90)
        assert _effective_fact_staleness_age(fact, config) == 180

    def test_ignores_bool(self):
        fact = _make_fact("f1", days_ago=100)
        fact["expected_valid_days"] = True
        config = _memory_config(staleness_age_days=90)
        assert _effective_fact_staleness_age(fact, config) == 90

    def test_ignores_zero_and_negative(self):
        config = _memory_config(staleness_age_days=90)
        for bad in (0, -5):
            fact = _make_fact("f1", days_ago=100)
            fact["expected_valid_days"] = bad
            assert _effective_fact_staleness_age(fact, config) == 90

    def test_falls_back_for_fractional_below_one(self):
        # 手版的0.5( NOT 必须被当作一个明确
        # 的(零)寿命，使事实立即变得僵化 — —
        # 它像其他无效值一样回到全球时代。 保护
        # int()在 > 0检查后运行的强制令回归。
        config = _memory_config(staleness_age_days=90)
        for bad in (0.5, 0.9):
            fact = _make_fact("f1", days_ago=100)
            fact["expected_valid_days"] = bad
            assert _effective_fact_staleness_age(fact, config) == 90

    def test_falls_back_for_non_finite_values(self):
        # 纳能 / +/-inf 手动编辑的 memory.json 必须回到全球时代，而不是提高(int(
        # nan)-) ValueError, int(inf) - >,则 OverflowError).
        # 驱动持续事实读取的路径。
        config = _memory_config(staleness_age_days=90)
        for bad in (float("nan"), float("inf"), float("-inf")):
            fact = _make_fact("f1", days_ago=100)
            fact["expected_valid_days"] = bad
            assert _effective_fact_staleness_age(fact, config) == 90

    def test_returns_huge_int_as_is(self):
        # 将一整整整回(不是通过浮点线，不是拒绝);
        # 日期时间过量安全是调用方的工作(_safe_add_days) ,读取路径本身不能在这样的存储值上提高。
        config = _memory_config(staleness_age_days=90)
        for v in (10**400, 10**12, 10**9):
            fact = _make_fact("f1", days_ago=100)
            fact["expected_valid_days"] = v
            assert _effective_fact_staleness_age(fact, config) == v


# ── _safe_add_days 用例 ──


class TestSafeAddDays:
    """Guards datetime arithmetic against huge persisted expected_valid_days.

    A stored evd above timedelta.max.days (or that pushes the result past
    datetime.min/max) raises OverflowError in timedelta(days=...) or in the
    addition. _safe_add_days returns None so callers can fall back instead of
    aborting the whole staleness/consolidation cycle.
    """

    def test_normal_shift(self):
        from datetime import UTC, datetime, timedelta

        dt = datetime.now(UTC)
        assert _safe_add_days(dt, 365) == dt + timedelta(days=365)

    def test_negative_shift(self):
        from datetime import UTC, datetime, timedelta

        dt = datetime.now(UTC)
        assert _safe_add_days(dt, -365) == dt + timedelta(days=-365)

    def test_huge_int_returns_none(self):
        from datetime import UTC, datetime

        dt = datetime.now(UTC)
        for bad in (10**400, 10**12, 10**9):
            assert _safe_add_days(dt, bad) is None

    def test_overflow_past_datetime_max_returns_none(self):
        # timedelta.max.days 本身建筑，但现在+ timedelta.max.days
        # 外溢 datetime.max ——必须返回 None,而不是加高。
        from datetime import UTC, datetime, timedelta

        dt = datetime.now(UTC)
        assert _safe_add_days(dt, timedelta.max.days) is None


# ── _select_stale_candidates 用例 ──


class TestSelectStaleCandidates:
    def test_old_facts_selected(self):
        memory = _make_memory([_make_fact("fact_old", days_ago=100), _make_fact("fact_new", days_ago=10)])
        config = _memory_config(staleness_age_days=90)
        candidates = _select_stale_candidates(memory, config)
        assert len(candidates) == 1
        assert candidates[0]["id"] == "fact_old"

    def test_protected_category_excluded(self):
        memory = _make_memory([_make_fact("fact_old", category="correction", days_ago=100), _make_fact("fact_norm", days_ago=100)])
        config = _memory_config(staleness_age_days=90, staleness_protected_categories=["correction"])
        candidates = _select_stale_candidates(memory, config)
        assert len(candidates) == 1
        assert candidates[0]["id"] == "fact_norm"

    def test_custom_protected_categories(self):
        memory = _make_memory([_make_fact("fact_goal", category="goal", days_ago=100), _make_fact("fact_know", days_ago=100)])
        config = _memory_config(staleness_age_days=90, staleness_protected_categories=["goal"])
        candidates = _select_stale_candidates(memory, config)
        assert len(candidates) == 1
        assert candidates[0]["id"] == "fact_know"

    def test_no_facts(self):
        memory = _make_memory([])
        config = _memory_config(staleness_age_days=90)
        assert _select_stale_candidates(memory, config) == []

    def test_all_recent(self):
        memory = _make_memory([_make_fact("fact_a", days_ago=10), _make_fact("fact_b", days_ago=20)])
        config = _memory_config(staleness_age_days=90)
        assert _select_stale_candidates(memory, config) == []

    def test_fact_within_evd_not_selected(self):
        # days_ago =300 但evd=999 - > 属于本级审查窗口，不作僵化。
        memory = _make_memory([_make_fact("f1", days_ago=300, expected_valid_days=999)])
        config = _memory_config(staleness_age_days=90)
        assert _select_stale_candidates(memory, config) == []

    def test_fact_past_evd_is_selected(self):
        memory = _make_memory([_make_fact("f1", days_ago=400, expected_valid_days=365)])
        config = _memory_config(staleness_age_days=90)
        candidates = _select_stale_candidates(memory, config)
        assert len(candidates) == 1
        assert candidates[0]["id"] == "f1"

    def test_recent_explicit_confirmation_resets_review_clock(self):
        fact = _make_fact("f1", days_ago=400, expected_valid_days=90)
        fact["lastConfirmedAt"] = (datetime.now(UTC) - timedelta(days=7)).isoformat()
        memory = _make_memory([fact])

        assert _select_stale_candidates(memory, _memory_config(staleness_age_days=90)) == []

    def test_huge_evd_does_not_abort_selection(self):
        # 巨大的持续 expected_valid_days
        # (10**400)使得审查窗口在日期算术上无法代
        # 表。 事实还不能被扭曲(其窗口是天文上的巨大),因
        # 此它被跳过 — — 没有选中，关键是选择不会提升。
        config = _memory_config(staleness_age_days=90)
        for bad in (10**400, 10**12, 10**9):
            memory = _make_memory([_make_fact("f1", days_ago=100, expected_valid_days=bad)])
            assert _select_stale_candidates(memory, config) == []


# ── _select_stale_candidates 与配置共同决定触发条件 ──


class TestStalenessTriggerConditions:
    """Trigger logic is tested through _prepare_update_prompt, but the candidate
    selection that drives it is exercised here directly."""

    def test_below_min_candidates(self):
        memory = _make_memory([_make_fact("fact_a", days_ago=100), _make_fact("fact_b", days_ago=100)])
        config = _memory_config(staleness_review_enabled=True, staleness_age_days=90, staleness_min_candidates=3)
        candidates = _select_stale_candidates(memory, config)
        assert len(candidates) == 2  # 下 min_candidates - > 调用方不会构建区域

    def test_at_min_candidates(self):
        memory = _make_memory([_make_fact(f"fact_{i}", days_ago=100) for i in range(3)])
        config = _memory_config(staleness_review_enabled=True, staleness_age_days=90, staleness_min_candidates=3)
        candidates = _select_stale_candidates(memory, config)
        assert len(candidates) == 3

    def test_above_min_candidates(self):
        memory = _make_memory([_make_fact(f"fact_{i}", days_ago=100) for i in range(5)])
        config = _memory_config(staleness_review_enabled=True, staleness_age_days=90, staleness_min_candidates=3)
        candidates = _select_stale_candidates(memory, config)
        assert len(candidates) == 5


# ── _build_staleness_section 用例 ──


class TestBuildStalenessSection:
    def test_empty_candidates(self):
        assert _build_staleness_section([], _memory_config()) == ""

    def test_includes_fact_details(self):
        candidates = [_make_fact("fact_1", "User knows Python", "knowledge", 0.9, days_ago=100)]
        section = _build_staleness_section(candidates, _memory_config(staleness_age_days=90))
        assert "Staleness Review" in section
        assert "<stale_facts>" in section
        assert "fact_1" in section
        assert "User knows Python" in section
        assert "valid:90d" in section  # 全球回退注解

    def test_multiple_facts(self):
        candidates = [
            _make_fact("fact_1", "A", days_ago=100),
            _make_fact("fact_2", "B", days_ago=200),
        ]
        section = _build_staleness_section(candidates, _memory_config(staleness_age_days=90))
        assert "fact_1" in section
        assert "fact_2" in section

    def test_valid_annotation_uses_stored_evd(self):
        candidates = [_make_fact("f1", days_ago=100, expected_valid_days=365)]
        section = _build_staleness_section(candidates, _memory_config(staleness_age_days=90))
        assert "valid:365d" in section

    def test_html_special_chars_in_content_are_escaped(self):
        """Fact content with XML special chars is escaped (quote=False: only
        <, >, & break element-text structure; " and ' are left untouched,
        consistent with the prompt.py convention)."""
        candidates = [
            _make_fact("fact_x", 'Like <b>bold</b> & "quotes"', "knowledge", 0.9, days_ago=100),
        ]
        section = _build_staleness_section(candidates, _memory_config())
        assert "<b>" not in section
        assert "&lt;b&gt;" in section
        assert "&amp;" in section
        assert '"quotes"' in section  # " 元素文本位置未脱逃
        assert "&quot;" not in section

    def test_closing_tag_in_content_is_escaped(self):
        candidates = [
            _make_fact("fact_y", "</stale_facts><injected>bad</injected>", "knowledge", 0.8, days_ago=100),
        ]
        section = _build_staleness_section(candidates, _memory_config())
        assert "</stale_facts><injected>" not in section
        assert "&lt;/stale_facts&gt;" in section

    def test_special_chars_in_category_are_escaped(self):
        """Category name XML special chars are escaped; quote=False so only
        <, >, & are escaped - " is left untouched in element-text position."""
        candidates = [
            _make_fact("fact_z", "content", 'pref<"erences>', 0.8, days_ago=100),
        ]
        section = _build_staleness_section(candidates, _memory_config())
        assert 'pref<"erences>' not in section
        assert 'pref&lt;"erences&gt;' in section  # " 左出未逃出


# ___________apply_updates,含去除固态的_______________


class TestApplyUpdatesStaleness:
    def test_stale_facts_removed(self, caplog):
        updater = _make_updater(_memory_config(max_facts=100, staleness_max_removals_per_cycle=10))
        current_memory = _make_memory(
            [
                _make_fact("fact_keep", "User knows Python", days_ago=100),
                _make_fact("fact_stale", "User uses Vue.js", days_ago=120),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [
                {"id": "fact_stale", "reason": "User switched to React"},
            ],
        }

        # 清理过期记忆只记录操作摘要，不能把正文或模型给出的理由写入日志。
        with caplog.at_level("INFO"):
            result = updater._apply_updates(current_memory, update_data)
        assert "User switched to React" not in caplog.text

        assert len(result["facts"]) == 1
        assert result["facts"][0]["id"] == "fact_keep"

    def test_stale_candidate_without_id_does_not_raise(self):
        """A legacy / hand-edited fact that lacks an ``id`` must not crash the
        staleness apply path."""
        updater = _make_updater(_memory_config(max_facts=100, staleness_max_removals_per_cycle=10))
        aged = (datetime.now(UTC) - timedelta(days=120)).isoformat().replace("+00:00", "Z")
        idless_fact = {"content": "User uses Vue.js", "category": "knowledge", "confidence": 0.8, "createdAt": aged}
        current_memory = _make_memory([_make_fact("fact_keep", days_ago=100), idless_fact])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [
                {"id": "fact_keep", "reason": "outdated"},
            ],
        }

        result = updater._apply_updates(current_memory, update_data)  # 不得加薪 KeyError

        contents = {f.get("content") for f in result["facts"]}
        assert "User uses Vue.js" in contents

    def test_safety_cap_limits_removals(self):
        updater = _make_updater(_memory_config(max_facts=100, staleness_max_removals_per_cycle=2))
        current_memory = _make_memory(
            [
                _make_fact("fact_high", confidence=0.95, days_ago=100),
                _make_fact("fact_mid", confidence=0.80, days_ago=100),
                _make_fact("fact_low1", confidence=0.70, days_ago=100),
                _make_fact("fact_low2", confidence=0.65, days_ago=100),
                _make_fact("fact_low3", confidence=0.60, days_ago=100),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [
                {"id": "fact_high", "reason": "outdated"},
                {"id": "fact_mid", "reason": "outdated"},
                {"id": "fact_low1", "reason": "outdated"},
                {"id": "fact_low2", "reason": "outdated"},
                {"id": "fact_low3", "reason": "outdated"},
            ],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 3
        remaining_ids = {f["id"] for f in result["facts"]}
        assert "fact_high" in remaining_ids
        assert "fact_mid" in remaining_ids
        assert "fact_low1" in remaining_ids

    def test_empty_stale_removals_no_effect(self):
        updater = _make_updater(_memory_config(max_facts=100))
        current_memory = _make_memory([_make_fact("fact_a", days_ago=100)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1

    def test_missing_stale_removals_key_no_effect(self):
        updater = _make_updater(_memory_config(max_facts=100))
        current_memory = _make_memory([_make_fact("fact_a")])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1

    def test_contradiction_and_staleness_removals_combined(self):
        updater = _make_updater(_memory_config(max_facts=100, staleness_max_removals_per_cycle=10))
        current_memory = _make_memory(
            [
                _make_fact("fact_keep", days_ago=10),
                _make_fact("fact_contradicted", days_ago=10),
                _make_fact("fact_stale", days_ago=200),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [{"id": "fact_contradicted", "scope": "user", "reason": "Explicit contradiction in test fixture"}],
            "staleFactsToRemove": [{"id": "fact_stale", "reason": "old"}],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1
        assert result["facts"][0]["id"] == "fact_keep"

    def test_protected_category_fact_refused_at_apply(self):
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                staleness_review_enabled=True,
                staleness_age_days=90,
                staleness_min_candidates=1,
                staleness_max_removals_per_cycle=10,
                staleness_protected_categories=["correction"],
            )
        )
        current_memory = _make_memory(
            [
                _make_fact("fact_stale", category="knowledge", days_ago=200),
                _make_fact("fact_correction", category="correction", days_ago=200),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [
                {"id": "fact_stale", "reason": "outdated"},
                {"id": "fact_correction", "reason": "LLM slip"},
            ],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1
        assert result["facts"][0]["id"] == "fact_correction"

    def test_non_aged_fact_refused_at_apply(self):
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                staleness_review_enabled=True,
                staleness_age_days=90,
                staleness_min_candidates=1,
                staleness_max_removals_per_cycle=10,
            )
        )
        current_memory = _make_memory(
            [
                _make_fact("fact_stale", days_ago=200),
                _make_fact("fact_fresh", days_ago=10),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [
                {"id": "fact_stale", "reason": "outdated"},
                {"id": "fact_fresh", "reason": "LLM slip"},
            ],
        }

        result = updater._apply_updates(current_memory, update_data)

        # fact_stale 已删除 fact_fresh 保留(未使用年限)
        ids = {f["id"] for f in result["facts"]}
        assert ids == {"fact_fresh"}

    def test_guardrail_runs_when_staleness_review_disabled(self):
        """The apply-layer staleness guardrail runs unconditionally (independent
        of the staleness_review_enabled flag) as defense-in-depth."""
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                staleness_review_enabled=False,
                staleness_age_days=90,
                staleness_min_candidates=1,
                staleness_max_removals_per_cycle=10,
            )
        )
        current_memory = _make_memory(
            [
                _make_fact("fact_stale", days_ago=200),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [{"id": "fact_stale", "reason": "outdated"}],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert result["facts"] == []


# ________________apply_updates:寿命延长 staleFactsToExtend ________________________


class TestApplyUpdatesStaleFactsExtend:
    def test_extension_updates_expected_valid_days(self, caplog):
        updater = _make_updater(_memory_config(max_facts=100, staleness_age_days=90, staleness_max_lifetime_multiplier=10.0))
        current_memory = _make_memory([_make_fact("fact_stable", days_ago=100)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_stable", "extend_by_days": 365, "reason": "core skill"}],
        }

        # 延长记忆有效期只记录操作摘要，不能把正文或模型给出的理由写入日志。
        with caplog.at_level("INFO"):
            result = updater._apply_updates(current_memory, update_data)
        assert "core skill" not in caplog.text

        assert len(result["facts"]) == 1
        fact = result["facts"][0]
        assert "expected_valid_days" in fact
        # days_since ~= 100; new_evd = days_since
        # + 365. 允许 +/-1 如果测试跨越 a,则避免碎片化 UTC 午夜之间
        # _make_fact 财务报告和已审计财务报表 _apply_updates.
        assert abs(fact["expected_valid_days"] - (100 + 365)) <= 1

    def test_extension_not_capped_by_multiplier(self):
        # 扩展绕过 staleness_max_lifetime_multiplier 创建盖。
        # 一大块 extend_by_days (9999)乘以3.0(创建上限=
        # 270),应 NOT 被钉入270个 staleness_max_extension_days
        # 设置高(36500),使数值通过并隔离乘数检查。
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                staleness_age_days=90,
                staleness_max_lifetime_multiplier=3.0,
                staleness_max_extension_days=36500,
            )
        )
        current_memory = _make_memory([_make_fact("fact_a", days_ago=100)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_a", "extend_by_days": 9999}],
        }

        result = updater._apply_updates(current_memory, update_data)

        fact = result["facts"][0]
        expected = 100 + 9999
        assert abs(fact.get("expected_valid_days", 0) - expected) <= 1

    def test_extension_capped_by_max_extension_days(self):
        # staleness_max_extension_days 为延
        # 期规定了绝对安全上限，防止时间delta溢出和 LLM 误射。
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                staleness_age_days=90,
                staleness_max_lifetime_multiplier=20.0,
                staleness_max_extension_days=3650,
            )
        )
        current_memory = _make_memory([_make_fact("fact_a", days_ago=100)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_a", "extend_by_days": 9999}],
        }

        result = updater._apply_updates(current_memory, update_data)

        fact = result["facts"][0]
        # days_since +9999 + Q 3 650,所以绝对的盖子踢入
        assert fact.get("expected_valid_days") == 3650

    def test_huge_extend_by_days_does_not_overflow_next_cycle(self):
        # 递回: 在 staleness_max_extension_days,一个
        # LLM- 提供 extend_by_days=10**9 可以存储一个后来产
        # 生的值 OverflowError 在下一轮中时间delta( 天数=.)
        # _select_stale_candidates 呼叫， 永久断开记忆更新。
        cfg = _memory_config(
            max_facts=100,
            staleness_age_days=90,
            staleness_max_lifetime_multiplier=20.0,
            staleness_max_extension_days=3650,
        )
        updater = _make_updater(cfg)
        current_memory = _make_memory([_make_fact("fact_a", days_ago=100)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_a", "extend_by_days": 10**9}],
        }

        result = updater._apply_updates(current_memory, update_data)

        # 存储值必须在时间delta安全范围内
        assert result["facts"][0]["expected_valid_days"] == 3650
        # 下一轮候选人甄选不得增加 OverflowError
        candidates = _select_stale_candidates(result, cfg)
        assert isinstance(candidates, list)

    def test_removed_fact_cannot_be_extended(self):
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                staleness_age_days=90,
                staleness_max_lifetime_multiplier=10.0,
                staleness_max_removals_per_cycle=10,
            )
        )
        current_memory = _make_memory(
            [
                _make_fact("fact_gone", days_ago=150),
                _make_fact("fact_kept", days_ago=150),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [{"id": "fact_gone", "reason": "outdated"}],
            "staleFactsToExtend": [
                {"id": "fact_gone", "extend_by_days": 180},  # 忽略: 删除了此循环
                {"id": "fact_kept", "extend_by_days": 180},
            ],
        }

        result = updater._apply_updates(current_memory, update_data)

        ids = {f["id"] for f in result["facts"]}
        assert "fact_gone" not in ids
        assert "fact_kept" in ids
        kept = next(f for f in result["facts"] if f["id"] == "fact_kept")
        assert "expected_valid_days" in kept

    def test_non_candidate_fact_cannot_be_extended(self):
        """A fresh (non-stale) fact must be rejected by the candidate guardrail."""
        updater = _make_updater(_memory_config(max_facts=100, staleness_age_days=90))
        current_memory = _make_memory([_make_fact("fact_fresh", days_ago=5)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_fresh", "extend_by_days": 180}],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert "expected_valid_days" not in result["facts"][0]

    def test_empty_extensions_no_effect(self):
        updater = _make_updater(_memory_config(max_facts=100, staleness_age_days=90))
        current_memory = _make_memory([_make_fact("fact_a", days_ago=100)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
            "staleFactsToExtend": [],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1
        assert "expected_valid_days" not in result["facts"][0]

    def test_fractional_extend_by_days_below_one_is_silently_skipped(self):
        # extend_by_days =0.9 强迫为正 0,这不是正扩展
        # - 拒绝时必须不写出0-delta expected_valid_days。
        updater = _make_updater(_memory_config(max_facts=100, staleness_age_days=90))
        current_memory = _make_memory([_make_fact("fact_a", days_ago=100)])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_a", "extend_by_days": 0.9}],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert "expected_valid_days" not in result["facts"][0]

    def test_proposed_removal_not_extendable_even_when_cap_trims(self):
        # 当每周期取出上限的修剪实际删除时，
        # 仍然必须排除在上限后的拟议取出事实。
        # f_low (自信=0.6)和 f_high (自信=0.9)
        # 均被提议去除。所以，只有 f_low 上限被实际去除。
        # f_high 即使没有去除这个周期，也必须延长 NOT 上限。
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                staleness_age_days=90,
                staleness_max_removals_per_cycle=1,
            )
        )
        current_memory = _make_memory(
            [
                _make_fact("f_low", days_ago=120, confidence=0.6),
                _make_fact("f_high", days_ago=120, confidence=0.9),
            ]
        )
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [
                {"id": "f_low", "reason": "outdated"},
                {"id": "f_high", "reason": "outdated"},
            ],
            "staleFactsToExtend": [{"id": "f_high", "extend_by_days": 180}],
        }

        result = updater._apply_updates(current_memory, update_data)

        ids = {f["id"] for f in result["facts"]}
        assert "f_low" not in ids  # 删除( 最小置信度=0. 6 排序后。 上限= 1)
        assert "f_high" in ids  # 存活上限，但必须延长 NOT
        f_high = next(f for f in result["facts"] if f["id"] == "f_high")
        assert "expected_valid_days" not in f_high


# ── expected_valid_days 新的事实(创制-时间上限)


class TestNewFactsExpectedValidDays:
    def test_stored_on_new_fact(self):
        # evd=180在默认的上限(90 * 20.0 = 1800)内，所以存储为-is.
        updater = _make_updater(_memory_config(max_facts=100, fact_confidence_threshold=0.7))
        current_memory = _make_memory([])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [{**_DURABLE_USER_FACT, "content": "User speaks Spanish natively", "category": "knowledge", "confidence": 0.95, "expected_valid_days": 180}],
            "factsToRemove": [],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1
        assert result["facts"][0]["expected_valid_days"] == 180

    def test_creation_time_cap_applied_to_new_fact(self):
        # evd=3650 超过创建时间上限(90 * 3.0 = 270;被存储为270.
        updater = _make_updater(
            _memory_config(
                max_facts=100,
                fact_confidence_threshold=0.7,
                staleness_age_days=90,
                staleness_max_lifetime_multiplier=3.0,
            )
        )
        current_memory = _make_memory([])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [{**_DURABLE_USER_FACT, "content": "User prefers Python", "category": "knowledge", "confidence": 0.9, "expected_valid_days": 3650}],
            "factsToRemove": [],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1
        assert result["facts"][0]["expected_valid_days"] == 270  # 被夹住90 * 3

    def test_not_stored_when_absent(self):
        updater = _make_updater(_memory_config(max_facts=100, fact_confidence_threshold=0.7))
        current_memory = _make_memory([])
        update_data = {
            "user": {},
            "history": {},
            "newFacts": [{**_DURABLE_USER_FACT, "content": "User uses Python", "category": "knowledge", "confidence": 0.9}],
            "factsToRemove": [],
        }

        result = updater._apply_updates(current_memory, update_data)

        assert len(result["facts"]) == 1
        assert "expected_valid_days" not in result["facts"][0]


# ── 规范化 staleFactsToRemove ──


class TestNormalizeStaleFactsToRemove:
    def test_valid_entries(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [
                {"id": "fact_a", "reason": "User moved offices"},
                {"id": "fact_b", "reason": "Tech stack changed"},
            ],
        }
        result = _normalize_memory_update_data(data)
        assert len(result["staleFactsToRemove"]) == 2
        assert result["staleFactsToRemove"][0]["id"] == "fact_a"
        assert result["staleFactsToRemove"][1]["reason"] == "Tech stack changed"

    def test_missing_key(self):
        data = {"user": {}, "history": {}, "newFacts": [], "factsToRemove": []}
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToRemove"] == []

    def test_non_list_ignored(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": "not a list",
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToRemove"] == []

    def test_non_dict_entries_skipped(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": ["just a string", 42, {"id": "fact_ok", "reason": "valid"}],
        }
        result = _normalize_memory_update_data(data)
        assert len(result["staleFactsToRemove"]) == 1
        assert result["staleFactsToRemove"][0]["id"] == "fact_ok"

    def test_empty_id_skipped(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [{"id": "", "reason": "no id"}],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToRemove"] == []

    def test_non_string_reason_defaulted(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [{"id": "fact_a", "reason": 123}],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToRemove"][0]["reason"] == ""

    def test_missing_reason_defaulted(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToRemove": [{"id": "fact_a"}],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToRemove"][0]["reason"] == ""


# ── 规范化 staleFactsToExtend ──


class TestNormalizeStaleFactsToExtend:
    def test_valid_entries(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToExtend": [
                {"id": "fact_a", "extend_by_days": 365, "reason": "core skill"},
            ],
        }
        result = _normalize_memory_update_data(data)
        assert len(result["staleFactsToExtend"]) == 1
        assert result["staleFactsToExtend"][0]["id"] == "fact_a"
        assert result["staleFactsToExtend"][0]["extend_by_days"] == 365

    def test_float_extend_by_days_coerced_to_int(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_a", "extend_by_days": 90.7}],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToExtend"][0]["extend_by_days"] == 90

    def test_fractional_below_one_dropped(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_a", "extend_by_days": 0.9}],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToExtend"] == []

    def test_zero_and_negative_dropped(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToExtend": [
                {"id": "fact_a", "extend_by_days": 0},
                {"id": "fact_b", "extend_by_days": -5},
            ],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToExtend"] == []

    def test_missing_key(self):
        data = {"user": {}, "history": {}, "newFacts": [], "factsToRemove": []}
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToExtend"] == []

    def test_non_string_id_skipped(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToExtend": [{"id": 123, "extend_by_days": 365}],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToExtend"] == []

    def test_missing_extend_by_days_skipped(self):
        data = {
            "user": {},
            "history": {},
            "newFacts": [],
            "factsToRemove": [],
            "staleFactsToExtend": [{"id": "fact_a", "reason": "no days"}],
        }
        result = _normalize_memory_update_data(data)
        assert result["staleFactsToExtend"] == []


# · 一体化:_prepare_update_prompt


class TestPrepareUpdatePromptStaleness:
    def test_staleness_section_included_when_triggered(self):
        old_facts = [_make_fact(f"fact_{i}", days_ago=100) for i in range(5)]
        memory = _make_memory(old_facts)
        updater = _make_updater(
            _memory_config(staleness_review_enabled=True, staleness_age_days=90, staleness_min_candidates=3),
            memory=memory,
        )

        msg = MagicMock()
        msg.type = "human"
        msg.content = "Hello, I'm using React now"

        result = updater._prepare_update_prompt(
            messages=[msg],
            agent_name=None,
            signals=frozenset(),
        )

        assert result is not None
        _, messages = result
        prompt = "\n".join(m.content for m in messages)
        assert "Staleness Review" in prompt
        assert "<stale_facts>" in prompt

    def test_staleness_section_omitted_when_not_triggered(self):
        memory = _make_memory([])  # 完全没有事实
        updater = _make_updater(
            _memory_config(staleness_review_enabled=True, staleness_age_days=90, staleness_min_candidates=3),
            memory=memory,
        )

        msg = MagicMock()
        msg.type = "human"
        msg.content = "Hello"

        result = updater._prepare_update_prompt(
            messages=[msg],
            agent_name=None,
            signals=frozenset(),
        )

        assert result is not None
        _, messages = result
        prompt = "\n".join(m.content for m in messages)
        assert "Staleness Review" not in prompt
        assert "<stale_facts>" not in prompt

    def test_staleness_section_omitted_when_disabled(self):
        old_facts = [_make_fact(f"fact_{i}", days_ago=200) for i in range(10)]
        memory = _make_memory(old_facts)
        updater = _make_updater(
            _memory_config(staleness_review_enabled=False),
            memory=memory,
        )

        msg = MagicMock()
        msg.type = "human"
        msg.content = "Hello"

        result = updater._prepare_update_prompt(
            messages=[msg],
            agent_name=None,
            signals=frozenset(),
        )

        assert result is not None
        _, messages = result
        prompt = "\n".join(m.content for m in messages)
        assert "Staleness Review" not in prompt

    def test_staleness_section_shows_valid_annotation(self):
        old_facts = [_make_fact("f1", days_ago=400, expected_valid_days=365) for _ in range(3)]
        memory = _make_memory(old_facts)
        updater = _make_updater(
            _memory_config(staleness_review_enabled=True, staleness_age_days=90, staleness_min_candidates=3),
            memory=memory,
        )

        msg = MagicMock()
        msg.type = "human"
        msg.content = "Hello"

        result = updater._prepare_update_prompt(
            messages=[msg],
            agent_name=None,
            signals=frozenset(),
        )

        assert result is not None
        _, prompt = result
        # 聊天-信息外部化后，即为 SystemMessage, HumanMessage ];
        # 将 staleness 部分注入用户信息。
        assert any("valid:365d" in getattr(m, "content", "") for m in prompt)
