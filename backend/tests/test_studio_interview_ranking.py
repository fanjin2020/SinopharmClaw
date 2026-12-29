"""访谈按完整数量解释排名，不能忽略作者的限制。"""

import pytest

from app.gateway.skill_studio.interview_ranking import parse_ranking, ranking_mentions


@pytest.mark.parametrize(
    "text, expected",
    [
        ("按公司看月销售，前五名，同比", ("top", 5)),
        ("取前 ８０ 名", ("top", 80)),
        ("倒数两名", ("bottom", 2)),
        ("后十名", ("bottom", 10)),
        ("前十一", ("top", 11)),
        ("后七十九名", ("bottom", 79)),
        ("前八十名", ("top", 80)),
        ("Top1", ("top", 1)),
        ("TOP-10", ("top", 10)),
        ("按公司看前3，11月同比", ("top", 3)),
        ("按公司 BOTTOM 5", ("bottom", 5)),
        ("Top twenty-five", ("top", 25)),
        ("Piano Top 5", ("top", 5)),
        ("bottom five", ("bottom", 5)),
        ("先看前五名，并突出前5名", ("top", 5)),
        ("不要前五名，改后五", ("bottom", 5)),
        ("取消排名，改看后十名", ("bottom", 10)),
        ("不看后10名，只看前3名", ("top", 3)),
        ("前3个月按公司汇总后取前十名", ("top", 10)),
    ],
)
def test_rank_direction_and_count(text, expected):
    assert parse_ranking(text) == expected


@pytest.mark.parametrize("text", ["前100名", "TOP 81", "bottom 1234", "后八十一名", "前一百名", "前0名", "后零名", "前8.5名", "前五到十名", "前10%", "top -5", "top one hundred", "前1,000名", "前负五名", "前五点五名"])
def test_invalid_limit_never_applies_a_numeric_prefix(text):
    with pytest.raises(ValueError, match="1 到 80"):
        parse_ranking(text)


@pytest.mark.parametrize("text", ["前5名及后5名", "前五名和倒数三名", "top 10 / bottom 5", "前后各五名", "首尾五名"])
def test_one_direction_per_step(text):
    with pytest.raises(ValueError, match="方向"):
        parse_ranking(text)


def test_different_counts_require_clarification():
    with pytest.raises(ValueError, match="数量"):
        parse_ranking("前五名或前八名")


@pytest.mark.parametrize("text", ["不要排名，改成环比", "关闭排名", "取消排名", "不限排名", "不再排名", "去掉前五名", "取消 TOP 10", "remove ranking", "no top 5", "前五名，取消排名", "取消排名前五"])
def test_disable_ranking(text):
    assert parse_ranking(text) == ("", 10)


@pytest.mark.parametrize("text", ["前天", "前3个月", "前三季度", "后两年", "2026年后", "前一年同比", "后十天增长", "上月营业额", "desktop 5"])
def test_time_periods_and_unrelated_words_are_not_ranks(text):
    assert parse_ranking(text) is None


def test_manual_text_can_contain_multiple_rankings():
    assert ranking_mentions("前五名跟后十名对比，不看前一年的数据。") == [("top", 5), ("bottom", 10)]
    assert ranking_mentions("不要前五名，换为后八名") == [("bottom", 8)]
    assert ranking_mentions("只列前 100 名。") == [("top", 100)]
