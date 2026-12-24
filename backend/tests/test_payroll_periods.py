"""验证跨年薪酬只依据可见人员确定期间，跨库环境不混用数据标识。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from sinopharm.persistence.organization import details  # noqa: F401  注册任职表的组织外键
from sinopharm.tools.hr_database import HRDatabaseQuery


@pytest.mark.parametrize("start,end", [(202600, 202612), (202613, 202702), (202701, 202612), (None, 202704), (202601, None)])
def test_reject_invalid_periods(start, end):
    with pytest.raises(ValidationError):
        HRDatabaseQuery(action="metric", metrics=["实发薪酬"], period_start=start, period_end=end)


def test_report_period_must_be_explicit_and_can_cross_years():
    from sinopharm.tools.hr_database import MetricRequest

    months = MetricRequest(metrics=["已发布薪酬指标"], period_start=202612, period_end=202702, monthly=True)
    assert months.period_start == 202612 and months.period_end == 202702
    with pytest.raises(ValidationError):
        MetricRequest(metrics=["已发布薪酬指标"], monthly=True)


def test_published_migrations_use_frozen_definitions():
    versions = Path(__file__).parents[1] / "packages/harness/sinopharm/persistence/migrations/versions"
    for number in (f"{version:04}" for version in range(57, 64)):
        assert "from sinopharm.persistence." not in next(versions.glob(number + "_*.py")).read_text(encoding="utf8")
