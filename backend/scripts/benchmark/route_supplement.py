"""按应用汇总脱敏的补选验收记录。

在后端目录运行 python -m scripts.benchmark.route_supplement < cases.jsonl。
每行必须有独立审核的 target、初始 candidates、实际查得的 catalog、自动执行回执
automatic 和补选提交回执 confirmed。目标均为 [应用编号, 智能体编号, 技能编号]。
未搜索时 catalog 为 null，搜索无结果为 []。未执行、未提交的回执分别填 null。
不接收问题、数据、账号或确认令牌，不将用户点击视为正确答案。
"""

import json
import sys
from collections import Counter, defaultdict
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(min_length=1, max_length=256)]
Target = tuple[Identifier, Identifier, Identifier]


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    target: Target
    candidates: list[Target]
    catalog: list[Target] | None
    automatic: Target | None
    confirmed: Target | None


def summarize(records):
    totals = defaultdict(Counter)
    for row in records:
        item = Review.model_validate(row)
        counts = totals[item.target[0]]
        counts["cases"] += 1
        counts["wrong_automatic"] += int(item.automatic is not None and item.automatic != item.target)
        found = item.target in item.candidates
        counts["candidate_hits"] += int(found)
        # 未打开补选目录时无法证明目标不存在，不把缺失观测算作失败。
        counts["observed"] += int(found or item.catalog is not None)
        counts["findable"] += int(found or item.target in (item.catalog or []))
        counts["attempts"] += int(item.catalog is not None)
        counts["successes"] += int(item.target == item.confirmed and item.target in (item.catalog or []))
    return {
        app: dict(
            counts,
            findable_rate=counts["findable"] / counts["observed"] if counts["observed"] else None,
            supplement_success_rate=counts["successes"] / counts["attempts"] if counts["attempts"] else None,
        )
        for app, counts in sorted(totals.items())
    }


if __name__ == "__main__":
    print(json.dumps(summarize(json.loads(line) for line in sys.stdin if line.strip()), ensure_ascii=False, indent=2))
